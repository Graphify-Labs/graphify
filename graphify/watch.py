# monitor a folder and auto-trigger --update when files change
from __future__ import annotations
import contextlib
import errno
import inspect
import json
import logging
import os
import posixpath
import multiprocessing
import re
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Callable

# Single source of truth in graphify.paths (#1423); re-exported as _GRAPHIFY_OUT.
from graphify.paths import (
    GRAPHIFY_OUT as _GRAPHIFY_OUT,
    is_absolute_any_platform,
    os_replace_with_fallback,
    write_text_atomic,
    resolve_cached,
)

logger = logging.getLogger(__name__)
_PENDING_FILENAME = ".pending_changes"
_PENDING_FULL_FILENAME = ".pending_full"
_PENDING_INCREMENTAL_FILENAME = ".pending_incremental"
_PENDING_DRAIN_MAX_PASSES = 20


def _queue_pending(out_dir: Path, changed_paths: list[Path]) -> None:
    """Append ``changed_paths`` to ``out_dir/.pending_changes`` (one per line).

    Used by a post-commit hook process that cannot acquire ``_rebuild_lock``
    so its change set is not silently dropped (#1059). The lock-holding
    process drains this file before and after its rebuild and merges the
    contents with its own change set.

    Opened in append mode so concurrent writers do not clobber each other on
    POSIX; each ``write()`` of a small payload is effectively atomic. A
    trailing newline is always written so partial-line corruption stays
    confined to the offending entry and is skipped on drain.
    """
    if not changed_paths:
        return
    out_dir.mkdir(parents=True, exist_ok=True)
    pending = out_dir / _PENDING_FILENAME
    payload = "".join(f"{os.fspath(p)}\n" for p in changed_paths)
    with open(pending, "a", encoding="utf-8") as fh:
        fh.write(payload)


def _drain_pending(out_dir: Path) -> list[Path]:
    """Read + unlink ``out_dir/.pending_changes`` and return deduplicated paths.

    Returns an empty list if the file does not exist. Empty/whitespace lines
    are silently skipped so a partial concurrent write that left only a
    fragment cannot poison the merge.
    """
    pending = out_dir / _PENDING_FILENAME
    if not pending.exists():
        return []
    try:
        raw = pending.read_text(encoding="utf-8")
    except OSError:
        return []
    # Unlink BEFORE returning so a crash between read and process retains the
    # data in the next caller's view via the lines we are about to return —
    # i.e. losing the file after reading is fine, losing it before would be a
    # bug. Use missing_ok to tolerate a racing drain on platforms where
    # rename/unlink may interleave.
    with contextlib.suppress(FileNotFoundError):
        pending.unlink()
    seen: set[str] = set()
    out: list[Path] = []
    for line in raw.splitlines():
        s = line.strip()
        if not s or s in seen:
            continue
        seen.add(s)
        out.append(Path(s))
    return out


def _queue_pending_full(out_dir: Path) -> None:
    """Record that a full-corpus rebuild was requested but could not run.

    Full requests (watcher, post-checkout hook) have no path list to append to
    ``.pending_changes``, so they leave a marker file instead. The lock-holder
    consumes it and runs one more full pass before releasing (#4274).

    A derived incremental request has no path list either, but it needs a pass of
    its own kind rather than a full one; that is
    :func:`_queue_pending_incremental`.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / _PENDING_FULL_FILENAME).touch()


def _drain_pending_full(out_dir: Path) -> bool:
    """Consume the full-rebuild marker. Returns True if one was queued."""
    try:
        (out_dir / _PENDING_FULL_FILENAME).unlink()
    except FileNotFoundError:
        return False
    return True


def _queue_pending_incremental(out_dir: Path) -> None:
    """Record that an incremental rebuild was requested but could not run.

    An incremental request names no paths: it derives its change set from the
    manifest *inside* the lock (#4740). So it cannot append to
    ``.pending_changes``, and ``.pending_full`` would be a lie — the drain runs
    after the lock the caller then wins, so a full marker would upgrade that
    caller's own pass to a full rebuild. This third marker says the one thing the
    other two cannot: run an incremental pass.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / _PENDING_INCREMENTAL_FILENAME).touch()


def _drain_pending_incremental(out_dir: Path) -> bool:
    """Consume the incremental-rebuild marker. Returns True if one was queued."""
    try:
        (out_dir / _PENDING_INCREMENTAL_FILENAME).unlink()
    except FileNotFoundError:
        return False
    return True


# Build options that must survive into later rebuilds. The initial `extract`
# scan honours `--exclude`, but `update`/`watch`/hook rebuilds re-run detect()
# and would silently re-include excluded paths unless the patterns are persisted
# (#1886). We store them beside the graph so any rebuild driver can re-apply them.
_BUILD_CONFIG_FILENAME = ".graphify_build.json"


def _write_build_config(
    out_dir: Path,
    *,
    excludes: "list[str] | None",
    gitignore: bool | None = None,
    code_only: bool | None = None,
) -> None:
    """Persist corpus-shaping options under ``out_dir``.

    Best effort and non clobbering: omitted options retain their existing values.
    ``code_only`` records that the graph was built with ``extract --code-only``
    so a later hook/update/watch rebuild keeps that scope (#4923).
    """
    if not excludes and gitignore is None and code_only is None:
        return
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / _BUILD_CONFIG_FILENAME
        try:
            config = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        except (OSError, json.JSONDecodeError):
            config = {}
        if not isinstance(config, dict):
            config = {}
        if excludes:
            config["excludes"] = list(excludes)
        if gitignore is not None:
            config["gitignore"] = gitignore
        if code_only is not None:
            config["code_only"] = code_only
        path.write_text(json.dumps(config), encoding="utf-8")
    except OSError:
        pass


def _read_build_excludes(out_dir: Path) -> list[str]:
    """Return the persisted ``--exclude`` patterns for this graph, or []."""
    try:
        path = out_dir / _BUILD_CONFIG_FILENAME
        if path.is_file():
            cfg = json.loads(path.read_text(encoding="utf-8"))
            ex = cfg.get("excludes") if isinstance(cfg, dict) else None
            if isinstance(ex, list):
                return [str(x) for x in ex if isinstance(x, str) and x]
    except (OSError, json.JSONDecodeError):
        pass
    return []


def _read_build_gitignore(out_dir: Path) -> bool:
    """Return whether rebuilds should honor VCS ignore files (default True)."""
    try:
        path = out_dir / _BUILD_CONFIG_FILENAME
        if path.is_file():
            cfg = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(cfg, dict) and isinstance(cfg.get("gitignore"), bool):
                return cfg["gitignore"]
    except (OSError, json.JSONDecodeError):
        pass
    return True


def _read_build_code_only(out_dir: Path) -> bool:
    """Return whether the graph was built with ``--code-only`` (default False).

    A rebuild has no CLI flag of its own, so this record is the only way it can
    tell a deliberately code-only graph from a full one (#4923).
    """
    try:
        path = out_dir / _BUILD_CONFIG_FILENAME
        if path.is_file():
            cfg = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(cfg, dict) and cfg.get("code_only") is True:
                return True
    except (OSError, json.JSONDecodeError):
        pass
    return False


def _merge_changed_paths(*sources: "list[Path] | None") -> list[Path]:
    """Concatenate path lists, preserving order and dropping duplicates.

    Used to combine a hook process's own ``changed_paths`` with the drained
    contents of ``.pending_changes`` so the lock-holding rebuild covers
    every queued commit's worth of files (#1059).
    """
    seen: set[str] = set()
    out: list[Path] = []
    for src in sources:
        if not src:
            continue
        for p in src:
            key = os.fspath(p)
            if key in seen:
                continue
            seen.add(key)
            out.append(p)
    return out


def _salted_stub_holders(
    stored_nodes: list[dict],
    stored_edges: list[dict],
    identity: "Callable[[str], str | None]",
    root: Path,
) -> "dict[str, set[str]]":
    """Bare id -> the files that hold a path-salted sourceless stub of it.

    A type no file defines (Swift ``Int``, Scala ``String``) is a sourceless
    stub. When two files of one batch reference it, extract() salts a copy per
    file: ``a_swift_int``, ``b_swift_int``. The stored stub has no
    ``source_file`` (and its ``origin_file`` hint is not persisted), so its
    owner is read from its edges: a salted copy is referenced from one file
    only, its id starts with that file's ``make_id(<path>)`` prefix, and the
    rest of the id is the id of its label. The label check keeps out a bare
    stub whose own name merely starts like the path (a type ``A_Swift_Int``
    in ``A.swift``). Anything else is not a salted stub and is left out.
    """
    from graphify.ids import make_id

    stubs = {
        node["id"]: node.get("label") for node in stored_nodes
        if isinstance(node.get("id"), str) and node["id"] and not node.get("source_file")
    }
    if not stubs:
        return {}
    referrers: dict[str, set[str]] = {}
    for edge in stored_edges:
        source_file = edge.get("source_file")
        if not isinstance(source_file, str) or not source_file:
            continue
        for end in (edge.get("target"), edge.get("source")):
            if isinstance(end, str) and end in stubs:
                referrers.setdefault(end, set()).add(source_file)

    owners: dict[str, "tuple[str, str] | None"] = {}
    holders: dict[str, set[str]] = {}
    for nid, files in referrers.items():
        if len(files) != 1:
            continue
        raw = next(iter(files))
        if raw not in owners:
            owner = None
            source = identity(raw)
            if source:
                try:
                    rel = Path(os.path.abspath(source)).relative_to(root)
                except ValueError:
                    rel = None
                if rel is not None:
                    owner = (source, make_id(rel.as_posix()) + "_")
            owners[raw] = owner
        owner = owners[raw]
        if owner is None:
            continue
        source, prefix = owner
        if not nid.startswith(prefix) or len(nid) == len(prefix):
            continue
        bare = nid[len(prefix):]
        label = stubs[nid]
        if isinstance(label, str) and make_id(label) == bare:
            holders.setdefault(bare, set()).add(source)
    return holders


def _context_salted_stub_ids(
    stored_nodes: list[dict],
    stored_edges: list[dict],
    identity: "Callable[[str], str | None]",
    root: Path,
    live: "set[str | None]",
) -> "set[str]":
    """Bare stub ids a live file outside this run's batch already holds salted.

    A re-extracted file that references the same type must salt its copy too,
    as a full build would: the collision is with a file the batch does not
    contain. ``live`` holds the identities of the unchanged, still-scanned files.
    """
    holders = _salted_stub_holders(stored_nodes, stored_edges, identity, root)
    return {bare for bare, files in holders.items() if files & live}


def _id_collision_partners(
    targets: list[Path],
    deleted: "set[str]",
    code_files: list[Path],
    stored_nodes: list[dict],
    identity: "Callable[[str], str | None]",
    root: Path,
    exclude: "set[Path]",
    stored_edges: "list[dict] | None" = None,
) -> list[Path]:
    """Corpus files that must be re-extracted together with ``targets``.

    extract() salts a node id two files both produce (``sample.go`` and
    ``sample.java`` both yield ``sample_dataprocessor``; two XAML files both
    yield ``binding_username``) into ``make_id(<path>, <id>)``, but only when
    the colliding files are extracted in the same batch. An incremental run
    that re-extracted one of them alone gave it the bare id a full build never
    uses, and deleting one left the others on salted ids, so the graph drifted
    from a full build of the same tree.

    Partners are found two ways: files with the same file-node id as a target
    (catches a newly added sibling), and files holding a salted node whose bare
    id a target's or deleted file's salted node also carries. The second is
    repeated until no new file joins, because a partner can collide with yet
    another file on a different id.

    A salted sourceless stub (``stored_edges`` given) needs no such partner
    while another unchanged file holds it: extract() is told the id is taken
    (``_context_salted_stub_ids``). Only the last other holder is joined, when a
    target or deleted file shared the stub with exactly one unchanged file:
    that file returns to the bare id if it ends up the only one referencing it.
    """
    from graphify.extract import _file_node_id
    from graphify.ids import make_id

    # The corpus scan and the stored sources ask for the same paths, and
    # pathlib's relative_to walks every parent of root, so each is resolved once.
    rels: dict[str, Path | None] = {}

    def _rel(path: str | Path) -> "Path | None":
        key = os.fspath(path)
        if key not in rels:
            try:
                rels[key] = Path(os.path.abspath(key)).relative_to(root)
            except ValueError:
                rels[key] = None
        return rels[key]

    corpus: dict[str, Path] = {}
    for path in code_files:
        absolute = Path(os.path.abspath(path))
        if absolute not in exclude and absolute.is_file():
            corpus[absolute.as_posix()] = absolute

    # Salted nodes per stored source: (source identity, bare id). A source
    # holds many nodes, so its salt prefix is derived once, not per node.
    salted: list[tuple[str, str]] = []
    prefixes: dict[str, str | None] = {}
    for node in stored_nodes:
        nid = node.get("id")
        source = identity(node.get("source_file") or "")
        if not isinstance(nid, str) or not source:
            continue
        if source not in prefixes:
            rel = _rel(source)
            prefixes[source] = None if rel is None else make_id(rel.as_posix()) + "_"
        prefix = prefixes[source]
        if prefix is not None and nid.startswith(prefix) and len(nid) > len(prefix):
            salted.append((source, nid[len(prefix):]))

    group = {Path(os.path.abspath(p)).as_posix() for p in targets} | set(deleted)
    stems = {_file_node_id(r) for r in map(_rel, group) if r is not None}
    for key in corpus:
        rel = _rel(key)
        if rel is not None and _file_node_id(rel) in stems:
            group.add(key)

    if stored_edges:
        changed = set(group)
        for bare, files in sorted(
            _salted_stub_holders(stored_nodes, stored_edges, identity, root).items()
        ):
            if not files & changed:
                continue
            others = sorted(f for f in files - changed if f in corpus)
            if len(others) == 1:
                group.add(others[0])

    while True:
        bare = {raw for source, raw in salted if source in group}
        joined = {source for source, raw in salted if raw in bare and source not in group}
        if not joined:
            break
        group |= joined

    have = {Path(os.path.abspath(p)).as_posix() for p in targets}
    return [corpus[key] for key in sorted(group - have) if key in corpus]


# ``includes`` covers template composition (EJS ``include()``, Blade ``@include``):
# a full build gives an include of a deleted partial a stub node, like an import.
_IMPORT_EDGE_RELATIONS = frozenset({"imports", "imports_from", "re_exports", "includes"})


def _invalidated_import_partners(
    targets: list[Path],
    invalidated: "set[str]",
    code_files: list[Path],
    stored_nodes: list[dict],
    stored_edges: list[dict],
    identity: "Callable[[str], str | None]",
    exclude: "set[Path]",
) -> list[Path]:
    """Unchanged live importers and Java package peers of invalidated files.

    Deletions remove call endpoints; Java declaration edits can retarget calls
    while all old nodes remain. Re-extracting recorded importers, including
    transitive import/re-export dependencies, resolves against the current corpus.
    Recorded Java package peers need no explicit import to use a provider.
    """
    if not invalidated:
        return []

    corpus: dict[str, Path] = {}
    for path in code_files:
        absolute = Path(os.path.abspath(path))
        if absolute in exclude or not absolute.is_file():
            continue
        key = identity(str(absolute))
        if key:
            corpus[key] = absolute

    node_source: dict[str, str] = {}
    java_packages: dict[str, set[str]] = {}
    for node in stored_nodes:
        nid = node.get("id")
        sf = node.get("source_file")
        if isinstance(nid, str) and sf:
            key = identity(str(sf))
            if key:
                node_source[nid] = key
                java_type = node.get("_java_type")
                if key.lower().endswith(".java") and isinstance(java_type, dict):
                    package = java_type.get("package")
                    if isinstance(package, str):
                        java_packages.setdefault(package, set()).add(key)

    affected = set(invalidated)
    for files in java_packages.values():
        if files & invalidated:
            affected |= files & corpus.keys()
    while True:
        added: set[str] = set()
        for edge in stored_edges:
            if edge.get("relation") not in _IMPORT_EDGE_RELATIONS:
                continue
            edge_file = identity(str(edge.get("source_file") or ""))
            if not edge_file or edge_file not in corpus or edge_file in affected:
                continue
            src_file = node_source.get(str(edge.get("source") or ""))
            tgt_file = node_source.get(str(edge.get("target") or ""))
            if src_file in affected or tgt_file in affected:
                added.add(edge_file)
        if not added:
            break
        affected |= added

    # SQL names a table, view or routine another file defines only through a
    # sourceless stub, which the build binds to the definition. Once the defining
    # file is gone, a full build leaves the referrer on that stub; an unchanged
    # referrer holding the bound edge must re-extract to get it back. Every SQL
    # edge but `contains` can cross files this way. The deleted file's own nodes
    # are all that disappear, so this does not chain.
    for edge in stored_edges:
        if edge.get("relation") == "contains":
            continue
        raw_file = str(edge.get("source_file") or "")
        if not raw_file.lower().endswith(".sql"):
            continue
        edge_file = identity(raw_file)
        if not edge_file or edge_file not in corpus or edge_file in affected:
            continue
        if node_source.get(str(edge.get("target") or "")) in invalidated:
            affected.add(edge_file)

    have = {key for p in targets if (key := identity(str(p)))}
    return [corpus[key] for key in sorted(affected - invalidated - have) if key in corpus]


# A file with one of these stems is imported by its directory (`./lib` for
# `lib/index.ts`, `pkg.mod` for `pkg/mod/__init__.py`, `mod m` for `m/mod.rs`).
_DIRECTORY_MODULE_STEMS = frozenset({"index", "__init__", "mod"})
_TS_DECLARATION_SUFFIXES = frozenset({".ts", ".mts", ".cts"})


def _added_import_partners(
    targets: list[Path],
    code_files: list[Path],
    stored_nodes: list[dict],
    stored_edges: list[dict],
    identity: "Callable[[str], str | None]",
    exclude: "set[Path]",
) -> list[Path]:
    """Unchanged files waiting on an unresolved import that an added file may satisfy.

    An importer extracted before the file it imports existed holds an
    unresolved-import placeholder (``a``, ``ref_m``, ``pkg_sub_a``,
    ``go_pkg_ex_p``) and none of the import/call edges a full build draws into
    the file once it exists. Only re-extracting the importer re-resolves it.

    A placeholder names the import, so its id ends with the module the import
    resolves to: the added file's stem, or its directory for a directory module
    (an ``index`` / ``__init__`` / ``mod`` file, or any Go file, since Go
    imports a package directory). Only placeholders whose id ends with one of
    those names, as whole ``_``-separated tokens, are followed; a directory
    name elsewhere in an id (``src``, ``lib``) matches nothing. Placeholders do
    not say whether they stand for an external package or a missing project
    file, so a same-named package can still widen the run: that only costs a
    re-extraction, never a wrong edge.

    A Rust `use crate::m::f;` placeholders on the ITEM it binds (`f`, the name
    later calls in the file reference), not the module (`m`), so an added
    `m.rs` never satisfies the id check above (#5725). Such an edge carries
    its own path segments in `_rust_use_module_path` regardless of what its
    target id is; an edge whose segments name an added file's module, between
    the path's root and its final (item) segment, widens the run the same way.
    """
    from graphify.build import _is_ast_tier
    from graphify.ids import make_id

    corpus: dict[str, Path] = {}
    for path in code_files:
        absolute = Path(os.path.abspath(path))
        if absolute in exclude or not absolute.is_file():
            continue
        key = identity(str(absolute))
        if key:
            corpus[key] = absolute

    stored_sources: set[str] = set()
    placeholders: set[str] = set()
    for node in stored_nodes:
        nid = node.get("id")
        if not isinstance(nid, str) or not nid:
            continue
        source = identity(str(node.get("source_file"))) if node.get("source_file") else None
        if source:
            stored_sources.add(source)
        else:
            placeholders.add(nid)

    have = {key for p in targets if (key := identity(str(p)))}
    names: set[str] = set()
    added_java: set[str] = set()
    for key in have - stored_sources:
        path = Path(key)
        if path.suffix == ".java":
            added_java.add(path.name)
        stem = path.stem
        # `./api` resolves to `api.d.ts` too: its module name is `api`, not `api.d`.
        if path.suffix.lower() in _TS_DECLARATION_SUFFIXES and stem.lower().endswith(".d"):
            stem = stem[:-2]
        directory = path.suffix.lower() == ".go" or stem in _DIRECTORY_MODULE_STEMS
        for part in ((stem, path.parent.name) if directory else (stem,)):
            name = make_id(part)
            if name:
                names.add(name)
    if not names:
        return []
    # A missing Java import can alias a file in another package (#6231). Its target
    # then has source, so the placeholder check alone misses it when the real file arrives.
    java_aliases = {
        node["id"] for node in stored_nodes
        if node.get("id") and str(node.get("label") or "").endswith(".java")
        and Path(str(node.get("source_file") or "")).name in added_java
    } if added_java else set()
    waiting = {
        nid for nid in placeholders
        if any(nid == name or nid.endswith(f"_{name}") for name in names)
    }

    partners: set[str] = set()
    for edge in stored_edges:
        if not _is_ast_tier(edge):
            continue
        target = edge.get("target")
        hit = target in waiting or (
            target in java_aliases and edge.get("relation") == "imports"
            and str(edge.get("source_file") or "").endswith(".java")
        )
        if not hit and target in placeholders:
            path_info = edge.get("_rust_use_module_path")
            segments = path_info.get("segments") if isinstance(path_info, dict) else None
            if isinstance(segments, list) and len(segments) > 2:
                hit = any(
                    make_id(str(segment)) in names for segment in segments[1:-1]
                )
        if not hit:
            continue
        owner = identity(str(edge.get("source_file"))) if edge.get("source_file") else None
        if owner and owner not in have and owner in corpus:
            partners.add(owner)
    return [corpus[key] for key in sorted(partners)]


# Comments and string/rune literals, blanked before the Go declarations scan so
# a `type T` inside one is not taken for a declaration. Newlines are kept.
_GO_SKIP_RE = re.compile(
    r"//[^\n]*|/\*[\s\S]*?\*/|\"(?:\\.|[^\"\\\n])*\"|`[^`]*`|'(?:\\.|[^'\\\n])*'"
)
# A Go identifier starts with a Unicode letter or `_` (not a digit).
_GO_TOKEN_RE = re.compile(r"[^\W\d]\w*|[{}()\[\];\n]")
_GO_LABEL_RE = re.compile(r"^\.?([^\W\d]\w*)")


def _go_declared_names(path: str) -> "set[str]":
    """Top-level names a Go file declares that its package can use unimported.

    `type T`, each spec of a `type ( ... )` group, `func F` and `func (r R) M`,
    at any indentation. Struct fields and interface methods (inside braces),
    and anything in a comment or literal, are not declarations.
    """
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set()
    text = _GO_SKIP_RE.sub(lambda m: "\n" * m.group(0).count("\n") or " ", text)
    tokens = _GO_TOKEN_RE.findall(text)
    names: set[str] = set()
    braces = 0  # { } nesting
    parens = 0  # ( ) and [ ] nesting
    group = None  # paren depth inside an open `type ( ... )` group
    spec_start = False  # next identifier in the group starts a spec
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "{":
            braces += 1
        elif tok == "}":
            braces = max(braces - 1, 0)
        elif tok in "([":
            parens += 1
        elif tok in ")]":
            parens = max(parens - 1, 0)
            if group is not None and parens < group:
                group = None
        if braces:
            i += 1
            continue
        if group is not None:
            if tok in ("\n", ";") or (tok == "(" and parens == group):
                spec_start = parens == group
            elif spec_start and tok not in "()[]":
                names.add(tok)
                spec_start = False
            i += 1
            continue
        if parens == 0 and tok in ("type", "func") and (i == 0 or tokens[i - 1] in ("\n", ";")):
            j = i + 1
            while j < len(tokens) and tokens[j] == "\n":
                j += 1
            if tok == "type" and j < len(tokens) and tokens[j] == "(":
                parens += 1
                group, spec_start = parens, True
                i = j + 1
                continue
            if tok == "func" and j < len(tokens) and tokens[j] == "(":
                depth = 0  # skip the receiver `(r *R)`
                while j < len(tokens):
                    depth += {"(": 1, ")": -1}.get(tokens[j], 0)
                    j += 1
                    if depth == 0:
                        break
            if j < len(tokens) and tokens[j] not in "{}()[];\n":
                names.add(tokens[j])
            i = j
            continue
        i += 1
    return names


def _go_package_partners(
    targets: list[Path],
    deleted: "set[str]",
    code_files: list[Path],
    stored_nodes: list[dict],
    stored_edges: list[dict],
    identity: "Callable[[str], str | None]",
    exclude: "set[Path]",
    already: "list[Path] | None" = None,
) -> list[Path]:
    """Unchanged Go files whose same-package reference a changed file moves.

    A Go file names the types and functions of its own package with no
    import, and their ids are scoped to the package, not the file
    (``proj_base`` for ``type Base`` in any file of the package). So no import
    edge ties ``b.go``'s ``embeds`` / ``references`` edge to the ``a.go`` that
    declares the type, and none of the other passes re-extract ``b.go`` when
    ``a.go`` changes:

    * ``a.go`` is added, or edited to declare ``Base``: ``b.go`` stays on the
      bare ``base`` placeholder it got while nothing declared the type.
    * ``a.go`` is deleted, or edited to drop ``Base``: ``b.go``'s edge to
      ``proj_base`` goes with the node, where a full build keeps the
      placeholder.

    A sibling in a changed file's directory is re-extracted only when one of
    its AST edges ends on a placeholder that a changed file now declares, or
    on a node of a changed or deleted file whose name that file no longer
    declares. Moving ``Base`` between two files keeps its id and widens
    nothing.
    """
    from graphify.build import _is_ast_tier
    from graphify.ids import make_id

    def _is_go(key: str) -> bool:
        return key.lower().endswith(".go")

    have = {key for p in targets if (key := identity(str(p))) and _is_go(key)}
    gone = {key for key in deleted if _is_go(key)}
    if not have and not gone:
        return []
    dirs = {str(Path(key).parent) for key in have | gone}
    # Files the run already re-extracts need no widening of their own.
    skip = have | {key for p in already or () if (key := identity(str(p)))}

    corpus: dict[str, Path] = {}
    for path in code_files:
        absolute = Path(os.path.abspath(path))
        if absolute in exclude or not absolute.is_file():
            continue
        key = identity(str(absolute))
        if key and _is_go(key) and key not in skip and str(Path(key).parent) in dirs:
            corpus[key] = absolute
    if not corpus:
        return []

    declared: dict[str, set[str]] = {key: _go_declared_names(key) for key in have}
    declared_ids = {make_id(name) for names in declared.values() for name in names}
    declared_ids.discard("")

    placeholders: set[str] = set()
    dropped: set[str] = set()
    for node in stored_nodes:
        nid = node.get("id")
        if not isinstance(nid, str) or not nid:
            continue
        source = identity(str(node.get("source_file"))) if node.get("source_file") else None
        if not source:
            if nid in declared_ids:
                placeholders.add(nid)
            continue
        if source in gone:
            dropped.add(nid)
        elif source in declared:
            label = str(node.get("label") or "")
            if label == Path(source).name:
                continue  # the file node itself, not a declaration
            match = _GO_LABEL_RE.match(label)
            if match and match.group(1) not in declared[source]:
                dropped.add(nid)
    if not placeholders and not dropped:
        return []

    partners: set[str] = set()
    for edge in stored_edges:
        if not _is_ast_tier(edge) or edge.get("target") not in placeholders | dropped:
            continue
        owner = identity(str(edge.get("source_file"))) if edge.get("source_file") else None
        if owner in corpus:
            partners.add(owner)
    return [corpus[key] for key in sorted(partners)]


_BARREL_IMPORT_RELATIONS = frozenset({"imports", "imports_from", "re_exports"})

# `export * from`, `export * as ns from`, `export { a, b as c } from`,
# `export type { T } from`, with whitespace or comments between the tokens.
# Over-matching (e.g. inside a comment) only widens the re-extraction; it
# never adds an edge.
_JS_GAP = r"(?:\s|/\*[\s\S]*?\*/|//[^\n]*)*"
_JS_REEXPORT_RE = re.compile(
    rf"\bexport{_JS_GAP}(?:type\b{_JS_GAP})?"
    rf"(?:\*{_JS_GAP}(?:as\b{_JS_GAP}[\w$]+{_JS_GAP})?|\{{[^}}]*\}}{_JS_GAP})"
    rf"from{_JS_GAP}['\"]"
)


def _has_js_reexport(source: str) -> bool:
    try:
        text = Path(source).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return _JS_REEXPORT_RE.search(text) is not None


def _js_barrel_importers(
    targets: list[Path],
    deleted: "set[str]",
    code_files: list[Path],
    stored_nodes: list[dict],
    stored_edges: list[dict],
    identity: "Callable[[str], str | None]",
    exclude: "set[Path]",
) -> list[Path]:
    """Unchanged JS/TS files that resolved an import through a changed barrel.

    ``app.ts`` importing ``x`` from ``./lib`` owns the ``imports``/``calls``
    edges that land on the module ``lib/index.ts`` re-exports ``x`` from. When
    the barrel is edited (``export * from './x'`` becomes ``'./z'``) or deleted,
    those edges are still ``app.ts``'s, and only re-extracting ``app.ts``
    re-resolves them; an update that re-extracted the barrel alone kept
    EXTRACTED edges to ``lib/x.ts`` that a full build of the same tree never
    has. A barrel is a target that had a ``re_exports`` edge in the stored
    graph, or a changed target whose new source re-exports (a module that
    becomes a barrel in this edit), and the walk continues through importers
    that are barrels themselves (``api.ts`` re-exporting ``./lib``), since
    their importers resolved through the whole chain.
    """
    from graphify.extractors.models import _JS_CACHE_BYPASS_SUFFIXES

    # Asked once per stored edge, so answered once per source file.
    js_sources: dict[str, bool] = {}

    def _is_js(source: str) -> bool:
        js = js_sources.get(source)
        if js is None:
            js = js_sources[source] = Path(source).suffix.lower() in _JS_CACHE_BYPASS_SUFFIXES
        return js

    corpus: dict[str, Path] = {}
    for path in code_files:
        absolute = Path(os.path.abspath(path))
        if absolute not in exclude and absolute.is_file():
            corpus[absolute.as_posix()] = absolute

    node_source: dict[str, str] = {}
    for node in stored_nodes:
        nid = node.get("id")
        source = identity(node.get("source_file") or "")
        if isinstance(nid, str) and source:
            node_source[nid] = source

    barrels: set[str] = set()
    importers: dict[str, set[str]] = {}
    for edge in stored_edges:
        owner = identity(edge.get("source_file") or "")
        relation = edge.get("relation")
        if not owner or not _is_js(owner) or relation not in _BARREL_IMPORT_RELATIONS:
            continue
        if relation == "re_exports":
            barrels.add(owner)
        target_id = edge.get("target")
        target = node_source.get(target_id) if isinstance(target_id, str) else None
        if target and target != owner and _is_js(target):
            importers.setdefault(target, set()).add(owner)

    have = {Path(os.path.abspath(p)).as_posix() for p in targets}
    # A changed module that re-exports for the first time has no stored
    # `re_exports` edge, but its importers resolved through what it used to
    # define and must re-resolve too. Its new source is the only evidence.
    for source in have - barrels:
        if _is_js(source) and _has_js_reexport(source):
            barrels.add(source)
    pending = [source for source in (have | set(deleted)) if source in barrels]
    seen = set(pending)
    found: set[str] = set()
    while pending:
        barrel = pending.pop()
        for importer in importers.get(barrel, ()):
            if importer in seen:
                continue
            seen.add(importer)
            found.add(importer)
            if importer in barrels:
                pending.append(importer)
    return [corpus[key] for key in sorted(found - have) if key in corpus]


def _js_module_keys(source: str) -> set[str]:
    """Import paths a JS/TS file answers to, without the extension.

    ``lib/m.ts`` answers ``./lib/m``; ``lib/index.ts`` also answers ``./lib``;
    ``api.d.ts`` answers ``./api``.
    """
    path = Path(source)
    stem = path.stem
    if stem.lower().endswith(".d"):
        stem = stem[:-2]
    keys = {(path.parent / stem).as_posix()}
    if stem == "index":
        keys.add(path.parent.as_posix())
    return keys


def _js_shadowed_importers(
    targets: list[Path],
    code_files: list[Path],
    stored_nodes: list[dict],
    stored_edges: list[dict],
    identity: "Callable[[str], str | None]",
    exclude: "set[Path]",
) -> list[Path]:
    """Unchanged JS/TS files whose import an added file now resolves instead.

    ``./index`` resolves to ``index.js`` until ``index.ts`` is added next to it,
    and ``./lib`` to ``lib/index.ts`` until ``lib.ts`` is added, since a file
    with a higher-precedence extension (and a file over a directory index)
    wins. The importer is unchanged and kept its edges to the old target, so it
    is re-extracted when an added JS/TS file answers to the same import path as
    a file it imports. Matching on the path can over-select (an import spelled
    with an explicit extension); that only costs a re-extraction.
    """
    from graphify.extractors.models import _JS_CACHE_BYPASS_SUFFIXES

    def _is_js(source: str) -> bool:
        return Path(source).suffix.lower() in _JS_CACHE_BYPASS_SUFFIXES

    corpus: dict[str, Path] = {}
    for path in code_files:
        absolute = Path(os.path.abspath(path))
        if absolute in exclude or not absolute.is_file():
            continue
        key = identity(str(absolute))
        if key:
            corpus[key] = absolute

    node_source: dict[str, str] = {}
    for node in stored_nodes:
        nid = node.get("id")
        source = identity(str(node.get("source_file"))) if node.get("source_file") else None
        if isinstance(nid, str) and source:
            node_source[nid] = source
    stored_sources = set(node_source.values())

    have = {key for p in targets if (key := identity(str(p)))}
    added_keys: set[str] = set()
    for source in have - stored_sources:
        if _is_js(source):
            added_keys |= _js_module_keys(source)
    if not added_keys:
        return []

    partners: set[str] = set()
    for edge in stored_edges:
        if edge.get("relation") not in _BARREL_IMPORT_RELATIONS:
            continue
        owner = identity(str(edge.get("source_file"))) if edge.get("source_file") else None
        if not owner or owner in have or owner not in corpus or not _is_js(owner):
            continue
        target_id = edge.get("target")
        target = node_source.get(target_id) if isinstance(target_id, str) else None
        if target and target != owner and _is_js(target) and _js_module_keys(target) & added_keys:
            partners.add(owner)
    return [corpus[key] for key in sorted(partners)]


_PY_SHADOW_SUFFIXES = frozenset({".py", ".pyi"})
_PY_IMPORT_STMT_RE = re.compile(r"(?:^|\n)\s*(?:from\b|import\b)")


def _has_py_import(source: str) -> bool:
    try:
        text = Path(source).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return _PY_IMPORT_STMT_RE.search(text) is not None


def _py_shadowed_targets(source: str) -> tuple[set[str], set[str]]:
    """Existing Python files whose importers may re-resolve when ``source`` is added.

    Returns ``(shadowed_targets, enclosing_inits)`` as POSIX paths in the same
    coordinate space as ``source``:
    - ``pkg/mod.py`` (or ``.pyi``): importers of ``pkg/__init__.py``/``.pyi``
      (``from pkg import mod``, ``from . import mod``) and any sibling ``.py``/``.pyi``.
    - ``pkg/sub/__init__.py`` (or ``.pyi``): importers of parent
      ``pkg/__init__.py``/``.pyi`` (``from pkg import sub``), sibling module
      ``pkg/sub.py``/``.pyi`` shadowed by the new package, and sibling ``__init__.py``/``.pyi``.
    ``enclosing_inits`` are also checked directly because a package ``__init__.py``
    containing ``from . import mod`` holds no self-import edge in the stored graph.
    """
    path = Path(source)
    stem = path.stem
    targets: set[str] = set()
    enclosing_inits: set[str] = set()

    if stem == "__init__":
        pkg_dir = path.parent
        for suffix in _PY_SHADOW_SUFFIXES:
            sibling_init = (pkg_dir / f"__init__{suffix}").as_posix()
            if sibling_init != source:
                targets.add(sibling_init)
        if pkg_dir.name and pkg_dir.parent != pkg_dir:
            parent_dir = pkg_dir.parent
            for suffix in _PY_SHADOW_SUFFIXES:
                targets.add((parent_dir / f"{pkg_dir.name}{suffix}").as_posix())
                parent_init = (parent_dir / f"__init__{suffix}").as_posix()
                targets.add(parent_init)
                enclosing_inits.add(parent_init)
    else:
        for suffix in _PY_SHADOW_SUFFIXES:
            sibling = path.with_suffix(suffix).as_posix()
            if sibling != source:
                targets.add(sibling)
            parent_init = (path.parent / f"__init__{suffix}").as_posix()
            targets.add(parent_init)
            enclosing_inits.add(parent_init)

    return targets, enclosing_inits


def _py_shadowed_importers(
    targets: list[Path],
    code_files: list[Path],
    stored_nodes: list[dict],
    stored_edges: list[dict],
    identity: "Callable[[str], str | None]",
    exclude: "set[Path]",
) -> list[Path]:
    """Importers affected by a new module or a change to a package's exports."""
    corpus: dict[str, Path] = {}
    for path in code_files:
        if path.suffix.lower() not in _PY_SHADOW_SUFFIXES:
            continue
        absolute = Path(os.path.abspath(path))
        if absolute in exclude or not absolute.is_file():
            continue
        key = identity(str(absolute))
        if key:
            corpus[key] = absolute

    node_source: dict[str, str] = {}
    for node in stored_nodes:
        nid = node.get("id")
        source = identity(str(node.get("source_file"))) if node.get("source_file") else None
        if isinstance(nid, str) and source:
            node_source[nid] = source
    stored_sources = set(node_source.values())

    have = {key for p in targets if (key := identity(str(p)))}
    shadowed_targets: set[str] = set()
    enclosing_inits: set[str] = set()
    for source in have - stored_sources:
        if source in corpus:
            t_set, init_set = _py_shadowed_targets(source)
            shadowed_targets |= t_set
            enclosing_inits |= init_set
    # A client owns the call to the concrete definition. Changing only the
    # package's re-export leaves that call pointing at the old definition.
    # Even an initializer with no previous exports can gain its first one.
    changed_inits = {
        key for key in have & stored_sources if key in corpus and corpus[key].name == "__init__.py"
    }
    if not shadowed_targets and not changed_inits:
        return []

    watched = shadowed_targets.copy()
    exported: set[str] = set()
    if changed_inits:
        watched.update(key for key, path in corpus.items() if path.name == "__init__.py")
        # A function-local import may only have the resolved symbol edge,
        # and a reciprocal package import can lose its file edge on merge.
        # Revisit importers of those exact symbols too. Re-extraction decides
        # whether they came through the edited package or imported directly.
        exported = {
            edge["target"] for edge in stored_edges
            if edge.get("_python_reexport_names") and isinstance(edge.get("target"), str)
            and node_source.get(str(edge.get("source"))) in changed_inits
        }
    partners: set[str] = set()
    importers: dict[str, set[str]] = {}
    for edge in stored_edges:
        if edge.get("relation") not in _BARREL_IMPORT_RELATIONS:
            continue
        target_id = edge.get("target")
        if not isinstance(target_id, str):
            continue
        target = node_source.get(target_id)
        via_symbol = edge["relation"] == "imports" and target_id in exported
        if not target or (target not in watched and not via_symbol):
            continue
        owner = identity(str(edge.get("source_file"))) if edge.get("source_file") else None
        if not owner or owner == target or owner in have or owner not in corpus:
            continue
        if via_symbol or target in shadowed_targets:
            partners.add(owner)
        if changed_inits and target in watched:
            importers.setdefault(target, set()).add(owner)

    # A parent package can re-export the name again. Stop at ordinary
    # clients and visit each initializer once, including in import cycles.
    changed_inits.update(p for p in partners if corpus[p].name == "__init__.py")
    pending = list(changed_inits)
    while pending:
        for importer in importers.get(pending.pop(), ()):
            partners.add(importer)
            if corpus[importer].name == "__init__.py" and importer not in changed_inits:
                changed_inits.add(importer)
                pending.append(importer)

    for init_key in enclosing_inits:
        if init_key not in have and init_key in corpus and _has_py_import(str(corpus[init_key])):
            partners.add(init_key)

    return [corpus[key] for key in sorted(partners)]


def _kotlin_callback_partners(
    targets: list[Path], deleted: set[str], code_files: list[Path], nodes: list[dict],
    identity: Callable[[str], str | None], exclude: set[Path],
) -> list[Path]:
    """Recheck shadowed calls when an input class appears, disappears or becomes an alias."""
    changed = [p for p in targets if p.suffix.lower() in (".kt", ".kts")]
    touched = {key for key in deleted if key.lower().endswith((".kt", ".kts"))}
    if not changed and not touched:
        return []
    callers = [n for n in nodes if n.get("_kotlin_callback_inputs") and n.get("source_file")]
    if not callers:
        return []
    watched = {name for n in callers for name in n["_kotlin_callback_inputs"]}
    touched.update(key for p in changed if (key := identity(str(p))))
    names = {n["label"].strip("`") for n in nodes if n.get("_callable_class") and n.get("label")
             and n["label"].strip("`") in watched and identity(str(n.get("source_file") or "")) in touched}
    # Kotlin declarations need not match filenames. A token match only widens
    # re-extraction; the resolver still requires a unique class in scope.
    for path in changed:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
            tokens = re.findall(r"`[^`\n]+`|\w+", text)
            names.update(watched.intersection(t.strip("`") for t in tokens))
        except OSError:
            continue
    affected = {identity(n["source_file"]) for n in callers if not names.isdisjoint(n["_kotlin_callback_inputs"])}
    affected.discard(None)
    if not affected:
        return []
    return [p for p in code_files if p not in exclude and identity(str(p)) in affected and p.is_file()]
def _java_constructor_callers(
    targets: list[Path],
    code_files: list[Path],
    nodes: list[dict],
    edges: list[dict],
    identity: "Callable[[str], str | None]",
    exclude: "set[Path]",
) -> list[Path]:
    """A new or removed constructor moves a call between the type and its constructor (#6248)."""
    from graphify.build import _is_ast_tier

    changed = {identity(str(p)) for p in targets if p.suffix == ".java"} - {None}
    if not changed:
        return []
    constructed = {
        n["id"] for n in nodes
        if n.get("id") and str(n.get("source_file") or "").endswith(".java")
        and identity(n["source_file"]) in changed and _is_ast_tier(n)
        and (n.get("_java_type") or (n.get("metadata") or {}).get("kind") == "constructor")
    }
    if not constructed:
        return []
    callers = {
        identity(e["source_file"]) for e in edges
        if e.get("relation") == "calls" and e.get("target") in constructed
        and str(e.get("source_file") or "").endswith(".java") and _is_ast_tier(e)
    } - changed - {None}
    if not callers:
        return []
    return [
        p for p in code_files if p.suffix == ".java" and identity(str(p)) in callers
        and Path(os.path.abspath(p)) not in exclude and p.is_file()
    ]


def _incremental_partners(
    targets: list[Path],
    deleted: "set[str]",
    code_files: list[Path],
    stored_graph: dict,
    identity: "Callable[[str], str | None]",
    root: Path,
    exclude: "set[Path]",
) -> list[Path]:
    """Unchanged files an incremental run must re-extract along with ``targets``.

    Chained widening: id-collision partners and Java constructor callers,
    then the importers of any deleted, graph-only or edited Java file
    (``includes`` partials too), then the importers
    waiting on a placeholder an added file may satisfy, then the JS/TS and
    Python importers whose import an added file now resolves or shadows
    (including package ``__init__.py`` submodules), importers of edited Python
    package initializers and their parent packages, then the JS/TS importers of
    any barrel among the widened set, so a barrel's colliding sibling and a
    deleted partial's importers are both followed.
    """
    nodes = stored_graph.get("nodes", [])
    edges = stored_graph.get("links", stored_graph.get("edges", []))
    collision = _id_collision_partners(
        targets, deleted, code_files, nodes, identity, root, exclude, edges,
    )
    java_callers = _java_constructor_callers(targets, code_files, nodes, edges, identity, exclude)
    widened = targets + collision + java_callers
    invalidated = deleted | {
        key for path in targets
        if path.suffix.lower() == ".java" and (key := identity(str(path)))
    }
    invalidated_importers = _invalidated_import_partners(
        widened, invalidated, code_files, nodes, edges, identity, exclude,
    )
    widened = widened + invalidated_importers
    added_importers = _added_import_partners(
        widened, code_files, nodes, edges, identity, exclude,
    )
    widened = widened + added_importers
    # Only the changed files: an importer the chain widened has the same
    # declarations as last time, so it neither declares nor drops a name.
    go_package = _go_package_partners(
        targets, deleted, code_files, nodes, edges, identity, exclude,
        already=widened,
    )
    kotlin = _kotlin_callback_partners(targets, deleted, code_files, nodes, identity, exclude)
    widened = widened + go_package + kotlin
    shadowed = _js_shadowed_importers(
        widened, code_files, nodes, edges, identity, exclude,
    )
    widened = widened + shadowed
    py_shadowed = _py_shadowed_importers(
        widened, code_files, nodes, edges, identity, exclude,
    )
    widened = widened + py_shadowed
    barrel = _js_barrel_importers(
        widened, deleted, code_files, nodes, edges, identity, exclude,
    )
    # A file the chain adds after the collision pass needs its own collision
    # partners, or it is re-extracted alone and loses the salt a full build gives.
    later = [*java_callers, *invalidated_importers, *added_importers, *go_package, *kotlin, *shadowed, *py_shadowed, *barrel]
    if later:
        collision += _id_collision_partners(
            widened + barrel, deleted, code_files, nodes, identity, root, exclude, edges,
        )
    seen = {Path(os.path.abspath(p)).as_posix() for p in targets}
    out: list[Path] = []
    for p in (*collision, *later):
        key = Path(os.path.abspath(p)).as_posix()
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out

# msvcrt.locking reports a byte range held by another handle as EACCES
# (EDEADLOCK is the LK_LOCK flavour). Any other errno means the lock call
# itself is unsupported on this filesystem, so waiting for it is pointless.
_WIN_LOCK_CONTENDED_ERRNOS = frozenset({errno.EACCES, errno.EDEADLK})


def _win_try_lock(fh, msvcrt, offset: int) -> OSError | None:
    """One non-blocking msvcrt lock attempt: None on success, else the error."""
    try:
        fh.seek(offset)
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError as exc:
        return exc
    return None


@contextlib.contextmanager
def _rebuild_lock(out_dir: Path, *, blocking: bool = False):
    """Per-repo advisory lock around a rebuild.

    Yields True if acquired, False if another rebuild is already running and
    ``blocking`` is False. Uses fcntl.flock (POSIX) or msvcrt.locking (Windows)
    so the lock is released automatically if the process is killed (no stale-lock
    cleanup needed).

    While the lock is held, ``.rebuild.lock`` contains the owning PID followed
    by a newline so external pollers (publish scripts, etc.) can read it.
    On successful release the file is unlinked so downstream tooling that
    waits for the lock to clear by polling for its absence unblocks promptly.

    Falls back to a no-op yield(True) on platforms without fcntl or msvcrt.
    On Windows, a filesystem where msvcrt.locking is unsupported (e.g. the WSL
    share \\wsl.localhost) also gets yield(True), with a warning on stderr,
    instead of waiting forever for a lock that can never be taken (#4924). That
    path leaves an existing ``.rebuild.lock`` untouched: it may belong to a
    flock holder on the other side of the share.
    """
    try:
        import fcntl
    except ImportError:
        fcntl = None
    try:
        import msvcrt
    except ImportError:
        msvcrt = None

    if fcntl is None and msvcrt is None:
        yield True
        return

    out_dir.mkdir(parents=True, exist_ok=True)
    lock_path = out_dir / ".rebuild.lock"
    # "a+" creates the file if missing without truncating an existing holder's
    # PID payload — important because another process may have already written
    # its PID before we attempt the flock.
    created_lock_file = not lock_path.exists()
    fh = open(lock_path, "a+", encoding="utf-8")
    acquired = False
    # On Windows, byte-range locks are mandatory. Locking byte offset 4096 allows
    # external readers to inspect the PID payload at byte 0 without PermissionError.
    _win_lock_offset = 4096
    try:
        if fcntl is not None:
            flags = fcntl.LOCK_EX if blocking else (fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                fcntl.flock(fh.fileno(), flags)
            except BlockingIOError:
                yield False
                return
            # flock locks the open file's INODE, not the path (#4273). The
            # release below unlinks the path (so a poller watching for the
            # file's absence unblocks promptly), but a blocking waiter that
            # was already parked in flock() when that unlink happened ends up
            # holding the lock on an orphaned inode with no path at all — a
            # LATER caller then opens the path fresh, gets a brand-new inode
            # that was never locked, and flock succeeds on it immediately.
            # Two holders are then inside the rebuild at once. Guard against
            # this directly: after flock succeeds, confirm the fd we locked
            # is still the file CURRENTLY at lock_path. If not — we won a
            # race for an inode the path has already moved on from — drop
            # this lock and retry against whatever is at the path now.
            for _ in range(100):
                try:
                    fh_stat = os.fstat(fh.fileno())
                    path_stat = os.stat(lock_path)
                except OSError:
                    same_file = False
                else:
                    same_file = (
                        fh_stat.st_dev == path_stat.st_dev
                        and fh_stat.st_ino == path_stat.st_ino
                    )
                if same_file:
                    break
                with contextlib.suppress(OSError):
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                fh.close()
                fh = open(lock_path, "a+", encoding="utf-8")
                try:
                    fcntl.flock(fh.fileno(), flags)
                except BlockingIOError:
                    fh.close()
                    yield False
                    return
            else:
                # Pathological unlink/recreate storm — give up rather than
                # spin forever; the caller gets the same outcome as losing
                # the non-blocking race.
                with contextlib.suppress(OSError):
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                fh.close()
                yield False
                return
        else:
            while True:
                lock_error = _win_try_lock(fh, msvcrt, _win_lock_offset)
                if lock_error is None:
                    break
                if lock_error.errno not in _WIN_LOCK_CONTENDED_ERRNOS:
                    # The filesystem cannot byte-range lock at all (EINVAL on
                    # the WSL share \\wsl.localhost seen from Windows, #4924).
                    # Retrying can never succeed, and treating it as "held"
                    # made blocking callers spin forever and non-blocking ones
                    # never rebuild. Proceed unlocked, like the no-locking-API
                    # fallback above, without taking over the lock file: a
                    # WSL-side flock holder may own it, and writing our PID
                    # into it or unlinking it on release would let a second
                    # WSL-side caller in on a fresh inode (#4273). Only undo
                    # our own creation of an empty file, before the rebuild.
                    print(
                        f"[graphify watch] cannot lock {lock_path} "
                        f"({lock_error.__class__.__name__}: {lock_error}); this "
                        "filesystem does not support byte-range locks, so "
                        "rebuilds of this graph are not serialized.",
                        file=sys.stderr,
                    )
                    fh.close()
                    if created_lock_file:
                        with contextlib.suppress(OSError):
                            if lock_path.stat().st_size == 0:
                                lock_path.unlink()
                    yield True
                    return
                if not blocking:
                    yield False
                    return
                time.sleep(0.05)
        acquired = True
        # Replace any prior owner's PID with ours so external readers see a
        # single parseable line, not a digit-concatenation across rebuilds.
        try:
            fh.seek(0)
            fh.truncate()
            fh.write(f"{os.getpid()}\n")
            fh.flush()
        except OSError:
            pass
        yield True
    finally:
        if acquired:
            if fcntl is not None:
                # Unlink BEFORE unlocking (#4273): flock() only ever wakes a
                # blocked waiter at the LOCK_UN call below, so doing the
                # unlink first guarantees it has already happened by the
                # time any waiter's flock() can return — closing the window
                # the retry check above relies on. The other order (unlock
                # then unlink) lets a waiter's flock() return, and its
                # stat-based check run, in the gap before the unlink syscall
                # actually lands — a false "still valid" read moments before
                # the path disappears under it.
                with contextlib.suppress(OSError):
                    lock_path.unlink()
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            elif msvcrt is not None:
                try:
                    fh.seek(_win_lock_offset)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
        fh.close()
        # Signal "rebuild done" by removing the lock file. Only the holder
        # unlinks; a non-acquiring caller leaves the existing lock in place.
        # The fcntl branch above already did this (order matters there,
        # #4273); this covers msvcrt and the no-fcntl-no-match fallback.
        if acquired and fcntl is None:
            with contextlib.suppress(OSError):
                lock_path.unlink()


def _apply_resource_limits() -> None:
    """Best-effort nice + memory cap. Called from inline hook scripts.

    GRAPHIFY_REBUILD_MEMORY_LIMIT_MB caps RSS-ish memory. Uses RLIMIT_DATA on
    macOS (RLIMIT_AS is unreliable under Apple's libmalloc) and RLIMIT_AS on
    Linux. Silently skips if the platform doesn't support it.
    """
    try:
        os.nice(10)
    except (OSError, AttributeError):
        pass
    mb = os.environ.get("GRAPHIFY_REBUILD_MEMORY_LIMIT_MB", "").strip()
    if not mb:
        return
    try:
        limit = int(mb) * 1024 * 1024
    except ValueError:
        return
    try:
        import resource
        which = resource.RLIMIT_DATA if sys.platform == "darwin" else resource.RLIMIT_AS
        soft, hard = resource.getrlimit(which)
        new_hard = hard if hard != resource.RLIM_INFINITY and hard < limit else limit
        resource.setrlimit(which, (limit, new_hard))
    except (ImportError, ValueError, OSError):
        pass


def _git_head(cwd: Path | str | None = None) -> str | None:
    """Return current git HEAD commit hash, or None outside a repo.

    ``cwd`` selects the repository to ask (#2316). Without it the command
    inherits the caller's working directory, so `graphify update <target>`
    stamped the *invoking* repo's commit into the target's graph.json — the
    same CWD-anchoring mistake as the manifest path, but writing wrong
    provenance rather than a misplaced file.
    """
    import subprocess as _sp
    try:
        r = _sp.run(
            ["git", "rev-parse", "HEAD"], stdin=_sp.DEVNULL,
            capture_output=True, text=True, timeout=3,
            cwd=str(cwd) if cwd is not None else None,
        )
        return r.stdout.strip() if r.returncode == 0 else None
    except Exception:
        return None


from graphify.detect import (
    CODE_EXTENSIONS,
    DOC_EXTENSIONS,
    PAPER_EXTENSIONS,
    IMAGE_EXTENSIONS,
    _load_graphifyignore,
    _is_ignored,
    ignored_predicate,
)
from graphify.rcfile import (
    RC_FILENAME,
    activate_language_overrides,
    effective_suffix,
    set_language_overrides,
)

_WATCHED_EXTENSIONS = CODE_EXTENSIONS | DOC_EXTENSIONS | PAPER_EXTENSIONS | IMAGE_EXTENSIONS
_CODE_EXTENSIONS = CODE_EXTENSIONS


def _report_root_label(watch_path: Path) -> str:
    if watch_path.is_absolute():
        return watch_path.name or str(watch_path)
    return Path.cwd().name if watch_path == Path(".") else str(watch_path)


def _graphify_root_marker_value(watch_path: Path) -> str:
    """The value to write into ``.graphify_root``.

    Ordinarily preserves the caller-supplied path verbatim (relative or
    absolute) so a committed ``graphify-out/.graphify_root`` stays portable
    across clones and CI runners (#777): a relative marker like ``.`` is
    meaningless outside the CWD it was written from, but every normal reader
    of it (the generated git hooks, an unqualified ``graphify watch``) only
    runs with that same CWD anyway.

    That assumption breaks when ``GRAPHIFY_OUT`` itself is an absolute,
    shared location (the multi-worktree / shared-output setup from #686):
    the same marker file is then reachable from any worktree's CWD, not just
    the one that wrote it, so a relative value silently resolves against
    whichever worktree happens to be reading it instead of the one that was
    actually scanned (#3375). Resolve to an absolute path in that case, since
    portability across clones is not the goal there to begin with, the
    output directory is already outside any one clone.
    """
    if Path(_GRAPHIFY_OUT).is_absolute():
        return str(watch_path.resolve())
    return str(watch_path)


_JS_LOCKFILE_NAMES = frozenset({"package-lock.json", "pnpm-lock.yaml", "yarn.lock"})


def _is_js_config_file(path: Path) -> bool:
    from graphify.detect import _TS_CONFIG_NAME_RE

    name = path.name.lower()
    return name == "jsconfig.json" or bool(_TS_CONFIG_NAME_RE.match(name))


def _has_js_workspace_marker(directory: Path) -> bool | None:
    """True if directory holds a JS/TS workspace or lockfile marker.

    Returns None when package.json cannot be parsed, so callers fail closed.
    """
    if (directory / "pnpm-workspace.yaml").is_file():
        return True
    if any((directory / name).is_file() for name in _JS_LOCKFILE_NAMES):
        return True
    pkg_json = directory / "package.json"
    if pkg_json.is_file():
        try:
            data = json.loads(pkg_json.read_text(encoding="utf-8"))
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        return "workspaces" in data
    return False


def _has_cross_root_tsconfig_dep(
    code_files: list[str],
    affected_roots: list[Path],
) -> bool:
    """True if a tsconfig/jsconfig outside affected_roots points into one via
    ``extends`` or ``references`` (or fails closed True on read/parse error).
    """
    from graphify.extractors.resolution import _strip_jsonc

    for raw_path in code_files:
        cfg = Path(raw_path)
        if not _is_js_config_file(cfg):
            continue
        try:
            cfg_res = resolve_cached(cfg)
        except (OSError, RuntimeError):
            return True
        if any(_is_relative_to(cfg_res, root) for root in affected_roots):
            continue
        try:
            raw = cfg_res.read_text(encoding="utf-8")
        except OSError:
            return True
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            try:
                data = json.loads(_strip_jsonc(raw))
            except Exception:
                return True
        if not isinstance(data, dict):
            return True

        refs: list[str] = []
        extends = data.get("extends")
        if isinstance(extends, str):
            refs.append(extends)
        elif isinstance(extends, list):
            refs.extend(e for e in extends if isinstance(e, str))
        references = data.get("references")
        if isinstance(references, list):
            for ref in references:
                if isinstance(ref, dict):
                    ref_path = ref.get("path")
                    if isinstance(ref_path, str):
                        refs.append(ref_path)

        for ref in refs:
            if not ref or ref.startswith("@"):
                continue
            try:
                target = resolve_cached(cfg_res.parent / ref)
            except (OSError, RuntimeError):
                return True
            if any(_is_relative_to(target, root) for root in affected_roots):
                return True
    return False


def _scoped_js_resolution_roots(
    changed_inputs: list[str],
    *,
    watch_root: Path,
    code_files: list[str],
) -> list[Path] | None:
    """Return enclosing workspace/repo roots for changed JS/TS resolution inputs,
    or None when a full code rebuild is required (#6154).
    """
    from graphify.detect import _find_vcs_root

    root_marker = _has_js_workspace_marker(watch_root)
    if root_marker is None or root_marker:
        return None

    affected: list[Path] = []
    seen: set[Path] = set()
    has_config_change = False

    for raw_input in changed_inputs:
        try:
            inp = resolve_cached(raw_input)
        except (OSError, RuntimeError):
            return None
        if _is_js_config_file(inp):
            has_config_change = True
        if not _is_relative_to(inp, watch_root) or inp.parent == watch_root:
            return None

        # Walk upward stopping strictly below watch_root; keep the outermost
        # marker so a nested package inside a monorepo invalidates the whole
        # monorepo without touching sibling repos.
        best: Path | None = None
        cur = inp.parent
        while cur != watch_root and _is_relative_to(cur, watch_root):
            marker = _has_js_workspace_marker(cur)
            if marker is None:
                return None
            if marker or ((cur / ".git").exists() and _find_vcs_root(cur) == cur):
                best = cur
            cur = cur.parent

        if best is None:
            return None
        if best not in seen:
            seen.add(best)
            affected.append(best)

    if not affected:
        return None
    if has_config_change and _has_cross_root_tsconfig_dep(code_files, affected):
        return None
    return affected


def _scoped_js_targets(
    code_files: list[str],
    scoped_roots: list[Path],
) -> list[str] | None:
    """Return JS/TS code files inside scoped_roots, or None if any path cannot
    be resolved (fail closed to a full rebuild).
    """
    from graphify.extractors.models import _JS_CACHE_BYPASS_SUFFIXES
    from graphify.rcfile import effective_suffix

    targets: list[str] = []
    for raw_path in code_files:
        if effective_suffix(raw_path) not in _JS_CACHE_BYPASS_SUFFIXES:
            continue
        try:
            resolved = resolve_cached(raw_path)
        except (OSError, RuntimeError):
            return None
        if any(_is_relative_to(resolved, root) for root in scoped_roots):
            targets.append(raw_path)
    return targets


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _changed_path_candidates(raw: Path, *, change_root: Path, watch_root: Path) -> list[Path]:
    """Return plausible absolute locations for a hook-provided changed path.

    Git hooks pass paths relative to the repository root. Watch callers may
    also pass paths relative to the watched root. Keep both interpretations so
    a graph rooted at ``src`` accepts ``src/app.py`` and ``app.py``.
    """
    if raw.is_absolute():
        lexical = Path(os.path.abspath(raw))
        resolved = raw.resolve()
        return [lexical] if lexical == resolved else [lexical, resolved]

    candidates: list[Path] = []
    seen: set[str] = set()
    for base in (change_root, watch_root):
        lexical = Path(os.path.abspath(base / raw))
        for cand in (lexical, lexical.resolve()):
            key = os.fspath(cand)
            if key in seen:
                continue
            seen.add(key)
            candidates.append(cand)
    return candidates


# Every stored path that names a file in the scanned tree. ``definition_file``
# is the implementation site recorded when a C/C++/ObjC declaration and its
# definition merge into one node; it must stay repo-relative like its sibling
# ``source_file`` so a graph built on one machine reads on another.
_PORTABLE_PATH_KEYS = ("source_file", "definition_file")


def _relativize_source_files(payload: dict, root: Path, *, scope: Path | None = None) -> None:
    for bucket in ("nodes", "edges", "hyperedges"):
        for item in payload.get(bucket, []):
            for key in _PORTABLE_PATH_KEYS:
                source = item.get(key)
                if not source:
                    continue
                source_path = Path(source)
                if not source_path.is_absolute():
                    continue
                try:
                    resolved = source_path.resolve()
                    if scope is not None and not _is_relative_to(resolved, scope):
                        continue
                    item[key] = resolved.relative_to(root).as_posix()
                except ValueError:
                    continue


def _rebase_relative_source_files(payload: dict, source_root: Path, target_root: Path) -> None:
    """Rebase cache-root-relative source paths onto the project root."""
    if source_root == target_root:
        return
    for bucket in ("nodes", "edges", "hyperedges"):
        for item in payload.get(bucket, []):
            declarations = (item.get("metadata") or {}).get("cpp_declaration_sites", [])
            proofs = [{"source_file": sf} for sf in item.get("_cpp_reconcile_files", [])]
            for record in [item, *declarations, *proofs]:
                for key in _PORTABLE_PATH_KEYS:
                    source = record.get(key)
                    if not source or Path(source).is_absolute():
                        continue
                    try:
                        record[key] = (source_root / source).relative_to(target_root).as_posix()
                    except ValueError:
                        continue
            if proofs:
                item["_cpp_reconcile_files"] = [proof["source_file"] for proof in proofs]


class _StoredSourcePaths:
    """Resolve source_file values across current and legacy graph roots."""

    def __init__(
        self,
        existing: dict,
        *,
        out: Path,
        project_root: Path,
        watch_root: Path,
        normalize_source,
    ) -> None:
        self.project_root = project_root
        self.watch_root = watch_root
        self._normalize_source = normalize_source
        self.existing_source_root = project_root
        self._identity_cache: dict[str, str | None] = {}
        self._in_watch_root_cache: dict[str, bool] = {}
        self._absolute_identity_cache: dict[tuple[str, Path], str | None] = {}
        self._rebased_cache: dict[str, str | None] = {}
        relative_marker_prefix: str | None = None

        root_marker = out / ".graphify_root"
        if root_marker.exists():
            try:
                saved_root = Path(root_marker.read_text(encoding="utf-8-sig").strip())
                if saved_root.is_absolute():
                    # #2603: the marker holds the SCAN root, but stored
                    # source_file values are relative to the BUILD's cwd
                    # (the skill builds from the repo root scoped to a
                    # subfolder). Trusting the marker blindly re-anchors
                    # "src/mod.py" under src/, doubling the path; every
                    # unchanged source is then judged deleted and evicted,
                    # collapsing the graph. Only adopt an anchor the stored
                    # paths actually resolve under; when none does, keep the
                    # marker (previous behavior) so a fully-deleted corpus
                    # still evicts.
                    resolved = saved_root.resolve()
                    if self._anchors_stored_sources(existing, resolved):
                        self.existing_source_root = resolved
                    else:
                        # In the #2603 hook path watch_path is the absolute
                        # marker, so project_root == watch_root == the bad
                        # marker and the first candidate also fails to anchor;
                        # Path.cwd() (the repo root a post-commit hook runs from)
                        # is the load-bearing rescue candidate here. Keep both so
                        # a relative-watch_path invocation is also covered.
                        for candidate in (self.project_root, Path.cwd().resolve()):
                            if self._anchors_stored_sources(existing, candidate):
                                self.existing_source_root = candidate
                                break
                        else:
                            self.existing_source_root = resolved
                else:
                    invocation_root = Path.cwd().resolve()
                    if (invocation_root / saved_root).resolve() == watch_root:
                        self.existing_source_root = invocation_root
                        relative_marker_prefix = posixpath.normpath(saved_root.as_posix())
            except (OSError, ValueError):
                pass

        self.legacy_watch_relative = False
        if relative_marker_prefix not in (None, "."):
            has_project_relative_source = False
            for bucket in ("nodes", "links", "edges", "hyperedges"):
                for item in existing.get(bucket, []):
                    stored = normalize_source(item.get("source_file"))
                    if not stored or Path(stored).is_absolute():
                        continue
                    normalized = posixpath.normpath(stored)
                    if (
                        normalized == relative_marker_prefix
                        or normalized.startswith(relative_marker_prefix + "/")
                    ):
                        has_project_relative_source = True
                        break
                if has_project_relative_source:
                    break
            self.legacy_watch_relative = not has_project_relative_source

    def _anchors_stored_sources(self, existing: dict, root: Path, sample: int = 25) -> bool:
        """Whether stored relative source_file paths resolve under ``root``.

        Samples the first ``sample`` relative entries: the first hit accepts
        the anchor; ``sample`` consecutive misses reject it. A graph with no
        relative sources returns True (any anchor is harmless there). The
        bound keeps the check O(sample) on large graphs; its known limit is a
        commit that deletes ``sample``-plus files whose nodes happen to sort
        first — the anchor then falls back to the marker, matching the
        pre-fix behavior (no worse).
        """
        checked = 0
        for bucket in ("nodes", "links", "edges", "hyperedges"):
            for item in existing.get(bucket, []):
                raw = item.get("source_file") if isinstance(item, dict) else None
                stored = self._normalize_source(raw) if raw else None
                if not stored or is_absolute_any_platform(stored):
                    continue
                checked += 1
                if (root / Path(posixpath.normpath(stored))).exists():
                    return True
                if checked >= sample:
                    return False
        return checked == 0

    def normalize(self, source_file: str | None) -> str | None:
        normalized = self._normalize_source(source_file, str(self.project_root))
        return posixpath.normpath(normalized) if normalized else normalized

    def absolute_identity(self, source_file: str | None, root: Path) -> str | None:
        # An incremental update asks this for every stored node and edge while
        # building the resolve context, so cache it per file and root like
        # identity() below.
        if not isinstance(source_file, str):
            return self._absolute_identity_uncached(source_file, root)
        key = (source_file, root)
        try:
            return self._absolute_identity_cache[key]
        except KeyError:
            identity = self._absolute_identity_cache[key] = self._absolute_identity_uncached(source_file, root)
            return identity

    def _absolute_identity_uncached(self, source_file: str | None, root: Path) -> str | None:
        normalized = self._normalize_source(source_file)
        if not normalized:
            return normalized
        source_path = Path(posixpath.normpath(normalized))
        if not source_path.is_absolute():
            source_path = root / source_path
        return Path(os.path.abspath(source_path)).as_posix()

    def identity(self, source_file: str | None) -> str | None:
        # Every node, edge and hyperedge asks for its file's identity, several
        # times per item, but a graph has far fewer distinct source files than
        # items. The answer depends only on ``source_file`` and roots fixed in
        # __init__, so compute it once per file instead of rebuilding Path
        # objects (and an abspath) on every call.
        if not isinstance(source_file, str):
            return self._identity_uncached(source_file)
        try:
            return self._identity_cache[source_file]
        except KeyError:
            identity = self._identity_cache[source_file] = self._identity_uncached(source_file)
            return identity

    def _identity_uncached(self, source_file: str | None) -> str | None:
        normalized = self._normalize_source(source_file)
        if normalized and not Path(normalized).is_absolute() and self.legacy_watch_relative:
            return self.absolute_identity(normalized, self.watch_root)
        return self.absolute_identity(normalized, self.existing_source_root)

    def in_watch_root(self, source_file: str | None) -> bool:
        if isinstance(source_file, str) and source_file in self._in_watch_root_cache:
            return self._in_watch_root_cache[source_file]
        identity = self.identity(source_file)
        inside = bool(identity) and _is_relative_to(Path(identity), self.watch_root)
        if isinstance(source_file, str):
            self._in_watch_root_cache[source_file] = inside
        return inside

    def is_evicted(self, item: dict, identities: set[str]) -> bool:
        return self.identity(item.get("source_file")) in identities

    def rebase_preserved(self, item: dict) -> None:
        # Called once for every preserved node, edge and hyperedge. The new
        # source_file depends only on the old one, so work it out once per file.
        source_file = item.get("source_file")
        if not isinstance(source_file, str):
            rebased = self._rebased_uncached(source_file)
        else:
            try:
                rebased = self._rebased_cache[source_file]
            except KeyError:
                rebased = self._rebased_cache[source_file] = self._rebased_uncached(source_file)
        if rebased is not None:
            item["source_file"] = rebased
        # A reverse_call stamp carries its own nested call-site paths
        # (#5944); rebase them with the edge, or terse output keeps the
        # stale path after a source-root move.
        stamp = item.get("reverse_call")
        if isinstance(stamp, dict):
            self.rebase_preserved(stamp)
            for site in stamp.get("also_seen", []):
                if isinstance(site, dict):
                    self.rebase_preserved(site)

    def _rebased_uncached(self, source_file: str | None) -> str | None:
        """The source_file a preserved item is stored with, or None to leave it as is."""
        identity = self.identity(source_file)
        if not identity:
            return None
        identity_path = Path(identity)
        if not _is_relative_to(identity_path, self.watch_root):
            return self.normalize(source_file) or None
        try:
            return identity_path.relative_to(self.project_root).as_posix()
        except ValueError:
            return identity


# A source_file that is a URL/virtual scheme (gdoc://, s3://, http://, ...) rather
# than a filesystem path: its on-disk existence is meaningless, so it must never be
# evicted by the disk-absence sweep. Matched with a regex, NOT a literal "://",
# because path normalization on the write side (Path.as_posix) collapses the double
# slash to one — a stored "gdoc://x" reads back as "gdoc:/x" on the next update, and
# a literal "://" check would then miss it and wrongly evict the node (#2051 follow-up).
# The scheme is required to be 2+ chars so a Windows drive letter (C:/...) is not
# misread as a remote source.
_REMOTE_SOURCE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]+://?")


def _is_remote_source(source_file: str) -> bool:
    return bool(_REMOTE_SOURCE_RE.match(source_file))


def _reconcile_markdown_links(
    result: dict,
    preserved_edges: list[dict],
    preserved_nodes: list[dict],
    code_files: list[Path],
    extract_targets: list[Path],
    full_rebuild: bool,
    project_root: Path,
    source_paths,
) -> list[dict]:
    """Reconcile Markdown links without losing semantic-backed targets.

    Semantic-backed documents are deliberately skipped by the AST quick scan
    (#1915/#1954), so their canonical file node can be absent. Re-point an
    authored link only when both files have unique representatives. If either
    side is ambiguous, retain the existing AST edge instead of guessing or
    deleting it. A link removed from its owning Markdown source is pruned.

    Only authored links are owned here. A code-span mention (a ``references``
    edge the markdown_mentions resolver emits) targets a code symbol rather
    than a file representative, so it is left to the AST ownership rule above:
    re-extracting the document regenerates it and re-extracting the code side
    keeps or drops it with the target node.
    """
    from graphify.build import _is_ast_tier
    from graphify.extract import _file_node_id, _safe_extract_with_xaml_root
    from graphify.extractors.base import _make_id
    from graphify.extractors.markdown import extract_markdown
    from graphify.markdown_resolution import MARKDOWN_MENTION_SUFFIXES, _is_file_node

    markdown_files = code_files if full_rebuild else extract_targets
    markdown_files = [
        path
        for path in markdown_files
        if path.suffix.lower() in MARKDOWN_MENTION_SUFFIXES
    ]
    if not markdown_files:
        # Nothing was parsed, so every edge passes _keep_edge on its
        # "owner not in parsed_sources" check and no edge is added. Skip the
        # whole-graph indexes below.
        return preserved_edges

    all_nodes = result.get("nodes", []) + preserved_nodes
    nodes_by_id = {node["id"]: node for node in all_nodes if node.get("id")}
    nodes_by_source: dict[str, list[dict]] = {}
    for node in all_nodes:
        if source_file := node.get("source_file"):
            normalized = source_paths.normalize(source_file)
            nodes_by_source.setdefault(normalized, []).append(node)

    representatives: dict[str, str | None] = {}
    for source_file, nodes in nodes_by_source.items():
        canonical_id = _file_node_id(Path(source_file))
        canonical = [node for node in nodes if node["id"] == canonical_id]
        pages = [node for node in nodes if node.get("node_kind") == "page"]
        semantic_documents = [
            node
            for node in nodes
            if node.get("file_type") == "document" and node.get("_origin") != "ast"
        ]
        if len(canonical) == 1:
            representatives[source_file] = canonical[0]["id"]
        elif len(pages) == 1:
            representatives[source_file] = pages[0]["id"]
        elif len(semantic_documents) == 1:
            representatives[source_file] = semantic_documents[0]["id"]
        else:
            representatives[source_file] = None

    parsed_sources: set[str] = set()
    authored_links: set[tuple[str, str]] = set()
    authored_raw_pairs: set[frozenset[str]] = set()
    unresolved_authored_sites: dict[tuple[str, str], set[str]] = {}
    resolved_raw_pairs: dict[frozenset[str], frozenset[str]] = {}
    desired_edges: list[tuple[str, str, dict, str, str]] = []
    node_sources = {
        node["id"]: source_paths.normalize(node["source_file"])
        for node in all_nodes
        if node.get("source_file")
    }

    for markdown_file in markdown_files:
        try:
            relative_source = markdown_file.relative_to(project_root)
        except ValueError:
            relative_source = markdown_file
        source_file = source_paths.normalize(str(relative_source))
        source_rep = representatives.get(source_file)

        extraction = _safe_extract_with_xaml_root(
            extract_markdown, markdown_file, project_root
        )
        if extraction.get("error"):
            continue
        parsed_sources.add(source_file)
        for edge in extraction.get("edges", []):
            if edge.get("relation") != "references":
                continue
            if not edge.get("target_file"):
                source_location = str(edge.get("source_location") or "")
                if source_location:
                    unresolved_authored_sites.setdefault(
                        (source_file, source_location), set()
                    ).add(str(edge.get("target") or ""))
                continue
            target_path = Path(edge["target_file"])
            try:
                target_path = target_path.relative_to(project_root)
            except ValueError:
                pass
            target_file = source_paths.normalize(str(target_path))
            authored_links.add((source_file, target_file))
            raw_pair = frozenset(
                (_file_node_id(Path(source_file)), _file_node_id(Path(target_file)))
            )
            authored_raw_pairs.add(raw_pair)

            target_rep = representatives.get(target_file)
            if not source_rep or not target_rep:
                logger.debug(
                    "Preserving ambiguous Markdown link %s -> %s",
                    source_file,
                    target_file,
                )
                continue
            if source_rep != target_rep:
                resolved_raw_pairs[raw_pair] = frozenset((source_rep, target_rep))
                desired_edges.append(
                    (source_rep, target_rep, edge, source_file, target_file)
                )

    desired_file_pairs = {
        frozenset((source_file, target_file))
        for _, _, _, source_file, target_file in desired_edges
    }
    desired_reps_by_file_pair = {
        frozenset((source_file, target_file)): frozenset((source_rep, target_rep))
        for source_rep, target_rep, _, source_file, target_file in desired_edges
    }

    def _matches_unresolved_target(
        raw_target: str, owner: str, target_source: str
    ) -> bool:
        candidate = project_root / Path(owner).parent / Path(target_source).name
        return raw_target == _make_id(str(candidate))

    def _is_code_span_mention(edge: dict) -> bool:
        target = nodes_by_id.get(edge.get("target"))
        return (
            target is not None
            and target.get("file_type") == "code"
            and not _is_file_node(target)
        )

    def _is_code_file_citation(edge: dict) -> bool:
        """A page -> source-file link citation minted by markdown resolution (#4804)."""
        if edge.get("relation") != "references" or edge.get("target_file"):
            return False
        target = nodes_by_id.get(edge.get("target"))
        source = nodes_by_id.get(edge.get("source"))
        return (
            target is not None
            and target.get("file_type") == "code"
            and _is_file_node(target)
            and source is not None
            and source.get("file_type") == "document"
        )

    def _keep_edge(edge: dict) -> bool:
        if not (_is_ast_tier(edge) and edge.get("relation") == "references"):
            return True
        if _is_code_span_mention(edge) or _is_code_file_citation(edge):
            return True
        owner = source_paths.normalize(edge.get("source_file"))
        if owner not in parsed_sources:
            return True

        unresolved_targets = unresolved_authored_sites.get(
            (owner, str(edge.get("source_location") or "")), set()
        )
        if unresolved_targets:
            target_sources = {
                source
                for endpoint in (edge.get("source"), edge.get("target"))
                if (source := node_sources.get(endpoint)) and source != owner
            }
            if any(
                _matches_unresolved_target(raw_target, owner, target_source)
                for raw_target in unresolved_targets
                for target_source in target_sources
            ):
                return True

        raw_pair = frozenset((edge.get("source"), edge.get("target")))
        if raw_pair in authored_raw_pairs:
            desired_pair = resolved_raw_pairs.get(raw_pair)
            return desired_pair is None or raw_pair == desired_pair

        endpoint_files = {
            node_sources.get(edge.get("source")),
            node_sources.get(edge.get("target")),
        }
        endpoint_files.discard(None)
        targets = endpoint_files - {owner}
        if len(targets) == 1:
            target_file = targets.pop()
        elif edge.get("target_file"):
            target_path = Path(edge["target_file"])
            try:
                target_path = target_path.relative_to(project_root)
            except ValueError:
                pass
            target_file = source_paths.normalize(str(target_path))
        else:
            return True

        file_pair = frozenset((owner, target_file))
        if (owner, target_file) not in authored_links:
            return False
        if file_pair not in desired_file_pairs:
            return True
        return raw_pair == desired_reps_by_file_pair[file_pair]

    result["edges"] = [edge for edge in result.get("edges", []) if _keep_edge(edge)]
    preserved_edges = [edge for edge in preserved_edges if _keep_edge(edge)]
    existing_pairs = {
        frozenset((edge.get("source"), edge.get("target")))
        for edge in result["edges"] + preserved_edges
    }
    for source_rep, target_rep, edge, source_file, _ in desired_edges:
        pair = frozenset((source_rep, target_rep))
        # graphify uses a simple graph. Never overwrite another relation that
        # already occupies the representative pair.
        if pair in existing_pairs:
            continue
        reconciled = edge.copy()
        reconciled.pop("target_file", None)
        reconciled.update(
            source=source_rep,
            target=target_rep,
            source_file=source_file,
            _origin="ast",
        )
        result["edges"].append(reconciled)
        existing_pairs.add(pair)

    return preserved_edges


def _referenced_unscanned_identities(
    existing: dict,
    source_paths: "_StoredSourcePaths",
    *,
    out: Path,
    project_root: Path,
    live_sources: "set[str | None]",
    rebuilt_sources: "set[str | None]",
) -> set[str]:
    """Missing source paths that were never scanned but an unchanged file still points at.

    An extractor can mint a node for a file that is not in the checkout: the
    target of an unresolved dynamic import (``import('./queue.js')``) or a
    project a ``.sln`` / ``<ProjectReference>`` names. The node carries that
    path as its ``source_file``, but it is the REFERRING file's output. The
    corpus sweep read the missing path as a deleted source and evicted it, so
    the unchanged referrer's preserved edges to it dangled and were dropped,
    while a full rebuild of the same tree keeps both.

    Deletion evidence (#1795) is the previous scan: a path listed in
    manifest.json was a real file and is evicted as before. A path that was
    never scanned cannot have been deleted; its nodes stay while a referrer
    that is not re-extracted this run still points at them. A re-extracted
    referrer re-emits them (or not) itself. A path whose nodes carry a
    ``source_location``, or that is the ``source_file`` of any edge, was
    extracted itself and is evicted even if the manifest is stale. Without a
    readable manifest that lists today's files, the old behaviour is kept.
    """
    from graphify.build import _is_ast_tier

    try:
        scanned = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    if not isinstance(scanned, dict):
        return set()
    scanned_before = {source_paths.absolute_identity(str(key), project_root) for key in scanned}
    if not scanned_before & live_sources:
        # A manifest that lists none of today's files was anchored elsewhere
        # (or is unusable): it is no evidence either way.
        return set()

    owner: dict[str, str] = {}
    produced_by_itself: set[str] = set()
    for node in existing.get("nodes", []):
        source_file = node.get("source_file")
        if not source_file or not node.get("id") or not _is_ast_tier(node):
            continue
        identity = source_paths.identity(source_file)
        if identity and identity not in live_sources and identity not in scanned_before:
            owner[node["id"]] = identity
            if node.get("source_location"):
                produced_by_itself.add(identity)
    if not owner:
        return set()
    missing = set(owner.values())
    referenced: set[str] = set()
    for edge in existing.get("links", existing.get("edges", [])):
        edge_source = source_paths.identity(edge.get("source_file"))
        if edge_source in missing:
            # The missing path emitted edges itself, so it was extracted: a
            # real file, even if the manifest does not list it.
            produced_by_itself.add(edge_source)
            continue
        if edge_source not in live_sources or edge_source in rebuilt_sources:
            continue
        for endpoint in (edge.get("source"), edge.get("target")):
            identity = owner.get(endpoint)
            if identity:
                referenced.add(identity)
    return referenced - produced_by_itself


def _reconcile_existing_graph(
    existing_graph: Path,
    result: dict,
    *,
    out: Path,
    project_root: Path,
    watch_root: Path,
    code_files: list[Path],
    extract_targets: list[Path],
    full_rebuild: bool,
    deleted_paths: set[str],
    deleted_source_identities: set[str],
    is_ignored_always: Callable[[Path], bool] | None = None,
    is_ignored_full: Callable[[Path], bool] | None = None,
) -> tuple[dict, dict]:
    """Merge fresh extraction with preserved graph entries and evict stale sources.

    ``is_ignored_always``/``is_ignored_full`` (#2495) report whether a LIVE
    ignore rule matches a path, mirroring the detect() call that produced
    ``code_files`` (detect.ignored_predicate). ``is_ignored_always`` covers
    .graphifyignore + persisted ``--exclude`` patterns — unambiguous
    graph-level intent, honored on every rebuild. ``is_ignored_full`` adds
    .gitignore-driven rules, honored only on a full rebuild (an explicit
    ``graphify update``) so the incremental/hook path keeps preserving a
    deliberately-graphed .gitignore'd tree (#1795).
    """
    existing_graph_data: dict = {}
    if not existing_graph.exists():
        return result, existing_graph_data

    # Fail-closed load (#2251): build._read_existing_graph_json raises
    # ValueError when the file exceeds the size cap and RuntimeError when it
    # exists but cannot be parsed. Those failures must PROPAGATE to the caller
    # — swallowing them here left existing_graph_data == {}, which _check_shrink
    # reads as "no baseline, write allowed", so the hook overwrote a graph it
    # merely failed to READ. A missing file (None) keeps first-build behavior:
    # reconcile proceeds with an empty baseline and the write is allowed.
    # Reconcile needs the full dict (hyperedges, per-node community for
    # _node_community_map, topology compare), so parse it once here.
    from graphify.build import _read_existing_graph_json
    existing = _read_existing_graph_json(existing_graph)
    if existing is None:
        return result, existing_graph_data
    existing_graph_data = existing

    # Backfill tier provenance on legacy items (#2334), mirroring
    # build._load_existing_graph (this reconcile path loads the raw dict
    # separately, so the backfill there does not reach it). Stamping preserved
    # items means the graph self-heals on this write.
    from graphify.build import _backfill_origin, _is_ast_tier, _is_external_stub
    for _bucket in ("nodes", "links", "edges"):
        for _item in existing.get(_bucket, []):
            if isinstance(_item, dict):
                _backfill_origin(_item)

    try:
        from graphify.build import _norm_source_file as _nsf
        from graphify.extract import _get_extractor
        source_paths = _StoredSourcePaths(
            existing,
            out=out,
            project_root=project_root,
            watch_root=watch_root,
            normalize_source=_nsf,
        )
        new_ast_ids = {n["id"] for n in result["nodes"]}
        current_sources = {
            source_paths.absolute_identity(str(path), project_root) for path in code_files
        }
        rebuilt_source_identities = {
            source_paths.absolute_identity(str(path), project_root) for path in extract_targets
        }
        node_evicted_source_identities = set(deleted_source_identities)
        hyperedge_evicted_source_identities = set(deleted_source_identities)
        # Deletion evicts edges regardless of tier; re-extraction only owns a
        # source's AST-tier edges (checked per-edge below, #1865).
        edge_evicted_source_identities = set(deleted_source_identities)
        # Re-extraction only owns AST-tier nodes. Adding rebuilt sources to
        # provenance-blind node eviction would delete semantic nodes from the
        # exact YAML file being incrementally rebuilt (#4896 follow-up).
        # Node eviction below is reserved for actual deletion/ignore evidence.

        # Reconcile every rebuild against the current watched corpus. Hook change
        # lists can contain only a rename destination, so explicit paths alone
        # cannot identify the stale source. Keep the comparison scoped to the
        # watched root so subfolder updates preserve records outside that subtree.
        #
        # Fail-closed eviction: a source identity missing from the corpus is only
        # DELETION evidence when the file is actually gone from disk. A file that
        # still exists but stopped being collected was *excluded*, and treating
        # that as deletion silently mass-evicts good nodes. Evicting an alive
        # source therefore needs POSITIVE evidence — a live ignore rule matching
        # the path (#2495) — not mere corpus absence: a filter regression, an
        # extractor loss, or the sensitive-file heuristic still preserves, with
        # a loud message (#1795).
        excluded_alive_files: set[str] = set()
        excluded_alive_nodes = 0
        newly_ignored_files: set[str] = set()
        newly_ignored_nodes = 0
        _alive_cache: dict[str, bool] = {}
        _unscanned_refs: set[str] | None = None

        def _referenced_unscanned(identity: str) -> bool:
            nonlocal _unscanned_refs
            if _unscanned_refs is None:
                _unscanned_refs = _referenced_unscanned_identities(
                    existing,
                    source_paths,
                    out=out,
                    project_root=project_root,
                    live_sources=current_sources,
                    rebuilt_sources=rebuilt_source_identities,
                )
            return identity in _unscanned_refs
        _ignored_cache: dict[str, bool] = {}

        def _ignored_now(identity: str) -> bool:
            """True when a live ignore rule matches this alive, corpus-absent source.

            .graphifyignore/--exclude matches evict on every rebuild;
            .gitignore-driven matches only on a full rebuild (see docstring).
            """
            ignored = _ignored_cache.get(identity)
            if ignored is None:
                target = Path(identity)
                ignored = bool(
                    (is_ignored_always is not None and is_ignored_always(target))
                    or (
                        full_rebuild
                        and is_ignored_full is not None
                        and is_ignored_full(target)
                    )
                )
                _ignored_cache[identity] = ignored
            return ignored

        # #4978: is this source AST-owned? A per-file question, so answer it once
        # per file. It is keyed by identity, not source_file, because one file can
        # appear as both "big.h" and an absolute path in the same graph.
        _ast_owned_cache: dict[str, bool] = {}

        def _ast_owned(source: str) -> bool:
            owned = _ast_owned_cache.get(source)
            if owned is None:
                owned = _get_extractor(Path(source), sniff_headers=False) is not None
                _ast_owned_cache[source] = owned
            return owned

        for node in existing.get("nodes", []):
            source_file = node.get("source_file")
            if not source_file or _is_remote_source(source_file):
                continue  # sourceless stub or remote/virtual source: never evict
            identity = source_paths.identity(source_file)
            if not source_paths.in_watch_root(source_file):
                continue
            if not _ast_owned(identity or source_file):
                # Non-AST source (semantic doc/paper/image — .txt/.pdf/.png/...):
                # never present in current_sources (built from AST-extractable
                # code_files), so corpus absence is meaningless. Deletion
                # evidence here is disk absence — otherwise its semantic nodes
                # are preserved forever and returned as authoritative even after
                # the file is deleted (#2051) — or a live ignore rule matching
                # the alive file (#2495), the same positive evidence the AST
                # branch below requires. A present-but-unexcluded-but-
                # unextractable file stays preserved (alive -> skip).
                if identity:
                    alive = _alive_cache.get(identity)
                    if alive is None:
                        alive = Path(identity).exists()
                        _alive_cache[identity] = alive
                    if not alive and _referenced_unscanned(identity):
                        continue  # never scanned: a referrer's placeholder, not a deletion
                    ignored = alive and _ignored_now(identity)
                    if ignored:
                        newly_ignored_files.add(identity)
                        newly_ignored_nodes += 1
                    if not alive or ignored:
                        normalized = source_paths.normalize(source_file)
                        if normalized:
                            deleted_paths.add(normalized)
                        node_evicted_source_identities.add(identity)
                        edge_evicted_source_identities.add(identity)
                        hyperedge_evicted_source_identities.add(identity)
                continue
            if identity not in current_sources:
                if identity:
                    alive = _alive_cache.get(identity)
                    if alive is None:
                        alive = Path(identity).exists()
                        _alive_cache[identity] = alive
                    if alive:
                        if _ignored_now(identity):
                            # Intentionally excluded by a live ignore rule:
                            # deliberate graph-level intent, so treat it exactly
                            # like a deletion (#2495) — fall through to evict.
                            newly_ignored_files.add(identity)
                            newly_ignored_nodes += 1
                        else:
                            excluded_alive_files.add(identity)
                            excluded_alive_nodes += 1
                            continue
                    elif _referenced_unscanned(identity):
                        continue  # never scanned: a referrer's placeholder, not a deletion
                normalized = source_paths.normalize(source_file)
                if normalized:
                    deleted_paths.add(normalized)
                if identity:
                    node_evicted_source_identities.add(identity)
                    edge_evicted_source_identities.add(identity)
                    hyperedge_evicted_source_identities.add(identity)
        # Edges and hyperedges may own a source with no corresponding node.
        # Positive exclusion evidence applies to these records too (#4912).
        seen_record_sources: set[str] = set()
        for item in existing.get("links", existing.get("edges", [])) + existing.get("hyperedges", []):
            source_file = item.get("source_file")
            if source_file in seen_record_sources:
                continue
            if source_file:
                seen_record_sources.add(source_file)
            if (not source_file or _is_remote_source(source_file)
                    or not source_paths.in_watch_root(source_file)):
                continue
            identity = source_paths.identity(source_file)
            if identity and identity not in current_sources and Path(identity).exists() and _ignored_now(identity):
                edge_evicted_source_identities.add(identity)
                hyperedge_evicted_source_identities.add(identity)
                newly_ignored_files.add(identity)
        if newly_ignored_files:
            print(
                f"[graphify watch] pruned {newly_ignored_nodes} node(s) from "
                f"{len(newly_ignored_files)} newly-ignored file(s) "
                "(matched by a live ignore rule while absent from the scan corpus)."
            )
        if excluded_alive_files:
            print(
                f"[graphify watch] fail-closed: kept {excluded_alive_nodes} node(s) "
                f"from {len(excluded_alive_files)} file(s) that left the scan corpus "
                "but still exist on disk and match no current ignore rule (filters "
                "changed?). Add them to .graphifyignore if the exclusion is intentional."
            )

        # #4896 follow-up: an extractor upgrade can mint an AST node with
        # exactly the ID of a saved independently evidenced semantic node.
        # Pure ID-based replacement below would silently replace its rationale,
        # author, and capture information, and _check_shrink would miss it
        # because the ID still exists. Keep the existing semantic ID stable;
        # move the new AST node to a stable source-qualified ID and retarget
        # *fresh AST* edges/hyperedges, never the preserved semantic edges.
        from graphify.build import _has_independent_semantic_evidence
        from hashlib import sha256
        old_nodes_by_id = {
            n["id"]: n for n in existing.get("nodes", [])
            if isinstance(n, dict) and isinstance(n.get("id"), str)
        }
        collisions = {}
        for fresh in result["nodes"]:
            nid = fresh.get("id")
            old = old_nodes_by_id.get(nid)
            if (
                not isinstance(nid, str) or not old
                or _is_ast_tier(old)
                or not _has_independent_semantic_evidence(old)
                or source_paths.is_evicted(old, node_evicted_source_identities)
            ):
                continue
            if fresh.get("_origin") != "ast":
                raise ValueError(
                    f"Cannot safely reconcile same-ID semantic and non-AST node: {nid}"
                )
            # Different AST extractors may emit multiple source records with
            # the same legacy AST ID. These already coalesce in build_from_json.
            # Alias by the *original AST ID* (not a varying source) so every
            # occurrence and its edges use the same stable successor across
            # full/incremental rebuilds. This preserves existing AST collision
            # behavior while keeping the independent semantic record separate.
            salt = sha256(nid.encode("utf-8")).hexdigest()[:16]
            alias = nid + "__ast_" + salt
            former = old_nodes_by_id.get(alias)
            if alias in new_ast_ids or (
                former is not None and not _is_ast_tier(former)
            ):
                raise ValueError(f"AST ID collision cannot be safely rekeyed: {nid}")
            if nid in collisions and collisions[nid] != alias:
                raise ValueError(f"Ambiguous AST successor ID: {nid}")
            collisions[nid] = alias
            fresh["id"] = alias
        if collisions:
            for edge in result.get("edges", []):
                for field in ("source", "target"):
                    if edge.get(field) in collisions:
                        edge[field] = collisions[edge[field]]
            for hyperedge in result.get("hyperedges", []):
                for field in ("nodes", "members", "node_ids"):
                    vals = hyperedge.get(field)
                    if isinstance(vals, list):
                        hyperedge[field] = [
                            collisions.get(value, value) if isinstance(value, str) else value
                            for value in vals
                        ]
            new_ast_ids = {n["id"] for n in result["nodes"]}
            print(
                "[graphify watch] preserved "
                f"{len(collisions)} independent semantic node(s) from AST ID collision"
            )

        # A full re-extraction owns the AST nodes of every source it actually
        # re-extracted (extract_targets, via rebuilt_source_identities) — NOT
        # every AST node under watch_root: a semantic-backed doc is excluded
        # from extract_targets (#1915), so its existing AST layer is not
        # regenerated this run and dropping it would be data loss (#2333,
        # COEXIST — the AST and semantic layers of a file coexist).
        # Incremental extraction owns only nodes from rebuilt or deleted
        # sources. Semantic-tier nodes (per _is_ast_tier) remain preserved.
        # Nodes explicitly classified as fail-closed preserved (#3695) must
        # not subsequently be removed by this AST ownership pass.
        preserved_nodes = [
            node
            for node in existing.get("nodes", [])
            if (node["id"] not in new_ast_ids
                or (node.get("_origin") == "semantic" and node.get("source_file")))
            and not (
                _is_ast_tier(node)
                and (
                    (
                        not node.get("source_file")
                        and (full_rebuild or not code_files)
                    )
                    or (
                        source_paths.is_evicted(node, rebuilt_source_identities)
                        and not source_paths.is_evicted(node, excluded_alive_files)
                    )
                )
            )
            and not (
                source_paths.is_evicted(node, node_evicted_source_identities)
                and not source_paths.is_evicted(node, excluded_alive_files)
            )
        ]
        all_ids = new_ast_ids | {node["id"] for node in preserved_nodes}

        # Edges are owned by source_file, but ownership is tier-scoped: the AST
        # pass replaces a re-extracted source's AST edges, while that source's
        # semantic/LLM edges — which the AST pass cannot regenerate — survive
        # until a semantic re-extraction supersedes them. Same provenance rule
        # the node reconciliation above applies via _origin (#1865). Deletion
        # eviction stays provenance-blind.
        def _edge_evicted(edge: dict) -> bool:
            return not source_paths.is_evicted(edge, excluded_alive_files) and (
                source_paths.is_evicted(edge, edge_evicted_source_identities)
                or (
                    _is_ast_tier(edge)
                    and source_paths.is_evicted(edge, rebuilt_source_identities)
                )
            )

        existing_edges = existing.get("links", existing.get("edges", []))
        preserved_edges = [
            edge
            for edge in existing_edges
            if edge.get("source") in all_ids
            and edge.get("target") in all_ids
            and not _edge_evicted(edge)
        ]
        # `reverse_import` stands for the target file's import back, which the
        # undirected build dropped in favour of this edge (#4839); `reverse_call`
        # is the same for a dropped mutual-call leg (#5944). That import or call
        # is the target file's, so it goes when an edge from that file would:
        # clear the stamp then (re-extracting the file stamps it again), and
        # move it onto the fresh edge when only this edge's own file was
        # re-extracted.
        node_files = {
            n.get("id"): n.get("source_file")
            for n in existing.get("nodes", []) if isinstance(n, dict)
        }

        def _reverse_leg_evicted(edge: dict) -> bool:
            return _edge_evicted({**edge, "source_file": node_files.get(edge.get("target"))})

        preserved_edges = [
            {k: v for k, v in edge.items() if k not in ("reverse_import", "reverse_call")}
            if (edge.get("reverse_import") or edge.get("reverse_call"))
            and _reverse_leg_evicted(edge) else edge
            for edge in preserved_edges
        ]
        carried_reverse = {
            (edge.get("source"), edge.get("target"), edge.get("relation"), "reverse_import")
            for edge in existing_edges
            if edge.get("reverse_import")
            and _edge_evicted(edge)
            and not _reverse_leg_evicted(edge)
        }
        # reverse_call carries the dropped leg's call site (#5944); keep the
        # whole stamp, not just its presence, so terse queries don't fall
        # back to a definition location after an incremental rebuild.
        carried_reverse_call = {
            (edge.get("source"), edge.get("target"), edge.get("relation")): edge.get(
                "reverse_call"
            )
            for edge in existing_edges
            if edge.get("reverse_call")
            and _edge_evicted(edge)
            and not _reverse_leg_evicted(edge)
        }
        for edge in result["edges"]:
            key = (edge.get("source"), edge.get("target"), edge.get("relation"))
            if (*key, "reverse_import") in carried_reverse:
                edge["reverse_import"] = True
            if key in carried_reverse_call:
                stamp = carried_reverse_call[key]
                # The stamp lands on a fresh edge, which the rebase pass
                # below never visits; rebase its nested call-site paths here
                # (#5944), or a source-root move leaves stale paths.
                if isinstance(stamp, dict):
                    source_paths.rebase_preserved(stamp)
                edge["reverse_call"] = stamp

        preserved_edges = _reconcile_markdown_links(
            result,
            preserved_edges,
            preserved_nodes,
            code_files,
            extract_targets,
            full_rebuild,
            project_root,
            source_paths,
        )

        new_hyperedge_ids = {
            edge.get("id") for edge in result.get("hyperedges", []) if edge.get("id")
        }
        preserved_hyperedges = []
        for edge in existing.get("hyperedges", []):
            members = edge.get("nodes", edge.get("members", edge.get("node_ids", [])))
            if edge.get("id") in new_hyperedge_ids:
                continue
            if (
                source_paths.is_evicted(edge, hyperedge_evicted_source_identities)
                and not source_paths.is_evicted(edge, excluded_alive_files)
            ):
                continue
            if isinstance(members, list) and any(member not in all_ids for member in members):
                continue
            preserved_hyperedges.append(edge)

        # An external import stub exists only so an import edge has a declared
        # endpoint (#2873); every write mints the ones still needed. Keeping one
        # whose last edge is gone left a permanent zero-degree node that a fresh
        # build of the same tree does not have.
        referenced_ids = {
            endpoint
            for edge in result["edges"] + preserved_edges
            for endpoint in (edge.get("source"), edge.get("target"))
        }
        for edge in preserved_hyperedges + result.get("hyperedges", []):
            members = edge.get("nodes", edge.get("members", edge.get("node_ids", [])))
            if isinstance(members, list):
                referenced_ids.update(members)
        # The same holds for a sourceless AST reference node (a base type such
        # as Kotlin's ``MutableList`` that no scanned file defines): it has no
        # source_file, so eviction never claims it, and once the only file that
        # referenced it is deleted or rewritten it was left behind with no
        # edges. Drop it only when it lost its edges in this run; a node that
        # was already edgeless is what a full build emits too, so it stays.
        previously_referenced = {
            endpoint
            for edge in existing.get("links", existing.get("edges", []))
            for endpoint in (edge.get("source"), edge.get("target"))
        }
        preserved_nodes = [
            node
            for node in preserved_nodes
            if node["id"] in referenced_ids
            or not (
                _is_external_stub(node)
                or (
                    not node.get("source_file")
                    and _is_ast_tier(node)
                    and node["id"] in previously_referenced
                )
            )
        ]

        for item in preserved_nodes + preserved_edges + preserved_hyperedges:
            source_paths.rebase_preserved(item)

        from graphify.dedup import _namespace_reference_stub_collisions
        merged_hyperedges = result.get("hyperedges", []) + preserved_hyperedges
        merged_nodes, merged_edges = _namespace_reference_stub_collisions(
            result["nodes"] + preserved_nodes,
            result["edges"] + preserved_edges,
            merged_hyperedges,
            project_root,
            preserve_saved_semantics=True,
        )
        # Unattributed or same-source copies must not overwrite fresh AST facts.
        merged_nodes = [
            node for node in merged_nodes
            if node["id"] not in new_ast_ids or _is_ast_tier(node)
        ]

        return {
            "nodes": merged_nodes,
            "edges": merged_edges,
            "hyperedges": merged_hyperedges,
            "input_tokens": 0,
            "output_tokens": 0,
        }, existing_graph_data
    except Exception as exc:
        # Post-load reconciliation failure: fall back to the fresh extraction
        # while keeping the loaded baseline, so _check_shrink still guards the
        # write against a collapse. Say so — this used to be silent (#2251).
        print(
            "[graphify watch] reconcile of existing graph failed "
            f"({exc.__class__.__name__}: {exc}); proceeding with fresh "
            "extraction only.",
            file=sys.stderr,
        )
        return result, existing_graph_data


def _node_community_map(graph_data: dict) -> dict[str, int]:
    out: dict[str, int] = {}
    for node in graph_data.get("nodes", []):
        node_id = node.get("id")
        cid = node.get("community")
        if node_id is None or cid is None:
            continue
        try:
            out[str(node_id)] = int(cid)
        except (TypeError, ValueError):
            print(
                f"[graphify watch] Skipping node with invalid community id: "
                f"node_id={node_id!r} community={cid!r}",
                file=sys.stderr,
            )
            continue
    return out


def _same_graph(left: dict, right: dict) -> bool:
    """Compare graph records as multisets, preserving exact JSON scalar types."""
    def encode(value: object) -> str:
        return json.dumps(value, sort_keys=True, ensure_ascii=False)

    a, b = dict(left), dict(right)
    for graph in (a, b):
        graph.pop("built_at_commit", None)
        # Legacy graphs omitted empty hyperedges. Keep required collections
        # and explicit non-list values distinct from an empty list.
        graph.setdefault("hyperedges", [])
        graph["directed"] = bool(graph.get("directed", False))
    # Reuse each record's sort key for equality. Comparing one collection at
    # a time avoids serializing both entire graphs again after sorting.
    for key in ("nodes", "links", "edges", "hyperedges"):
        if isinstance(a.get(key), list) and isinstance(b.get(key), list):
            if sorted(map(encode, a.pop(key))) != sorted(map(encode, b.pop(key))):
                return False
    return encode(a) == encode(b)


def _canonical_topology_for_compare(graph_data: dict) -> dict:
    canonical = dict(graph_data)
    canonical.pop("built_at_commit", None)

    # The on-disk graph.json carries format/version provenance under "graph"
    # (schema_version, graphify_version — #4167) that the candidate topology,
    # built fresh from node_link_data(G), never has. These are metadata, not
    # topology, so drop them before comparing or every incremental update would
    # be judged a topology change and needlessly re-cluster/re-render.
    graph_meta = canonical.get("graph")
    if isinstance(graph_meta, dict):
        graph_meta = dict(graph_meta)
        graph_meta.pop("schema_version", None)
        graph_meta.pop("graphify_version", None)
        canonical["graph"] = graph_meta

    nodes = canonical.get("nodes")
    if isinstance(nodes, list):
        norm_nodes = []
        for node in nodes:
            if not isinstance(node, dict):
                continue
            n = dict(node)
            n.pop("community", None)
            n.pop("community_name", None)
            n.pop("norm_label", None)
            norm_nodes.append(n)
        canonical["nodes"] = sorted(
            norm_nodes,
            key=lambda item: json.dumps(item, sort_keys=True, ensure_ascii=False, default=str),
        )

    for key in ("links", "edges"):
        items = canonical.get(key)
        if not isinstance(items, list):
            continue
        norm_edges = []
        for edge in items:
            if not isinstance(edge, dict):
                continue
            e = dict(edge)
            # to_json writes _src/_tgt as the canonical directed endpoints and
            # overwrites source/target with them before serialising, so the
            # on-disk graph has no _src/_tgt. The candidate topology (fresh from
            # node_link_data) still has them. Popping and reassigning here makes
            # both sides comparable: existing gets no-op pops (None), candidate
            # gets source/target overwritten from _src/_tgt — same result.
            true_src = e.pop("_src", None)
            true_tgt = e.pop("_tgt", None)
            if true_src is not None and true_tgt is not None:
                e["source"] = true_src
                e["target"] = true_tgt
            e.pop("confidence_score", None)
            norm_edges.append(e)
        canonical[key] = sorted(
            norm_edges,
            key=lambda item: json.dumps(item, sort_keys=True, ensure_ascii=False, default=str),
        )

    hyperedges = canonical.get("hyperedges")
    if isinstance(hyperedges, list):
        canonical["hyperedges"] = sorted(
            hyperedges,
            key=lambda item: json.dumps(item, sort_keys=True, ensure_ascii=False, default=str),
        )

    return canonical


# Sentinel: a normalizer returns this to skip an element (matches the old
# _canonical_topology_for_compare's ``continue`` for non-dict nodes/edges).
_SKIP = object()


def _topology_signature_for_compare(graph_data: dict) -> dict:
    """Order-independent topology fingerprint, equivalent to comparing the
    sorted canonical form of ``_canonical_topology_for_compare`` but computed in
    a single O(N+E) pass with no global sort and no full-graph re-serialize.

    For each node/edge/hyperedge we hash *exactly* the same canonical per-element
    JSON that ``_canonical_topology_for_compare`` used as its sort key (same field
    stripping: nodes drop community/community_name/norm_label; links & edges
    normalise _src/_tgt -> source/target and drop confidence_score), then combine
    the per-element digests order-independently (modular SUM, which — unlike XOR —
    preserves multiset multiplicity so duplicate/parallel elements can't cancel).
    Each list is replaced by a tiny {count, digest} summary; the surrounding
    metadata (built_at_commit dropped, graph schema_version/graphify_version
    dropped) is carried through unchanged so the overall equality verdict is
    identical to the old sort-and-serialize compare.
    """
    import hashlib

    _MASK = (1 << 128) - 1

    def _elem_digest(item) -> int:
        payload = json.dumps(item, sort_keys=True, ensure_ascii=False, default=str)
        return int.from_bytes(
            hashlib.blake2b(payload.encode("utf-8"), digest_size=16).digest(),
            "big",
        )

    def _combine(items, normalize) -> dict:
        total = 0
        count = 0
        for item in items:
            norm = normalize(item)
            if norm is _SKIP:
                continue
            total = (total + _elem_digest(norm)) & _MASK
            count += 1
        return {"__topo_count__": count, "__topo_digest__": f"{total:032x}"}

    canonical = dict(graph_data)
    canonical.pop("built_at_commit", None)

    graph_meta = canonical.get("graph")
    if isinstance(graph_meta, dict):
        graph_meta = dict(graph_meta)
        graph_meta.pop("schema_version", None)
        graph_meta.pop("graphify_version", None)
        canonical["graph"] = graph_meta

    def _norm_node(node):
        if not isinstance(node, dict):
            return _SKIP
        n = dict(node)
        n.pop("community", None)
        n.pop("community_name", None)
        n.pop("norm_label", None)
        return n

    nodes = canonical.get("nodes")
    if isinstance(nodes, list):
        canonical["nodes"] = _combine(nodes, _norm_node)

    def _norm_edge(edge):
        if not isinstance(edge, dict):
            return _SKIP
        e = dict(edge)
        true_src = e.pop("_src", None)
        true_tgt = e.pop("_tgt", None)
        if true_src is not None and true_tgt is not None:
            e["source"] = true_src
            e["target"] = true_tgt
        e.pop("confidence_score", None)
        return e

    for key in ("links", "edges"):
        items = canonical.get(key)
        if not isinstance(items, list):
            continue
        canonical[key] = _combine(items, _norm_edge)

    hyperedges = canonical.get("hyperedges")
    if isinstance(hyperedges, list):
        # _canonical_topology_for_compare sorts hyperedges verbatim (no field
        # stripping, no dict filtering), so hash each element as-is.
        canonical["hyperedges"] = _combine(hyperedges, lambda h: h)

    return canonical


def _topology_from_graph(G) -> dict:
    from networkx.readwrite import json_graph
    try:
        data = json_graph.node_link_data(G, edges="links")
    except TypeError:
        data = json_graph.node_link_data(G)
    data["hyperedges"] = getattr(G, "graph", {}).get("hyperedges", [])
    return data


def _check_shrink(
    force: bool,
    existing_data: dict,
    new_data: dict,
    tmp: "Path | None" = None,
    *,
    had_explicit_deletions: bool = False,
    rebuilt_sources: "set[str] | None" = None,
    failed_sources: "set[str] | None" = None,
    deleted_sources: "set[str] | None" = None,
) -> bool:
    """Return True (ok to proceed) or False (shrink refused).

    When False, cleans up *tmp* if provided and prints a warning to stderr.

    The shrink-guard exists to catch SILENT shrinkage from failed extraction
    chunks (a half-written semantic pass leaving thousands of nodes
    unaccounted for). When ``had_explicit_deletions`` is True, the caller
    has declared which files were removed (e.g. the post-commit hook saw
    a ``D`` in ``git diff --name-only``) and a smaller graph is the expected
    outcome — skip the guard so legitimate refactors don't require ``--force``.

    ``rebuilt_sources`` (when given) is the set of source files re-extracted this
    run. A net shrink is legitimate — not a failed chunk — when every *lost* node
    belonged to one of those files (a symbol removed from a re-extracted file) or
    carries no source_file. Only an unexplained loss (a node from a file we did
    NOT touch — e.g. a dropped semantic/doc node) refuses the write. This lets a
    plain ``graphify update`` after deleting a function refresh the graph without
    ``--force`` (#1116 left stale nodes write-blocked even though build dropped them).
    Files in ``failed_sources`` never account for lost nodes: extraction did not
    complete, so their disappearance is the silent shrink this guard protects.

    A larger total is not enough when a saved semantic id is gone (#2229).
    ``deleted_sources`` is the files the user removed. A semantic node on one of
    those files may go. A semantic node on a file that is still present may not.
    The rebuilt set is not that list: an update re-extracts code and must not
    treat a rationale node on that file as a deleted symbol.
    """
    if force or not existing_data:
        return True
    if had_explicit_deletions and rebuilt_sources is None:
        # Legacy callers declare deletions but pass no rebuilt_sources, so the
        # per-source accounting below can't run — keep the wholesale bypass for
        # them. When rebuilt_sources IS given, deleted paths are folded into it
        # (see call site), so genuine deletions still pass the _accounted check
        # while an unexplained loss (a present-but-unextractable file wrongly
        # routed to _add_deleted_source, or a dropped semantic node) is still
        # caught rather than being waved through by the mere presence of any
        # deletion in the change set (#2056).
        return True
    existing_nodes = existing_data.get("nodes", [])
    new_nodes = new_data.get("nodes", [])
    from graphify.build import _lost_saved_semantic_nodes
    missing = _lost_saved_semantic_nodes(existing_nodes, new_nodes, deleted_sources)
    if missing:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
        ids = ", ".join(str(node.get("id")) for node in missing)
        print(
            "[graphify] WARNING: Refusing to overwrite — saved semantic "
            f"node(s) are missing from the new graph: {ids}.",
            file=sys.stderr,
        )
        if len(new_nodes) < len(existing_nodes):
            print(
                f"[graphify] WARNING: new graph has {len(new_nodes)} nodes but existing "
                f"graph.json has {len(existing_nodes)}. Refusing to overwrite — you may be "
                f"missing chunk files from a previous session. "
                f"Pass --force to override.",
                file=sys.stderr,
            )
        return False
    # A node ID can remain present while its independent semantic metadata
    # disappears (e.g. a newly supported YAML AST extractor mints the same ID).
    # This is semantic data loss, not an ordinary node-count change. Fail closed.
    from graphify.build import _has_independent_semantic_evidence, _is_ast_tier
    new_by_id = {
        node.get("id"): node for node in new_nodes
        if isinstance(node, dict) and isinstance(node.get("id"), str)
    }
    provenance_fields = (
        "rationale", "source_url", "author", "contributor", "captured_at", "metadata"
    )
    stripped = []
    for old in existing_nodes:
        if not isinstance(old, dict) or _is_ast_tier(old):
            continue
        if not _has_independent_semantic_evidence(old):
            continue
        fresh = new_by_id.get(old.get("id"))
        if fresh is None:
            continue  # Missing IDs are already checked above.
        if any(
            old.get(field) not in (None, "", [], {})
            and fresh.get(field) in (None, "", [], {})
            for field in provenance_fields
        ):
            stripped.append(old["id"])
    if stripped:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
        print(
            "[graphify] WARNING: Refusing to overwrite — saved semantic "
            "provenance field(s) stripped from "
            f"{len(stripped)} node(s): {', '.join(str(x) for x in stripped[:10])}.",
            file=sys.stderr,
        )
        return False
    if len(new_nodes) >= len(existing_nodes):
        return True
    if rebuilt_sources is not None:
        from graphify.build import _norm_source_file
        new_ids = {n.get("id") for n in new_nodes}
        lost = [n for n in existing_nodes if n.get("id") not in new_ids]

        def _accounted(n: dict) -> bool:
            sf = n.get("source_file")
            if sf and failed_sources and _norm_source_file(sf) in failed_sources:
                return False
            return (not sf
                    or sf in rebuilt_sources
                    or _norm_source_file(sf) in rebuilt_sources)
        if all(_accounted(n) for n in lost):
            return True
    if tmp is not None:
        tmp.unlink(missing_ok=True)
    print(
        f"[graphify] WARNING: new graph has {len(new_nodes)} nodes but existing "
        f"graph.json has {len(existing_nodes)}. Refusing to overwrite — you may be "
        f"missing chunk files from a previous session. "
        f"Pass --force to override.",
        file=sys.stderr,
    )
    return False


def _report_for_compare(report_text: str) -> str:
    return re.sub(r"^- Built from commit: `[^`]+`\n?", "", report_text, flags=re.MULTILINE)


def _is_single_line(path: Path) -> bool:
    """True when ``path`` holds one line (the compact graph.json layout, #3413)."""
    with path.open("rb") as f:
        f.readline()
        return not f.readline()


def _json_text(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n"


def _stabilize_rebuild_cwd(watch_path: Path) -> bool:
    """Ensure relative rebuild paths have a usable CWD before queue/lock setup.

    Detached git hooks can inherit a transient working directory that is deleted
    before the background rebuild starts. In that state Path.cwd(),
    Path('.').resolve(), and relative graphify-out mkdirs raise FileNotFoundError
    before the normal rebuild error handling can run. Hooks that know the repo
    root export GRAPHIFY_REPO_ROOT so the rebuild can recover by chdir'ing there.
    """
    if watch_path.is_absolute():
        return True

    repo_root = os.environ.get("GRAPHIFY_REPO_ROOT", "").strip()
    if repo_root and Path(repo_root).is_dir():
        try:
            os.chdir(repo_root)
            return True
        except OSError:
            pass

    try:
        Path.cwd()
        return True
    except FileNotFoundError:
        print(
            "[graphify watch] Rebuild failed: current working directory "
            "no longer exists and GRAPHIFY_REPO_ROOT is not set."
        )
        return False


def _inputs_unchanged(detected: dict, manifest_path: Path, root: Path) -> bool:
    """True when nothing that can change the code graph changed since the last run.

    Compares the fresh scan against the previous run's manifest by CONTENT
    (``ast_hash``), never by mtime alone, over three input sets: every detected
    bucket, the manifest rows the scan no longer covers, and the JS/TS resolution
    inputs. A tsconfig/jsconfig/package.json edit can move a .ts result without
    touching a source file, and the lock files are resolution inputs the scan
    skips by name, so detect() reports them separately (#4740).

    Fails closed. A missing or unreadable manifest, a row that cannot be verified,
    or anything this cannot prove unchanged returns False so the caller takes the
    full path: a false "changed" only costs time, a false "unchanged" ships a
    stale graph.
    """
    from graphify.detect import classify_manifest_files, load_manifest
    from graphify.paths import nfc

    try:
        manifest = load_manifest(str(manifest_path), root=root)
    except Exception:
        return False
    if not manifest:
        return False

    def _abs(p: object) -> str:
        # The scan may report CWD-relative paths while load_manifest re-anchors
        # its keys at `root`; compare both sides in one absolute, NFC form.
        try:
            return nfc(str(Path(os.path.abspath(str(p)))))
        except (OSError, ValueError, TypeError):
            return nfc(str(p))

    buckets = {
        ftype: [_abs(f) for f in flist]
        for ftype, flist in (detected.get("files") or {}).items()
    }
    buckets["resolution_inputs"] = [
        _abs(f) for f in (detected.get("resolution_inputs") or [])
    ]
    keyed = {_abs(k): v for k, v in manifest.items()}

    # unstamped_is_changed=True: a scanned file with no manifest row or a blanked
    # ast_hash (e.g. one that previously FAILED extraction, #2543) counts as
    # changed, so fixing it later takes the full rebuild instead of being skipped
    # forever. The only cost is that a corpus with a permanently-failing file never
    # fast-paths — the safe direction (a false "changed" only costs time).
    changed, _unchanged = classify_manifest_files(
        buckets, keyed, kind="ast", unstamped_is_changed=True
    )
    if any(changed.values()):
        return False

    # A row with no matching scan entry is a deletion, or a file a changed ignore
    # rule just excluded. Both can move the graph, and neither is provable here.
    current = {f for flist in buckets.values() for f in flist}
    return all(f in current for f in keyed)


_BUILD_STATE_NAME = ".graphify_build_state.json"


def _extractor_epoch() -> str:
    """Identity of the extraction pipeline behind the current AST output.

    The same triple the AST cache is namespaced by, so anything that invalidates
    cached fragments also invalidates a graph built from the old ones. Without it
    the gate would skip a graph the current extractor would not reproduce, which
    is how the legacy-stub and legacy-marker heals work (#4740).
    """
    from graphify.cache import (
        _AST_CACHE_SCHEMA,
        _EXTRACTOR_VERSION,
        _grammar_fingerprint,
    )

    return f"v{_EXTRACTOR_VERSION}-s{_AST_CACHE_SCHEMA}-g{_grammar_fingerprint()}"


def _scan_digest(detected: dict) -> str:
    """Fingerprint of WHICH files the scan covers, not what they contain (#4740).

    The manifest cannot answer this on its own: a source whose extraction fails
    is deliberately left unstamped (#2543), so it has no row and a row-based
    comparison cannot tell "same file, still failing" from "file is new". Only
    the in-scope path set separates those, and it is also what catches an edit to
    an ignore rule, a rename and an outright deletion.
    """
    import hashlib

    paths = [
        os.path.abspath(str(f))
        for flist in (detected.get("files") or {}).values()
        for f in flist
    ]
    paths += [
        os.path.abspath(str(f)) for f in (detected.get("resolution_inputs") or [])
    ]
    return hashlib.md5(
        "\n".join(sorted(paths)).encode("utf-8"), usedforsecurity=False
    ).hexdigest()


def _current_build_state(
    *,
    watch_root: Path,
    follow_symlinks: bool,
    no_cluster: bool,
    gitignore: bool,
    excludes: list[str] | None,
    scan_digest: str,
    code_only: bool = False,
) -> dict:
    """Everything besides file content that a rebuild's output depends on (#4740).

    A different scan root, file set, ignore set, output shape or extractor
    necessarily writes a different graph, so the previous run's stamp cannot
    vouch for it.
    """
    import hashlib

    rc = watch_root / RC_FILENAME
    try:
        rc_digest = (
            hashlib.md5(rc.read_bytes(), usedforsecurity=False).hexdigest()
            if rc.is_file()
            else ""
        )
    except OSError:
        rc_digest = ""
    return {
        "epoch": _extractor_epoch(),
        "scan_root": str(watch_root),
        "scan_digest": scan_digest,
        "follow_symlinks": bool(follow_symlinks),
        "no_cluster": bool(no_cluster),
        "gitignore": bool(gitignore),
        "excludes": sorted(excludes or []),
        "code_only": bool(code_only),
        "rcfile": rc_digest,
        # Env knobs that change the written output rather than just the timing:
        # the viz cap removes graph.html outright, and the ambiguous-edge scale
        # moves community assignment. Read raw so this cannot drift from how
        # each consumer parses them.
        "viz_node_limit": os.environ.get("GRAPHIFY_VIZ_NODE_LIMIT", ""),
        "ambiguous_scale": os.environ.get("GRAPHIFY_AMBIGUOUS_SCALE", ""),
    }


def _graph_json_is_complete(path: Path) -> bool:
    """Cheap structural check that ``path`` holds a whole JSON object (#4748).

    Deliberately not a full ``json.load``. graph.json is capped at 512 MiB by
    default (``GRAPHIFY_MAX_GRAPH_BYTES``), and the rebuild that just wrote it is
    still holding its own copy of the graph, so parsing it again can add a
    gigabyte of peak RSS to answer one question: did the bytes land whole.
    Reading the first and last non-whitespace byte answers that for the failure
    this guards, a partial or truncated publish, which the atomic replace can
    still produce through its non-atomic fallback.

    Says nothing about corruption in the middle of the file. That would change
    mtime, which the caller's own stat comparison catches.
    """
    try:
        size = path.stat().st_size
        if size < 2:
            return False
        from graphify.paths import os_long_path
        with open(os_long_path(path), "rb") as f:
            head = f.read(64)
            f.seek(max(0, size - 64))
            tail = f.read(64)
    except OSError:
        return False
    head = head.lstrip()
    tail = tail.rstrip()
    return bool(head) and bool(tail) and head[:1] == b"{" and tail[-1:] == b"}"


def _write_build_state(out: Path, state: dict, *, full_clean: bool) -> None:
    """Stamp what the next run has to match to skip (#4740).

    Refuses to stamp unless the outputs it is about to describe are on disk and
    whole. A stamp is a promise that the next run may skip, so writing one over a
    graph.json that a failed or partial publish left behind turns that promise
    into a stale graph nothing ever repairs (#4748). Any doubt means no stamp,
    which costs the next run a full rebuild and nothing else.
    """
    graph = out / "graph.json"
    try:
        st = graph.stat()
    except OSError:
        return
    if not _graph_json_is_complete(graph):
        return
    from graphify.exporters.html import _HTML_STALE_MARKER
    if (out / _HTML_STALE_MARKER).exists():
        # A pending re-render means graph.html does not describe this graph yet.
        # _build_state_matches() rejects such a stamp anyway, so writing one that
        # could never match would only make "a stamp exists" meaningless.
        return
    payload = {
        **state,
        "full_clean": bool(full_clean),
        "graph_size": st.st_size,
        "graph_mtime_ns": st.st_mtime_ns,
        "html_present": (out / "graph.html").exists(),
    }
    try:
        (out / _BUILD_STATE_NAME).write_text(
            json.dumps(payload, sort_keys=True), encoding="utf-8"
        )
    except OSError:
        pass


def _build_state_matches(out: Path, state: dict) -> bool:
    """True when ``out`` still holds exactly what the last stamped rebuild wrote.

    Fails closed on anything it cannot prove: a missing or unreadable stamp, a
    graph.json another writer replaced or partly wrote, a pending HTML re-render,
    or a last rebuild that was itself incremental (which is never a sound base
    for skipping a full one).
    """
    try:
        prev = json.loads((out / _BUILD_STATE_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(prev, dict):
        return False
    for key, value in state.items():
        if prev.get(key) != value:
            return False
    # Only a full rebuild leaves a graph a full rebuild could have produced.
    if prev.get("full_clean") is not True:
        return False
    try:
        st = (out / "graph.json").stat()
    except OSError:
        return False
    if prev.get("graph_size") != st.st_size or prev.get("graph_mtime_ns") != st.st_mtime_ns:
        return False
    from graphify.exporters.html import _HTML_STALE_MARKER
    if (out / _HTML_STALE_MARKER).exists():
        return False
    return prev.get("html_present") is (out / "graph.html").exists()


def _reconcile_graph_html(out: Path, graph_data: dict) -> str | None:
    """Reconcile missing, stale, or explicitly disabled HTML visualization.

    The unchanged-topology update path deliberately avoids clustering and
    rewriting core artifacts. HTML is independently derivable, so rebuild it
    from the communities and names already stored in graph.json when absent or
    marked stale by a prior failed render.

    Returns ``"rendered"`` or ``"removed"`` when it changed the HTML state,
    otherwise ``None``.
    """
    html_target = out / "graph.html"
    from graphify.exporters.html import _HTML_STALE_MARKER, _viz_node_limit
    stale_marker = out / _HTML_STALE_MARKER

    def clear_stale_marker() -> None:
        try:
            stale_marker.unlink(missing_ok=True)
        except OSError as exc:
            print(
                "[graphify watch] graph.html stale marker could not be cleared; "
                f"regeneration may be retried: {exc}"
            )

    limit = _viz_node_limit()
    if limit <= 0:
        changed = html_target.exists() or stale_marker.exists()
        html_target.unlink(missing_ok=True)
        clear_stale_marker()
        return "removed" if changed else None
    if html_target.exists() and not stale_marker.exists():
        return None

    had_html = html_target.exists()

    node_communities = _node_community_map(graph_data)
    communities: dict[int, list[str]] = {}
    for node_id, cid in node_communities.items():
        communities.setdefault(cid, []).append(node_id)

    labels: dict[int, str] = {}
    for node in graph_data.get("nodes", []):
        cid = node_communities.get(str(node.get("id")))
        name = node.get("community_name")
        if cid is not None and isinstance(name, str) and name:
            labels.setdefault(cid, name)

    try:
        from graphify.export import to_html
        from graphify.paths import load_node_link_graph

        persisted_graph = load_node_link_graph(graph_data)
        written = to_html(
            persisted_graph,
            communities,
            str(html_target),
            community_labels=labels or None,
            node_limit=limit,
        )
    except Exception as exc:
        if had_html:
            print(
                "[graphify watch] Stale graph.html left unchanged; "
                f"regeneration will be retried: {exc}"
            )
        else:
            print(f"[graphify watch] Missing graph.html could not be regenerated: {exc}")
        return None

    if not written or not html_target.exists():
        if had_html:
            print(
                "[graphify watch] Stale graph.html left unchanged; "
                "no useful community view was generated."
            )
        else:
            print("[graphify watch] Missing graph.html has no useful community view; skipped.")
        return None
    clear_stale_marker()
    return "rendered"


def _keep_unchanged_clustered_graph(
    graph_tmp: Path,
    existing_graph_data: dict,
    report_path: Path,
    report: str,
    *,
    same_graph: bool,
) -> bool:
    """Keep a matching graph if the report already matches or can be restored."""
    report_missing = not report_path.exists()
    if not report_missing:
        old_report = report_path.read_text(encoding="utf-8")
        if _report_for_compare(old_report) != _report_for_compare(report):
            return False
    if not same_graph:
        return False

    graph_tmp.unlink(missing_ok=True)
    if report_missing:
        write_text_atomic(report_path, report)
        print(f"[graphify watch] GRAPH_REPORT.md restored in {report_path.parent}")
        _reconcile_graph_html(report_path.parent, existing_graph_data)
    else:
        print("[graphify watch] No code-graph changes detected; graph.json/GRAPH_REPORT.md left untouched.")
    return True


_SKILL_INTERMEDIATE_NAMES: frozenset[str] = frozenset({
    ".graphify_detect.json",
    ".graphify_ast.json",
    ".graphify_extract.json",
    ".graphify_semantic.json",
    ".graphify_semantic_new.json",
    ".graphify_cached.json",
    ".graphify_incremental.json",
    ".graphify_chunks_plan.json",
    ".graphify_analysis.json",
    ".graphify_old.json",
    ".graphify_transcripts.json",
    ".graphify_uncached.txt",
    ".graphify_partial.txt",
})

_INTERMEDIATE_PATH_KEYS: frozenset[str] = frozenset({
    "source_file",
    "root",
    "path",
    "file",
    "file_path",
    "files",
    "all_files",
    "new_files",
    "deleted_files",
    "unchanged",
    "unclassified",
    "chunks",
    "transcripts",
})

_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:[/\\]")


def _norm_abs_for_root_check(raw: str) -> tuple[str, bool]:
    """Normalize an absolute path into ``(comparable_posix, is_windows_abs)``."""
    if _WIN_DRIVE_RE.match(raw):
        drive = raw[:2].lower()
        rest = posixpath.normpath("/" + raw[2:].replace("\\", "/"))
        if rest == "/":
            return f"{drive}/", True
        return f"{drive}{rest.lower()}", True
    if raw.startswith("\\\\"):
        stripped = raw.replace("\\", "/").lstrip("/")
        norm = posixpath.normpath("/" + stripped).lower()
        return f"//{norm.lstrip('/')}", True
    return posixpath.normpath("/" + raw.replace("\\", "/").lstrip("/")), False


def _is_foreign_abs_path(
    raw: str, allowed_roots: tuple[tuple[str, bool], ...]
) -> bool:
    """Return True when ``raw`` is an absolute path outside ``allowed_roots``."""
    s = raw.strip()
    if not s or not is_absolute_any_platform(s):
        return False
    norm_s, is_win = _norm_abs_for_root_check(s)
    for root_norm, root_is_win in allowed_roots:
        if is_win != root_is_win:
            continue
        prefix = root_norm if root_norm.endswith("/") else root_norm + "/"
        if norm_s == root_norm or norm_s.startswith(prefix):
            return False
    return True


def _foreign_path_exists_on_host(raw: str) -> bool:
    """Return True when a foreign absolute path exists on this host or cannot be checked here."""
    s = raw.strip()
    _, is_win = _norm_abs_for_root_check(s)
    if is_win != (os.name == "nt"):
        return True
    try:
        return Path(s).exists()
    except OSError:
        return True


def _is_stale_foreign_abs_path(
    raw: str, allowed_roots: tuple[tuple[str, bool], ...]
) -> bool:
    """Return True when ``raw`` is an absolute path outside ``allowed_roots`` that does not exist."""
    if not _is_foreign_abs_path(raw, allowed_roots):
        return False
    return not _foreign_path_exists_on_host(raw)


def _iter_intermediate_paths(obj: object, *, in_path_field: bool = False):
    """Yield path-bearing string values from a parsed intermediate JSON object."""
    if isinstance(obj, str):
        if in_path_field:
            yield obj
        return
    if isinstance(obj, list):
        for item in obj:
            yield from _iter_intermediate_paths(item, in_path_field=in_path_field)
        return
    if isinstance(obj, dict):
        for key, value in obj.items():
            if in_path_field:
                if isinstance(key, str) and is_absolute_any_platform(key):
                    yield key
                # A bare string under a non-path key (a note, a hash) is not a path; containers still are.
                if isinstance(value, str) and key not in _INTERMEDIATE_PATH_KEYS:
                    continue
                yield from _iter_intermediate_paths(value, in_path_field=True)
            elif key in _INTERMEDIATE_PATH_KEYS:
                yield from _iter_intermediate_paths(value, in_path_field=True)
            else:
                yield from _iter_intermediate_paths(value, in_path_field=False)


def _intermediate_has_foreign_paths(
    path: Path, allowed_roots: tuple[tuple[str, bool], ...]
) -> bool:
    """Return True if a skill intermediate file embeds missing absolute paths outside the scan root."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return False
    try:
        data = json.loads(text)
        # .graphify_transcripts.json is a bare top-level list of transcript paths.
        bare_paths = path.name == ".graphify_transcripts.json" and isinstance(data, list)
        return any(
            _is_stale_foreign_abs_path(candidate, allowed_roots)
            for candidate in _iter_intermediate_paths(data, in_path_field=bare_paths)
        )
    except (ValueError, TypeError, RecursionError):
        return False


def _drop_stale_txt_entries(
    path: Path, allowed_roots: tuple[tuple[str, bool], ...]
) -> bool:
    """Drop missing out-of-root paths from a one-path-per-line scratch file; return True if it changed.

    Valid entries (e.g. in-root retries in ``.graphify_partial.txt``) are kept,
    and the file is removed only when no entries remain.
    """
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return False
    lines = [line for line in text.splitlines() if line.strip()]
    kept = [line for line in lines if not _is_stale_foreign_abs_path(line, allowed_roots)]
    if len(kept) == len(lines):
        return False
    try:
        if kept:
            path.write_text("\n".join(kept) + "\n", encoding="utf-8")
        else:
            path.unlink(missing_ok=True)
    except OSError:
        return False
    return True


def _prune_stale_intermediates(
    out: Path, watch_root: Path, *, watch_path: Path | None = None
) -> list[str]:
    """Remove leftover skill-workflow scratch files whose absolute paths point to missing files outside ``watch_root`` (#2330).

    Skill runs write temporary intermediates (``.graphify_detect.json``,
    ``.graphify_uncached.txt``, etc.) into ``graphify-out/`` and only delete
    them in Step 9. If a run is interrupted or ``graphify-out/`` is committed
    and moved/cloned to another path, those files keep stale absolute paths
    from the previous checkout across CLI ``graphify update`` runs.

    Only known scratch files containing at least one missing absolute path
    outside the current scan root and output directory are removed (one-path-
    per-line ``.txt`` files only lose those entries); relative
    paths, valid in-root scratch files, existing out-of-root paths (e.g.
    external transcripts from an active skill run), symlinks, and persistent
    outputs (``graph.json``, ``manifest.json``, ``.graphify_labels.json``,
    ``.graphify_root``) are left untouched.
    """
    if not out.is_dir():
        return []
    roots_raw: list[str] = [str(watch_root)]
    for extra in (watch_path, out):
        if extra is None:
            continue
        for root_candidate in (extra.resolve(), extra.absolute()):
            root_str = str(root_candidate)
            if root_str not in roots_raw:
                roots_raw.append(root_str)
    allowed_roots = tuple(_norm_abs_for_root_check(r) for r in roots_raw)

    pruned: list[str] = []
    try:
        entries = list(os.scandir(out))
    except OSError:
        return []
    for entry in entries:
        name = entry.name
        if not (
            name in _SKILL_INTERMEDIATE_NAMES
            or (name.startswith(".graphify_chunk_") and name.endswith(".json"))
        ):
            continue
        try:
            if not entry.is_file(follow_symlinks=False):
                continue
        except OSError:
            continue
        candidate = Path(entry.path)
        if candidate.suffix == ".txt":
            if _drop_stale_txt_entries(candidate, allowed_roots):
                pruned.append(name)
        elif _intermediate_has_foreign_paths(candidate, allowed_roots):
            try:
                candidate.unlink(missing_ok=True)
                pruned.append(name)
            except OSError:
                pass
    pruned.sort()
    return pruned


def _rebuild_code(
    watch_path: Path,
    *,
    changed_paths: list[Path] | None = None,
    incremental: bool = False,
    follow_symlinks: bool = False,
    force: bool = False,
    no_cluster: bool = False,
    acquire_lock: bool = True,
    block_on_lock: bool = False,
) -> bool:
    """Re-run AST extraction + build + optional cluster + report for code files. No LLM needed.

    Thin wrapper: the rebuild freezes the heap once extraction is done (see
    :func:`_freeze_heap_for_graph_phases`) and this unfreezes it on every exit
    path, so a long-lived ``watch``/MCP process goes back to collecting normally
    between rebuilds.

    When ``force`` is True the node-count safety check in ``to_json`` is bypassed
    so the rebuilt graph overwrites graph.json even if it has fewer nodes.
    Use this after refactors that legitimately delete code.

    When ``changed_paths`` is provided, only those files are re-extracted; nodes
    for unchanged files are preserved from the existing graph. Deleted paths
    in ``changed_paths`` (paths that no longer exist on disk) are dropped from
    the preserved set. When ``changed_paths`` is None the full code corpus is
    re-extracted (used by the watcher and post-checkout hook).

    ``incremental`` asks for the change set to be derived from the manifest
    instead of from ``changed_paths`` (#4740). It applies only when
    ``changed_paths`` is None and ``force`` is False, so an explicit list always
    wins and ``--force`` always means a full rebuild. A manifest that is
    missing, unreadable or empty leaves the full path in place: "no rows" means
    "unknown", never "nothing changed".

    ``acquire_lock`` (default True) takes a non-blocking per-repo flock around
    the rebuild so concurrent post-commit hooks across multiple repos do not
    pile up. Returns False with a log line if the lock is held. Pass
    ``block_on_lock=True`` to wait instead of skip (used by the interactive
    ``graphify update`` CLI).

    ``no_cluster`` skips community detection and writes raw merged extraction
    JSON to graphify-out/graph.json (mirrors ``extract --no-cluster``).

    Returns True on success, False on error or skipped-due-to-lock.
    """
    frozen = _gc_frozen_here()
    try:
        return _rebuild_code_inner(
            watch_path,
            changed_paths=changed_paths,
            incremental=incremental,
            follow_symlinks=follow_symlinks,
            force=force,
            no_cluster=no_cluster,
            acquire_lock=acquire_lock,
            block_on_lock=block_on_lock,
        )
    finally:
        _gc_unfreeze(frozen)


_GC_BUILD_MODE = os.environ.get("GRAPHIFY_BUILD_GC", "freeze").strip().lower()


def _gc_frozen_here() -> bool:
    """True when the heap was already frozen when this rebuild started."""
    try:
        import gc
        return bool(gc.get_freeze_count())  # type: ignore[attr-defined]
    except Exception:
        return False


def _freeze_heap_for_graph_phases() -> None:
    """Freeze everything reachable now that extraction is finished.

    A rebuild allocates millions of short-lived dicts while holding the whole
    extracted graph, so every cyclic collection walks a live set that only grows
    — 45k collections, 3.6-4.8% of a full build's wall time. Nothing already
    alive is garbage, so moving it to gc's permanent generation takes it out of
    the scan; only the objects the graph phases themselves allocate are walked.
    The wrapper above unfreezes on exit. ``GRAPHIFY_BUILD_GC=off`` disables it.
    """
    if _GC_BUILD_MODE in ("off", "0", "none"):
        return
    try:
        import gc
        gc.collect()
        if _GC_BUILD_MODE == "disable":
            gc.disable()
        else:
            gc.freeze()
    except Exception:
        pass


def _gc_unfreeze(was_frozen: bool) -> None:
    if _GC_BUILD_MODE in ("off", "0", "none") or was_frozen:
        return
    try:
        import gc
        gc.unfreeze()
        if not gc.isenabled():
            gc.enable()
    except Exception:
        pass


def _rebuild_code_inner(
    watch_path: Path,
    *,
    changed_paths: list[Path] | None = None,
    incremental: bool = False,
    follow_symlinks: bool = False,
    force: bool = False,
    no_cluster: bool = False,
    acquire_lock: bool = True,
    block_on_lock: bool = False,
) -> bool:
    if not _stabilize_rebuild_cwd(watch_path):
        return False

    out = watch_path / _GRAPHIFY_OUT
    if acquire_lock:
        # #1059: a hook must not drop its request when another rebuild is
        # already running. Queue before attempting the lock so a non-blocking
        # failure still records the work; the lock-holder drains the queue.
        #
        # Three request kinds, three records:
        #   explicit paths -> .pending_changes, one path per line
        #   full corpus    -> .pending_full, a marker meaning "re-extract all"
        #   derived        -> .pending_incremental, a marker meaning "run an
        #                     incremental pass"; it has no paths of its own, and
        #                     a full marker would upgrade the holder that then
        #                     drains it (#4274, #4769)
        queued = False
        if not block_on_lock:
            if incremental and changed_paths is None:
                # #4740: this request derives its change set from the manifest
                # inside the lock, so it names no paths. Without a record of its
                # own, losing the lock below drops it. The marker says "run an
                # incremental pass", which a later full pass also satisfies.
                _queue_pending_incremental(out)
                queued = True
            elif changed_paths is None:
                _queue_pending_full(out)
                queued = True
            elif changed_paths:
                _queue_pending(out, list(changed_paths))
                queued = True
        with _rebuild_lock(out, blocking=block_on_lock) as got:
            if not got:
                print("[graphify watch] Rebuild already in progress for "
                      f"{watch_path.resolve()} - "
                      f"{'changes queued' if queued else 'nothing to queue'}.")
                return False
            # Lock acquired. Drain anything queued by earlier contenders
            # (including, importantly, what we just queued ourselves). A
            # queued full request upgrades this run to a full rebuild, which
            # supersedes any incremental work queued before it starts.
            #
            # #4740: an incremental request is NOT a full one even though it
            # also arrives with changed_paths unset. It derives its own change
            # set in the call below, and a drained path hint adds nothing to
            # that: the derivation compares the whole scan against the manifest,
            # so every add, edit and on-disk deletion a hint could name is
            # already in it. That is why merged stays None here — passing the
            # hints would suppress the derivation and re-extract only them.
            queued_full = _drain_pending_full(out)
            queued_incremental = _drain_pending_incremental(out)
            pending = _drain_pending(out)
            # A queued incremental request has to be honoured even when this
            # caller's own flag is off. The marker exists because that request
            # lost the lock; its change set is the manifest diff, which this
            # holder can compute just as well.
            incremental_effective = incremental or queued_incremental
            if queued_full:
                full = True
            elif changed_paths is None:
                full = not incremental_effective
            else:
                full = False
            # A queued incremental request also overrides this caller's own path
            # list, as in the late-arrival drain below: the derived change set
            # already contains those paths, and passing them would suppress the
            # derivation the queued request is waiting for.
            merged = (
                _merge_changed_paths(changed_paths, pending)
                if changed_paths is not None and not full and not queued_incremental
                else None
            )
            ok = _rebuild_code(
                watch_path,
                changed_paths=merged,
                # A queued full request overrides the hint: a hook saw a tree
                # change it could not describe, so re-extract everything.
                incremental=incremental_effective and not queued_full,
                follow_symlinks=follow_symlinks,
                force=force,
                no_cluster=no_cluster,
                acquire_lock=False,
            )
            # Late-arrival drain: another hook may have queued work while we
            # were rebuilding — even a full rebuild only saw files as they were
            # when it walked the corpus (#4274). Loop up to
            # _PENDING_DRAIN_MAX_PASSES times so a storm of commits eventually
            # quiesces without livelocking.
            for _ in range(_PENDING_DRAIN_MAX_PASSES):
                late_full = _drain_pending_full(out)
                late_incremental = _drain_pending_incremental(out)
                late = _drain_pending(out)
                if not late_full and not late and not late_incremental:
                    break
                ok = _rebuild_code(
                    watch_path,
                    changed_paths=None if (late_full or late_incremental) else late,
                    incremental=(incremental or late_incremental) and not late_full,
                    follow_symlinks=follow_symlinks,
                    force=force,
                    no_cluster=no_cluster,
                    acquire_lock=False,
                ) and ok
            return ok

    watch_root = watch_path.resolve()
    pruned_intermediates = _prune_stale_intermediates(
        out, watch_root, watch_path=watch_path
    )
    if pruned_intermediates:
        print(
            f"[graphify watch] Pruned {len(pruned_intermediates)} stale intermediate "
            f"file(s) from moved root: {', '.join(pruned_intermediates)}"
        )
    # project_root stays CWD-anchored for a relative invocation on purpose: the
    # persisted graph rehomes source_file across invocation styles against it
    # (tests/test_watch.py:1389, :1428). The manifest is a different artifact
    # with a different anchor — see the save_manifest calls below.
    project_root = Path.cwd().resolve() if not watch_path.is_absolute() else watch_root
    report_root = _report_root_label(watch_path)
    try:
        from graphify.extract import extract, _get_extractor
        from graphify.detect import (
            classify_manifest_deletions,
            classify_manifest_files,
            detect,
            is_resolution_input,
            load_manifest,
        )
        from graphify.build import build_from_json, _is_ast_tier, _norm_source_file as _nsf
        from graphify.cluster import cluster, remap_communities_to_previous, score_all
        from graphify.analyze import god_nodes, surprising_connections, suggest_questions
        from graphify.report import generate
        from graphify.export import to_json
        from graphify.security import check_graph_file_size_cap

        # Re-apply the excludes the initial extract recorded, so an update/watch/
        # hook rebuild does not silently re-include deliberately excluded paths
        # (#1886).
        _persisted_excludes = _read_build_excludes(out)
        _gitignore_enabled = _read_build_gitignore(out)
        # #4923: honour the scope the graph was built with. Without this a
        # `--code-only` graph silently grows doc nodes on the next hook rebuild.
        _code_only = _read_build_code_only(out)
        detected = detect(
            watch_path, follow_symlinks=follow_symlinks,
            extra_excludes=_persisted_excludes or None,
            gitignore=_gitignore_enabled,
        )
        code_files = [Path(f) for f in detected['files']['code']]

        # #3511: `graphify extract` has surfaced files it saw but could not
        # classify since #1692; this update/watch rebuild path never did,
        # so a corpus in a language with no extractor (no supported
        # extension or shebang) rebuilt "successfully" with those files
        # silently absent from the graph. Same wording as the extract path.
        _unclassified = detected.get("unclassified", []) if isinstance(detected, dict) else []
        if _unclassified:
            _names = ", ".join(sorted({Path(p).name for p in _unclassified})[:6])
            _more = f" (+{len(_unclassified) - 6} more)" if len(_unclassified) > 6 else ""
            print(
                f"[graphify watch] {len(_unclassified)} file(s) not classified "
                f"(no supported extension or shebang), skipped: {_names}{_more}"
            )
        # #2942: when that count is a large SHARE of the corpus, the count
        # alone reads as routine noise; say plainly that the graph is missing
        # a structurally significant part of the codebase.
        _unclassified_warning = detected.get("unclassified_warning") if isinstance(detected, dict) else None
        if _unclassified_warning:
            print(f"[graphify watch] warning: {_unclassified_warning}")

        # #4740: stop before extraction when nothing that reaches the code graph
        # has changed. The only no-change exit today sits at the very end of the
        # pipeline (the topology compare), so a zero-change run still pays for
        # detect -> extract -> build -> cluster and its gigabytes.
        #
        # `changed_paths` already names the change set, so that path is left
        # alone, and --force means "accept a shrink", not "prove nothing changed".
        #
        # Below, this state is both what the gate compares and what every
        # successful rebuild stamps: the skip key has to cover everything a
        # rebuild's output depends on besides file content.
        _build_state_now = _current_build_state(
            watch_root=watch_root,
            follow_symlinks=follow_symlinks,
            no_cluster=no_cluster,
            gitignore=_gitignore_enabled,
            excludes=_persisted_excludes,
            scan_digest=_scan_digest(detected),
            code_only=_code_only,
        )

        report_path = out / "GRAPH_REPORT.md"
        report_missing = not no_cluster and not report_path.exists()
        if changed_paths is None and not force:
            if (
                not report_missing
                and _inputs_unchanged(detected, out / "manifest.json", watch_root)
                and _build_state_matches(out, _build_state_now)
            ):
                print(
                    "[graphify watch] No relevant changes; "
                    "graphify-out left untouched."
                )
                return True

        # #4740: the caller asked for an incremental update. The manifest already
        # records the ast_hash of every file the last build extracted, so the
        # change set can be read off it instead of re-extracting the whole
        # corpus. `detected` was computed above for the full path anyway, so this
        # costs one manifest read, not a second scan. A manifest cannot
        # restore unchanged nodes when the graph it describes is missing.
        #
        # A manifest that is missing, unreadable or empty leaves changed_paths
        # None — the full path. "No rows" means the baseline is unknown, and the
        # only safe reading of unknown is "do the work"; `detect_incremental`
        # makes the same call for `graphify extract` (#1925).
        if incremental and changed_paths is None and not force and (out / "graph.json").is_file():
            manifest = load_manifest(str(out / "manifest.json"), root=watch_root)
            if manifest:
                resolution_inputs = detected.get("resolution_inputs") or []
                _changed_buckets, _unchanged_buckets = classify_manifest_files(
                    {**detected["files"], "resolution_inputs": resolution_inputs},
                    manifest,
                    kind="ast",
                )
                modified = [f for bucket in _changed_buckets.values() for f in bucket]
                # Rows that left the corpus belong in the change set too. A row
                # whose file is gone from disk must reach the deleted branch
                # below, or its nodes survive and the shrink guard refuses the
                # write (_accounted only excuses a source in rebuilt_sources).
                # A row that is still alive but out of scan is an ignore-rule
                # change, which the corpus sweep handles on positive evidence
                # alone (#2495), so it stays out of the change set.
                deleted_rows, excluded_rows = classify_manifest_deletions(
                    manifest,
                    [
                        *resolution_inputs,
                        *(f for bucket in detected["files"].values() for f in bucket),
                    ],
                    root=watch_root,
                )
                res_changes = [
                    f
                    for f in (*modified, *deleted_rows, *excluded_rows)
                    if is_resolution_input(f)
                ]
                if res_changes:
                    code_list = detected["files"].get("code", [])
                    scoped_roots = _scoped_js_resolution_roots(
                        res_changes,
                        watch_root=watch_root,
                        code_files=code_list,
                    )
                    scoped_js = (
                        _scoped_js_targets(code_list, scoped_roots)
                        if scoped_roots is not None
                        else None
                    )
                    if scoped_roots is None or scoped_js is None:
                        # An unchanged importer may resolve differently when its
                        # config or workspace layout changes. Re-resolve the corpus.
                        print(
                            "[graphify watch] JS/TS resolution inputs changed; rebuilding the full code graph."
                        )
                    else:
                        changed_paths = list(
                            dict.fromkeys(
                                Path(f) for f in (*modified, *deleted_rows, *scoped_js)
                            )
                        )
                        scanned = sum(len(v) for v in detected["files"].values())
                        print(
                            "[graphify watch] Incremental: JS/TS resolution inputs changed in "
                            f"{len(scoped_roots)} root(s); re-extracting {len(changed_paths)} "
                            f"of {scanned} scanned files."
                        )
                else:
                    changed_paths = [Path(f) for f in (*modified, *deleted_rows)]
                    scanned = sum(len(v) for v in detected["files"].values())
                    if changed_paths:
                        print(
                            f"[graphify watch] Incremental: re-extracting {len(changed_paths)} "
                            f"of {scanned} scanned files that changed since the last build."
                        )
                    else:
                        print(
                            f"[graphify watch] Incremental: none of the {scanned} scanned "
                            "files differ from the last build."
                        )
                        if not excluded_rows and not report_missing:
                            return True

        # #2495: hand reconcile the same ignore decisions the detect() call
        # above made, so a newly-ignored file that still exists on disk is
        # purged from the graph instead of preserved forever by the fail-closed
        # keep. Two tiers: .graphifyignore + persisted --exclude patterns are
        # unambiguous graph-level intent (evict on every rebuild), while
        # .gitignore-driven exclusion is honored only on a full rebuild — the
        # incremental/hook path keeps preserving a deliberately-graphed
        # .gitignore'd tree (#1795).
        from graphify.detect import ignored_predicate
        _ignored_always = ignored_predicate(
            watch_root, extra_excludes=_persisted_excludes or None, gitignore=False,
        )
        _ignored_full = ignored_predicate(
            watch_root, extra_excludes=_persisted_excludes or None, gitignore=True,
        ) if _gitignore_enabled else _ignored_always

        # Include document files that have AST extractors (e.g. .md, .mdx, .qmd).
        # A document that detect() reclassified as a paper (_looks_like_paper,
        # e.g. Markdown notes quoting an arXiv abstract) gets the same quick-scan
        # when it has an AST extractor; otherwise an AST-only rebuild gives it
        # zero nodes with no warning (#4750). Only formats with an extractor
        # qualify (.md/.mdx/.qmd today): PDFs and plain .txt still have none, so
        # the _get_extractor filter keeps them out exactly as before.
        # A `--code-only` graph (#4923) opted out of documents entirely, so the
        # quick-scan is skipped; doc nodes already in the graph are preserved
        # untouched (they are not in code_files, so reconcile keeps them).
        ast_doc_files: list[Path] = []
        for doc_file in ([] if _code_only else [*detected['files'].get('document', []),
                                                *detected['files'].get('paper', [])]):
            p = Path(doc_file)
            if _get_extractor(p) is not None:
                code_files.append(p)
                ast_doc_files.append(p)

        existing_graph = out / "graph.json"
        if not code_files and not existing_graph.exists():
            print("[graphify watch] No code files found - nothing to rebuild.")
            return False

        # #1915: a document that already carries SEMANTIC (LLM) nodes in the
        # existing graph must not ALSO be AST-quick-scanned — otherwise every
        # rebuild mints heading nodes on top of the preserved semantic nodes
        # and the doc is represented twice (~4x graph bloat vs the CLI update
        # path, which AST-extracts only code). A semantic-backed doc is never
        # re-quick-scanned, and any AST layer it already carries coexists and
        # is preserved rather than regenerated (#2333, COEXIST); the
        # quick-scan stays as a fallback for docs with no semantic layer (the
        # no-LLM doc-structure feature, #09b33b7) and for brand-new docs the
        # graph has never seen. These docs stay in ``code_files`` so
        # corpus membership (#1795 fail-closed deletion evidence) and the
        # shrink accounting below still cover them — a previously-bloated
        # graph must be allowed to self-heal on a full rebuild without the
        # shrink-guard refusing the smaller write.
        semantic_doc_files: set[Path] = set()
        if ast_doc_files and existing_graph.exists():
            try:
                check_graph_file_size_cap(existing_graph)
                prior = json.loads(existing_graph.read_text(encoding="utf-8"))
                prior_paths = _StoredSourcePaths(
                    prior,
                    out=out,
                    project_root=project_root,
                    watch_root=watch_root,
                    normalize_source=_nsf,
                )
                # Semantic doc nodes lack the AST origin marker. Gate on the
                # doc-shaped subset of the six-value file_type enum
                # (document/concept/rationale/paper AND code) rather than
                # "document" alone: per the extraction spec, a doc full of named
                # concepts may be represented with ONLY concept/rationale
                # nodes and no separate "document" node — that's still
                # evidence of a semantic layer, not a marker-less AST node
                # (#1954). "code" is included too (#2014): the semantic pass
                # legitimately mints code-typed nodes for symbols surfaced from
                # WITHIN a doc (llm.py `_bind_node_evidence`), and it cannot be
                # confused with a pre-#1865 marker-less AST code node — those are
                # sourced from code files, which never intersect ast_doc_files
                # below, whereas the AST quick-scan of a doc only ever mints
                # "document" nodes (extractors/markdown.py). "image" stays out.
                semantic_doc_identities: set[str] = set()
                for node in prior.get("nodes", []):
                    # _is_ast_tier, not a raw _origin check (#2334): a legacy
                    # unstamped AST heading node (source_location "L<n>") must
                    # not fake a semantic layer, or the doc would be excluded
                    # from the AST quick-scan forever.
                    if _is_ast_tier(node):
                        continue
                    if node.get("file_type") not in (
                        "document", "concept", "rationale", "paper", "code"
                    ):
                        continue
                    identity = prior_paths.identity(node.get("source_file"))
                    if identity:
                        semantic_doc_identities.add(identity)
                if semantic_doc_identities:
                    semantic_doc_files = {
                        p for p in ast_doc_files
                        if prior_paths.absolute_identity(str(p), project_root)
                        in semantic_doc_identities
                    }
            except Exception:
                semantic_doc_files = set()

        # Incremental path: when the caller passed an explicit change list,
        # extract only changed-and-still-existing files. Deleted paths are
        # tracked separately so their stale nodes can be evicted below.
        deleted_paths: set[str] = set()
        deleted_source_identities: set[str] = set()
        def _add_deleted_source(path: Path) -> None:
            deleted_source_identities.add(Path(os.path.abspath(path)).as_posix())
            for root in (project_root, watch_root):
                deleted_paths.add(_nsf(str(path), str(root)) or str(path))

        if changed_paths is not None:
            code_set = {Path(os.path.abspath(p)) for p in code_files}
            # #1915: semantic-backed docs are never AST-quick-scanned; their
            # semantic nodes are the sole representation. Mirroring #1865's
            # tier-scoped edge rule at the node level, they also must NOT
            # enter extract_targets (hence rebuilt/node-evicted identities) on
            # an incremental rebuild, or their semantic nodes would be wiped.
            semantic_doc_set = {Path(os.path.abspath(p)) for p in semantic_doc_files}
            wanted: list[Path] = []
            ignore_rules_changed = False
            change_root = Path.cwd().resolve()
            for raw in changed_paths:
                candidates = _changed_path_candidates(
                    raw,
                    change_root=change_root,
                    watch_root=watch_root,
                )
                if any(
                    cand.name in {".graphifyignore", ".gitignore"}
                    and _is_relative_to(cand, watch_root)
                    for cand in candidates
                ):
                    ignore_rules_changed = True
                tracked = next((cand for cand in candidates if cand.exists() and cand in code_set), None)
                if tracked is not None:
                    if tracked not in wanted and tracked not in semantic_doc_set:
                        wanted.append(tracked)
                    continue

                existing_in_root = next(
                    (
                        cand for cand in candidates
                        if cand.exists() and _is_relative_to(cand, watch_root)
                    ),
                    None,
                )
                if existing_in_root is not None:
                    # The path exists under the watched root but detect filtered
                    # it out of code_set (no AST extractor, excluded, or
                    # sensitive). Existence is NOT deletion evidence (#2056): the
                    # file may carry semantic (LLM) nodes an AST rebuild cannot
                    # regenerate, and mis-routing it to _add_deleted_source both
                    # evicts those nodes AND sets had_explicit_deletions, which
                    # disables the shrink guard that would otherwise catch the
                    # loss. Preserve it — a genuine deletion still evicts via the
                    # branch below, the corpus sweep evicts a truly-gone non-AST
                    # source, and a deliberate exclusion is purged by the
                    # corpus sweep's ignore-rule check (#2495).
                    continue

                deleted_in_root = next(
                    (cand for cand in candidates if _is_relative_to(cand, watch_root)),
                    None,
                )
                if deleted_in_root is not None:
                    # File was deleted or renamed away inside the watched root.
                    # Evict preserved nodes that still claim this source path.
                    _add_deleted_source(deleted_in_root)
            from graphify.extractors.terraform import refresh_terraform_paths
            wanted = refresh_terraform_paths(wanted, code_files, changed_paths)
            # Ignore changes can introduce sources absent from the prior graph.
            # Cached extraction still avoids reparsing unchanged ASTs.
            if ignore_rules_changed:
                wanted = [p for p in code_files if p not in semantic_doc_files]
            # With an existing graph, an empty batch can still have stale sources
            # (for example a destination-only rename to an unsupported suffix).
            if not wanted and not deleted_paths and not existing_graph.exists():
                return True
            extract_targets = wanted
        else:
            # Full rebuild: skip the AST quick-scan for semantic-backed docs
            # (#1915). They remain in code_files for corpus membership and
            # shrink accounting, but because they are not extract targets the
            # full-rebuild AST ownership rule (scoped to
            # rebuilt_source_identities, #2333 COEXIST) leaves their existing
            # AST heading layer intact alongside the semantic layer.
            extract_targets = [p for p in code_files if p not in semantic_doc_files]

        # #2406: an incremental rebuild parses only the changed files, so the
        # cross-file resolvers could not see a callee living in an unchanged
        # file and every changed->unchanged `calls` edge disappeared (reconcile
        # evicts the old one as AST-tier output of a re-extracted source, and
        # nothing regenerates it). Hand extract() read-only resolution context:
        # the persisted AST nodes of files this run is NOT re-extracting —
        # including bounded resolver metadata and callability markers — plus
        # the structural edges needed to resolve against unchanged types.
        #
        # Scoping rules, in order of importance:
        #   * AST-tier only — semantic/LLM nodes are not symbol definitions.
        #   * never a file in extract_targets (its fresh nodes are authoritative)
        #     nor a deleted one (its persisted symbols are gone).
        #   * only sources still in the scanned corpus, so a renamed/removed file
        #     cannot stay a resolver target.
        # extract() uses these to widen the resolvers' indexes. JS/TS can read
        # export facts from live unchanged modules. Their records retain
        # their original ownership in the existing graph.
        resolution_context_nodes: list[dict] = []
        resolution_context_edges: list[dict] = []
        # Sourceless stub ids an unchanged file holds salted with its path: a
        # re-extracted file referencing the same type salts its copy as well.
        resolution_context_stub_ids: set[str] = set()
        # Unchanged files re-extracted only because a neighbour changed. Their
        # AST cache entry replays how their imports resolved before the change,
        # so they are parsed again rather than served from it.
        neighbour_partners: list[Path] = []
        if changed_paths is not None and existing_graph.exists():
            try:
                check_graph_file_size_cap(existing_graph)
                ctx_graph = json.loads(existing_graph.read_text(encoding="utf-8"))
                ctx_paths = _StoredSourcePaths(
                    ctx_graph,
                    out=out,
                    project_root=project_root,
                    watch_root=watch_root,
                    normalize_source=_nsf,
                )
                from graphify.extractors.resolution import _cpp_reconciliation_paths
                extract_targets = _cpp_reconciliation_paths(
                    extract_targets, ctx_graph.get("nodes", []), project_root,
                    available_paths=code_files,
                    changed_paths=[Path(p) for p in deleted_source_identities],
                )
                neighbour_partners = _incremental_partners(
                    extract_targets,
                    deleted_source_identities,
                    code_files,
                    ctx_graph,
                    lambda sf: ctx_paths.absolute_identity(sf, project_root) if sf else None,
                    Path(watch_root).resolve(),
                    {Path(os.path.abspath(p)) for p in semantic_doc_files},
                )
                extract_targets = extract_targets + neighbour_partners
                ctx_live = {
                    ctx_paths.absolute_identity(str(p), project_root) for p in code_files
                }
                ctx_live -= {
                    ctx_paths.absolute_identity(str(p), project_root) for p in extract_targets
                }
                ctx_live -= deleted_source_identities
                ctx_live.discard(None)
                resolution_context_stub_ids = _context_salted_stub_ids(
                    ctx_graph.get("nodes", []),
                    ctx_graph.get("links", ctx_graph.get("edges", [])),
                    lambda sf: ctx_paths.absolute_identity(sf, project_root) if sf else None,
                    Path(watch_root).resolve(),
                    ctx_live,
                )
                for node in ctx_graph.get("nodes", []):
                    if not node.get("id") or not _is_ast_tier(node):
                        continue
                    source_file = node.get("source_file")
                    # ctx_live is built from project_root-anchored paths, so the
                    # membership test has to use the same anchoring. identity()
                    # resolves a stored relative path against the root recorded
                    # in graphify-out/.graphify_root, and a copied checkout left
                    # that pointing at its original location — every stored node
                    # then read as corpus-absent, the context came back empty,
                    # and the changed batch lost its cross-file edges (#2406).
                    ctx_identity = ctx_paths.absolute_identity(source_file, project_root)
                    if not source_file or ctx_identity not in ctx_live:
                        continue
                    ctx_node = {
                        "id": node["id"],
                        "label": node.get("label"),
                        "source_file": source_file,
                        "file_type": node.get("file_type"),
                        "type": node.get("type"),
                    }
                    # Persisted resolver markers are never re-derived from a
                    # label: callability protects indirect calls (#2438), and
                    # Rust impl identity connects alpha-renamed generic blocks.
                    for marker in (
                        "_callable", "_callable_class", "_elixir_module", "_kotlin_class", "_cpp_qualified",
                        "_cpp_class_kind", "_cpp_fields", "_cpp_reconcile_files",
                        "_cpp_member_records", "_cpp_lookup", "_cpp_field_positions",
                        "_cpp_type_bindings", "_cpp_include_positions", "_cpp_include_paths",
                        "_rust_impl_key", "_rust_declaration_count", "_rust_ret",
                        "_ts_public_twin", "_py_property", "_java_ret", "_java_type", "_java_anonymous",
                        "_ts_fields", "_ts_static_fields", "_ts_static_returns", "_ts_property_shape",
                        "_ts_required_direct_methods",
                        "_py_fixture", "_py_return_type", "_go_fields", "_go_field_names",
                        "_go_package_path",
                    ):
                        if node.get(marker) or (marker.startswith("_cpp_") and isinstance(node.get(marker), (dict, list))):
                            ctx_node[marker] = node[marker]
                    metadata = node.get("metadata")
                    if isinstance(metadata, dict):
                        fwd_metadata = {
                            key: metadata[key]
                            for key in (
                                "ruby_resolution_schema",
                                "ruby_method_kind",
                                "ruby_lookup_unsafe",
                                "python_opaque_bases",
                                "cpp_conditions",
                                "ruby_reopened",
                                "ruby_external_method_owners",
                                "type_path",
                                "namespace",
                                "scope_chain",
                                "is_nested_type",
                                "is_partial",
                                # Erlang remote-call resolution keys (#3714): an
                                # unchanged callee module must keep its
                                # module/name/arity so `foo:bar()` still resolves
                                # on an incremental rebuild, not just a full build.
                                "language",
                                "kind",
                                "module",
                                "name",
                                "arity",
                                # C# overloads (#4584): which one a call's
                                # argument count fits.
                                "min_arity",
                                "variadic",
                                "signature",
                                # VB cross-file call resolution (#4570): a unchanged
                                # type keeps its owner, namespace and overload
                                # arities, and a C# type its namespace.
                                "owner",
                                "full_name",
                                "accepted_arities",
                                "namespace",
                            )
                            if key in metadata
                        }
                        if fwd_metadata:
                            ctx_node["metadata"] = fwd_metadata
                    resolution_context_nodes.append(ctx_node)
                # #2437: the member-call resolvers map receiver type -> owning
                # class -> method through contains/method edges; hand over the
                # unchanged corpus's, scoped exactly like the nodes above so a
                # deleted/re-extracted file's edges can never resurrect. Import
                # edges come too: a TS field inherited from an unchanged file is
                # typed by that file's imports, as in a full build.
                # Go `embeds` edges and type-set constraints complete an unchanged
                # interface's method set, which interface dispatch matches against.
                for edge in ctx_graph.get("links", ctx_graph.get("edges", [])):
                    if edge.get("relation") not in (
                        "contains", "method", "inherits", "imports", "imports_from",
                        "embeds",
                    ):
                        if not (edge.get("relation") == "references"
                                and edge.get("context") in ("return_type", "type_constraint")):
                            continue
                    if not _is_ast_tier(edge):
                        continue
                    source_file = edge.get("source_file")
                    # Same anchoring as the nodes above, or an unchanged file's
                    # import edge drops out of the resolve context and a changed
                    # file's call into it cannot be resolved (#2437).
                    ctx_identity = ctx_paths.absolute_identity(source_file, project_root)
                    if not source_file or ctx_identity not in ctx_live:
                        continue
                    context_edge = {
                        "source": edge.get("source"),
                        "target": edge.get("target"),
                        "relation": edge.get("relation"),
                        "source_file": source_file,
                    }
                    if (edge.get("_cpp_include_proof")
                            and not (edge.get("metadata") or {}).get("cpp_conditions")):
                        context_edge["_cpp_include_proof"] = True
                    if edge.get("relation") == "imports" and isinstance(edge.get("source_location"), str):
                        context_edge["source_location"] = edge["source_location"]
                    if edge.get("relation") == "imports" and isinstance(edge.get("_python_reexport_names"), list):
                        # A package __init__.py's re-exports, for `pkg.Name()` calls.
                        context_edge["_python_reexport_names"] = edge["_python_reexport_names"]
                    if edge.get("context") in ("return_type", "type_constraint"):
                        context_edge["context"] = edge["context"]
                    edge_metadata = edge.get("metadata")
                    if (
                        isinstance(edge_metadata, dict)
                        and isinstance(
                            edge_metadata.get("ruby_superclass_ref"), str
                        )
                    ):
                        context_edge["metadata"] = {
                            "ruby_superclass_ref": edge_metadata[
                                "ruby_superclass_ref"
                            ]
                        }
                        lexical_scopes = edge_metadata.get(
                            "ruby_lexical_scopes"
                        )
                        if isinstance(lexical_scopes, list) and all(
                            isinstance(scope, str) for scope in lexical_scopes
                        ):
                            context_edge["metadata"]["ruby_lexical_scopes"] = list(
                                lexical_scopes
                            )
                    resolution_context_edges.append(context_edge)
            except Exception:
                # Unreadable/oversized graph: resolve with the changed batch only
                # (pre-#2406 behavior). Reconcile below still fails closed on it.
                resolution_context_nodes = []
                resolution_context_edges = []
                resolution_context_stub_ids = set()

        commit = _git_head(cwd=watch_root)
        result = extract(
            extract_targets,
            cache_root=watch_root,
            resolution_context_nodes=resolution_context_nodes or None,
            resolution_context_edges=resolution_context_edges or None,
            resolution_context_stub_ids=resolution_context_stub_ids or None,
            refresh_paths=neighbour_partners or None,
        ) if extract_targets else {
            "nodes": [], "edges": [], "hyperedges": [],
            "input_tokens": 0, "output_tokens": 0,
        }
        _rebase_relative_source_files(result, watch_root, project_root)

        # Extraction is over: everything reachable is live for the rest of the
        # rebuild, so take it out of the cyclic collector's scan before the graph
        # phases (build/cluster/betweenness/export) allocate on top of it. The
        # wrapper above unfreezes on exit.
        _freeze_heap_for_graph_phases()

        # #2543: AST sources that failed this run (error result, or extractor
        # present but zero nodes) must not be stamped kind="ast" below, and any
        # prior stamp must be blanked (clear_ast) — otherwise the incremental
        # gate reports them unchanged forever and only deleting graphify-out/
        # recovers. Mirrors the extract CLI's _stamped_manifest_files handling.
        _failed_ast_sources = set(result.get("failed_sources") or [])

        def _ast_manifest_files() -> dict[str, list[str]]:
            """detected["files"] minus this run's failed AST sources (#2543).

            Only the STAMPED set shrinks; scan_corpus at the save sites stays
            the raw detect output so #1908 pruning is unaffected.

            The JS/TS resolution inputs detect() skips by name are stamped under
            their own bucket so the no-change gate can compare their content on
            the next run (#4740). They are not extract targets and stay out of
            scan_corpus, so nothing else sees them.
            """
            if not _failed_ast_sources:
                stamped = detected["files"]
            else:
                failed_res = set(_failed_ast_sources)
                for p in _failed_ast_sources:
                    try:
                        failed_res.add(str(resolve_cached(p)))
                    except (OSError, RuntimeError):
                        pass

                def _failed(f: str) -> bool:
                    if f in failed_res:
                        return True
                    try:
                        return str(resolve_cached(f)) in failed_res
                    except (OSError, RuntimeError):
                        return False

                stamped = {
                    ftype: [f for f in flist if not _failed(f)]
                    for ftype, flist in detected["files"].items()
                }
            resolution = detected.get("resolution_inputs") or []
            if resolution:
                stamped = {**stamped, "resolution_inputs": list(resolution)}
            return stamped

        def _stamp_build_state() -> None:
            """Record what the NEXT run has to match to skip (#4740).

            Only ever called once a rebuild has finished writing its outputs, so
            the stamp describes a graph that is on disk and current. A rebuild
            that fails before this point leaves the previous stamp in place, and
            the gate compares against the outputs too, so it cannot vouch for a
            graph that was half written.
            """
            _write_build_state(out, _build_state_now, full_clean=changed_paths is None)

        # Preserve semantic nodes/edges from a previous full run.
        # AST-only rebuild replaces nodes for changed files; everything else is kept.
        # Filter by node ID membership in the new AST output, not by file_type —
        # INFERRED/AMBIGUOUS nodes extracted from code files also carry file_type="code"
        # and would be wrongly dropped by a file_type-based filter.
        # When the caller supplied changed_paths, also evict preserved nodes whose
        # source_file matches a path that was changed (re-extracted) or deleted —
        # otherwise the old nodes for those files would survive forever.
        try:
            result, existing_graph_data = _reconcile_existing_graph(
                existing_graph,
                result,
                out=out,
                project_root=project_root,
                watch_root=watch_root,
                code_files=code_files,
                extract_targets=extract_targets,
                full_rebuild=changed_paths is None,
                deleted_paths=deleted_paths,
                deleted_source_identities=deleted_source_identities,
                is_ignored_always=_ignored_always,
                is_ignored_full=_ignored_full,
            )
        except (RuntimeError, ValueError) as exc:
            # Existing graph present but unreadable — over the size cap
            # (ValueError) or unparseable JSON (RuntimeError, both via
            # build._load_existing_graph). Refuse to overwrite a graph we
            # merely failed to READ (#2251), mirroring the CLI's fail-closed
            # contract (#2169). --force deliberately does NOT bypass this:
            # force means "accept a shrink", not "clobber an unreadable
            # graph".
            print(f"error: {exc}", file=sys.stderr)
            return False

        # The equality skips below compare parsed data, not layout; an existing
        # multi-line graph.json must still be rewritten compact (#3413).
        legacy_layout = existing_graph.exists() and not _is_single_line(existing_graph)

        _relativize_source_files(result, project_root, scope=watch_root)
        # Source files re-extracted this run — their symbol sets may legitimately
        # shrink (a removed function), so the shrink-guard should not block the
        # write when every lost node belongs to one of them (or a deleted file).
        _rebuilt_root = str(project_root)
        if changed_paths is None:
            rebuilt_sources = {
                _nsf(str(p.relative_to(project_root)), _rebuilt_root)
                for p in code_files if p.is_relative_to(project_root)
            }
        else:
            rebuilt_sources = {(_nsf(str(p), _rebuilt_root) or str(p)) for p in extract_targets}
        rebuilt_sources |= set(deleted_paths)
        failed_sources = {
            _nsf(source, _rebuilt_root) or source
            for source in _failed_ast_sources
        }
        out.mkdir(exist_ok=True)

        if no_cluster:
            # Normalise to "links" key so schema is consistent with the full clustered path.
            # Dedupe parallel edges (the clustered path's DiGraph collapses them implicitly);
            # without it, --no-cluster + repeated `update` accumulate duplicates and edge
            # counts diverge across build modes (#1317).
            from graphify.build import (
                dedupe_edges as _dedupe_edges,
                dedupe_nodes as _dedupe_nodes,
                disambiguate_file_labels_in_nodes as _disamb_labels,
                finalize_raw_graph_endpoints as _finalize_raw_graph_endpoints,
                qualify_csharp_method_labels_in_nodes as _qualify_cs_methods,
                has_parallel_links as _has_parallel_links,
            )
            raw_nodes = _dedupe_nodes(result.get("nodes", []))
            _disamb_labels(raw_nodes)
            _qualify_cs_methods(raw_nodes, result.get("edges", []))
            from graphify.extract import RUN_ONLY_EXTRACTION_KEYS as _RUN_ONLY_KEYS
            _directed = bool((existing_graph_data or {}).get("directed", False))
            raw_links = _dedupe_edges(result.get("edges", []))
            candidate_graph_data = {
                **{
                    k: v for k, v in result.items()
                    if k not in ("edges", "nodes") and k not in _RUN_ONLY_KEYS
                },
                "nodes": raw_nodes,
                "links": raw_links,
                # A first build's fresh extraction may carry no hyperedges key,
                # while a reconciled rebuild always does; write it either way so
                # the two builds of one tree give the same file.
                "hyperedges": list(result.get("hyperedges", [])),
                # Inherit the existing graph's directed flag (#2342) so
                # `graphify update --no-cluster` can't silently drop it -
                # `result` (the raw merged extraction) never carries one.
                "directed": _directed,
                "multigraph": _has_parallel_links(raw_links, directed=_directed),
            }
            # This path writes the raw merged extraction, not a build_from_json
            # graph, so mint the same external stubs the builder does — otherwise
            # an import to stdlib / a third-party module leaves an undeclared
            # endpoint in graph.json that every loader materialises as an
            # attribute-less phantom (#2873). Any other edge without two declared
            # endpoints is dropped, as build_from_json drops it.
            _finalize_raw_graph_endpoints(candidate_graph_data)
            candidate_graph_text = _json_text(candidate_graph_data)
            same_graph = False
            if existing_graph.exists():
                try:
                    check_graph_file_size_cap(existing_graph)
                    existing_payload = json.loads(existing_graph.read_text(encoding="utf-8"))
                except Exception as exc:
                    # A load failure is NOT "graph changed" (#2251): refuse to
                    # overwrite a graph we merely failed to read. Normally
                    # unreachable — the reconcile load above already failed
                    # closed — but a race rewriting the file can land here.
                    print(
                        f"error: Cannot read {existing_graph}: {exc}. "
                        "Refusing to overwrite; delete the file and run a "
                        "full rebuild.",
                        file=sys.stderr,
                    )
                    return False
                try:
                    same_graph = _same_graph(existing_payload, candidate_graph_data)
                except Exception:
                    same_graph = False
            same_graph = same_graph and not legacy_layout
            if not same_graph:
                if not _check_shrink(
                    force, existing_graph_data, candidate_graph_data,
                    had_explicit_deletions=bool(deleted_paths),
                    rebuilt_sources=rebuilt_sources,
                    failed_sources=failed_sources,
                    deleted_sources=deleted_paths,
                ):
                    return False
                from graphify.export import backup_if_protected as _backup
                _backup(out)
                # Atomic replace via tmp file, matching the clustered path: a
                # crash mid-write must not leave a truncated graph.json.
                # os_replace_with_fallback, not a plain Path.replace (#2689):
                # this function just read existing_graph a few lines up, and
                # on a VMware HGFS shared folder a replace over a destination
                # read earlier in the same process raises PermissionError
                # even on the same drive.
                graph_tmp = out / ".graph.tmp.json"
                graph_tmp.write_text(candidate_graph_text, encoding="utf-8")
                os_replace_with_fallback(graph_tmp, existing_graph)

            # Write the scan root only after the candidate graph is accepted,
            # so a refused shrink cannot mismatch graph and marker. See
            # _graphify_root_marker_value for why this isn't always the raw
            # caller-supplied value (#3375).
            (out / ".graphify_root").write_text(
                _graphify_root_marker_value(watch_path), encoding="utf-8"
            )

            try:
                from graphify.detect import save_manifest
                # detected["files"] is a FULL detect of the watched root, so
                # pass it as the scan corpus too: rows for files that left the
                # scan but still exist on disk (newly excluded) are pruned
                # instead of surviving as phantom "deleted" entries (#1908).
                # Failed AST sources are dropped from the stamped set and
                # their prior hashes blanked (#2543).
                save_manifest(
                    _ast_manifest_files(), manifest_path=str(out / "manifest.json"),
                    kind="ast", root=watch_root,
                    scan_corpus={f for _fl in detected["files"].values() for f in _fl},
                    clear_ast=_failed_ast_sources or None,
                )
                _stamp_build_state()
            except Exception:
                pass

            if same_graph:
                print("[graphify watch] No code-graph changes detected (--no-cluster); outputs left untouched.")
            else:
                print(
                    "[graphify watch] Rebuilt (no clustering): "
                    f"{len(candidate_graph_data.get('nodes', []))} nodes, "
                    f"{len(candidate_graph_data.get('links', []))} edges"
                )
                print(f"[graphify watch] graph.json updated in {out}")
            return True

        detection = {
            "files": {"code": [str(f) for f in code_files], "document": [], "paper": [], "image": []},
            "total_files": len(code_files),
            "total_words": detected.get("total_words", 0),
            "unclassified": detected.get("unclassified", []),
            "unclassified_warning": detected.get("unclassified_warning"),
        }

        # Inherit the existing graph's directed flag (#2342) so `graphify
        # update` can't silently downgrade a directed graph to undirected -
        # build_from_json defaults to directed=False otherwise.
        G = build_from_json(result, directed=bool((existing_graph_data or {}).get("directed", False)))
        candidate_topology = _topology_from_graph(G)
        if existing_graph_data and not legacy_layout:
            try:
                same_topology = (
                    json.dumps(_topology_signature_for_compare(existing_graph_data), sort_keys=True, ensure_ascii=False, default=str)
                    == json.dumps(_topology_signature_for_compare(candidate_topology), sort_keys=True, ensure_ascii=False, default=str)
                )
            except Exception:
                same_topology = False
            # A missing report still needs the clustered report generator.
            if same_topology and not report_missing:
                try:
                    from graphify.detect import save_manifest
                    # Full-scan save: prune excluded-but-alive rows (#1908);
                    # leave failed AST sources unstamped (#2543).
                    save_manifest(
                        _ast_manifest_files(), manifest_path=str(out / "manifest.json"),
                        kind="ast", root=watch_root,
                        scan_corpus={f for _fl in detected["files"].values() for f in _fl},
                        clear_ast=_failed_ast_sources or None,
                    )
                except Exception:
                    pass
                html_action = _reconcile_graph_html(out, existing_graph_data)
                if html_action == "rendered":
                    print(
                        "[graphify watch] No code-graph topology changes detected; "
                        "regenerated missing or stale graph.html."
                    )
                elif html_action == "removed":
                    print(
                        "[graphify watch] No code-graph topology changes detected; "
                        "removed graph.html because HTML visualization is disabled."
                    )
                else:
                    print("[graphify watch] No code-graph topology changes detected; outputs left untouched.")
                # Stamped last: it records the outputs as they now are, and this
                # path may have just re-rendered or removed graph.html.
                _stamp_build_state()
                return True

        communities = cluster(G, cache_dir=out)
        previous_node_community = _node_community_map(existing_graph_data)
        if previous_node_community:
            communities = remap_communities_to_previous(communities, previous_node_community)
        cohesion = score_all(G, communities)
        gods = god_nodes(G)
        surprises = surprising_connections(G, communities)
        labels_file = out / ".graphify_labels.json"
        sig_file = out / (".graphify_labels.json" + ".sig")
        # #3334: a community without a curated name gets a deterministic hub
        # fallback below so reports and graph.json always show something
        # readable -- but that fallback used to be written straight into the
        # same tracked file as genuinely-curated (manual or LLM) names, so a
        # from-empty rebuild (a fresh clone, a new worktree, any CI run) kept
        # appending fallback entries to a file users are told is the reviewed,
        # committable semantic layer. Fallback names now live in a SEPARATE
        # sidecar (`pending_labels_file`) that never needs reviewing, so the
        # tracked file only ever contains names someone actually set.
        # `pending_cids` tracks which entries in `labels` came from there (or
        # from this run's hub-fill) rather than the tracked file, so the write
        # step below can route each cid back to the file it belongs in.
        pending_labels_file = out / ".graphify_labels.pending.json"
        try:
            raw = json.loads(labels_file.read_text(encoding="utf-8")) if labels_file.exists() else {}
            # Skip persisted "Community N" placeholders so the hub-fill below
            # replaces them instead of perpetuating them on every rebuild (#2073).
            labels = {
                int(k): v for k, v in raw.items()
                if int(k) in communities and v != f"Community {int(k)}"
            }
        except Exception:
            raw = {}
            labels = {}
        pending_cids: set[int] = set()
        try:
            pending_raw = (
                json.loads(pending_labels_file.read_text(encoding="utf-8"))
                if pending_labels_file.exists() else {}
            )
            for k, v in pending_raw.items():
                cid = int(k)
                if cid in communities and cid not in labels and v != f"Community {cid}":
                    labels[cid] = v
                    pending_cids.add(cid)
        except Exception:
            pass
        # A saved label belongs to a cid, but re-clustering reassigns cids: after a
        # rebuild that adds nodes, cid 30 can cover a completely different community
        # and its old name is then simply wrong. Validate every reused label against
        # the membership signature saved beside the labels — the same guard the
        # cluster-only path applies — and drop any whose overlap is not a strict
        # majority of both the saved members and the current members so the
        # hub-fill below renames it, deterministically and correct-by-construction.
        # Without this, an incremental `graphify update` launders stale names into
        # labels.json as though they were current (#label-stale).
        from graphify.cluster import community_member_sigs, label_still_applies, members_by_community
        cur_sigs = community_member_sigs(communities)
        previous_members = members_by_community(previous_node_community)
        saved_sigs: dict[int, str] = {}
        if sig_file.exists():
            try:
                saved_sigs = {
                    int(k): v for k, v in
                    json.loads(sig_file.read_text(encoding="utf-8")).items()
                    if isinstance(v, str)
                }
            except Exception:
                saved_sigs = {}
        if saved_sigs:
            # Equal signature, or a strict majority of both the saved members
            # and the current members (#2298).
            stale = {
                cid for cid in labels
                if not label_still_applies(
                    cid,
                    communities.get(cid, []),
                    previous_node_community,
                    saved_sigs.get(cid),
                    cur_sigs.get(cid),
                    previous_members,
                )
            }
        elif len(raw) != len(communities):
            # No sidecar (labels predate it). A differing community count used
            # to drop every label; keep one only on that same majority overlap.
            # Compare against the tracked file alone (`raw`), not the
            # pending-merged `labels` -- a from-empty rebuild's fresh pending
            # entries must not count toward "how many labels were saved".
            stale = {
                cid for cid in labels
                if not label_still_applies(
                    cid,
                    communities.get(cid, []),
                    previous_node_community,
                    None,
                    None,
                    previous_members,
                )
            }
        else:
            stale = set()
        for cid in stale:
            del labels[cid]
            pending_cids.discard(cid)
        missing = {cid: members for cid, members in communities.items() if cid not in labels}
        if missing:
            # Deterministic hub name (highest-degree member) beats a bare "Community N"
            # placeholder for any community without a saved label.
            from graphify.cluster import label_communities_by_hub
            labels.update(label_communities_by_hub(G, missing))
            pending_cids.update(missing)
        if stale:
            print(
                f"[graphify watch] community set changed since labeling "
                f"({len(raw)} saved labels, {len(communities)} communities now; "
                f"renamed {len(stale)} community(ies) by their hub). "
                f"Run `graphify label` to refresh names with the LLM.",
                file=sys.stderr,
            )
        questions = suggest_questions(G, communities, labels)
        from graphify.report import load_learning_for_report as _llfr
        from graphify.report import load_report_token_cost as _lrtc
        report = generate(G, communities, cohesion, labels, gods, surprises, detection,
                          _lrtc(out), report_root, suggested_questions=questions,
                          built_at_commit=commit, learning=_llfr(out / "graph.json"))
        # Split back into the tracked (curated) file and the pending
        # (hub-fallback) sidecar (#3334) -- report/graph.json generation above
        # already used the full, merged `labels` so a fallback-named community
        # still reads correctly there; only the on-disk split changes.
        curated_labels = {cid: v for cid, v in labels.items() if cid not in pending_cids}
        pending_labels = {cid: v for cid, v in labels.items() if cid in pending_cids}
        labels_json = json.dumps({str(k): v for k, v in sorted(curated_labels.items())}, ensure_ascii=False, indent=2) + "\n"
        pending_labels_json = json.dumps({str(k): v for k, v in sorted(pending_labels.items())}, ensure_ascii=False, indent=2) + "\n"
        graph_tmp = out / ".graph.tmp.json"
        json_written = to_json(G, communities, str(graph_tmp), force=True, built_at_commit=commit, community_labels=labels)
        if not json_written:
            return False
        candidate_graph_data = json.loads(graph_tmp.read_text(encoding="utf-8"))
        same_graph = False
        if existing_graph.exists():
            try:
                check_graph_file_size_cap(existing_graph)
                existing_payload = json.loads(existing_graph.read_text(encoding="utf-8"))
            except Exception as exc:
                # A load failure is NOT "graph changed" (#2251): refuse to
                # overwrite a graph we merely failed to read. Normally
                # unreachable — the reconcile load above already failed
                # closed — but a race rewriting the file can land here.
                graph_tmp.unlink(missing_ok=True)
                print(
                    f"error: Cannot read {existing_graph}: {exc}. "
                    "Refusing to overwrite; delete the file and run a "
                    "full rebuild.",
                    file=sys.stderr,
                )
                return False
            try:
                same_graph = _same_graph(existing_payload, candidate_graph_data)
            except Exception:
                same_graph = False
        same_graph = same_graph and not legacy_layout
        keep_graph = _keep_unchanged_clustered_graph(
            graph_tmp, existing_graph_data, report_path, report, same_graph=same_graph,
        )
        if not keep_graph:
            if not _check_shrink(
                force, existing_graph_data, candidate_graph_data,
                tmp=graph_tmp,
                had_explicit_deletions=bool(deleted_paths),
                rebuilt_sources=rebuilt_sources,
                failed_sources=failed_sources,
                deleted_sources=deleted_paths,
            ):
                return False
            from graphify.exporters.html import _HTML_STALE_MARKER
            # Mark before graph.json advances so an interruption cannot leave a
            # previous visualization looking current to the fast path.
            (out / _HTML_STALE_MARKER).touch()
            from graphify.export import backup_if_protected as _backup
            _backup(out)
            # os_replace_with_fallback, not a plain Path.replace (#2689): this
            # function read existing_graph a few lines up for the same_graph
            # comparison, and on a VMware HGFS shared folder a replace over a
            # destination read earlier in the same process raises
            # PermissionError even on the same drive.
            os_replace_with_fallback(graph_tmp, existing_graph)
            write_text_atomic(report_path, report)
            # Keep the membership signatures in step with the labels we just wrote.
            # Skipping this was the other half of the stale-label bug: labels.json
            # advanced every rebuild while the sidecar kept describing an older
            # clustering, so the guard above had nothing accurate to check against.
            #
            # Each write is atomic, so a kill mid-write can never publish a
            # half-written sidecar (a torn one would be unparseable, which the
            # guard reads as "no saved signatures" and falls back to the
            # count heuristic).
            #
            # Labels go down BEFORE the signatures, and that order matters. The
            # guard above compares the SAVED signatures against ones recomputed
            # from the current clustering — not against the labels. So publishing
            # signatures first and crashing would leave a sidecar that already
            # describes the new clustering sitting beside the OLD labels: the
            # guard recomputes the same signatures, finds them equal, reports
            # nothing stale, and silently keeps names that describe a clustering
            # that no longer exists. Writing labels first keeps the sidecar
            # trailing, which the guard sees as a mismatch and re-labels.
            write_text_atomic(labels_file, labels_json)
            if pending_labels:
                write_text_atomic(pending_labels_file, pending_labels_json)
            else:
                # Every community now has a curated name (or there simply are
                # none pending this run) -- a leftover empty/stale sidecar would
                # otherwise sit there forever once its last entry is promoted to
                # a real label.
                pending_labels_file.unlink(missing_ok=True)
            write_text_atomic(
                sig_file, json.dumps({str(k): v for k, v in cur_sigs.items()}))

        # See _graphify_root_marker_value for why this isn't always the raw
        # caller-supplied value (#3375).
        (out / ".graphify_root").write_text(
            _graphify_root_marker_value(watch_path), encoding="utf-8"
        )

        try:
            from graphify.detect import save_manifest
            # Full-scan save: prune excluded-but-alive rows (#1908);
            # leave failed AST sources unstamped (#2543).
            save_manifest(
                _ast_manifest_files(), manifest_path=str(out / "manifest.json"),
                kind="ast", root=watch_root,
                scan_corpus={f for _fl in detected["files"].values() for f in _fl},
                clear_ast=_failed_ast_sources or None,
            )
        except Exception:
            pass

        # Reconcile from the persisted graph. The stale marker was written
        # before graph.json advanced, so a failed or interrupted atomic render
        # remains retryable from the unchanged-topology fast path.
        html_written = False
        if not keep_graph:
            html_action = _reconcile_graph_html(out, candidate_graph_data)
            html_written = html_action == "rendered"

        # Regenerate callflow HTML if the user previously generated one —
        # opt-in by existence so users who never ran callflow-html aren't affected.
        callflow_files = list(out.glob("*-callflow.html"))
        if callflow_files and not keep_graph:
            try:
                from graphify.callflow_html import write_callflow_html
                for cf in callflow_files:
                    write_callflow_html(
                        graph=out / "graph.json",
                        report=out / "GRAPH_REPORT.md",
                        labels=out / ".graphify_labels.json",
                        output=cf,
                        verbose=False,
                    )
            except Exception as cf_err:
                print(f"[graphify watch] callflow HTML update skipped: {cf_err}")

        if not keep_graph:
            print(f"[graphify watch] Rebuilt: {G.number_of_nodes()} nodes, "
                  f"{G.number_of_edges()} edges, {len(communities)} communities")
            products = "graph.json" + (", graph.html" if html_written else "") + " and GRAPH_REPORT.md"
            if callflow_files:
                products += f", {len(callflow_files)} callflow HTML"
            print(f"[graphify watch] {products} updated in {out}")
        # Stamped last: every output this rebuild writes is on disk by now, and
        # the gate compares against those outputs as well as the input manifest.
        _stamp_build_state()
        return True

    except Exception as exc:
        print(f"[graphify watch] Rebuild failed: {exc}")
        return False


def check_update(watch_path: Path) -> bool:
    """Check for pending semantic update flag and notify the user if set.

    Cron-safe: always returns True so cron jobs do not alarm.
    Non-code file changes (docs, papers, images) require LLM-backed
    re-extraction via `/graphify --update` — this function only signals
    that the update is needed.
    """
    flag = Path(watch_path) / _GRAPHIFY_OUT / "needs_update"
    if flag.exists():
        print(f"[graphify check-update] Pending non-code changes in {watch_path}.")
        print("[graphify check-update] Run `/graphify --update` to apply semantic re-extraction.")
    return True


def _notify_only(watch_path: Path) -> None:
    """Write a flag file and print a notification (fallback for non-code-only corpora)."""
    flag = watch_path / _GRAPHIFY_OUT / "needs_update"
    flag.parent.mkdir(parents=True, exist_ok=True)
    flag.write_text("1", encoding="utf-8")
    print(f"\n[graphify watch] New or changed files detected in {watch_path}")
    print("[graphify watch] Non-code files changed - semantic re-extraction requires LLM.")
    print("[graphify watch] Run `/graphify --update` in Claude Code to update the graph.")
    print(f"[graphify watch] Flag written to {flag}")


def _has_non_code(changed_paths: list[Path]) -> bool:
    return any(effective_suffix(p).lower() not in _CODE_EXTENSIONS for p in changed_paths)


def _batch_triggers_rebuild(batch: list[Path]) -> bool:
    """True when a debounced watch batch needs an immediate rebuild.

    Code changes always rebuild (AST extraction needs no LLM). Deletions of
    ANY watched file also rebuild: eviction needs no LLM either — the full
    corpus reconcile drops nodes whose source is gone from disk. Without
    this, a doc-only deletion batch would sit behind the needs_update flag
    until the next code event or a manual `graphify update` (#2580).
    """
    has_code = any(effective_suffix(p).lower() in _CODE_EXTENSIONS for p in batch)
    has_deletion = any(not p.exists() for p in batch)
    return has_code or has_deletion


def _watch_event_filter():
    """Watchdog events that mean a file actually changed, not just was read.

    Passing this as ``event_filter`` keeps ``IN_OPEN`` and
    ``IN_CLOSE_NOWRITE`` out of the inotify mask. The recursive watch-setup
    walk then produces no events of its own, so it cannot overflow the kernel
    queue and trigger watchdog's rebuild loop (#5033).
    """
    from watchdog import events as we

    return [
        we.FileCreatedEvent,
        we.FileModifiedEvent,
        we.FileDeletedEvent,
        we.FileMovedEvent,
        we.FileClosedEvent,
        we.DirCreatedEvent,
        we.DirDeletedEvent,
        we.DirMovedEvent,
    ]


def _observer_accepts_event_filter(observer) -> bool:
    """True when this watchdog's ``schedule()`` declares ``event_filter``.

    ``event_filter`` was added in watchdog 4.0. Graphify does not pin a minimum
    watchdog version, so detect support instead of raising TypeError on older
    installs. Introspection failures are treated as unsupported; the caller
    warns on that path so a future signature change is visible.
    """
    try:
        return "event_filter" in inspect.signature(observer.schedule).parameters
    except (TypeError, ValueError):
        return False


_READ_ONLY_EVENT_TYPES = frozenset({"opened", "closed_no_write"})


def _is_read_only_event(event) -> bool:
    """True for watchdog events that mean a file was merely READ, not changed.

    On Linux, inotify (watchdog >= 2.3) reports ``opened`` and, since watchdog 4,
    ``closed_no_write`` for every file open/close — including the watcher's own
    AST rebuild reading the tree, hook guards stat-ing sources, and editors or
    agents reading files. Counting those as changes makes the watcher re-trigger
    itself forever ("N file(s) changed" while nothing was modified), burn CPU and
    keep re-writing the ``needs_update`` flag. Only creation, modification, move,
    deletion and close-after-write are changes; macOS (PollingObserver) never
    emits these, so the filter is a no-op there.
    """
    return getattr(event, "event_type", None) in _READ_ONLY_EVENT_TYPES


def _batch_needs_llm_flag(batch: list[Path]) -> bool:
    """True when the batch contains a non-code file that still exists on disk.

    Only surviving non-code files need the needs_update flag (LLM-backed
    re-extraction); deleted ones are already handled by the rebuild's
    reconcile sweep, so a pure-deletion batch must not leave a stale flag.
    """
    return _has_non_code([p for p in batch if p.exists()])


@contextlib.contextmanager
def _rebuild_timeout():
    """Bound one watch-loop rebuild by GRAPHIFY_REBUILD_TIMEOUT seconds (0 disables).

    Mirrors the hook rebuild (#791, #2148): SIGALRM raises TimeoutError where it
    exists; elsewhere (Windows) a timer thread kills the pool workers and exits
    the process, since nothing can interrupt the main thread (#2173).
    """
    timeout = int(os.environ.get("GRAPHIFY_REBUILD_TIMEOUT", "600"))
    if timeout <= 0:
        yield
        return
    # SIGALRM can only be armed from the main thread: signal.signal() raises
    # ValueError ("signal only works in main thread") anywhere else. watch()'s
    # dispatch loop is not always the main thread (it is run in a worker thread
    # both under test and when embedded), and that ValueError would escape the
    # `except TimeoutError` guard and tear the watch loop down before the
    # rebuild runs (#4724 regressed gh-928). Off the main thread, fall back to
    # the signal-free Timer path, which bounds the rebuild just the same.
    if hasattr(signal, "SIGALRM") and threading.current_thread() is threading.main_thread():
        def _sigalrm_bail(*_a):
            # Kill workers before raising: TimeoutError would otherwise block in
            # the pool's shutdown(wait=True) on a worker the alarm cannot stop.
            for child in multiprocessing.active_children():
                child.kill()
            raise TimeoutError(f"graphify rebuild exceeded {timeout}s")
        previous = signal.signal(signal.SIGALRM, _sigalrm_bail)
        signal.alarm(timeout)
        try:
            yield
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)
    else:
        def _bail():
            print(f"[graphify watch] graphify rebuild exceeded {timeout}s", flush=True)
            for child in multiprocessing.active_children():
                child.kill()
            os._exit(1)
        watchdog = threading.Timer(timeout, _bail)
        watchdog.daemon = True
        watchdog.start()
        try:
            yield
        finally:
            watchdog.cancel()


def watch(watch_path: Path, debounce: float = 3.0) -> None:
    """
    Watch watch_path for new or modified files and auto-update the graph.

    For code-only changes: re-runs AST extraction + rebuild immediately (no LLM).
    For doc/paper/image changes: writes a needs_update flag and notifies the user
    to run /graphify --update (LLM extraction required).

    debounce: seconds to wait after the last change before triggering (avoids
    running on every keystroke when many files are saved at once).
    """
    try:
        from watchdog.observers import Observer
        from watchdog.observers.polling import PollingObserver
        from watchdog.events import FileCreatedEvent, FileSystemEventHandler
    except ImportError as e:
        raise ImportError("watchdog not installed. Run: pip install watchdog") from e

    last_trigger: float = 0.0
    pending: bool = False
    changed: set[Path] = set()

    # Load .graphifyignore patterns ONCE at startup so the handler does not
    # re-parse the file on every filesystem event. Watchdog's handler runs on
    # the observer thread and is invoked for every event the OS delivers
    # (Time Machine writes, Docker/Colima VM I/O, Spotlight indexing, …) —
    # without this short-circuit a busy volume can saturate a CPU core
    # discarding events one extension at a time. (gh-928)
    watch_root_for_ignore = watch_path.resolve()
    ignore_gitignore = _read_build_gitignore(watch_path / _GRAPHIFY_OUT)
    ignore_patterns = _load_graphifyignore(
        watch_root_for_ignore,
        gitignore=ignore_gitignore,
    )
    ignored = ignored_predicate(watch_root_for_ignore, gitignore=ignore_gitignore)

    # Observer and dispatch threads need the same root-specific snapshot.
    root_config_path = watch_root_for_ignore / RC_FILENAME
    override_snapshot: dict[str, str] = activate_language_overrides(watch_root_for_ignore)
    config_changed = False
    directory_removed = False
    # Only Linux prunes the recursive watch tree. macOS and Windows keep the
    # recursive schedule, so their handler must not require a `watched` entry.
    manual = sys.platform.startswith("linux")

    class Handler(FileSystemEventHandler):
        def on_any_event(self, event):
            nonlocal last_trigger, pending, override_snapshot, config_changed
            nonlocal ignore_patterns, ignored, directory_removed
            if event.is_directory:
                if not manual or _is_read_only_event(event):
                    return
                path = Path(os.fsdecode(event.src_path)).resolve()
                if path.parent not in watched:
                    return
                # Files below a moved/deleted directory may have no individual
                # events. Reconcile only subtrees that were actually watched.
                if path in watched and event.event_type in {"deleted", "moved"}:
                    directory_removed = True
                    last_trigger = time.monotonic()
                    pending = True
                if event.event_type == "created":
                    add_tree(path, emit_existing=True)
                elif event.event_type == "deleted":
                    remove_tree(path)
                elif event.event_type == "moved":
                    remove_tree(path)
                    dest = Path(os.fsdecode(event.dest_path)).resolve()
                    if under_root(dest):
                        add_tree(dest, emit_existing=True)
                return
            if _is_read_only_event(event):
                return
            path = Path(os.fsdecode(event.src_path)).resolve()
            if manual and (
                path.parent not in watched or not path.parent.exists()
            ):
                return
            if path.name in {".graphifyignore", ".gitignore"}:
                ignore_patterns = _load_graphifyignore(
                    watch_root_for_ignore, gitignore=ignore_gitignore
                )
                ignored = ignored_predicate(
                    watch_root_for_ignore, gitignore=ignore_gitignore
                )
                if manual:
                    remove_tree(watch_root_for_ignore)
                    add_tree(watch_root_for_ignore, emit_existing=False)
                return
            # Atomic replacement reports the new root config in dest_path.
            dest_raw = getattr(event, "dest_path", None)
            dest_path = Path(os.fsdecode(dest_raw)).resolve() if dest_raw else None
            if path == root_config_path or dest_path == root_config_path:
                override_snapshot = activate_language_overrides(watch_root_for_ignore)
                config_changed = True
                last_trigger = time.monotonic()
                pending = True
                return
            # Check .graphifyignore BEFORE the extension/dotfile/out filters so
            # the cheapest short-circuit for users with broad ignore patterns
            # (node_modules/, .venv/, build/, …) fires first. _is_ignored
            # tolerates absolute paths outside watch_root via its internal
            # relative_to guard, so a stray symlinked event won't raise.
            if ignore_patterns and _is_ignored(path, watch_root_for_ignore, ignore_patterns):
                return
            set_language_overrides(override_snapshot)
            if effective_suffix(path).lower() not in _WATCHED_EXTENSIONS:
                return
            try:
                filter_parts = path.relative_to(watch_root_for_ignore).parts
            except ValueError:
                filter_parts = path.parts
            if any(part.startswith(".") for part in filter_parts):
                return
            if _GRAPHIFY_OUT in filter_parts:
                return
            last_trigger = time.monotonic()
            pending = True
            changed.add(path)

    handler = Handler()
    observer = (
        Observer()
        if manual
        else (PollingObserver() if sys.platform == "darwin" else Observer())
    )
    watched: dict[Path, object] = {}
    warned_no_filter = False

    def under_root(path: Path) -> bool:
        try:
            path.resolve().relative_to(watch_root_for_ignore)
            return True
        except (OSError, ValueError):
            return False

    def schedule_one(path: Path) -> None:
        nonlocal warned_no_filter
        path = path.resolve()
        if path in watched or not under_root(path):
            return
        if path != watch_root_for_ignore and ignored(path):
            return
        if path == watch_root_for_ignore / _GRAPHIFY_OUT:
            return
        kwargs = {"recursive": False}
        if _observer_accepts_event_filter(observer):
            kwargs["event_filter"] = _watch_event_filter()
        elif not warned_no_filter:
            warned_no_filter = True
            logger.warning(
                "watchdog does not declare event_filter; read-only inotify "
                "events may overflow the queue and lose changes (#5033)"
            )
        try:
            watched[path] = observer.schedule(handler, str(path), **kwargs)
        except OSError as exc:
            if exc.errno == errno.ENOSPC:
                logger.warning(
                    "inotify watch limit reached while watching %s; "
                    "changes below it will be missed", path
                )
                return
            raise

    def remove_tree(path: Path) -> None:
        path = path.resolve()
        prefix = str(path) + os.sep
        for key in [p for p in watched if str(p) == str(path) or str(p).startswith(prefix)]:
            watch = watched.pop(key)
            try:
                observer.unschedule(watch)
            except Exception:
                pass

    def add_tree(path: Path, *, emit_existing: bool) -> None:
        path = path.resolve()
        stack = [path]
        while stack:
            current = stack.pop()
            if not under_root(current):
                continue
            if current != watch_root_for_ignore and ignored(current):
                continue
            if current == watch_root_for_ignore / _GRAPHIFY_OUT:
                continue
            schedule_one(current)
            try:
                entries = list(os.scandir(current))
            except OSError:
                continue
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    stack.append(Path(entry.path))
                elif emit_existing and entry.is_file(follow_symlinks=False):
                    handler.on_any_event(FileCreatedEvent(entry.path))

    if manual:
        add_tree(watch_root_for_ignore, emit_existing=False)
    elif _observer_accepts_event_filter(observer):
        observer.schedule(
            handler,
            str(watch_root_for_ignore),
            recursive=True,
            event_filter=_watch_event_filter(),
        )
    else:
        logger.warning(
            "watchdog does not declare event_filter; read-only inotify events "
            "may overflow the queue and lose changes (#5033)"
        )
        observer.schedule(handler, str(watch_root_for_ignore), recursive=True)
    observer.start()

    print(f"[graphify watch] Watching {watch_path.resolve()} - press Ctrl+C to stop")
    print(f"[graphify watch] Code changes rebuild graph automatically. "
          f"Doc/image changes require /graphify --update.")
    print(f"[graphify watch] Debounce: {debounce}s")

    try:
        while True:
            time.sleep(0.5)
            if pending and (time.monotonic() - last_trigger) >= debounce:
                pending = False
                batch = list(changed)
                changed.clear()
                config_event, config_changed = config_changed, False
                directory_event, directory_removed = directory_removed, False
                if directory_event:
                    print("\n[graphify watch] A watched directory moved or was removed")
                else:
                    print(f"\n[graphify watch] {len(batch)} file(s) changed")
                # Reapply the observer's snapshot on the dispatch thread.
                set_language_overrides(override_snapshot)
                if config_event or directory_event or _batch_triggers_rebuild(batch):
                    try:
                        with _rebuild_timeout():
                            _rebuild_code(watch_path)
                    except TimeoutError as exc:
                        print(f"[graphify watch] {exc}")
                if config_event or _batch_needs_llm_flag(batch):
                    _notify_only(watch_path)
    except KeyboardInterrupt:
        print("\n[graphify watch] Stopped.")
    finally:
        observer.stop()
        observer.join()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Watch a folder and auto-update the graphify graph")
    parser.add_argument("path", nargs="?", default=".", help="Folder to watch (default: .)")
    parser.add_argument("--debounce", type=float, default=3.0,
                        help="Seconds to wait after last change before updating (default: 3)")
    args = parser.parse_args()
    watch(Path(args.path), debounce=args.debounce)
