"""Terse `file:line` lookup subcommands — a token-cheap alternative to `query`.

``graphify query "<q>"`` prints a scored subgraph (~1.6k-3.9k tokens) regardless
of how small the question is. For a precise structural lookup — "where is this
defined", "who calls it", "what does it call" — the answer is a handful of
``file:line`` lines (tens of tokens). These subcommands read an existing
``graphify-out/graph.json`` and print exactly that, in the shape ``rg`` prints:
no banners, no JSON, one answer per line.

This module only READS the graph. It never builds or mutates it, never touches an
extractor or the AST cache schema, and never calls an LLM or the network.

The one place the graph alone is not trusted is ``callers``: the graph's
``calls``/``indirect_call`` edges under-report call sites (a measured example:
``normalize_id`` had 12 caller sites in 3 files in the graph, but ``rg`` found
call sites in ~9 files the graph missed). So ``callers`` always cross-checks with
``rg`` over the target's language and reports any call line the graph has no edge
for, or prints ``rg agrees`` when there is nothing to add.
"""
from __future__ import annotations

import posixpath
import re
import shutil
import subprocess
import sys
from pathlib import Path, PurePosixPath

# Reuse the same exit codes as query/path/explain so callers can script on them.
EXIT_OK = 0
EXIT_AMBIGUOUS = 3
EXIT_NOT_FOUND = 4

# Relations that represent one symbol calling another. `method` is a
# class->member containment relation, not a call, so it is excluded here.
CALL_RELATIONS = frozenset({"calls", "indirect_call"})
# Bound for the member expansion in cmd_tests: outer type -> nested type ->
# its methods is 2 edges; 8 leaves generous headroom without walking a
# pathological graph forever.
_MEMBER_EXPANSION_DEPTH = 8
IMPORT_RELATIONS = frozenset({"imports", "imports_from"})

TERSE_COMMANDS = frozenset(
    {"def", "callers", "callees", "chain", "importers", "tests", "outline"}
)

# Node file_types that describe prose/evidence attached to a file rather than a
# real code symbol (semantic "rationale" nodes carry a sentence as their label).
# They must never be mistaken for a definition or listed in a file outline.
_NON_SYMBOL_FILE_TYPES = frozenset(
    {"rationale", "section", "doc", "paper", "image", "video", "url"}
)

# ripgrep globs keyed by file extension, so the caller cross-check scans the
# target symbol's own language rather than the whole tree. Each entry covers the
# whole language family: a function in ``util.ts`` is called from ``App.tsx``, a
# ``.jsx`` component's helper from ``index.js``, a header's inline function from
# ``.c``/``.cpp`` files. Scanning only the target's own extension would hide those
# call sites and print "rg agrees" over a real graph miss.
_JS_TS_GLOBS = ("*.ts", "*.tsx", "*.mts", "*.cts", "*.js", "*.jsx", "*.mjs", "*.cjs")
_C_CPP_GLOBS = ("*.c", "*.h", "*.cc", "*.cpp", "*.cxx", "*.hpp", "*.hh", "*.hxx", "*.ino")
_PY_GLOBS = ("*.py", "*.pyi")
_KT_GLOBS = ("*.kt", "*.kts")
_EX_GLOBS = ("*.ex", "*.exs")
_EXT_TO_GLOB: dict[str, tuple[str, ...]] = {
    **{g[1:]: _JS_TS_GLOBS for g in _JS_TS_GLOBS},
    **{g[1:]: _C_CPP_GLOBS for g in _C_CPP_GLOBS},
    **{g[1:]: _PY_GLOBS for g in _PY_GLOBS},
    **{g[1:]: _KT_GLOBS for g in _KT_GLOBS},
    **{g[1:]: _EX_GLOBS for g in _EX_GLOBS},
    ".go": ("*.go",),
    ".java": ("*.java",),
    ".rb": ("*.rb",),
    ".rs": ("*.rs",),
    ".cs": ("*.cs",),
    ".swift": ("*.swift",),
    ".php": ("*.php",),
    ".scala": ("*.scala",),
    ".dart": ("*.dart",),
}


# ---------------------------------------------------------------------------
# Graph access
# ---------------------------------------------------------------------------
class TerseGraph:
    """A thin, read-only view over a parsed ``graph.json``.

    Deliberately works on the raw node/link dicts (not a NetworkX graph): the
    call SITE lives on the edge (``source_file``/``source_location`` point at the
    caller's line), which is exactly what a terse ``file:line`` answer needs, and
    the raw form keeps the direction (``source`` is the caller, ``target`` the
    callee) without any canonicalization to undo.
    """

    def __init__(self, raw: dict, root: Path):
        self.root = root
        self.nodes: dict[str, dict] = {}
        for n in raw.get("nodes") or []:
            nid = n.get("id")
            if nid is not None:
                self.nodes[str(nid)] = n
        self.links: list[dict] = list(raw.get("links") or raw.get("edges") or [])
        # Files the extractor flagged as partially extracted (a syntax-error
        # region cost them symbols). The record rides on the file node (see
        # extract()); keyed by normalized source_file so lookups can warn
        # instead of presenting an incomplete map as whole.
        self.partial_files: dict[str, dict] = {}
        for n in raw.get("nodes") or []:
            info = n.get("partial_extraction")
            if isinstance(info, dict) and n.get("source_file"):
                self.partial_files[_norm_path(n["source_file"])] = info
        # Cache the source text of files we have already read for line lookups.
        self._line_cache: dict[str, list[str]] = {}

    # -- edge direction (legacy canonicalized files flip the arc; _src/_tgt hold
    # the truth, mirroring the rest of the codebase) --
    @staticmethod
    def edge_src(e: dict) -> str:
        raw = e.get("_src")
        return str(e.get("source") if raw in (None, "") else raw)

    @staticmethod
    def edge_tgt(e: dict) -> str:
        raw = e.get("_tgt")
        return str(e.get("target") if raw in (None, "") else raw)

    def source_line(self, source_file: str, line: int | None) -> str:
        """The stripped text of ``source_file`` at 1-indexed ``line``, or ``""``."""
        if not source_file or not line:
            return ""
        lines = self._line_cache.get(source_file)
        if lines is None:
            try:
                text = (self.root / source_file).read_text(
                    encoding="utf-8", errors="replace"
                )
                lines = text.splitlines()
            except (OSError, ValueError):
                lines = []
            self._line_cache[source_file] = lines
        if 1 <= line <= len(lines):
            return lines[line - 1].strip()
        return ""


def load_graph(graph_path: str) -> "TerseGraph | tuple[None, str]":
    """Parse ``graph_path`` into a :class:`TerseGraph`, or return (None, error)."""
    from graphify.paths import graph_root_for, read_graph_json
    from graphify.security import check_graph_file_size_cap

    gp = Path(graph_path).resolve()
    if not gp.exists():
        return None, f"error: graph file not found: {gp}"
    try:
        check_graph_file_size_cap(gp)
    except ValueError as exc:
        return None, f"error: {exc}"
    try:
        raw = read_graph_json(gp)
    except Exception as exc:  # noqa: BLE001 - surface any parse failure terse-style
        return None, f"error: could not load graph: {exc}"
    root = graph_root_for(gp)
    return TerseGraph(raw, root)


# ---------------------------------------------------------------------------
# Name resolution
# ---------------------------------------------------------------------------
def _loc_to_int(loc: object) -> "int | None":
    m = re.fullmatch(r"L?(\d+)", str(loc or ""))
    return int(m.group(1)) if m else None


def _symbol_of_label(label: str) -> str:
    """The dotted symbol a node label names: trailing ``()`` and a leading ``.``
    stripped. ``"normalize_id()"`` -> ``"normalize_id"``, ``".resolve()"`` ->
    ``"resolve"``, ``"Foo.bar()"`` -> ``"Foo.bar"``."""
    s = str(label or "").strip()
    if s.endswith("()"):
        s = s[:-2]
    return s.lstrip(".")


def _simple(name: str) -> str:
    """Final dotted component: ``"Foo.bar"`` -> ``"bar"``."""
    return name.rsplit(".", 1)[-1]


def _norm_path(path: object) -> str:
    return str(path or "").replace("\\", "/")


def _basename(path: str) -> str:
    return PurePosixPath(_norm_path(path)).name


def _path_matches(source_file: str, qualifier: str, fold: bool = False) -> bool:
    """Whether ``source_file`` is ``qualifier`` or ends with it on a path
    component boundary, with or without the file extension. ``fold`` compares
    case-insensitively, as Windows paths do."""
    sf = source_file.replace("\\", "/")
    if fold:
        sf, qualifier = sf.casefold(), qualifier.casefold()
    stem = str(PurePosixPath(sf).with_suffix("")) if PurePosixPath(sf).suffix else sf
    return any(
        cand == qualifier or cand.endswith("/" + qualifier) for cand in (sf, stem)
    )


_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")


def _qualifier_path(root: Path, raw: str) -> str:
    """A path qualifier as a root-relative POSIX path for :func:`_path_matches`.

    An absolute path (POSIX, or a Windows drive-letter path) under the graph
    root is made relative to it; symlinks are resolved first, so ``/tmp/x`` and
    ``/private/tmp/x`` agree. Any other path is normalized as given.
    """
    q = raw.replace("\\", "/")
    drive = bool(_DRIVE_RE.match(q))
    if q.startswith("/") or drive:
        if not drive:
            try:
                q = Path(q).resolve().as_posix()
            except (OSError, RuntimeError):
                pass
        bases = {Path(root).as_posix().rstrip("/")}
        try:
            bases.add(Path(root).resolve().as_posix().rstrip("/"))
        except (OSError, RuntimeError):
            pass
        for base in bases:
            # Drive-letter paths compare case-insensitively, as Windows does.
            head, prefix = (q.lower(), base.lower() + "/") if drive else (q, base + "/")
            if head.startswith(prefix):
                q = q[len(prefix):]
                break
    return posixpath.normpath(q).lstrip("/")


def _parse_name(name: str) -> tuple[str | None, str]:
    """Split a ``FILE:NAME`` qualifier. Returns (file_or_None, symbol).

    A single trailing ``:`` qualifier is a file filter (``ids.py:normalize_id``
    or ``ids:normalize_id``). ``Class.method`` carries no colon, so it is left
    whole as the symbol.
    """
    # A Windows drive letter (``C:\\src\\util.py:helper``) is part of FILE: split
    # the rest, then put the drive back.
    drive = ""
    if _DRIVE_RE.match(name):
        drive, name = name[:2], name[2:]
    # Only treat as FILE:NAME when there is exactly one colon and both sides are
    # non-empty; this keeps ``Class.method`` and bare names intact.
    if name.count(":") == 1:
        left, right = name.split(":", 1)
        if left and right:
            return drive + left, right
    return None, drive + name


def resolve(graph: TerseGraph, name: str) -> list[dict]:
    """Every definition node matching ``name``.

    Matching strips a trailing ``()``; supports ``Class.method`` (the label's
    dotted tail must match) and ``FILE:NAME`` (the node's source file basename or
    stem must match ``FILE``; a ``FILE`` with a ``/`` matches the source path or
    its trailing components, so ``a/util.py:helper`` picks one of two
    ``util.py`` files). A bare name matches on the final dotted component
    so ``resolve`` finds both ``resolve()`` and ``Foo.resolve()``.
    """
    file_filter, sym = _parse_name(name)
    sym = _symbol_of_label(sym)
    sym_has_dot = "." in sym
    sym_simple = _simple(sym)
    class_part = sym.rsplit(".", 1)[0] if sym_has_dot else ""

    file_filter_norm = None
    file_filter_path = None
    file_filter_fold = False
    if file_filter:
        ff = file_filter.replace("\\", "/")
        if "/" in ff.strip("/"):
            # A path qualifier: the basename alone cannot tell a/util.py from
            # b/util.py, which is exactly the ambiguity it is meant to settle.
            file_filter_path = _qualifier_path(graph.root, file_filter)
            # A drive-letter path is a Windows path: its casing is not significant.
            file_filter_fold = bool(_DRIVE_RE.match(file_filter))
        else:
            bn = _basename(file_filter)
            file_filter_norm = {bn, bn.rsplit(".", 1)[0]}

    # Class membership for `Class.method` disambiguation. In many languages
    # (notably Python) the method node's label drops the class ("".resolve()""),
    # so the class is only recoverable from the `method` edge class->member.
    class_of: dict[str, str] = {}
    if sym_has_dot:
        for e in graph.links:
            if e.get("relation") == "method":
                cls = graph.nodes.get(graph.edge_src(e), {})
                class_of[graph.edge_tgt(e)] = _symbol_of_label(cls.get("label") or "")

    matches: list[dict] = []
    for node in graph.nodes.values():
        label = node.get("label")
        if not label:
            continue
        if node.get("file_type") in _NON_SYMBOL_FILE_TYPES:
            continue  # prose/evidence node, never a definition
        node_sym = _symbol_of_label(label)
        if not node_sym:
            continue
        if sym_has_dot:
            # Label carries the class (TS/Java style), or the class is recovered
            # from the method edge (Python style, label is ".method").
            label_ok = node_sym == sym or node_sym.endswith("." + sym)
            edge_cls = class_of.get(str(node.get("id")), "")
            edge_ok = (
                _simple(node_sym) == sym_simple
                and edge_cls
                and (edge_cls == class_part or edge_cls.endswith("." + class_part))
            )
            ok = label_ok or edge_ok
        else:
            ok = node_sym == sym or _simple(node_sym) == sym_simple
        if not ok:
            continue
        if file_filter_norm is not None:
            sf = str(node.get("source_file") or "")
            bn = _basename(sf)
            if bn not in file_filter_norm and bn.rsplit(".", 1)[0] not in file_filter_norm:
                continue
        if file_filter_path is not None and not _path_matches(
            str(node.get("source_file") or ""), file_filter_path, file_filter_fold
        ):
            continue
        matches.append(node)

    # Collapse exact duplicate (id) nodes and give a byte-stable order.
    seen: set[str] = set()
    uniq: list[dict] = []
    for n in sorted(matches, key=_node_sort_key):
        nid = str(n.get("id"))
        if nid not in seen:
            seen.add(nid)
            uniq.append(n)
    return uniq


def _node_sort_key(n: dict) -> tuple:
    return (
        str(n.get("source_file") or ""),
        _loc_to_int(n.get("source_location")) or 0,
        str(n.get("label") or ""),
        str(n.get("id") or ""),
    )


def _fmt_def(graph: TerseGraph, node: dict, with_text: bool = True) -> str:
    sf = str(node.get("source_file") or "")
    line = _loc_to_int(node.get("source_location"))
    loc = f"{sf}:{line}" if line else (sf or "(unknown)")
    if with_text and line:
        text = graph.source_line(sf, line)
        if text:
            return f"{loc}  {text}"
    return loc


def _partial_note(graph: TerseGraph, source_file: str) -> "str | None":
    """The partial-extraction warning for ``source_file``, or None.

    A file in this state lost symbols to a syntax-error region, so any
    answer drawn from it (a def, an outline) may be incomplete even
    though it looks authoritative.
    """
    info = graph.partial_files.get(_norm_path(source_file))
    if not info:
        return None
    line = info.get("error_line")
    kept = info.get("symbols_extracted")
    where = f"syntax error at line {line}" if line else "syntax error"
    return (
        f"note: {source_file} was partially extracted ({where}; "
        f"{kept} symbol(s) kept) — its symbols may be missing from this graph"
    )


def _not_found(out, name: str) -> int:
    file_filter, sym = _parse_name(name)
    sym = _symbol_of_label(sym)
    print(f"not found: no symbol matching '{name}'", file=out)
    hint_file = file_filter or f"<file>"
    print(
        f"  try `graphify def {sym}`, or `graphify outline {hint_file}` to list "
        f"a file's symbols",
        file=out,
    )
    return EXIT_NOT_FOUND


def _report_ambiguous(out, name: str, nodes: list[dict], graph: TerseGraph) -> int:
    print(
        f"ambiguous: '{name}' matches {len(nodes)} definitions; "
        f"disambiguate with Class.method or FILE:NAME:",
        file=out,
    )
    for n in nodes:
        print(f"  {_fmt_def(graph, n)}", file=out)
    return EXIT_AMBIGUOUS


# ---------------------------------------------------------------------------
# Edge helpers
# ---------------------------------------------------------------------------
def _edge_sites(edge: dict) -> list[tuple[str, int | None]]:
    """Every (file, line) an edge was seen at: its own, then each ``also_seen``."""
    own_file = str(edge.get("source_file") or "")
    sites: list[tuple[str, int | None]] = []
    seen: set[tuple[str, int | None]] = set()

    def add(f: str, ln: int | None):
        key = (_norm_path(f), ln)
        if key not in seen:
            seen.add(key)
            sites.append(key)

    add(own_file, _loc_to_int(edge.get("source_location")))
    also = edge.get("also_seen")
    if isinstance(also, list):
        for ev in also:
            if not isinstance(ev, dict):
                continue
            f = str(ev.get("source_file") or own_file)
            add(f, _loc_to_int(ev.get("source_location")))
    return sites


# ---------------------------------------------------------------------------
# rg cross-check
# ---------------------------------------------------------------------------
def _run_rg(
    symbol: str, root: Path, glob: "str | tuple[str, ...] | None"
) -> "list[tuple[str, int, str]] | None":
    """Run ``rg`` for ``symbol(`` under ``root``. Returns (file, line, text) hits
    relative to ``root``, or ``None`` when ``rg`` is unavailable/unusable."""
    if shutil.which("rg") is None:
        return None
    pattern = r"\b" + re.escape(symbol) + r"\s*\("
    cmd = ["rg", "--no-heading", "-n", "--null", "--no-messages"]
    for g in (glob,) if isinstance(glob, str) else (glob or ()):
        cmd += ["-g", g]
    cmd += ["--", pattern, "."]
    try:
        proc = subprocess.run(
            cmd,
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    # rg exits 1 when there are no matches (not an error); 2 is a real failure.
    if proc.returncode not in (0, 1):
        return None
    hits: list[tuple[str, int, str]] = []
    out = proc.stdout
    pos = 0
    end = len(out)
    while pos < end:
        nul = out.find("\0", pos)
        if nul == -1:
            if out[pos:].strip("\r\n"):
                return None
            break
        path = out[pos:nul]
        if not path:
            return None
        nl = out.find("\n", nul + 1)
        if nl == -1:
            rest = out[nul + 1:]
            pos = end
        else:
            rest = out[nul + 1:nl]
            pos = nl + 1
        lineno, sep, text = rest.rstrip("\r").partition(":")
        if not sep or not (lineno.isascii() and lineno.isdigit()):
            return None
        hits.append((_norm_path(path).removeprefix("./"), int(lineno), text.strip()))
    return hits


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------
def cmd_def(graph: TerseGraph, name: str, out, err) -> int:
    nodes = resolve(graph, name)
    if not nodes:
        code = _not_found(err, name)
        if graph.partial_files:
            print(
                f"note: this graph has {len(graph.partial_files)} partially "
                "extracted file(s); the symbol may be among their missing "
                "symbols",
                file=err,
            )
        return code
    # def LISTS every definition (ambiguity is the answer here, not a refusal).
    noted: set[str] = set()
    for n in nodes:
        print(_fmt_def(graph, n), file=out)
        sf = str(n.get("source_file") or "")
        if sf and sf not in noted:
            note = _partial_note(graph, sf)
            if note:
                print(note, file=err)
                noted.add(sf)
    return EXIT_OK


def _resolve_one(graph: TerseGraph, name: str, out, err) -> "dict | int":
    nodes = resolve(graph, name)
    if not nodes:
        return _not_found(err, name)
    if len(nodes) > 1:
        return _report_ambiguous(err, name, nodes, graph)
    return nodes[0]


def _caller_rows(
    graph: TerseGraph, target_id: str
) -> list[tuple[str, int | None, str, str]]:
    """(file, line, caller_label, caller_id) for every call site into ``target_id``."""
    rows: list[tuple[str, int | None, str, str]] = []
    seen: set[tuple[str, int | None, str, str]] = set()
    for e in graph.links:
        if e.get("relation") not in CALL_RELATIONS:
            continue
        if graph.edge_tgt(e) == target_id:
            caller_id = graph.edge_src(e)
            sites = _edge_sites(e)
        elif e.get("reverse_call") and graph.edge_src(e) == target_id:
            # The target is called through the reverse-direction leg the
            # undirected build dropped (#5944). The stamp carries the dropped
            # leg's call site; fall back to the caller's definition if absent.
            caller_id = graph.edge_tgt(e)
            stamp = e.get("reverse_call")
            sites = (
                [s for s in _edge_sites(stamp) if s[0]]
                if isinstance(stamp, dict)
                else []
            )
            if not sites:
                # Older stamps without site info: point at the caller's
                # definition rather than a misleading kept-leg site.
                caller_node = graph.nodes.get(caller_id, {})
                sites = [(
                    str(caller_node.get("source_file") or ""),
                    _loc_to_int(caller_node.get("source_location")),
                )]
        else:
            continue
        caller = graph.nodes.get(caller_id, {})
        caller_label = str(caller.get("label") or caller_id)
        for f, ln in sites:
            key = (f, ln, caller_label, caller_id)
            if key not in seen:
                seen.add(key)
                rows.append(key)
    rows.sort(key=lambda r: (r[0], r[1] or 0, r[2], r[3]))
    return rows


def cmd_callers(graph: TerseGraph, name: str, depth: int, out, err) -> int:
    node = _resolve_one(graph, name, out, err)
    if isinstance(node, int):
        return node
    target_id = str(node["id"])

    # Collect graph call sites for the primary target (for the rg reconciliation)
    # and print the caller tree to the requested depth.
    graph_sites: set[tuple[str, int]] = set()
    visited: set[str] = {target_id}

    def walk(tid: str, level: int):
        rows = _caller_rows(graph, tid)
        for f, ln, caller_label, caller_id in rows:
            loc = f"{f}:{ln}" if ln else f
            print(f"{'  ' * level}{loc}  {caller_label}", file=out)
            if level == 0 and ln:
                graph_sites.add((f, ln))
            if level + 1 < depth and caller_id not in visited:
                visited.add(caller_id)
                walk(caller_id, level + 1)

    walk(target_id, 0)

    # rg cross-check over the target's language (non-optional: the graph
    # under-reports callers). Exclude the call sites the graph already has and the
    # definition lines themselves; whatever remains is a graph miss.
    sym = _symbol_of_label(_parse_name(name)[1])
    sym_simple = _simple(sym)
    target_sf = str(node.get("source_file") or "")
    ext = PurePosixPath(target_sf.replace("\\", "/")).suffix
    glob = _EXT_TO_GLOB.get(ext)
    hits = _run_rg(sym_simple, graph.root, glob)
    if hits is None:
        print(
            "note: rg cross-check skipped (ripgrep not installed); "
            "graph callers may under-report",
            file=out,
        )
        return EXIT_OK

    def_sites = {
        (_norm_path(n.get("source_file")), _loc_to_int(n.get("source_location")))
        for n in resolve(graph, name)
    }
    misses: list[tuple[str, int, str]] = []
    for f, ln, text in hits:
        if (f, ln) in graph_sites or (f, ln) in def_sites:
            continue
        # Skip the definition keyword line even if the node had no recorded line.
        if re.match(r"\s*(def|func|function|fn|public|private|static).*\b"
                    + re.escape(sym_simple) + r"\s*\(", text):
            continue
        misses.append((f, ln, text))
    if not misses:
        print("rg agrees", file=out)
    else:
        print(
            f"rg found {len(misses)} call line(s) the graph has no edge for "
            f"(graph-miss):",
            file=out,
        )
        for f, ln, text in sorted(misses, key=lambda r: (r[0], r[1])):
            print(f"  {f}:{ln}  {text}", file=out)
    return EXIT_OK


def cmd_callees(graph: TerseGraph, name: str, out, err) -> int:
    node = _resolve_one(graph, name, out, err)
    if isinstance(node, int):
        return node
    source_id = str(node["id"])
    rows: list[tuple[str, int | None, str]] = []
    seen: set[tuple[str, int | None, str]] = set()
    for e in graph.links:
        if e.get("relation") not in CALL_RELATIONS:
            continue
        if graph.edge_src(e) == source_id:
            callee_id = graph.edge_tgt(e)
            sites = _edge_sites(e)
        elif e.get("reverse_call") and graph.edge_tgt(e) == source_id:
            # The source's own call into the surviving edge's source was the
            # reverse-direction duplicate the undirected build dropped
            # (#5944); the stamp carries the dropped leg's call site.
            callee_id = graph.edge_src(e)
            stamp = e.get("reverse_call")
            sites = (
                [s for s in _edge_sites(stamp) if s[0]]
                if isinstance(stamp, dict)
                else []
            )
            if not sites:
                callee_node = graph.nodes.get(callee_id, {})
                sites = [(
                    str(callee_node.get("source_file") or ""),
                    _loc_to_int(callee_node.get("source_location")),
                )]
        else:
            continue
        callee = graph.nodes.get(callee_id, {})
        callee_label = str(callee.get("label") or callee_id)
        for f, ln in sites:
            key = (f, ln, callee_label)
            if key not in seen:
                seen.add(key)
                rows.append(key)
    if not rows:
        print(f"no callees recorded for {node.get('label')}", file=out)
        return EXIT_OK
    for f, ln, callee_label in sorted(rows, key=lambda r: (r[0], r[1] or 0, r[2])):
        loc = f"{f}:{ln}" if ln else f
        print(f"{loc}  {callee_label}", file=out)
    return EXIT_OK


def cmd_chain(graph: TerseGraph, from_name: str, to_name: str, out, err) -> int:
    from collections import deque

    starts = resolve(graph, from_name)
    goals = resolve(graph, to_name)
    if not starts:
        return _not_found(err, from_name)
    if not goals:
        return _not_found(err, to_name)
    goal_ids = {str(n["id"]) for n in goals}
    start_ids = {str(n["id"]) for n in starts}

    # Adjacency over directed call edges, keeping the edge for later rendering.
    adj: dict[str, list[tuple[str, dict]]] = {}
    for e in graph.links:
        if e.get("relation") not in CALL_RELATIONS:
            continue
        adj.setdefault(graph.edge_src(e), []).append((graph.edge_tgt(e), e))
        if e.get("reverse_call"):
            # A mutual call keeps one stored edge; the dropped leg runs the
            # other way (#5944).
            adj.setdefault(graph.edge_tgt(e), []).append((graph.edge_src(e), e))

    # Multi-source BFS from every start definition to the nearest goal.
    prev: dict[str, tuple[str, dict]] = {}
    q: deque[str] = deque()
    seen: set[str] = set()
    for sid in sorted(start_ids):
        seen.add(sid)
        q.append(sid)
    found: str | None = None
    # The edge that closes a cycle back onto a start that is also a goal
    # (`chain f f` for a recursive f, or f -> g -> f): the start is already
    # `seen`, so the plain BFS step below would never reach it again.
    closing: "tuple[str, dict] | None" = None
    while q:
        cur = q.popleft()
        if cur in goal_ids and cur not in start_ids:
            found = cur
            break
        for nxt, edge in sorted(adj.get(cur, []), key=lambda t: t[0]):
            if nxt in start_ids and nxt in goal_ids:
                found, closing = nxt, (cur, edge)
                break
            if nxt not in seen:
                seen.add(nxt)
                prev[nxt] = (cur, edge)
                q.append(nxt)
                if nxt in goal_ids:
                    found = nxt
                    break
        if found:
            break

    if found is None:
        print(
            f"no call path from '{from_name}' to '{to_name}'", file=out
        )
        return EXIT_OK
    # Reconstruct the traversed hops, keeping direction: a hop across a
    # mutual-call stamp runs opposite to the stored edge (#5944).
    hops: list[tuple[str, str, dict]] = []
    cur = found
    if closing is not None:
        cur, last_edge = closing
        hops.append((cur, found, last_edge))
    while cur in prev:
        parent, edge = prev[cur]
        hops.append((parent, cur, edge))
        cur = parent
    hops.reverse()
    for frm, to, e in hops:
        src_label = graph.nodes.get(frm, {}).get("label", frm)
        tgt_label = graph.nodes.get(to, {}).get("label", to)
        f = str(e.get("source_file") or "")
        ln = _loc_to_int(e.get("source_location"))
        stamp = e.get("reverse_call")
        if (
            stamp
            and frm == graph.edge_tgt(e)
            and to == graph.edge_src(e)
            and isinstance(stamp, dict)
            and isinstance(stamp.get("source_file"), str)
        ):
            # Reverse hop: show the dropped leg's call site, not the kept
            # edge's (which describes the opposite call).
            f = str(stamp["source_file"])
            ln = _loc_to_int(stamp.get("source_location"))
        loc = f"{f}:{ln}" if ln else (f or "?")
        text = graph.source_line(f, ln)
        tail = f"  {text}" if text else ""
        print(f"{loc}  {src_label} -> {tgt_label}{tail}", file=out)
    return EXIT_OK


_MODULE_NAME_RE = re.compile(r"[A-Za-z_][\w]*(?:\.[A-Za-z_][\w]*)*")


def _module_file_ids(graph: TerseGraph, target: str) -> set[str]:
    """Nodes of the file a dotted module name (``pkg.store``, ``com.acme.Util``)
    names: ``pkg/store.<ext>`` or the package's ``pkg/store/__init__.<ext>``,
    matched on whole path components from the end of ``source_file``."""
    if not _MODULE_NAME_RE.fullmatch(target):
        return set()
    mod = target.replace(".", "/")
    ids: set[str] = set()
    for nid, n in graph.nodes.items():
        sf = str(n.get("source_file") or "").replace("\\", "/")
        p = PurePosixPath(sf)
        stem = str(p.with_suffix("")) if p.suffix else sf
        if p.stem == "__init__":
            stem = str(p.parent)
        if stem == mod or stem.endswith("/" + mod):
            ids.add(nid)
    return ids


def cmd_importers(graph: TerseGraph, target: str, out, err) -> int:
    # Match the imported file/module node(s). A node of a source file matches by
    # that file's name or stem (`store`, `store.py`, `foo.test` for foo.test.ts),
    # never by its own label: a class or Markdown heading named
    # `store` elsewhere is not the module `store.py`, and matching it reported
    # that other file's importers. A node with no source_file (an external or
    # unresolved module such as `react`) matches by label, and any node by id.
    bn = _basename(target)
    wanted = {target, bn, bn.rsplit(".", 1)[0]}
    # A file named exactly like the target wins over files that only have it as
    # their stem (`config.py` is not config.py.json).
    target_ids: set[str] = set()
    exact_ids: set[str] = set()
    stem_ids: set[str] = set()
    # A path target (`web/x/index.ts`) matches only nodes of that file: by
    # basename, it would also pull in every other index.ts and report its
    # importers as this file's (#5824). Absolute and drive-letter paths under
    # the graph root are made root-relative; a drive-letter path ignores case.
    path_target = "/" in target.replace("\\", "/").strip("/")
    if path_target:
        target_path = _qualifier_path(graph.root, target)
        fold = bool(_DRIVE_RE.match(target))
        exact_ids = {
            nid for nid, n in graph.nodes.items()
            if _path_matches(str(n.get("source_file") or ""), target_path, fold)
        }
    for nid, n in graph.nodes.items():
        label = str(n.get("label") or "")
        sf = str(n.get("source_file") or "")
        # An exact id, or the label of a node with no source_file (an external
        # module, including scoped ones such as `@angular/core`), always counts;
        # a path target only replaces the matching of source files.
        if nid == target:
            target_ids.add(nid)
        elif sf:
            if path_target:
                continue
            bsf = _basename(sf)
            if bsf == bn:
                exact_ids.add(nid)
            elif bsf.rsplit(".", 1)[0] == bn:
                stem_ids.add(nid)
        elif {label, label.rsplit(".", 1)[0]} & wanted:
            target_ids.add(nid)
    target_ids |= exact_ids or stem_ids
    if not target_ids:
        target_ids = _module_file_ids(graph, target)
    if not target_ids:
        print(f"not found: no file or module matching '{target}'", file=err)
        return EXIT_NOT_FOUND
    rows: list[tuple[str, int | None, str]] = []
    seen: set[tuple[str, int | None]] = set()
    for e in graph.links:
        if e.get("relation") not in IMPORT_RELATIONS:
            continue
        if graph.edge_tgt(e) not in target_ids:
            continue
        importer = graph.nodes.get(graph.edge_src(e), {})
        imp_file = str(importer.get("source_file") or e.get("source_file") or "")
        for f, ln in _edge_sites(e):
            ff = f or imp_file
            if (ff, ln) not in seen:
                seen.add((ff, ln))
                rows.append((ff, ln, imp_file))
    if not rows:
        print(f"no importers recorded for '{target}'", file=out)
        return EXIT_OK
    for f, ln, _imp in sorted(rows, key=lambda r: (r[0], r[1] or 0)):
        print(f"{f}:{ln}" if ln else f, file=out)
    return EXIT_OK


def cmd_tests(graph: TerseGraph, name: str, out, err) -> int:
    from graphify.paths import _is_test_path

    # Like callers/callees, fail closed on an ambiguous name: merging the tests
    # of every same-named definition would report tests of unrelated code as
    # exercising this one.
    node = _resolve_one(graph, name, out, err)
    if isinstance(node, int):
        return node
    target_ids = {str(node["id"])}
    # Tests exercise a type through its members far more often than through
    # the type node itself: a Kotlin test in the same package calls
    # `SelectionReport.render(...)`, and that calls edge targets the
    # `.render()` member node, not `SelectionReport` — so a class with a
    # thorough test suite reported "no tests found". Expand the target set
    # with the members hung off this node (`method` edges, plus `contains`
    # where a language emits membership that way) so member calls count.
    # The expansion walks member edges transitively (bounded): a method of
    # a nested class hangs two or more edges away, and a one-level walk
    # silently dropped its tests. It never starts from a file node: a file
    # `contains` every symbol it declares, so expanding one would report
    # tests of unrelated symbols as exercising the file.
    from graphify.build import _is_file_node_label

    if not _is_file_node_label(node.get("label"), node.get("source_file")):
        frontier = {str(node["id"])}
        for _ in range(_MEMBER_EXPANSION_DEPTH):
            nxt = {
                graph.edge_tgt(e)
                for e in graph.links
                if graph.edge_src(e) in frontier
                and e.get("relation") in ("method", "contains")
            } - target_ids
            if not nxt:
                break
            target_ids |= nxt
            frontier = nxt
    rows: list[tuple[str, int | None, str]] = []
    seen: set[tuple[str, int | None, str]] = set()
    for e in graph.links:
        if e.get("relation") not in CALL_RELATIONS:
            continue
        if graph.edge_tgt(e) not in target_ids:
            continue
        caller = graph.nodes.get(graph.edge_src(e), {})
        caller_label = str(caller.get("label") or graph.edge_src(e))
        for f, ln in _edge_sites(e):
            caller_file = f or str(caller.get("source_file") or "")
            if not _is_test_path(caller_file):
                continue
            key = (caller_file, ln, caller_label)
            if key not in seen:
                seen.add(key)
                rows.append(key)
    if not rows:
        print(f"no tests found exercising {node.get('label')}", file=out)
        return EXIT_OK
    for f, ln, caller_label in sorted(rows, key=lambda r: (r[0], r[1] or 0, r[2])):
        loc = f"{f}:{ln}" if ln else f
        print(f"{loc}  {caller_label}", file=out)
    return EXIT_OK


def cmd_outline(graph: TerseGraph, target: str, out, err) -> int:
    bn = _basename(target)
    # The target names a FILE, so match it against each node's source_file only.
    # Matching node labels too pulled in every file holding a symbol or Markdown
    # heading that happens to be named like the target (`# config` in a doc for
    # `outline config.py`), and could miss the file itself (`outline config`).
    # A file named exactly like the target wins (`config.py` is not
    # config.py.json); only when there is none does the target stand for a stem
    # (`config` -> config.py, `foo.test` -> foo.test.ts).
    exact: set[str] = set()
    by_stem: set[str] = set()
    # A path target names one file: match it by path, not basename (#5824).
    path_target = "/" in target.replace("\\", "/").strip("/")
    target_path = _qualifier_path(graph.root, target) if path_target else ""
    fold = bool(_DRIVE_RE.match(target))
    for n in graph.nodes.values():
        sf = str(n.get("source_file") or "")
        bsf = _basename(sf)
        if not sf:
            continue
        if path_target:
            if _path_matches(sf, target_path, fold):
                exact.add(sf)
        elif bsf == bn:
            exact.add(sf)
        elif bsf.rsplit(".", 1)[0] == bn:
            by_stem.add(sf)
    source_files = exact or by_stem
    if not source_files:
        print(f"not found: no file matching '{target}'", file=err)
        return EXIT_NOT_FOUND

    # Symbols: nodes whose source_file is one of the target files, excluding the
    # file node itself (its label is the basename).
    rows: list[tuple[int, str, str]] = []
    seen: set[str] = set()
    for n in graph.nodes.values():
        sf = str(n.get("source_file") or "")
        if sf not in source_files:
            continue
        if n.get("file_type") in _NON_SYMBOL_FILE_TYPES:
            continue  # prose/evidence node, not a symbol
        label = str(n.get("label") or "")
        sf_posix = sf.replace("\\", "/")
        # The file node, not a symbol: its label is the basename, or the path
        # (or a trailing part of it) when the build disambiguated same-named files.
        if label in (_basename(sf), sf_posix) or sf_posix.endswith("/" + label):
            continue
        line = _loc_to_int(n.get("source_location")) or 0
        nid = str(n.get("id"))
        if nid in seen:
            continue
        seen.add(nid)
        rows.append((line, sf, label))
    if not rows:
        print(f"no symbols recorded for '{target}'", file=out)
    else:
        for line, sf, label in sorted(rows, key=lambda r: (r[1], r[0], r[2])):
            loc = f"{sf}:{line}" if line else sf
            print(f"{loc}  {label}", file=out)
    for sf in sorted(source_files):
        note = _partial_note(graph, sf)
        if note:
            print(note, file=err)
    return EXIT_OK


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------
def _pop_graph_flag(args: list[str]) -> tuple[list[str], str]:
    """Strip ``--graph PATH`` / ``--graph=PATH`` from ``args``; return (rest, path)."""
    from graphify.paths import default_graph_json

    graph_path = default_graph_json()
    rest: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--graph" and i + 1 < len(args):
            graph_path = args[i + 1]
            i += 2
        elif a.startswith("--graph="):
            graph_path = a.split("=", 1)[1]
            i += 1
        else:
            rest.append(a)
            i += 1
    return rest, graph_path


_USAGE = {
    "def": 'Usage: graphify def NAME [--graph path]',
    "callers": "Usage: graphify callers NAME [--depth N] [--graph path]",
    "callees": "Usage: graphify callees NAME [--graph path]",
    "chain": "Usage: graphify chain FROM TO [--graph path]",
    "importers": "Usage: graphify importers FILE_OR_MODULE [--graph path]",
    "tests": "Usage: graphify tests NAME [--graph path]",
    "outline": "Usage: graphify outline FILE [--graph path]",
}


def dispatch_terse(cmd: str, argv: list[str], out=None, err=None) -> int:
    """Run a terse subcommand. ``argv`` is the args after the command name
    (i.e. ``sys.argv[2:]``). Returns an exit code; never calls ``sys.exit``."""
    out = out if out is not None else sys.stdout
    err = err if err is not None else sys.stderr
    usage = _USAGE.get(cmd, "")

    # --depth is only meaningful for callers; pull it before the graph flag.
    depth = 1
    args = list(argv)
    if cmd == "callers":
        rest: list[str] = []
        i = 0
        while i < len(args):
            a = args[i]
            if a == "--depth" and i + 1 < len(args):
                try:
                    depth = int(args[i + 1])
                except ValueError:
                    print("error: --depth must be an integer", file=err)
                    return 1
                i += 2
            elif a.startswith("--depth="):
                try:
                    depth = int(a.split("=", 1)[1])
                except ValueError:
                    print("error: --depth must be an integer", file=err)
                    return 1
                i += 1
            else:
                rest.append(a)
                i += 1
        args = rest
        if depth < 1:
            print("error: --depth must be >= 1", file=err)
            return 1

    args, graph_path = _pop_graph_flag(args)

    # Arity check.
    need = 2 if cmd == "chain" else 1
    positionals = [a for a in args if not a.startswith("-")]
    if len(positionals) < need:
        print(usage, file=err)
        return 1

    loaded = load_graph(graph_path)
    if isinstance(loaded, tuple):
        print(loaded[1], file=err)
        return 1
    graph = loaded

    if cmd == "def":
        return cmd_def(graph, positionals[0], out, err)
    if cmd == "callers":
        return cmd_callers(graph, positionals[0], depth, out, err)
    if cmd == "callees":
        return cmd_callees(graph, positionals[0], out, err)
    if cmd == "chain":
        return cmd_chain(graph, positionals[0], positionals[1], out, err)
    if cmd == "importers":
        return cmd_importers(graph, positionals[0], out, err)
    if cmd == "tests":
        return cmd_tests(graph, positionals[0], out, err)
    if cmd == "outline":
        return cmd_outline(graph, positionals[0], out, err)
    print(f"error: unknown terse command '{cmd}'", file=err)
    return 1
