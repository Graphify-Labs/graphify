"""SAS extractor (tree-sitter).

Extracts data steps, proc steps, and %macro definitions from a .sas file,
plus calls edges from %macro call sites to macros defined in the same file.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from graphify.extractors.base import _file_stem, _make_id, _read_source_bytes, _read_text


class _SasGraphBuilder:
    """Accumulates deduplicated nodes and edges for a single SAS file."""

    def __init__(self, path: Path) -> None:
        self.stem = _file_stem(path)
        self.str_path = str(path)
        self.file_nid = _make_id(self.str_path)
        self.nodes: list[dict] = []
        self.edges: list[dict] = []
        self._nodes_by_id: dict[str, dict] = {}
        self._seen_edges: set[tuple[str, str, str]] = set()
        self.add_node(self.file_nid, path.name, 1)

    def add_node(self, nid: str, label: str, line: int) -> dict:
        existing = self._nodes_by_id.get(nid)
        if existing is None:
            node = {
                "id": nid,
                "label": label,
                "file_type": "code",
                "source_file": self.str_path,
                "source_location": f"L{line}",
            }
            self._nodes_by_id[nid] = node
            self.nodes.append(node)
            return node
        return existing

    def add_edge(
        self,
        src: str,
        tgt: str,
        relation: str,
        line: int,
        context: str | None = None,
    ) -> None:
        key = (src, tgt, relation)
        if key in self._seen_edges:
            return
        self._seen_edges.add(key)
        edge = {
            "source": src,
            "target": tgt,
            "relation": relation,
            "confidence": "EXTRACTED",
            "source_file": self.str_path,
            "source_location": f"L{line}",
            "weight": 1.0,
        }
        if context:
            edge["context"] = context
        self.edges.append(edge)

    def add_macro(self, nid: str, name: str, line: int) -> None:
        label = f"%{name}"
        location = f"L{line}"
        existing = self._nodes_by_id.get(nid)
        if existing is None:
            self.add_node(nid, label, line)
        else:
            definitions = existing.setdefault(
                "definitions",
                [{"label": existing["label"], "source_location": existing["source_location"]}],
            )
            entry = {"label": label, "source_location": location}
            if entry not in definitions:
                definitions.append(entry)
            locations = existing.setdefault("source_locations", [existing["source_location"]])
            if location not in locations:
                locations.append(location)
            if label != existing["label"]:
                aliases = existing.setdefault("aliases", [])
                if label not in aliases:
                    aliases.append(label)
        self.add_edge(self.file_nid, nid, "defines", line, context="macro")

    def add_step(self, kind: str, label: str, node: Any) -> str:
        # Row/column stays stable across LF and CRLF checkouts while keeping
        # same-line steps distinct, like the C# scope IDs in the engine.
        row, column = node.start_point
        line = row + 1
        nid = _make_id(self.stem, kind, f"{row}:{column}")
        self.add_node(nid, label, line)
        self.add_edge(self.file_nid, nid, "defines", line, context=f"{kind}_step")
        return nid


def _child_text(node: Any, source: bytes, child_types: tuple[str, ...]) -> str | None:
    for child in node.children:
        if child.type in child_types:
            return _read_text(child, source).strip()
    return None


def _step_label(node: Any, source: bytes, default: str) -> str:
    text = _child_text(node, source, ("data_step_header", "proc_step_header"))
    # Strip the trailing `;` so the label reads `data work.customers`.
    return text.rstrip(";").strip() if text else default


def _parse_sas(path: Path) -> tuple[Any, bytes] | dict:
    """Parse a .sas file using the optional tree-sitter-sas grammar."""
    try:
        import tree_sitter_sas as tssas
        from tree_sitter import Language, Parser
    except ImportError as e:
        import importlib.util

        # Distinguish a genuinely-absent grammar from an installed-but-broken
        # one (e.g. a C extension built for a different Python ABI, #2602) so
        # the #1745 warning does not send the user to a no-op install.
        if importlib.util.find_spec("tree_sitter_sas") is None:
            return {"nodes": [], "edges": [], "error": "tree_sitter_sas not installed"}
        return {
            "nodes": [],
            "edges": [],
            "error": f"tree_sitter_sas is installed but failed to load: {e}",
        }

    try:
        parser = Parser(Language(tssas.language()))
        source = _read_source_bytes(path)
        return parser.parse(source).root_node, source
    except Exception as e:
        return {"nodes": [], "edges": [], "error": str(e)}


def _collect_macro_defs(root: Any, source: bytes, stem: str) -> dict[str, str]:
    """Collect macro definitions case-insensitively (per SAS semantics)."""
    macro_defs: dict[str, str] = {}
    for node in root.children:
        if node.type == "macro_definition":
            name = _child_text(node, source, ("macro_name",))
            if name:
                folded = name.casefold()
                macro_defs.setdefault(folded, _make_id(stem, folded))
    return macro_defs


def _emit_macro_calls(
    node: Any,
    source: bytes,
    macro_defs: dict[str, str],
    builder: _SasGraphBuilder,
    caller_nid: str | None = None,
) -> None:
    """Emit calls edges for macro call statements anywhere in the subtree."""
    source_nid = caller_nid or builder.file_nid
    stack = [node]
    while stack:
        current = stack.pop()
        if current.type == "macro_call_statement":
            name = _child_text(current, source, ("macro_name",))
            nid = macro_defs.get(name.casefold()) if name else None
            if nid:
                builder.add_edge(
                    source_nid,
                    nid,
                    "calls",
                    current.start_point.row + 1,
                    context="call",
                )
        stack.extend(current.children)


def _visit_top_level_node(
    node: Any,
    source: bytes,
    macro_defs: dict[str, str],
    builder: _SasGraphBuilder,
) -> None:
    caller_nid: str | None = None
    if node.type == "macro_definition":
        name = _child_text(node, source, ("macro_name",))
        if not name:
            return
        caller_nid = macro_defs[name.casefold()]
        builder.add_macro(caller_nid, name, node.start_point.row + 1)
    elif node.type in ("data_step", "proc_step"):
        kind = "data" if node.type == "data_step" else "proc"
        caller_nid = builder.add_step(kind, _step_label(node, source, kind), node)
    _emit_macro_calls(node, source, macro_defs, builder, caller_nid=caller_nid)


def _collect_sas_graph(root: Any, source: bytes, path: Path) -> dict:
    """Build nodes and edges from a parsed SAS syntax tree."""
    builder = _SasGraphBuilder(path)
    macro_defs = _collect_macro_defs(root, source, builder.stem)
    for node in root.children:
        _visit_top_level_node(node, source, macro_defs, builder)
    return {"nodes": builder.nodes, "edges": builder.edges}


def extract_sas(path: Path) -> dict:
    """Extract data/proc steps and macro definitions from a .sas file."""
    parsed = _parse_sas(path)
    if isinstance(parsed, dict):
        return parsed
    root, source = parsed
    return _collect_sas_graph(root, source, path)
