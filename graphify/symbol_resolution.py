"""Deterministic symbol indexing and conservative cross-file resolution helpers."""

from __future__ import annotations

import ast
import os
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from graphify.extractors.base import _read_source_text
from graphify.extractors.bash import _safe_to_probe, _within_tree
from graphify.ids import make_id as _shared_make_id
from graphify.paths import disambiguate_ambiguous_candidates
from graphify.security import sanitize_metadata
from graphify.rcfile import effective_suffix



@dataclass(frozen=True)
class ImportedSymbol:
    """A Python imported name that can be used as deterministic resolution evidence."""

    local_name: str
    imported_name: str
    module_stem: str
    source_file: str
    source_location: str


def normalise_callable_label(label: str) -> str:
    """Normalize a node label into the key used for call resolution."""

    return label.strip().strip("()").lstrip(".").lower()


def node_is_resolvable_symbol(node: dict[str, Any]) -> bool:
    """Return True when a node is suitable for deterministic symbol lookup.

    Requires ``file_type == "code"`` as the positive gate — only code-class
    nodes participate as call targets. ``_EXCLUDED_FILE_TYPES`` is kept as
    defensive-in-depth against legacy data, but the primary guard is the
    positive code check. Document/paper/image/concept nodes (e.g. a Markdown
    heading whose label happens to match a code identifier) MUST NOT become
    callees for a raw code call.
    """

    if node.get("file_type") != "code":
        return False
    label = str(node.get("label", "")).strip()
    if not label:
        return False
    if label.endswith((".py", ".js", ".ts", ".tsx", ".java", ".go", ".rs")):
        return False
    return bool(normalise_callable_label(label))


def build_label_index(
    nodes: list[dict[str, Any]],
    edges: "list[dict[str, Any]] | None" = None,
) -> dict[str, list[str]]:
    """Build label -> node id list for conservative cross-file resolution.

    An enum member can never be the target of a call, in any language that
    reaches this shared index — but it is a node like any other, and its
    label can collide with an unrelated bare name (a delegate-typed field
    named the same as one of its own enum's cases, #4245). When *edges* is
    given, a node that is the target of a `case_of` edge is excluded, the
    same way `_build_csharp_type_def_index` already excludes it from TYPE
    lookup (#3795).
    """

    case_of_targets: set[str] = set()
    if edges is not None:
        case_of_targets = {
            e.get("target") for e in edges if isinstance(e, dict) and e.get("relation") == "case_of"
        }
    index: dict[str, list[str]] = {}
    for node in nodes:
        if not node_is_resolvable_symbol(node):
            continue
        node_id = node.get("id")
        if not node_id:
            continue
        if node_id in case_of_targets:
            continue
        key = normalise_callable_label(str(node.get("label", "")))
        if not key:
            continue
        index.setdefault(key, []).append(str(node_id))
    return index


def existing_edge_pairs(edges: list[dict[str, Any]]) -> set[tuple[str, str, str]]:
    """Return all existing source/target/relation edge triples.

    Includes relation so that a prior "contains" or "method" edge does not
    suppress a semantically distinct "calls" edge between the same endpoints (#F5).
    """

    triples: set[tuple[str, str, str]] = set()
    for edge in edges:
        source = edge.get("source")
        target = edge.get("target")
        relation = edge.get("relation", "")
        if source and target:
            triples.add((str(source), str(target), str(relation)))
    return triples


def iter_raw_calls(per_file: Sequence[object]) -> list[dict[str, Any]]:
    """Return raw calls from all per-file extraction fragments.

    Parameter is ``Sequence[object]`` (not ``Sequence[dict[str, Any] | None]``)
    because external extraction output may contain arbitrary deserialized
    JSON. Defensive against malformed fragments: non-dict per-file entries
    are skipped, non-list ``raw_calls`` are treated as empty, and non-dict
    items inside the list are silently dropped. The downstream resolvers
    assume every returned item is a dict and they expect this guarantee.
    """

    calls: list[dict[str, Any]] = []
    for result in per_file:
        if not isinstance(result, dict):
            continue
        raw_calls = result.get("raw_calls", [])
        if not isinstance(raw_calls, list):
            continue
        for raw_call in raw_calls:
            if isinstance(raw_call, dict):
                calls.append(raw_call)
    return calls


def _module_stem(module_name: str | None) -> str:
    """Return the final module component used to match Graphify source stems."""

    if not module_name:
        return ""
    return module_name.strip(".").split(".")[-1]


def parse_python_import_aliases(path: Path) -> dict[str, ImportedSymbol]:
    """Parse deterministic Python import aliases from one source file.

    Supported forms:
        from helper import transform
        from helper import transform as tx
        from .helper import transform

    The function deliberately does not resolve plain ``import helper`` member
    calls because current raw call records do not preserve the receiver name from
    ``helper.transform()``. That can be added later only after raw call facts are
    extended to include the receiver expression.
    """

    try:
        source = _read_source_text(path, warn=False)
        tree = ast.parse(source)
    except (OSError, SyntaxError):
        return {}

    aliases: dict[str, ImportedSymbol] = {}
    source_file = str(path)

    # Only top-level `from ... import ...` statements count as file-wide
    # evidence. Nested/function-local imports do NOT — they're only valid
    # inside their lexical scope, and our raw-call records don't currently
    # carry enough scope info to match the import site safely. Walking
    # ast.walk(tree) would incorrectly justify calls in other scopes.
    for node in tree.body:
        if not isinstance(node, ast.ImportFrom):
            continue
        module_stem = _module_stem(node.module)
        if not module_stem:
            continue
        for alias in node.names:
            if alias.name == "*":
                continue
            local_name = alias.asname or alias.name
            aliases[local_name] = ImportedSymbol(
                local_name=local_name,
                imported_name=alias.name,
                module_stem=module_stem,
                source_file=source_file,
                source_location=f"L{getattr(node, 'lineno', 1)}",
            )

    return aliases


def _node_source_stem(node: dict[str, Any]) -> str:
    """Return the stem of a node's source file."""

    source_file = str(node.get("source_file", ""))
    if not source_file:
        return ""
    return Path(source_file).stem


def build_python_symbol_index(nodes: list[dict[str, Any]]) -> dict[tuple[str, str], list[str]]:
    """Build ``(module_stem, normalized_symbol_name) -> node_ids``.

    This index is stricter than the global label index. It uses both the module
    stem and the symbol label, which allows import evidence to resolve calls that
    global label uniqueness alone cannot safely resolve.
    """

    index: dict[tuple[str, str], list[str]] = {}
    for node in nodes:
        if not node_is_resolvable_symbol(node):
            continue
        source_stem = _node_source_stem(node)
        if not source_stem:
            continue
        label = normalise_callable_label(str(node.get("label", "")))
        if not label:
            continue
        node_id = node.get("id")
        if not node_id:
            continue
        index.setdefault((source_stem, label), []).append(str(node_id))
    return index


def find_unique_python_symbol(
    symbol_index: dict[tuple[str, str], list[str]],
    imported: ImportedSymbol,
) -> str | None:
    """Resolve one imported symbol to exactly one Graphify node id."""

    candidates = symbol_index.get((imported.module_stem, imported.imported_name.lower()), [])
    if len(candidates) == 1:
        return candidates[0]
    return None


def resolve_python_import_guided_calls(
    per_file: Sequence[object],
    paths: Sequence[Path],
    all_nodes: list[dict[str, Any]],
    all_edges: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Resolve raw Python calls using explicit import evidence.

    Only ``from module import symbol [as alias]`` forms are handled. Member calls
    remain skipped because the current raw call fact does not carry receiver
    information.

    Parameter ``per_file`` is ``Sequence[object]`` because external extraction
    output may contain arbitrary deserialized JSON. Non-dict slots are
    treated as empty fragments, and indices past ``len(per_file)`` are also
    treated as empty (paths longer than per_file is tolerated).
    """

    symbol_index = build_python_symbol_index(all_nodes)
    known_call_sites: set[tuple[str, str, str, str]] = {
        (str(edge["source"]), str(edge["target"]), "calls", str(edge.get("source_location") or ""))
        for edge in all_edges
        if edge.get("source") and edge.get("target") and edge.get("relation") == "calls"
    }
    # Build result_by_file defensively:
    #   - skip indices past the end of per_file (paths shorter than per_file
    #     also OK; the zip-like behavior is what callers expect)
    #   - non-dict per_file slots fall back to the empty fragment so the
    #     downstream `.get("raw_calls", [])` lookup never raises
    result_by_file: dict[str, dict[str, Any]] = {}
    for index, path in enumerate(paths):
        if effective_suffix(path) != ".py":
            continue
        slot: Any = per_file[index] if index < len(per_file) else None
        result_by_file[str(path)] = slot if isinstance(slot, dict) else {"nodes": [], "edges": []}
    resolved_edges: list[dict[str, Any]] = []

    for path in paths:
        if effective_suffix(path) != ".py":
            continue
        source_file = str(path)
        aliases = parse_python_import_aliases(path)
        if not aliases:
            continue
        file_result = result_by_file.get(source_file, {"raw_calls": []})
        raw_calls = file_result.get("raw_calls", [])
        if not isinstance(raw_calls, list):
            continue
        for raw_call in raw_calls:
            if not isinstance(raw_call, dict):
                continue
            if raw_call.get("is_member_call"):
                continue
            callee = str(raw_call.get("callee", "")).strip()
            if not callee:
                continue
            imported = aliases.get(callee)
            if imported is None:
                continue
            target = find_unique_python_symbol(symbol_index, imported)
            if target is None:
                continue
            caller = str(raw_call.get("caller_nid", ""))
            if not caller or caller == target:
                continue
            call_location = raw_call.get("source_location") or imported.source_location
            site = (caller, target, "calls", str(call_location or ""))
            # A locationless calls edge already covers this (caller, target) pair.
            if site in known_call_sites or (caller, target, "calls", "") in known_call_sites:
                continue
            known_call_sites.add(site)
            resolved_edges.append(
                {
                    "source": caller,
                    "target": target,
                    "relation": "calls",
                    "context": "import_guided_call",
                    "confidence": "EXTRACTED",
                    "confidence_score": 1.0,
                    "source_file": raw_call.get("source_file", source_file),
                    "source_location": call_location,
                    "weight": 1.0,
                    "metadata": sanitize_metadata({
                        "resolver": "python_import_guided",
                        "local_name": imported.local_name,
                        "imported_name": imported.imported_name,
                        "module_stem": imported.module_stem,
                        "import_source_location": imported.source_location,
                    }),
                }
            )

    return resolved_edges


@lru_cache(maxsize=4096)
def _rust_crate_root(source_file: str) -> str | None:
    """The crate a Rust file belongs to: the nearest directory holding a
    ``Cargo.toml``, else the directory above the nearest ``src``. None when
    neither is found (a flat layout this pass cannot place)."""
    path = Path(source_file)
    for parent in path.parents:
        try:
            if (parent / "Cargo.toml").is_file():
                return str(parent)
        except OSError:
            break
    parts = path.parts
    if "src" in parts[:-1]:
        idx = len(parts) - 1 - parts[::-1].index("src")
        return str(Path(*parts[:idx])) if idx else ""
    return None


def rust_scoped_call_survivors(
    qualifier: str,
    candidates: Sequence[str],
    nid_to_source_file: dict[str, str],
    caller_file: str = "",
    nid_to_label: "dict[str, str] | None" = None,
) -> list[str]:
    """Return the candidates a Rust ``module::function()`` qualifier verifies.

    The qualifier is matched right-to-left against each candidate's file path:
    the last segment must BE the defining module (``<seg>.rs`` or
    ``<seg>/mod.rs``), and every remaining segment must match the successive
    parent directory. Matching stops at ``crate``/``super``/``self`` — those
    are root-relative, and resolving the root needs a module-tree model this
    deliberately does not attempt; segments to their right are still verified.
    Matching only the last segment let ``std::fs::read()`` bind to an
    unrelated local ``fs.rs`` (shadowing std module names with wrapper modules
    is common Rust); the directory walk fails that on ``std`` vs ``src``.
    Candidates not defined in a ``.rs`` file are skipped — a bare stem match
    let a Rust ``b::helper()`` bind to a Python ``b.py``.

    A candidate must live in the caller's crate (see ``_rust_crate_root``):
    ``crate::util::f()`` in crate_a never means crate_b's ``util.rs``. Methods
    are skipped, since a module path names a free function, never an impl's.

    Returns [] outright when the qualifier disqualifies resolution: a bare
    ``crate``/``super``/``self`` names no module file, and an UpperCamelCase
    segment is a type (``Type::method()`` / ``Enum::Variant`` — rustc enforces
    the case convention), which keeps its pre-existing skipped behavior.
    """
    segments = [s.split("<", 1)[0].strip() for s in qualifier.split("::")]
    segments = [s for s in segments if s]
    if not segments:
        return []
    last = segments[-1]
    if last in ("crate", "super", "self") or last[:1].isupper():
        return []
    caller_crate = _rust_crate_root(caller_file) if caller_file else None
    survivors: list[str] = []
    for cand in candidates:
        cand_file = str(nid_to_source_file.get(cand, ""))
        if not cand_file.endswith(".rs"):
            continue
        if nid_to_label is not None and nid_to_label.get(cand, "").startswith("."):
            continue
        if caller_file and _rust_crate_root(cand_file) != caller_crate:
            continue
        path = Path(cand_file)
        if path.stem == last:
            cursor = path.parent
        elif path.stem == "mod" and path.parent.name == last:
            cursor = path.parent.parent
        else:
            continue
        matched = True
        for seg in reversed(segments[:-1]):
            if seg in ("crate", "super", "self"):
                break
            if cursor.name != seg:
                matched = False
                break
            cursor = cursor.parent
        if matched:
            survivors.append(cand)
    return survivors


def resolve_cross_file_raw_calls(
    per_file: Sequence[dict[str, Any] | None],
    all_nodes: list[dict[str, Any]],
    all_edges: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Resolve unqualified raw calls conservatively after all files are known.

    This intentionally preserves Graphify's existing behavior:
    - member calls are skipped;
    - ambiguous labels are skipped;
    - only a single unique candidate is emitted;
    - emitted edges are INFERRED because the raw call alone is not import proof.
    """

    label_index = build_label_index(all_nodes, all_edges)
    known_pairs = existing_edge_pairs(all_edges)
    # nid -> source_file, for the shared god-node tie-breakers (#1553) so a
    # same-named test mock no longer erases a real cross-file call.
    nid_to_source_file = {
        str(n.get("id")): str(n.get("source_file", ""))
        for n in all_nodes
        if n.get("id")
    }
    nid_to_label = {str(n.get("id")): str(n.get("label", "")) for n in all_nodes if n.get("id")}
    resolved: list[dict[str, Any]] = []

    for raw_call in iter_raw_calls(per_file):
        callee = str(raw_call.get("callee", "")).strip()
        if not callee:
            continue
        if raw_call.get("is_member_call"):
            continue
        if raw_call.get("is_scoped_call"):
            # Rust module-qualified call (`module::function()`), enqueued by
            # extractors/rust.py with its qualifier path. These must NEVER fall
            # through to the bare-name branch below — bare last-segment lookup
            # across crate boundaries is exactly what produced the spurious
            # INFERRED edges that motivated dropping scoped calls (#908).
            # Instead the qualifier is verified against the candidate's file
            # path (see rust_scoped_call_survivors); require exactly one
            # survivor or bail (god-node guard preserved). Emitted as EXTRACTED
            # because the source names the module explicitly — same reasoning
            # as the Python qualified-class-method pass (#1446/#1533).
            qualifier = str(raw_call.get("scope_qualifier", "")).strip()
            survivors = rust_scoped_call_survivors(
                qualifier, label_index.get(callee.lower(), []), nid_to_source_file,
                caller_file=str(raw_call.get("source_file", "")),
                nid_to_label=nid_to_label,
            )
            if len(survivors) != 1:
                continue
            target = survivors[0]
            caller = str(raw_call.get("caller_nid", ""))
            if not caller or target == caller:
                continue
            pair = (caller, target, "calls")
            if pair in known_pairs:
                continue
            known_pairs.add(pair)
            resolved.append(
                {
                    "source": caller,
                    "target": target,
                    "relation": "calls",
                    "context": "call",
                    "confidence": "EXTRACTED",
                    "confidence_score": 1.0,
                    "source_file": raw_call.get("source_file", ""),
                    "source_location": raw_call.get("source_location"),
                    "weight": 1.0,
                    "metadata": sanitize_metadata({
                        "resolver": "rust_scoped_module_call",
                        "scope_qualifier": qualifier,
                    }),
                }
            )
            continue
        candidates = label_index.get(callee.lower(), [])
        if not candidates:
            continue
        if len(candidates) == 1:
            target: str | None = candidates[0]
        else:
            # Ambiguous bare name. Apply the shared tie-breakers (non-test
            # preference, then path proximity); resolve only if exactly one
            # candidate survives, else preserve the god-node guard and skip.
            target = disambiguate_ambiguous_candidates(
                candidates,
                {c: nid_to_source_file.get(c, "") for c in candidates},
                str(raw_call.get("source_file", "")),
            )
            if target is None:
                continue
        caller = str(raw_call.get("caller_nid", ""))
        if not caller:
            continue
        if target == caller:
            continue
        pair = (caller, target, "calls")
        if pair in known_pairs:
            continue
        known_pairs.add(pair)
        resolved.append(
            {
                "source": caller,
                "target": target,
                "relation": "calls",
                "context": "call",
                "confidence": "INFERRED",
                # 0.85, not 0.8 — the extraction-spec rubric's INFERRED values
                # are a discrete set and 0.8 is not one of them (#2813).
                "confidence_score": 0.85,
                "source_file": raw_call.get("source_file", ""),
                "source_location": raw_call.get("source_location"),
                "weight": 1.0,
            }
        )

    return resolved


def _bash_make_id(*parts: str) -> str:
    """Bash symbol node ID via the single shared recipe (#1378).

    Previously an inline copy to dodge an import cycle; ``graphify.ids`` is
    dependency-free, so it can be imported directly.
    """
    return _shared_make_id(*parts)


from graphify.extractors.base import _file_stem as _bash_file_stem  # canonical recipe (no import cycle: base imports only graphify.ids)


def _file_node_id_for_path(path: Path, root: Path) -> str:
    # Produce the canonical {parent_dir}_{stem} file-node ID that extract()'s
    # id_remap generates (#1033), so bash `source` edges land on the real file
    # node instead of an orphan. _bash_make_id / _bash_file_stem are exact copies
    # of extract._make_id / extract._file_stem, so IDs match.
    try:
        rel = path.resolve().relative_to(root.resolve())
    except ValueError:
        return _bash_make_id(str(path))  # path outside root: hash absolute path as fallback
    return _bash_make_id(_bash_file_stem(rel))


def _context_file_nid(source_file: str, root: Path) -> str:
    p = Path(source_file)
    if not p.is_absolute():
        return _bash_make_id(_bash_file_stem(p))
    return _file_node_id_for_path(p, root)


def _resolve_bash_path(
    raw_target: Any,
    source_dir: Path,
    safe_roots: tuple[Path, ...],
    resolved_root: Path,
    *,
    require_in_roots: bool = False,
) -> Path | None:
    """Resolve a bash source target path safely, refusing UNC and out-of-root probes."""
    if not isinstance(raw_target, (str, Path)) or not str(raw_target).strip():
        return None
    cand = Path(raw_target)
    if not cand.is_absolute():
        cand = source_dir / cand
    if not _safe_to_probe(cand, None):
        return None
    if require_in_roots and not any(_safe_to_probe(cand, sr) for sr in safe_roots):
        return None
    try:
        resolved = cand.resolve()
    except (OSError, RuntimeError):
        return None
    if require_in_roots and not _safe_to_probe(resolved, resolved_root):
        return None
    return resolved


def _safe_bash_base_identity(
    base_str: str,
    safe_roots: tuple[Path, ...],
    resolved_root: Path,
) -> Path | None:
    """Return canonical Path identity for *base_str* if safe inside *safe_roots*, else None."""
    if not _safe_to_probe(Path(base_str), None):
        return None
    norm = Path(os.path.normpath(base_str))
    return _resolve_bash_path(norm, resolved_root, safe_roots, resolved_root, require_in_roots=True)


def _resolve_bash_var_source_target(
    vs: dict[str, Any],
    base_path: Path,
    safe_roots: tuple[Path, ...],
    resolved_root: Path,
    file_nid_by_path: dict[Path, str],
) -> str | None:
    """Resolve one variable-based `source` entry against a caller-supplied base."""
    suffix = vs.get("suffix")
    if not isinstance(suffix, str) or not suffix or "$" in suffix:
        return None
    is_dirname = bool(vs.get("dirname"))
    if (is_dirname and ".." in suffix.split("/")) or not _safe_to_probe(base_path, None):
        return None
    effective_base = base_path.parent if is_dirname else base_path
    candidate = Path(os.path.normpath(str(effective_base / suffix)))
    ceiling = effective_base if is_dirname else base_path.parent
    if not _within_tree(ceiling, candidate):
        return None
    resolved = _resolve_bash_path(candidate, resolved_root, safe_roots, resolved_root, require_in_roots=True)
    return file_nid_by_path.get(resolved) if resolved is not None else None


def _site_var_state(entry: dict[str, Any]) -> tuple[dict[str, str], set[str]]:
    """Return ``(var_bases, blocked_vars)`` active at a single source site."""
    rb, blk = entry.get("var_bases"), entry.get("blocked_vars")
    sv = {k: v for k, v in rb.items() if isinstance(k, str) and k and isinstance(v, str) and v} if isinstance(rb, dict) else {}
    sb = {k for k in blk if isinstance(k, str) and k} if isinstance(blk, (list, tuple, set)) else set()
    return sv, sb


def _bash_site_line(entry: dict[str, Any]) -> int | None:
    """Line number of a source site (``"L12"`` -> 12), or None when unknown."""
    loc = entry.get("source_location")
    if isinstance(loc, str) and loc.startswith("L") and loc[1:].isdigit():
        return int(loc[1:])
    return None


def _bash_site_position(entry: dict[str, Any]) -> tuple[int, int] | None:
    """Execution order of a top-level source site: ``(line, byte offset)``.

    The offset orders two sources on one line (`source a.sh; source "$X/b.sh"`).
    An entry without one (extracted before it was recorded) sorts first on its
    line, so it is never taken as running before another site on that line.
    """
    line = _bash_site_line(entry)
    if line is None:
        return None
    order = entry.get("source_order")
    return line, order if isinstance(order, int) and not isinstance(order, bool) else -1


def _bash_loaded_file_base(
    var_name: str,
    site: dict[str, Any],
    loads: list[tuple[tuple[int, int], str]],
    exported_by_nid: dict[str, tuple[dict[str, str], set[str]]],
    identity: Any,
) -> tuple[bool, Path | None]:
    """Base a file sourced earlier in the same script leaves in *var_name* (#5574).

    *loads* holds ``(position, target_nid)`` for the top-level sources of the
    site's file, positioned as by ``_bash_site_position``. The last load that runs
    before the site, on an earlier line or earlier on the same line, and whose
    target sets or clears the variable decides it, as in bash. Returns
    ``(decided, base)``: ``decided`` is False when no earlier load touches the
    variable; ``base`` is None when the deciding load clears it, leaves it
    unknown, or disagrees with another load at the same position.
    """
    site_pos = _bash_site_position(site)
    if site_pos is None:
        return False, None
    by_pos: dict[tuple[int, int], list[str]] = {}
    for pos, tgt_nid in loads:
        if pos < site_pos:
            by_pos.setdefault(pos, []).append(tgt_nid)
    for pos in sorted(by_pos, reverse=True):
        found: set[Path | None] = set()
        for tgt_nid in by_pos[pos]:
            bases, blocked = exported_by_nid.get(tgt_nid, ({}, set()))
            if var_name in bases:
                found.add(identity(bases[var_name]))
            elif var_name in blocked:
                found.add(None)
        if found:
            return True, (next(iter(found)) if len(found) == 1 else None)
    return False, None


def _propagate_bash_var_sources(
    var_sources_by_file: dict[str, list[dict[str, Any]]],
    concrete_source_items: list[tuple[str, str, dict[str, Any], str]],
    fallback_for_entry: dict[tuple[str, int], str],
    safe_roots: tuple[Path, ...],
    resolved_root: Path,
    file_nid_by_path: dict[Path, str],
    exported_by_nid: dict[str, tuple[dict[str, str], set[str]]] | None = None,
) -> tuple[dict[tuple[str, int], str], set[tuple[str, str, str]]]:
    """Fixed-point propagation of caller-defined variable bases across bash sources.

    A variable a site leaves unset can come from the scripts that source its
    file (#5563) or, taking precedence since it runs later, from a file its own
    script sourced on an earlier top-level line (#5574).
    """
    exported_by_nid = exported_by_nid or {}
    concrete_states = [_site_var_state(src_obj) for _, _, src_obj, _ in concrete_source_items]
    var_source_states = {
        (src_nid, idx): _site_var_state(vs)
        for src_nid, items in var_sources_by_file.items()
        for idx, vs in enumerate(items)
    }
    needed_vars: set[str] = {
        vs["var_name"]
        for items in var_sources_by_file.values()
        for vs in items
        if isinstance(vs.get("var_name"), str) and vs["var_name"]
    }
    resolved_var_targets: dict[tuple[str, int], str] = {}
    if needed_vars and (
        exported_by_nid or any(sv for sv, _ in (*concrete_states, *var_source_states.values()))
    ):
        ident_cache: dict[str, Path | None] = {}

        def _identity(vb_str: str) -> Path | None:
            if vb_str not in ident_cache:
                ident_cache[vb_str] = _safe_bash_base_identity(vb_str, safe_roots, resolved_root)
            return ident_cache[vb_str]

        concrete_loads: dict[str, list[tuple[tuple[int, int], str]]] = {}
        for src_nid, tgt_nid, src_obj, _ in concrete_source_items:
            pos = _bash_site_position(src_obj)
            if (
                pos is not None and src_nid != tgt_nid
                and not src_obj.get("in_function") and not src_obj.get("conditional")
            ):
                concrete_loads.setdefault(src_nid, []).append((pos, tgt_nid))
        for _ in range(max(len(file_nid_by_path), 1) + 2):
            active: dict[str, list[tuple[str, dict[str, str], set[str]]]] = {}
            for (src_nid, tgt_nid, _, _), (sv, sb) in zip(concrete_source_items, concrete_states):
                if src_nid != tgt_nid:
                    active.setdefault(tgt_nid, []).append((src_nid, sv, sb))
            for (src_nid, idx), tgt_nid in resolved_var_targets.items():
                if src_nid != tgt_nid:
                    active.setdefault(tgt_nid, []).append((src_nid, *var_source_states[(src_nid, idx)]))
            for (src_nid, idx), fb_nid in fallback_for_entry.items():
                if (src_nid, idx) not in resolved_var_targets and src_nid != fb_nid:
                    active.setdefault(fb_nid, []).append((src_nid, *var_source_states[(src_nid, idx)]))

            incoming_vars: dict[str, dict[str, set[Path | None]]] = {}
            for var_name in sorted(needed_vars):
                changed = True
                while changed:
                    changed = False
                    for tgt_nid in sorted(active):
                        cur = incoming_vars.setdefault(tgt_nid, {}).setdefault(var_name, set())
                        before = len(cur)
                        for loader_nid, sv, sb in active[tgt_nid]:
                            if var_name in sv:
                                cur.add(_identity(sv[var_name]))
                            elif var_name in sb:
                                cur.add(None)
                            else:
                                cur.update(incoming_vars.get(loader_nid, {}).get(var_name, ()))
                        if len(cur) != before:
                            changed = True

            next_resolved: dict[tuple[str, int], str] = {}
            for src_nid in sorted(var_sources_by_file):
                for idx, vs in enumerate(var_sources_by_file[src_nid]):
                    var_name = vs.get("var_name")
                    if not isinstance(var_name, str) or not var_name:
                        continue
                    sv, sb = var_source_states[(src_nid, idx)]
                    if var_name in sv or var_name in sb:
                        continue
                    loads = list(concrete_loads.get(src_nid, ()))
                    for (r_src, r_idx), r_tgt in resolved_var_targets.items():
                        r_vs = var_sources_by_file[r_src][r_idx]
                        r_pos = _bash_site_position(r_vs)
                        if (
                            r_src == src_nid and r_tgt != src_nid and r_pos is not None
                            and not r_vs.get("in_function") and not r_vs.get("conditional")
                        ):
                            loads.append((r_pos, r_tgt))
                    decided, loaded_base = _bash_loaded_file_base(
                        var_name, vs, loads, exported_by_nid, _identity
                    )
                    candidates = (
                        {loaded_base} if decided
                        else incoming_vars.get(src_nid, {}).get(var_name, set())
                    )
                    if len(candidates) == 1 and (chosen_base := next(iter(candidates))) is not None:
                        target_nid = _resolve_bash_var_source_target(
                            vs, chosen_base, safe_roots, resolved_root, file_nid_by_path
                        )
                        if target_nid is not None:
                            next_resolved[(src_nid, idx)] = target_nid

            if next_resolved == resolved_var_targets:
                break
            resolved_var_targets = next_resolved

    superseded_to_drop: set[tuple[str, str, str]] = set()
    if fallback_for_entry and resolved_var_targets:
        superseded: set[tuple[str, str, str]] = set()
        surviving: set[tuple[str, str, str]] = set()
        always = {
            (src_nid, tgt_nid, loc if isinstance((loc := src_obj.get("source_location")), str) else "")
            for src_nid, tgt_nid, src_obj, _ in concrete_source_items
        }
        for (src_nid, idx), fb_nid in fallback_for_entry.items():
            loc = var_sources_by_file[src_nid][idx].get("source_location")
            key = (src_nid, fb_nid, loc if isinstance(loc, str) else "")
            (superseded if (src_nid, idx) in resolved_var_targets and resolved_var_targets[(src_nid, idx)] != fb_nid else surviving).add(key)
        superseded_to_drop = superseded - always - surviving
    return resolved_var_targets, superseded_to_drop


def resolve_bash_source_edges(
    per_file: Sequence[dict | None],
    paths: Sequence[Path],
    root: Path,
    existing_edges: list[dict] | None = None,
    *,
    context_nodes: Sequence[dict] | None = None,
    context_edges: Sequence[dict] | None = None,
) -> list[dict]:
    """Resolve Bash source/import edges and source-backed function calls.

    Defensive against malformed extraction fragments: non-dict ``per_file``
    entries, missing ``bash_sources``/``raw_calls`` keys, non-dict items in
    those lists, and missing/empty ``id`` / ``target_path`` / ``caller_nid``
    fields all yield silent skips rather than ``KeyError``.

    ``bash_sources[].target_path`` contract (Graphify static-analysis policy):
        - Absolute paths: resolved as-is.
        - Relative paths: resolved against the *source file's* directory
          (i.e. ``Path(path).parent / target_path``).
          NOTE: this is a deterministic static-analysis policy chosen by
          Graphify, NOT bash runtime semantics. At runtime, ``source ./X``
          is resolved against the shell's current working directory. We
          prefer source-file-relative because static analysis cannot know
          the future CWD; resolving against the file being analyzed gives
          deterministic, reproducible edges across runs.
        - Inputs of type ``str`` and ``pathlib.Path`` are processed.
          Anything else is silently skipped.
    """
    resolved_root = Path(root).resolve()
    abs_root = Path(os.path.abspath(str(root)))
    safe_roots: tuple[Path, ...] = (
        (resolved_root,) if abs_root == resolved_root else (abs_root, resolved_root)
    )
    path_by_index = [Path(p).resolve() for p in paths]
    file_nid_by_path = {p: _file_node_id_for_path(p, root) for p in path_by_index}  # resolved paths only
    str_path_by_nid = {file_nid_by_path[p]: str(p) for p in path_by_index}
    bash_file_nids: set[str] = set(file_nid_by_path.values())

    functions_by_file: dict[str, dict[str, str]] = {}
    var_sources_by_file: dict[str, list[dict[str, Any]]] = {}
    exported_by_nid: dict[str, tuple[dict[str, str], set[str]]] = {}
    fallback_for_entry: dict[tuple[str, int], str] = {}
    fallback_counts: Counter[tuple[str, str, str]] = Counter()

    for result, path in zip(per_file, path_by_index):
        if not isinstance(result, dict):
            continue
        file_nid = file_nid_by_path[path]
        nodes = result.get("nodes", [])
        if isinstance(nodes, list):
            for node in nodes:
                if not isinstance(node, dict):
                    continue
                metadata = node.get("metadata", {})
                if not isinstance(metadata, dict) or metadata.get("kind") != "bash_function":
                    continue
                name = str(node.get("label", "")).removesuffix("()").strip()
                node_id = node.get("id")
                if not name or not node_id:
                    continue
                functions_by_file.setdefault(file_nid, {})[name] = str(node_id)

        exported = result.get("bash_exported_vars")
        if isinstance(exported, dict):
            ev, eb = _site_var_state(exported)
            if ev or eb:
                exported_by_nid[file_nid] = (ev, eb)

        raw_var_sources = result.get("bash_var_sources", [])
        if isinstance(raw_var_sources, list):
            for vs in raw_var_sources:
                if not isinstance(vs, dict):
                    continue
                vn, sfx = vs.get("var_name"), vs.get("suffix")
                if not isinstance(vn, str) or not vn or not isinstance(sfx, str) or not sfx:
                    continue
                entry_idx = len(var_sources_by_file.get(file_nid, ()))
                var_sources_by_file.setdefault(file_nid, []).append(vs)
                fb_res = _resolve_bash_path(
                    vs.get("fallback_target_path"), path.parent, safe_roots, resolved_root, require_in_roots=True
                )
                fb_nid = file_nid_by_path.get(fb_res) if fb_res is not None else None
                if fb_nid is not None:
                    fallback_for_entry[(file_nid, entry_idx)] = fb_nid
                    loc = vs.get("source_location")
                    fallback_counts[(file_nid, fb_nid, loc if isinstance(loc, str) else "")] += 1

    for node in context_nodes or ():
        if not isinstance(node, dict):
            continue
        metadata = node.get("metadata", {})
        if not isinstance(metadata, dict) or metadata.get("language") != "bash":
            continue
        kind = metadata.get("kind")
        if kind == "file" and node.get("id"):
            bash_file_nids.add(str(node["id"]))
            continue
        if kind != "bash_function":
            continue
        sf = node.get("source_file")
        name = str(node.get("label", "")).removesuffix("()").strip()
        node_id = node.get("id")
        if not isinstance(sf, str) or not sf or not name or not node_id:
            continue
        ctx_file_nid = _context_file_nid(sf, root)
        bash_file_nids.add(ctx_file_nid)
        functions_by_file.setdefault(ctx_file_nid, {}).setdefault(name, str(node_id))

    sourced_files: dict[str, set[str]] = {}
    for edge in context_edges or ():
        if not isinstance(edge, dict) or edge.get("relation") != "imports_from":
            continue
        src, tgt = edge.get("source"), edge.get("target")
        if not src or not tgt:
            continue
        src_s, tgt_s = str(src), str(tgt)
        if src_s in bash_file_nids or tgt_s in bash_file_nids:
            sourced_files.setdefault(src_s, set()).add(tgt_s)

    source_items: list[tuple[str, str, dict[str, Any], str, bool]] = []
    for result, path in zip(per_file, path_by_index):
        if not isinstance(result, dict):
            continue
        src_file_nid = file_nid_by_path[path]
        bash_sources = result.get("bash_sources", [])
        if not isinstance(bash_sources, list):
            continue
        for source in bash_sources:
            if not isinstance(source, dict):
                continue
            # Relative paths resolve against the source file's directory —
            # Graphify static-analysis policy (deterministic across runs).
            target_path = _resolve_bash_path(
                source.get("target_path"), path.parent, safe_roots, resolved_root
            )
            target_file_nid = file_nid_by_path.get(target_path) if target_path is not None else None
            if target_file_nid is None:
                continue
            loc = source.get("source_location")
            loc_str = loc if isinstance(loc, str) else ""
            fb_key = (src_file_nid, target_file_nid, loc_str)
            is_fb = fallback_counts.get(fb_key, 0) > 0
            if is_fb:
                fallback_counts[fb_key] -= 1
            source_items.append((src_file_nid, target_file_nid, source, str(path), is_fb))

    resolved_var_targets: dict[tuple[str, int], str] = {}
    superseded_to_drop: set[tuple[str, str, str]] = set()
    if var_sources_by_file:
        concrete_items = [item[:4] for item in source_items if not item[4]]
        resolved_var_targets, superseded_to_drop = _propagate_bash_var_sources(
            var_sources_by_file, concrete_items, fallback_for_entry,
            safe_roots, resolved_root, file_nid_by_path, exported_by_nid,
        )
    if superseded_to_drop and isinstance(existing_edges, list):
        existing_edges[:] = [
            e
            for e in existing_edges
            if not (
                e.get("relation") == "imports_from"
                and (str(e.get("source", "")), str(e.get("target", "")), str(e.get("source_location", "")))
                in superseded_to_drop
            )
        ]

    resolved_edges: list[dict] = []
    existing = existing_edge_pairs(existing_edges or [])

    def _emit_import(
        src_nid: str, tgt_nid: str, src_file: str, src_loc: str, *,
        confidence: str, confidence_score: float,
    ) -> None:
        sourced_files.setdefault(src_nid, set()).add(tgt_nid)
        key = (src_nid, tgt_nid, "imports_from")
        if key in existing:
            return
        existing.add(key)
        resolved_edges.append(
            {
                "source": src_nid,
                "target": tgt_nid,
                "relation": "imports_from",
                "context": "import",
                "confidence": confidence,
                "confidence_score": confidence_score,
                "source_file": src_file,
                "source_location": src_loc,
                "weight": 1.0,
            }
        )

    for src_nid, tgt_nid, src_obj, fallback_path, is_fb in source_items:
        loc = src_obj.get("source_location")
        loc_str = loc if isinstance(loc, str) else ""
        if is_fb and (src_nid, tgt_nid, loc_str) in superseded_to_drop:
            continue
        _emit_import(
            src_nid, tgt_nid,
            src_obj.get("source_file", fallback_path), loc_str,
            confidence="EXTRACTED", confidence_score=1.0,
        )
    for (src_nid, idx), tgt_nid in sorted(resolved_var_targets.items()):
        vs = var_sources_by_file[src_nid][idx]
        _emit_import(
            src_nid, tgt_nid,
            vs.get("source_file", str_path_by_nid.get(src_nid, "")),
            vs.get("source_location", ""),
            confidence="INFERRED", confidence_score=0.85,
        )

    def _transitive_loads(start_fid: str) -> set[str]:
        """All file IDs transitively sourced by *start_fid*, cycle-safe."""
        seen: set[str] = set()
        stack = list(sourced_files.get(start_fid, ()))
        while stack:
            fid = stack.pop()
            if fid in seen or fid == start_fid:
                continue
            seen.add(fid)
            stack.extend(sourced_files.get(fid, ()))
        return seen

    all_sourced_targets = {tgt for tgts in sourced_files.values() for tgt in tgts}
    entry_roots = sorted(
        fid for fid, tgts in sourced_files.items() if tgts and fid not in all_sourced_targets
    )
    entry_pools: dict[str, set[str]] = {
        entry_fid: _transitive_loads(entry_fid) for entry_fid in entry_roots
    }
    pools_for_file: dict[str, list[set[str]]] = {}
    for entry_fid in entry_roots:
        pool = entry_pools[entry_fid]
        for member_fid in sorted(pool):
            pools_for_file.setdefault(member_fid, []).append(pool)

    def _emit_call(
        caller_nid: str,
        target: str,
        raw_call: dict,
        path: Path,
        *,
        confidence: str,
        confidence_score: float,
    ) -> None:
        key = (caller_nid, target, "calls")
        if key in existing:
            return
        existing.add(key)
        resolved_edges.append(
            {
                "source": caller_nid,
                "target": target,
                "relation": "calls",
                "context": "call",
                "confidence": confidence,
                "confidence_score": confidence_score,
                "source_file": raw_call.get("source_file", str(path)),
                "source_location": raw_call.get("source_location", ""),
                "weight": 1.0,
            }
        )

    for result, path in zip(per_file, path_by_index):
        if not isinstance(result, dict):
            continue
        caller_file_nid = file_nid_by_path[path]
        direct_files = sorted(sourced_files.get(caller_file_nid, ()))
        own_reach = _transitive_loads(caller_file_nid)
        transitive_only = sorted(own_reach - set(direct_files))
        member_pools = pools_for_file.get(caller_file_nid, ())
        if not own_reach and not member_pools:
            continue
        raw_calls = result.get("raw_calls", [])
        if not isinstance(raw_calls, list):
            continue
        for raw_call in raw_calls:
            if not isinstance(raw_call, dict):
                continue
            if raw_call.get("language") != "bash":
                continue
            callee = raw_call.get("callee")
            caller_nid = raw_call.get("caller_nid")
            # callee must be a non-empty string — anything else (list, dict,
            # int, None, …) is silently skipped to avoid TypeError on the
            # `in functions_by_file[...]` membership check below.
            if not isinstance(callee, str) or not callee or not caller_nid:
                continue
            caller_nid_str = str(caller_nid)

            direct_matches = [
                functions_by_file[fid][callee]
                for fid in direct_files
                if callee in functions_by_file.get(fid, {})
            ]
            if len(direct_matches) > 1:
                continue
            if len(direct_matches) == 1:
                _emit_call(
                    caller_nid_str, direct_matches[0], raw_call, path,
                    confidence="EXTRACTED", confidence_score=1.0,
                )
                continue

            if transitive_only:
                trans_matches = [
                    functions_by_file[fid][callee]
                    for fid in transitive_only
                    if callee in functions_by_file.get(fid, {})
                ]
                if len(trans_matches) > 1:
                    continue
                if len(trans_matches) == 1:
                    _emit_call(
                        caller_nid_str, trans_matches[0], raw_call, path,
                        confidence="EXTRACTED", confidence_score=1.0,
                    )
                    continue

            for pool in member_pools:
                pool_matches = [
                    functions_by_file[fid][callee]
                    for fid in sorted(pool)
                    if callee in functions_by_file.get(fid, {})
                ]
                if len(pool_matches) == 1:
                    _emit_call(
                        caller_nid_str, pool_matches[0], raw_call, path,
                        confidence="INFERRED", confidence_score=0.85,
                    )

    return resolved_edges
