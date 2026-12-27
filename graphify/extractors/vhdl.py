"""Source-backed VHDL design units; no elaboration or cross-file binding."""
from __future__ import annotations

import hashlib
from pathlib import Path

from tree_sitter import Node

from graphify.extractors.base import _make_id, _read_source_bytes, _read_text


_UNIT_KINDS = {
    "entity_declaration": "entity",
    "architecture_body": "architecture",
    "package_declaration": "package",
    "package_body": "package_body",
}


def _name_key(name: str) -> str:
    return name if name.startswith("\\") else name.casefold()


def extract_vhdl(path: Path) -> dict:
    try:
        from tree_sitter_language_pack import get_parser
    except ImportError:
        return {"nodes": [], "edges": [], "error": "tree-sitter-language-pack not installed"}

    try:
        parser = get_parser("vhdl")
    except Exception as exc:
        return {"nodes": [], "edges": [], "error": f"VHDL grammar failed to load: {exc}"}

    try:
        source = _read_source_bytes(path)
    except OSError as exc:
        return {"nodes": [], "edges": [], "error": str(exc)}
    root = parser.parse(source).root_node
    if root.has_error:
        return {"nodes": [], "edges": [], "error": "VHDL syntax error; partial extraction discarded"}

    source_file = str(path)
    file_id = _make_id(source_file)
    nodes = [{
        "id": file_id, "label": path.name, "file_type": "code",
        "source_file": source_file, "source_location": "L1", "confidence_score": 1.0,
    }]
    edges: list[dict] = []
    entities: dict[str, list[str]] = {}
    architectures: list[tuple[str, str, str]] = []

    def edge(source_id: str, target_id: str, relation: str, location: str) -> None:
        edges.append({
            "source": source_id, "target": target_id, "relation": relation,
            "confidence": "EXTRACTED", "confidence_score": 1.0, "weight": 1.0,
            "source_file": source_file, "source_location": location,
        })

    def walk(node: Node) -> None:
        kind = _UNIT_KINDS.get(node.type)
        if kind is None:
            for child in node.named_children:
                walk(child)
            return
        name_node = node.child_by_field_name("package" if kind == "package_body" else "name")
        if name_node is None:
            return
        name = _read_text(name_node, source)
        entity_node = node.child_by_field_name("entity") if kind == "architecture" else None
        entity = _read_text(entity_node, source) if entity_node is not None else ""
        identity = f"{kind}:{_name_key(entity)}:{_name_key(name)}"
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
        nid = f"{file_id}_vhdl_{digest}"
        location = f"L{node.start_point[0] + 1}"
        nodes.append({
            "id": nid, "label": f"{name} (body)" if kind == "package_body" else name,
            "file_type": "code", "source_file": source_file,
            "source_location": location, "confidence_score": 1.0,
            "metadata": {"kind": kind, "language": "vhdl"},
        })
        edge(file_id, nid, "defines", location)
        if kind == "entity":
            entities.setdefault(_name_key(name), []).append(nid)
        elif entity_node is not None and entity_node.type in {"simple_name", "extended_simple_name"}:
            architectures.append((nid, _name_key(entity), location))

    walk(root)
    for nid, entity, location in architectures:
        candidates = entities.get(entity, [])
        if len(candidates) == 1:
            edge(nid, candidates[0], "implements", location)
    return {"nodes": nodes, "edges": edges}
