"""Bash extractor. Moved verbatim from graphify/extract.py."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from graphify.detect import _shebang_interpreter
from graphify.extractors.base import (
    _file_stem,
    _make_id,
    _read_source_bytes,
    _read_text,
    active_scan_root,
)


# Leading `${VAR}` / `$VAR` expansion segment(s) of a `source` path argument. The
# canonical `BENCH_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"` idiom makes
# such a variable resolve to the script's own directory, so the literal suffix that
# follows (`lib/x.sh`) can be resolved against the sourcing file's own dir (#2079).
_BASH_LEADING_EXPANSION = re.compile(
    r"^(?:(?:\$\{[^}]*\}|\$[A-Za-z_][A-Za-z0-9_]*)/?)+"
)


def _bash_source_suffix(raw: str, allow_dotdot: bool = False) -> str | None:
    """Return the literal path suffix of a variable-built `source` argument, or
    None when the remainder is empty or still holds an expansion.

    ``"${DIR}/lib/x.sh"`` -> ``"lib/x.sh"``.

    When *allow_dotdot* is False (the default — the base is a script-dir guess),
    ``..`` segments are rejected to prevent traversal outside the project tree.
    When True (the base is a tracked var_bases entry — a known directory),
    ``..`` is permitted and the caller normalises with ``os.path.normpath``.
    """
    suffix = _BASH_LEADING_EXPANSION.sub("", raw, count=1).lstrip("/")
    if not suffix or "$" in suffix:
        return None
    if not allow_dotdot and ".." in suffix.split("/"):
        return None
    return suffix


def _within_tree(ceiling: Path, target: Path) -> bool:
    """True if *target* is *ceiling* or lives beneath it, compared lexically
    (normpath, no filesystem access).

    A ``source`` path built with ``..`` (the ``$VAR/../lib`` idiom, #2596 form 4,
    or a ``$(dirname …)`` prefix) must not be allowed to walk up to an arbitrary
    host path: a corpus is attacker-controllable, and both the ``is_file()``
    existence probe and the recorded absolute ``target_file`` on the emitted edge
    are a corpus-side information leak (``source "$VAR/../../../../etc/passwd"``).
    Callers gate the probe/emit on this so a target that escapes the allowed tree
    is dropped before it is ever stat-ed. Defense in depth only:
    ``resolve_bash_source_edges`` independently keeps a *resolved* edge only when
    the target is itself a scanned corpus file."""
    c = os.path.normpath(str(ceiling))
    t = os.path.normpath(str(target))
    return t == c or t.startswith(c + os.sep)


def _safe_to_probe(target: Path, scan_root: Path | None) -> bool:
    """True when it is safe to stat *target*, a path named by the indexed corpus.

    A ``source`` line or script invocation in a scanned file can name a path the
    OS resolves off-host. The worst case is a UNC path (``\\\\host\\share\\x`` or
    ``//host/share/x``): on Windows, stat-ing one coerces outbound SMB
    authentication to an attacker-chosen host and leaks a NetNTLMv2 response, with
    no LLM call or other setup (GHSA-g6c9-j4vm-mwq4). An absolute path that escapes
    the indexed tree is a weaker, local information leak. The stat itself
    (``exists()`` / ``is_file()``) is the trigger, so every caller MUST check this
    first and short-circuit before probing.

    A UNC path is refused unconditionally. When the scan root is known (the normal
    ``extract()`` flow sets it), the target must stay within that tree. Outside a
    known root (a direct extractor call, e.g. in a unit test), legacy behavior is
    preserved except that UNC paths are still refused.
    """
    if str(target)[:2] in ("\\\\", "//"):
        return False
    if scan_root is None:
        return True
    # os.path.abspath is purely lexical (no stat, no symlink follow, no network),
    # so a relative corpus path compares correctly against the absolute scan root
    # and a UNC/out-of-tree path is rejected without ever being stat-ed.
    abs_target = os.path.abspath(str(target))
    if abs_target[:2] in ("\\\\", "//"):
        return False
    return _within_tree(scan_root, Path(abs_target))


def _resolve_safe(candidate: Path, scan_root: Path | None) -> "Path | None":
    """Resolve *candidate* (a corpus-named path) only when it is safe to stat.

    Returns the resolved path when it stays within the scan root and is not UNC,
    else None. The UNC/out-of-tree check runs on the UNRESOLVED candidate first,
    so a hostile ``//host/share`` path is never passed to ``resolve()`` — which on
    Windows can itself trigger the network round trip (GHSA-g6c9-j4vm-mwq4). The
    resolved path is re-checked to catch an in-tree path that normalizes outside
    the tree. Callers still gate the ``exists()``/``is_file()`` probe on a
    non-None return."""
    if not _safe_to_probe(candidate, scan_root):
        return None
    try:
        resolved = candidate.resolve()
    except OSError:
        return None
    if not _safe_to_probe(resolved, scan_root):
        return None
    return resolved


# Recognise ``$(dirname "$VAR")`` (or ``$(dirname "${VAR}")``) at the start of
# a ``source`` argument, capturing the variable name so the source resolver
# can treat the whole construct as ``var_bases[VAR].parent`` (#2596 form 3).
_BASH_SOURCE_DIRNAME = re.compile(
    r'\$\(dirname\s+"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?"\)'
)


# Name of the leading variable of a `source` argument: `${ROOT}/lib/x.sh` -> ROOT.
_BASH_LEADING_VAR = re.compile(
    r"^\$\{([A-Za-z_][A-Za-z0-9_]*)[^}]*\}|^\$([A-Za-z_][A-Za-z0-9_]*)"
)

# The `$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)` idiom, capturing the
# trailing `/..` hops applied to the dirname result.
_BASH_DIRNAME_IDIOM = re.compile(r"dirname[^)]*\)((?:/\.\.)*)")

# The literal path after the idiom's closing `&& pwd)`, as in
# `"$(cd "$(dirname "$0")/.." && pwd)/lib/x"` -> `/lib/x` (#5560).
_BASH_PWD_SUFFIX = re.compile(r"&&\s*pwd\s*\)((?:/[A-Za-z0-9._-]+)+)/?$")
# The literal path after the idiom's closing `&& pwd)` when the idiom is written
# inline in a `source` argument (#5562):
# `$(cd "$(dirname "$0")/.." && pwd)/lib/x.sh` -> `lib/x.sh`.
_BASH_INLINE_PWD_PATH = re.compile(
    r"&&\s*pwd\s*\)/((?:[A-Za-z0-9._-]+/)*[A-Za-z0-9._-]+)$"
)


def _bash_inline_script_dir_path(raw: str, script_dir: Path) -> Path | None:
    """The file a ``source`` argument names with the script-dir idiom inline, as in
    ``. "$(cd "$(dirname "$0")/.." && pwd)/lib/x.sh"``, or None for any other form
    (#5562). The idiom is the script's folder, up one per ``/..``; a ``..`` in the
    literal path after it is not followed."""
    if not raw.startswith("$(cd ") or "dirname" not in raw:
        return None
    if "BASH_SOURCE" not in raw and "$0" not in raw:
        return None
    tail = _BASH_INLINE_PWD_PATH.search(raw)
    if not tail or ".." in tail.group(1).split("/"):
        return None
    hops = _BASH_DIRNAME_IDIOM.search(raw)
    base = script_dir
    for _ in range((hops.group(1).count("..") if hops else 0)):
        base = base.parent
    return base / tail.group(1)

# A path in the script's own folder, as in `$(dirname "$0")/x.sh` or
# `$(dirname "${BASH_SOURCE[0]}")/lib/x.sh`: the path after it (#5575).
_BASH_DIRNAME_PATH = re.compile(
    r'^\$\(dirname\s+"?\$(?:0|\{0\}|BASH_SOURCE|\{BASH_SOURCE(?:\[0\])?\})"?\s*\)'
    r"/((?:[A-Za-z0-9._-]+/)*[A-Za-z0-9._-]+)$"
)


_GHA_EXPR_PLACEHOLDER_VAR = "__GHA_EXPR__"


def _neutralize_gha_expressions(text: str) -> str:
    """Replace GitHub Actions ``${{ ... }}`` expressions with a safe placeholder
    while preserving line count so errors never split adjacent tokens."""
    if "${{" not in text:
        return text
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        start = text.find("${{", i)
        if start == -1:
            out.append(text[i:])
            break
        out.append(text[i:start])
        j = start + 3
        in_single = False
        while j < n:
            ch = text[j]
            if in_single:
                if ch == "'" and j + 1 < n and text[j + 1] == "'":
                    j += 2
                    continue
                if ch == "'":
                    in_single = False
                j += 1
                continue
            if ch == "'":
                in_single = True
                j += 1
                continue
            if text.startswith("}}", j):
                j += 2
                break
            j += 1
        out.append("${" + _GHA_EXPR_PLACEHOLDER_VAR + "}" + ("\n" * text[start:j].count("\n")))
        i = j
    return "".join(out)


def _bash_assignment_base(
    value: str,
    script_dir: Path,
    var_bases: dict[str, Path] | None = None,
) -> Path | None:
    """Resolve a top-level assignment's value to a directory, or None if untracked.

    Covers the forms that make a ``source "${VAR}/lib/x.sh"`` target knowable
    statically (#2172):

    * the script-dir idiom ``"$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"``,
      including any number of trailing ``/..`` hops (and the ``$0`` spelling)
    * a leading tracked variable plus literal subpath (``"$ROOT/lib"``) when
      *var_bases* already holds ``ROOT`` and no command substitution is present
    * a literal path, absolute or relative to the script's own directory

    Anything else -- a value built from untracked variables, or command
    substitution we do not model -- is left untracked so the caller keeps its
    previous script-dir guess rather than binding somewhere invented.
    """
    val = value.strip().strip("'\"")
    if not val:
        return None
    if "dirname" in val and ("BASH_SOURCE" in val or "$0" in val):
        m = _BASH_DIRNAME_IDIOM.search(val)
        base = script_dir
        for _ in range((m.group(1).count("..") if m else 0)):
            base = base.parent
        # A literal suffix after `pwd)` names a folder below that base (#5560).
        # A suffix with `..` is left out: the base stays the idiom's folder.
        tail = _BASH_PWD_SUFFIX.search(val)
        if tail and ".." not in tail.group(1).split("/"):
            base = base / tail.group(1).lstrip("/")
        return base
    if "`" in val or "$(" in val:
        return None
    if "$" in val:
        if var_bases:
            m = _BASH_LEADING_VAR.match(val)
            if m:
                vn = m.group(1) or m.group(2)
                if vn in var_bases:
                    sub = val[m.end():].lstrip("/")
                    if "$" not in sub:
                        return var_bases[vn] if not sub else Path(os.path.normpath(var_bases[vn] / sub))
        return None
    candidate = Path(val)
    return candidate if candidate.is_absolute() else script_dir / candidate


def extract_bash(path: Path) -> dict:
    """Extract functions, source imports, and cross-function calls from a .sh file."""
    try:
        import tree_sitter_bash as tsbash  # noqa: F401
    except ImportError:
        return {"nodes": [], "edges": [], "error": "tree-sitter-bash not installed"}
    try:
        source = _read_source_bytes(path)
    except Exception as e:
        return {"nodes": [], "edges": [], "error": str(e)}
    return extract_bash_source(source, source_path=path, scan_root=active_scan_root())


def extract_bash_source(
    source: bytes,
    *,
    source_path: Path,
    base_dir: Path | None = None,
    file_nid: str | None = None,
    entry_nid: str | None = None,
    scan_root: Path | None = None,
    line_offset: int = 0,
    include_declarations: bool = True,
    initial_var_bases: dict[str, Path] | None = None,
    gha_mode: bool = False,
) -> dict:
    """Extract bash edges/nodes from in-memory *source* bytes anchored at *source_path*."""
    try:
        import tree_sitter_bash as tsbash
        from tree_sitter import Language, Parser
    except ImportError:
        return {"nodes": [], "edges": [], "error": "tree-sitter-bash not installed"}

    try:
        if gha_mode:
            source = _neutralize_gha_expressions(source.decode("utf-8", errors="replace")).encode("utf-8")
        language = Language(tsbash.language())
        parser = Parser(language)
        tree = parser.parse(source)
        root = tree.root_node
    except Exception as e:
        return {"nodes": [], "edges": [], "error": str(e)}

    path = source_path
    base_path = base_dir if base_dir is not None else path.parent
    stem = _file_stem(path)
    str_path = str(path)
    # Scan root of the extraction in flight (set by extract()); None on a direct
    # call. Used to keep corpus-chosen source/invocation paths from being stat-ed
    # outside the indexed tree, which on Windows coerces SMB auth over a UNC path
    # (GHSA-g6c9-j4vm-mwq4). Gated on via _safe_to_probe before every probe.
    if scan_root is None and include_declarations:
        scan_root = active_scan_root()
    nodes: list[dict] = []
    edges: list[dict] = []
    # Cross-file resolution scaffolding consumed by resolve_bash_source_edges in
    # the extract pipeline: `bash_sources` records which files this one `source`s,
    # `raw_calls` records calls whose callee isn't defined in this file (candidate
    # calls into a sourced library). The extractor sees one file at a time and so
    # can't resolve these itself (#2141).
    raw_calls: list[dict] = []
    bash_sources: list[dict] = []
    bash_var_sources: list[dict] = []
    raw_seen: set[tuple[str, str]] = set()
    seen_ids: set[str] = set()
    function_bodies: list[tuple[str, Any]] = []
    defined_functions: set[str] = set()
    scan_roots: tuple[Path, ...] = ()
    resolved_scan_root: Path | None = None
    if scan_root is not None:
        resolved_scan_root = scan_root.resolve()
        roots_list = [scan_root]
        if resolved_scan_root != scan_root:
            roots_list.append(resolved_scan_root)
        try:
            abs_self = Path(os.path.abspath(str(path)))
            rel_self = path.resolve().relative_to(resolved_scan_root)
            if rel_self.parts and len(abs_self.parts) > len(rel_self.parts):
                walked_cand = abs_self.parents[len(rel_self.parts) - 1]
                if walked_cand not in roots_list and walked_cand.resolve() == resolved_scan_root:
                    roots_list.append(walked_cand)
        except (OSError, RuntimeError, ValueError):
            pass
        scan_roots = tuple(roots_list)
    # Seed with any externally-injected bases (GHA's GITHUB_WORKSPACE, #5565);
    # in-script top-level assignments are then tracked dynamically in walk() via
    # _record_top_level_assignment, preserving #5602's source-order snapshotting.
    var_bases: dict[str, Path] = dict(initial_var_bases or {})
    blocked_vars: set[str] = set()
    unsafe_vars: set[str] = set()
    deferred_fn_sources: list[tuple[str, int]] = []
    # Set while the sources inside function bodies are processed: their line
    # says nothing about when they run, so the resolver must not order by it.
    in_function_body = [False]
    # Set while a top-level source that may not run is processed: one inside an
    # `if`, a loop, a `case` or an `&&`/`||` list (#5574).
    conditional_site = [False]

    from graphify.security import sanitize_metadata  # module-level cached import

    def line_of(row: int) -> int:
        return row + 1 + line_offset

    def add_node(nid: str, label: str, line: int, kind: str = "code") -> None:
        if nid and nid not in seen_ids:
            seen_ids.add(nid)
            nodes.append({"id": nid, "label": label, "file_type": "code",
                          "source_file": str_path, "source_location": f"L{line}",
                          "metadata": sanitize_metadata({"language": "bash", "kind": kind})})  # noqa: E501

    def add_edge(src: str, tgt: str, relation: str, line: int,
                 confidence: str = "EXTRACTED", weight: float = 1.0,
                 context: str | None = None,
                 target_file: str | None = None) -> None:
        if not src or not tgt or src == tgt:
            return
        edge = {"source": src, "target": tgt, "relation": relation,
                "confidence": confidence, "source_file": str_path,
                "source_location": f"L{line}", "weight": weight}
        if context:
            edge["context"] = context
        # Transient resolved-target hint (#1814/#2169), mirroring the Python/
        # markdown extractors: lets the extract() id-remap pass canonicalize a
        # target minted from an absolute path even when the target file is not
        # in the batch (incremental run) or lives out of root (#2243). Popped
        # before anything persists, never shipped into graph.json.
        if target_file is not None:
            edge["target_file"] = target_file
        edges.append(edge)

    file_nid = file_nid if file_nid is not None else _make_id(str(path))
    # file_nid is fully path-derived and never produced by _make_id(stem, func_name),
    # so appending "__entry" guarantees a distinct ID from any function node.
    entry_nid = entry_nid if entry_nid is not None else (file_nid + "__entry")
    if include_declarations:
        add_node(file_nid, path.name, 1, kind="file")
        add_node(entry_nid, f"{path.name} script", 1, kind="bash_entrypoint")
        add_edge(file_nid, entry_nid, "contains", 1)

    _BASH_SOURCE_COMMANDS = frozenset({"source", "."})
    _BASH_SCRIPT_RUNNERS = frozenset({"bash", "sh", "zsh", "ksh", "dash"})
    _BASH_NOARG_SHORT_FLAGS = re.compile(r"^[-+][abefhkmnptuvxBCHPlr]+$")
    _BASH_NOARG_LONG_FLAGS = frozenset({"--norc", "--noprofile", "--posix", "--login", "--restricted"})
    _BASH_ARG_FLAGS = frozenset({"-o", "+o", "-O", "+O", "--rcfile", "--init-file"})

    def _bash_runner_target_arg(args: list[Any]) -> Any | None:
        i = 0
        while i < len(args):
            arg_node = args[i]
            val = literal(arg_node)
            if val is None:
                return arg_node
            if val == "--":
                return args[i + 1] if i + 1 < len(args) else None
            if val in _BASH_ARG_FLAGS or (
                val.startswith(("-", "+"))
                and not val.startswith("--")
                and val.endswith(("o", "O"))
                and len(val) > 1
                and all(ch in "abefhkmnptuvxBCHPlroO" for ch in val[1:])
            ):
                i += 2
                continue
            if val.startswith("-") and not val.startswith("--") and any(ch in val[1:] for ch in ("c", "s")):
                return None
            if _BASH_NOARG_SHORT_FLAGS.match(val) or val in _BASH_NOARG_LONG_FLAGS:
                i += 1
                continue
            if val.startswith(("-", "+")):
                return None
            return arg_node
        return None
    # Keywords that open a branch or loop body; never a callee (#5572).
    _BASH_KEYWORDS = frozenset({"if", "then", "elif", "else", "do", "while", "until"})
    # Non-shell interpreters a pipeline orchestrator commonly hands a script
    # path to (#3802): `python3 scripts/stage_one.py`, `node build.js`. A
    # script run this way is most of what an orchestrator does, and none of
    # it produced an edge before — the orchestrator looked disconnected from
    # every stage it runs.
    _SCRIPT_INVOKERS = frozenset({"python", "python3", "python2", "node", "nodejs", "ruby", "perl"})
    _INVOKABLE_SCRIPT_EXTENSIONS = (".py", ".js", ".mjs", ".cjs", ".rb", ".pl", ".sh")
    # Parent node types that mean a contained command is part of a substitution
    # or expansion, not a real function call. Token-level filtering misses
    # these because `$(build)` exposes `build` as a child command whose name
    # token has no metacharacters — only the parent does.
    _BASH_EXPANSION_PARENTS = frozenset({
        "command_substitution",
        "process_substitution",
    })

    def text(node) -> str:
        return source[node.start_byte:node.end_byte].decode("utf-8", errors="replace")

    def is_inside_expansion(node) -> bool:
        parent = node.parent
        while parent is not None:
            if parent.type in _BASH_EXPANSION_PARENTS:
                return True
            parent = parent.parent
        return False

    def _bash_call_in_command_allowed(cmd_node) -> bool:
        """Whether a command node should emit call edges.

        A ``$(fn)`` used as a statement's command name (``$(build)``, #2141)
        and process substitutions stay suppressed. Anywhere else a ``$(fn)``
        runs fn: in an assignment (``x=$(fn)``, #2978), in an argument
        (``echo "at $(fn)"``) or in a test (``[ "$(fn)" = x ]``) (#5561).
        """
        parent = cmd_node.parent
        while parent is not None:
            if parent.type == "process_substitution":
                return False
            if (parent.type == "command_substitution" and parent.parent is not None
                    and parent.parent.type == "command_name"):
                return False
            parent = parent.parent
        return True

    def literal(node) -> str | None:
        # Token-level filter: rejects names containing shell metacharacters.
        # Combined with `is_inside_expansion` for parent-context rejection.
        raw = text(node).strip()
        if not raw:
            return None
        if raw[0:1] in {"'", '"'} and raw[-1:] == raw[0]:
            raw = raw[1:-1]
        if any(token in raw for token in ("$", "`", "$(", "<(", ">", "|", ";", "&")):
            return None
        return raw

    def invoked_script(operand, runner: bool) -> Path | None:
        raw = literal(operand)
        word = text(operand)
        if gha_mode and _GHA_EXPR_PLACEHOLDER_VAR in word:
            return None
        base = base_path
        if raw is None:
            # Only plain variable expansions with a literal suffix identify a path.
            word = word.removeprefix('"').removesuffix('"')
            own = _BASH_DIRNAME_PATH.match(word)
            if own and ".." not in own.group(1).split("/"):
                # `$(dirname "$0")/x.sh` is a file in the script's own folder (#5575);
                # base stays path.parent, so no `..` in the suffix is followed.
                raw = own.group(1)
            else:
                match = re.fullmatch(r"\$(?:\{(\w+)\}|(\w+))/([\w.-]+(?:/[\w.-]+)*)", word)
                if match and (name := match[1] or match[2]) in invocation_bases:
                    offset, tracked = invocation_bases[name]
                    if tracked is None or offset >= operand.start_byte or ".." in match[3].split("/"):
                        return None
                    base, raw = tracked, match[3]
                elif not runner and word.startswith("$") and word.endswith(".sh"):
                    raw = _bash_source_suffix(word)  # Legacy script-dir guess for direct runs.
        if not raw:
            return None
        if not raw.endswith(".sh"):
            # A bare command is looked up on PATH. Only inspect extensionless
            # path operands, after applying the same scan-root gate as .sh files.
            if Path(raw).suffix or raw.startswith("-") or "/" not in word:
                return None
        resolved = _resolve_safe(base / raw, scan_root)
        if resolved is None or not resolved.is_file():
            return None
        if not raw.endswith(".sh") and _shebang_interpreter(resolved) not in {"bash", "sh"}:
            return None
        return resolved

    def _bash_func_name(node) -> str | None:
        """Get the name from a function_definition node."""
        # bash grammar: function_definition has a word child (the name)
        for child in node.children:
            if child.type == "word":
                return literal(child)
        return None

    def walk_calls(body_node, func_nid: str, seen_calls: set) -> None:
        if body_node is None:
            return
        for child in body_node.children:
            if child.type == "function_definition":
                # Skip nested function definitions — their bodies are walked
                # separately, so we don't attribute their calls to the
                # enclosing scope.
                continue
            if child.type == "command" and _bash_call_in_command_allowed(child):
                if gha_mode and any(c.type == "ERROR" or c.is_error for c in child.children):
                    walk_calls(child, func_nid, seen_calls)
                    continue
                cmd_name_node = child.child_by_field_name("name")
                if cmd_name_node is None and child.children:
                    cmd_name_node = child.children[0]
                if cmd_name_node:
                    name = literal(cmd_name_node)
                    # tree-sitter-bash can read a line of assignments only and the
                    # next line's keyword as one command, as in `v=a w="$(f)"` then
                    # `elif fn x; then`, its name the keyword (#5572). The call is
                    # the first word after it, a `!` aside.
                    if name in _BASH_KEYWORDS:
                        name = next((literal(w) for w in child.children
                                     if w.type == "word" and text(w) != "!"),
                                    None)
                    # Defined-functions wins. Skip-lists for external commands
                    # would create false negatives when a user defines a
                    # function shadowing an external (`install`, `find`, etc.).
                    if name and name in defined_functions:
                        if include_declarations:
                            tgt = _make_id(stem, name)
                            key = (func_nid, tgt)
                            if tgt and key not in seen_calls:
                                seen_calls.add(key)
                                add_edge(func_nid, tgt, "calls",
                                         line_of(child.start_point[0]),
                                         confidence="EXTRACTED", context="call")
                    elif (name and name not in _BASH_SOURCE_COMMANDS
                          and name not in _BASH_SCRIPT_RUNNERS):
                        # Callee isn't defined in this file — it may be a function
                        # from a sourced library. Record an unresolved raw_call for
                        # resolve_bash_source_edges to bind against the files this
                        # script `source`s. A callee that is not a sourced function
                        # (a genuine external command) matches nothing there and
                        # yields no edge, so this can't over-connect the graph (#2141).
                        raw_key = (func_nid, name)
                        if raw_key not in raw_seen:
                            raw_seen.add(raw_key)
                            raw_calls.append({
                                "language": "bash",
                                "callee": name,
                                "caller_nid": func_nid,
                                "source_file": str_path,
                                "source_location": f"L{line_of(child.start_point[0])}",
                            })
            walk_calls(child, func_nid, seen_calls)

    def _probe_ok(p: Path) -> bool:
        if not _safe_to_probe(p, None):
            return False
        return scan_root is None or any(_safe_to_probe(p, sr) for sr in scan_roots)

    def _anchorable_base_str(vb: Path) -> str | None:
        if not _safe_to_probe(vb, None):
            return None
        abs_vb = Path(os.path.abspath(str(vb)))
        if not _safe_to_probe(abs_vb, None):
            return None
        if scan_root is None:
            return str(abs_vb)
        if _safe_to_probe(abs_vb, scan_root) or (
            resolved_scan_root is not None and _safe_to_probe(abs_vb, resolved_scan_root)
        ):
            return str(abs_vb)
        if any(_safe_to_probe(abs_vb, sr) for sr in scan_roots):
            try:
                res_vb = abs_vb.resolve()
            except OSError:
                return None
            if resolved_scan_root is not None and _safe_to_probe(res_vb, resolved_scan_root):
                return str(res_vb)
        return None

    def _snapshot_var_state() -> tuple[dict[str, str], list[str]]:
        serialized: dict[str, str] = {}
        effective_blocked = set(blocked_vars)
        for vn, vb in var_bases.items():
            anchored = _anchorable_base_str(vb)
            if anchored is not None:
                serialized[vn] = anchored
            else:
                effective_blocked.add(vn)
        return serialized, sorted(effective_blocked)

    def _record_top_level_assignment(assign_node) -> None:
        name_node = assign_node.child_by_field_name("name")
        value_node = assign_node.child_by_field_name("value")
        if name_node is None:
            return
        name = _read_text(name_node, source).strip()
        if not name:
            return
        if value_node is None:
            var_bases.pop(name, None)
            blocked_vars.add(name)
            unsafe_vars.add(name)
            return
        rhs = _read_text(value_node, source)
        base = _bash_assignment_base(rhs, base_path, var_bases=var_bases)
        if base is not None and _anchorable_base_str(base) is None:
            var_bases.pop(name, None)
            blocked_vars.add(name)
            unsafe_vars.add(name)
            return
        if base is not None:
            var_bases[name] = base
            blocked_vars.discard(name)
            unsafe_vars.discard(name)
        elif not re.fullmatch(rf'["\']?\$\{{?{re.escape(name)}(?::?-[^}}]*)?\}}?["\']?', rhs.strip()):
            var_bases.pop(name, None)
            blocked_vars.add(name)
            unsafe_vars.discard(name)

    def _apply_unset(tokens: list[str | None]) -> None:
        if "-f" in tokens:
            return
        for vn in tokens:
            if vn and not vn.startswith("-") and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", vn):
                var_bases.pop(vn, None)
                blocked_vars.add(vn)
                unsafe_vars.add(vn)

    def _process_source_command(raw: str, line: int, order: int | None = None) -> None:
        # A source target containing a neutralized GHA `${{ ... }}` expression
        # cannot be resolved statically; skip it (#5565).
        if gha_mode and _GHA_EXPR_PLACEHOLDER_VAR in raw:
            return
        site_bases, site_blocked = _snapshot_var_state()

        def _emit_source(resolved: Path, target_path: str, confidence: str) -> None:
            add_edge(file_nid, _make_id(str(resolved)), "imports_from", line,
                     confidence=confidence, context="import", target_file=str(resolved))
            entry: dict[str, Any] = {
                # In GHA mode (base_dir set) the source line is anchored at the
                # step's working-directory, not the workflow file's own folder, so
                # a relative raw would mis-resolve against source_file's dir in the
                # resolver; record the absolute resolved path instead (#5565).
                "target_path": str(resolved) if base_dir is not None else target_path,
                "source_file": str_path,
                "source_location": f"L{line}",
            }
            if site_bases:
                entry["var_bases"] = dict(site_bases)
            if site_blocked:
                entry["blocked_vars"] = list(site_blocked)
            if in_function_body[0]:
                entry["in_function"] = True
            if conditional_site[0]:
                entry["conditional"] = True
            if order is not None:
                entry["source_order"] = order
            bash_sources.append(entry)

        def _record_var_source(
            var_name: str, suffix: str, *, is_dirname: bool, fallback: Path | None,
        ) -> None:
            var_entry: dict[str, Any] = {
                "var_name": var_name,
                "suffix": suffix,
                "dirname": is_dirname,
                "source_file": str_path,
                "source_location": f"L{line}",
            }
            if site_bases:
                var_entry["var_bases"] = dict(site_bases)
            if site_blocked:
                var_entry["blocked_vars"] = list(site_blocked)
            if fallback is not None:
                var_entry["fallback_target_path"] = str(fallback)
            if in_function_body[0]:
                var_entry["in_function"] = True
            if conditional_site[0]:
                var_entry["conditional"] = True
            if order is not None:
                var_entry["source_order"] = order
            bash_var_sources.append(var_entry)

        if raw.startswith((".", "/")):
            # Only emit the edge if the target actually exists on disk (B-1, GHSA-g6c9-j4vm-mwq4).
            resolved = _resolve_safe(base_path / raw, scan_root)
            if resolved is not None and resolved.exists():
                _emit_source(resolved, raw, "EXTRACTED")
        elif "$" in raw:
            # Variable-built path, e.g. `source "${BENCH_DIR}/lib/x.sh"` (#2079),
            # `$(dirname "$VAR")/lib/x.sh` (#2596), or inline script-dir idiom (#5562).
            dirname_match = _BASH_SOURCE_DIRNAME.match(raw)
            inline = _bash_inline_script_dir_path(raw, base_path)
            if inline is not None:
                resolved = _resolve_safe(inline, scan_root)
                if resolved is not None and resolved.is_file():
                    _emit_source(resolved, str(resolved), "INFERRED")
            elif dirname_match:
                var_name = dirname_match.group(1)
                is_tracked = var_name in var_bases
                base = var_bases[var_name].parent if is_tracked else base_path.parent
                suffix = raw[dirname_match.end():].lstrip("/")
                resolved_dirname: Path | None = None
                if suffix and "$" not in suffix and ".." not in suffix.split("/"):
                    cand = base / suffix
                    if (is_tracked or var_name not in unsafe_vars) and _probe_ok(base) and _probe_ok(cand):
                        try:
                            resolved = cand.resolve()
                        except OSError:
                            resolved = None
                        if resolved is not None and _probe_ok(resolved) and resolved.is_file():
                            resolved_dirname = resolved
                            _emit_source(resolved, str(resolved), "INFERRED")
                    if not is_tracked and var_name not in blocked_vars:
                        _record_var_source(var_name, suffix, is_dirname=True, fallback=resolved_dirname)
            else:
                var_match = _BASH_LEADING_VAR.match(raw)
                var_name = (var_match.group(1) or var_match.group(2)) if var_match else ""
                is_tracked = bool(var_name and var_name in var_bases)
                # In GHA mode a leading variable that isn't a tracked base can't be
                # resolved against the step's working-directory; skip rather than
                # fall back to a script-dir guess that would mis-resolve (#5565).
                if gha_mode and var_name and not is_tracked:
                    return
                suffix = _bash_source_suffix(raw, allow_dotdot=is_tracked)
                fallback_resolved: Path | None = None
                if suffix and (is_tracked or var_name not in unsafe_vars):
                    base = var_bases[var_name] if is_tracked else base_path
                    cand = base / suffix
                    if is_tracked:
                        resolved = Path(os.path.normpath(cand)) if (_probe_ok(base) and _probe_ok(cand)) else None
                        # A tracked base normally allows reaching a sibling via
                        # `$VAR/../lib`, so the ceiling is one level up -- but a GHA
                        # repo-root base (GITHUB_WORKSPACE) must not be escaped, so
                        # its own directory is the ceiling (#5565).
                        ceiling = base if (gha_mode and var_name in (initial_var_bases or {})) else base.parent
                    else:
                        try:
                            resolved = cand.resolve() if _probe_ok(cand) else None
                        except OSError:
                            resolved = None
                        ceiling = base
                    if (
                        resolved is not None
                        and _within_tree(ceiling, resolved)
                        and _probe_ok(resolved)
                        and resolved.is_file()
                    ):
                        if not is_tracked:
                            fallback_resolved = resolved
                        _emit_source(resolved, str(resolved), "INFERRED")
                if var_name and not is_tracked and var_name not in blocked_vars:
                    var_suffix = _bash_source_suffix(raw, allow_dotdot=True)
                    if var_suffix:
                        _record_var_source(var_name, var_suffix, is_dirname=False, fallback=fallback_resolved)
        else:
            # Bare `source lib.sh` (#2171): bind to sibling if present, else opaque `imports`.
            sibling: Path | None = None
            if raw:
                try:
                    cand = _resolve_safe(base_path / raw, scan_root)
                    if cand is not None and cand.is_file():
                        sibling = cand
                except OSError:
                    sibling = None
            if sibling is not None:
                _emit_source(sibling, raw, "INFERRED")
            elif not gha_mode:
                # Outside GHA a bare name with no sibling keeps the opaque `imports`
                # edge; in GHA an unresolved bare source is not a real repo file, so
                # emit nothing rather than a dangling node (#5565).
                tgt_nid = _make_id(raw)
                if tgt_nid:
                    add_edge(file_nid, tgt_nid, "imports", line, context="import")

    def walk(node, parent_nid: str) -> None:
        t = node.type
        if t == "function_definition":
            name = _bash_func_name(node)
            if name:
                defined_functions.add(name)
                # find the compound_statement body
                body = None
                for child in node.children:
                    if child.type == "compound_statement":
                        body = child
                        break
                if include_declarations:
                    fn_nid = _make_id(stem, name)
                    line = line_of(node.start_point[0])
                    add_node(fn_nid, f"{name}()", line, kind="bash_function")
                    # Its file defines it, inside another function's body too, as
                    # bash does (#5573): an outer function's `defines` would share
                    # the pair with the outer's `calls` to it, and the graph keeps
                    # one edge per pair.
                    add_edge(file_nid, fn_nid, "defines", line)
                    function_bodies.append((fn_nid, body))
                    # Recurse into the body so nested function definitions are discovered
                    # and added to function_bodies for the second-pass walk_calls.
                    if body is not None:
                        walk(body, fn_nid)
                else:
                    function_bodies.append((entry_nid, body))
                    if body is not None:
                        walk(body, file_nid)
            return

        if t in ("variable_assignment", "variable_assignments"):
            if node.parent and node.parent.type == "program":
                for child in (node,) if t == "variable_assignment" else node.children:
                    if child.type == "variable_assignment":
                        _record_top_level_assignment(child)
            for child in node.children:
                walk(child, parent_nid)
            return

        if t == "unset_command":
            if node.parent and node.parent.type == "program":
                _apply_unset([
                    _read_text(c, source).strip()
                    for c in node.children
                    if c.type in ("word", "variable_name")
                ])
            return

        if t == "command":
            in_expansion = is_inside_expansion(node)
            if in_expansion and not _bash_call_in_command_allowed(node):
                return
            if gha_mode and any(c.type == "ERROR" or c.is_error for c in node.children):
                return
            cmd_name_node = node.child_by_field_name("name")
            if cmd_name_node is None and node.children:
                cmd_name_node = node.children[0]
            if cmd_name_node:
                cmd = literal(cmd_name_node)
                args = [c for c in node.children
                        if c.type in ("word", "string", "concatenation")
                        and c != cmd_name_node]
                if cmd in _BASH_SOURCE_COMMANDS and cmd not in defined_functions:
                    if in_expansion:
                        # `x=$(source lib.sh)` runs in a subshell we do not model;
                        # keep the suppression for the source itself, but a
                        # substitution in its arguments still runs a script.
                        for child in node.children:
                            walk(child, parent_nid)
                        return
                    # find the path argument (first word after command name)
                    if args:
                        raw = _read_text(args[0], source).strip().strip("'\"")
                        line = line_of(node.start_point[0])
                        if parent_nid == file_nid:
                            stmt = node.parent
                            while stmt is not None and stmt.type == "redirected_statement":
                                stmt = stmt.parent
                            conditional_site[0] = stmt is None or stmt.type != "program"
                            # The byte offset orders two sources on one line
                            # (`source a.sh; source "$X/b.sh"`) as bash runs them.
                            _process_source_command(raw, line, node.start_byte)
                            conditional_site[0] = False
                        else:
                            deferred_fn_sources.append((raw, line))
                elif (
                    cmd == "unset"
                    and cmd not in defined_functions
                    and node.parent
                    and node.parent.type == "program"
                ):
                    _apply_unset([literal(a) for a in args])
                elif cmd not in defined_functions:
                    runner = cmd in _BASH_SCRIPT_RUNNERS and bool(args)
                    operand = _bash_runner_target_arg(args) if runner else cmd_name_node
                    resolved = invoked_script(operand, runner) if operand is not None else None
                    if resolved is not None:
                        target_path = resolved
                        if not path.is_absolute():
                            try:
                                target_path = resolved.relative_to(Path.cwd().resolve())
                            except ValueError:
                                pass
                        caller_nid = entry_nid if parent_nid == file_nid else parent_nid
                        # target_file lets the extract() remap loop learn
                        # this script's canonical id even when it is not in
                        # the batch; the "__entry"-suffixed endpoint is
                        # rewritten there via the suffix-aware entry
                        # registration (#2243).
                        add_edge(caller_nid, _make_id(str(target_path)) + "__entry",
                                 "calls", line_of(node.start_point[0]),
                                 context="script_invocation",
                                 target_file=str(target_path))
                # python3 scripts/stage_one.py / node build.js / "$PYTHON"
                # scripts/stage_two.py (#3802): a script run through a
                # non-shell interpreter, or through a bare variable standing
                # in for one, is still a real dependency on that file -
                # independent of the .sh-specific runner/direct-invocation
                # handling above, so this never interferes with it.
                is_known_interpreter = (
                    cmd is not None and cmd in _SCRIPT_INVOKERS
                    and cmd not in defined_functions
                )
                cmd_word = text(cmd_name_node).strip()
                if cmd_word[0:1] in {"'", '"'} and cmd_word[-1:] == cmd_word[0]:
                    cmd_word = cmd_word[1:-1]
                # A bare variable standing in for an interpreter (`$PYTHON x.py`)
                # has no path separator; `"$DIR/run.sh" x.py` runs run.sh with
                # x.py as its ARGUMENT, so the `/` guard keeps us from minting a
                # spurious invokes edge to the argument on top of the real
                # `calls` edge the .sh runner path already emits.
                is_interpreter_variable = (
                    cmd is None and cmd_word.startswith("$")
                    and "$(" not in cmd_word and "/" not in cmd_word
                    and not (gha_mode and _GHA_EXPR_PLACEHOLDER_VAR in cmd_word)
                )
                if (is_known_interpreter or is_interpreter_variable) and args:
                    invoked_raw = literal(args[0])
                    if invoked_raw and invoked_raw.endswith(_INVOKABLE_SCRIPT_EXTENSIONS):
                        resolved = _resolve_safe(base_path / invoked_raw, scan_root)
                        if resolved is not None and resolved.is_file():
                            target_path = resolved
                            if not path.is_absolute():
                                try:
                                    target_path = resolved.relative_to(Path.cwd().resolve())
                                except ValueError:
                                    pass
                            caller_nid = entry_nid if parent_nid == file_nid else parent_nid
                            tgt_nid = _make_id(str(target_path))
                            if resolved.suffix == ".sh":
                                tgt_nid += "__entry"
                            add_edge(caller_nid, tgt_nid, "invokes",
                                     line_of(node.start_point[0]),
                                     confidence="INFERRED", context="script_invocation",
                                     target_file=str(target_path))
            # A command nested in an argument's expansion (`echo "$(./b.sh)"`),
            # under a prefix assignment (`X=$(./b.sh) true`) or inside `${...}`
            # sits below this command node, so it is never reached by the
            # generic descent below (#5705). The command's own handling is done;
            # a `$(fn)` used as its name stays suppressed by the expansion guard.
            for child in node.children:
                walk(child, parent_nid)
            return

        if t == "declaration_command":
            if not include_declarations:
                return
            # export/declare/readonly VAR=value at program level
            if node.parent and node.parent.type == "program":
                for child in node.children:
                    if child.type == "variable_assignment":
                        var_node = child.child_by_field_name("name")
                        if var_node:
                            var = _read_text(var_node, source).strip()
                            if var:
                                var_nid = _make_id(stem, var)
                                line = line_of(child.start_point[0])
                                add_node(var_nid, var, line)
                                add_edge(file_nid, var_nid, "defines", line)
                        _record_top_level_assignment(child)
            return

        for child in node.children:
            walk(child, parent_nid)

    # Pre-pass: collect all defined function names so the source-command handler
    # in walk() can detect user-defined functions that shadow 'source' / '.'
    # regardless of definition order in the file.
    def _prescan_functions(node) -> None:
        if node.type == "function_definition":
            name = _bash_func_name(node)
            if name:
                defined_functions.add(name)
            for child in node.children:
                _prescan_functions(child)
        else:
            for child in node.children:
                _prescan_functions(child)

    _prescan_functions(root)
    # Script-invocation directory bases (#5597); `var_bases` is tracked in
    # source order inside `walk()` so each `source` snapshots its site state
    # (var_bases is seeded from initial_var_bases at the top of this function and
    # updated dynamically there, so it is not re-populated statically here).
    # GHA (#5565) injects repo-root bases such as GITHUB_WORKSPACE via
    # initial_var_bases; seed invocation_bases with them at a sentinel offset -1.
    invocation_bases: dict[str, tuple[int, Path | None]] = {
        k: (-1, v) for k, v in (initial_var_bases or {}).items()
    }
    for _assign in root.children:
        if _assign.type != "variable_assignment":
            continue
        _name_node = _assign.child_by_field_name("name")
        _value_node = _assign.child_by_field_name("value")
        if _name_node is None:
            continue
        _name = _read_text(_name_node, source).strip()
        if not _name:
            continue
        _base = (_bash_assignment_base(_read_text(_value_node, source), base_path)
                 if _value_node is not None else None)
        # Multiple assignments make the runtime base uncertain.
        invocation_bases[_name] = (_assign.end_byte, None if _name in invocation_bases else _base)

    walk(root, file_nid)
    # What this file leaves set for a script that sources it (#5574): the
    # top-level state once the file has run. A variable assigned anywhere below
    # the top level (a branch, a loop, a function body) may or may not be set
    # when control returns, so it is exported as blocked, never as a base.
    exported_bases, exported_blocked = _snapshot_var_state()
    nested_assigned: set[str] = set()

    def _collect_nested_assignments(node, top_level: bool) -> None:
        if node.type == "variable_assignment" and not top_level:
            name_node = node.child_by_field_name("name")
            if name_node is not None and (name := _read_text(name_node, source).strip()):
                nested_assigned.add(name)
        elif not top_level and node.type in ("unset_command", "command"):
            # An `unset` that may or may not run leaves the variable unknown.
            words = [_read_text(c, source).strip() for c in node.children
                     if c.type in ("word", "variable_name", "command_name")]
            if node.type == "command":
                words = words[1:] if words[:1] == ["unset"] else []
            elif words[:1] == ["unset"]:
                words = words[1:]
            if "-f" not in words:
                nested_assigned.update(
                    w for w in words if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", w)
                )
        for child in node.children:
            child_top = top_level and node.type in ("program", "variable_assignments", "declaration_command")
            _collect_nested_assignments(child, child_top)

    for child in root.children:
        _collect_nested_assignments(child, True)
    for name in nested_assigned:
        exported_bases.pop(name, None)
    exported_blocked = sorted(set(exported_blocked) | nested_assigned)

    in_function_body[0] = True
    for fn_raw, fn_line in deferred_fn_sources:
        _process_source_command(fn_raw, fn_line)
    in_function_body[0] = False

    # Second pass: cross-function calls
    top_seen: set = set()
    walk_calls(root, entry_nid, top_seen)  # top-level calls attributed to the entrypoint
    for fn_nid, body in function_bodies:
        walk_calls(body, fn_nid, set())

    result: dict[str, Any] = {"nodes": nodes, "edges": edges,
                              "raw_calls": raw_calls, "bash_sources": bash_sources,
                              "bash_var_sources": bash_var_sources}
    if exported_bases or exported_blocked:
        result["bash_exported_vars"] = {
            "var_bases": exported_bases,
            "blocked_vars": exported_blocked,
        }
    return result
