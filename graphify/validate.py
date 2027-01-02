# validate extraction JSON against the graphify schema before graph assembly
from __future__ import annotations

VALID_FILE_TYPES = {"code", "document", "paper", "image", "rationale", "concept"}
VALID_CONFIDENCES = {"EXTRACTED", "INFERRED", "AMBIGUOUS"}
REQUIRED_NODE_FIELDS = {"id", "label", "file_type", "source_file"}
REQUIRED_EDGE_FIELDS = {"source", "target", "relation", "confidence", "source_file"}


def validate_extraction(data: dict) -> list[str]:
    """
    Validate an extraction JSON dict against the graphify schema.
    Returns a list of error strings - empty list means valid.
    """
    if not isinstance(data, dict):
        return ["Extraction must be a JSON object"]

    errors: list[str] = []

    # Collected during the node pass so the edge pass can reuse it. Only
    # hashable ids land here; a non-hashable id (e.g. a list emitted by a
    # malformed LLM extraction) is reported as an error rather than crashing
    # the validator on set construction.
    node_ids: set[str] = set()

    # Nodes
    if "nodes" not in data:
        errors.append("Missing required key 'nodes'")
    elif not isinstance(data["nodes"], list):
        errors.append("'nodes' must be a list")
    else:
        for i, node in enumerate(data["nodes"]):
            if not isinstance(node, dict):
                errors.append(f"Node {i} must be an object")
                continue
            if not REQUIRED_NODE_FIELDS.issubset(node):
                for field in REQUIRED_NODE_FIELDS:
                    if field not in node:
                        errors.append(f"Node {i} (id={node.get('id', '?')!r}) missing required field '{field}'")
            if "id" in node:
                nid = node["id"]
                if isinstance(nid, str):
                    node_ids.add(nid)
                else:
                    try:
                        hash(nid)
                    except TypeError:
                        errors.append(
                            f"Node {i} has non-hashable id {nid!r} - id must be a string"
                        )
                    else:
                        errors.append(f"Node {i} id must be a string")
            if not isinstance(node.get("label", ""), str):
                errors.append(f"Node {i} label must be a string")
            if not isinstance(node.get("source_file", ""), str):
                errors.append(f"Node {i} source_file must be a string")
            if "file_type" in node:
                ft = node["file_type"]
                if not isinstance(ft, str) or ft not in VALID_FILE_TYPES:
                    errors.append(
                        f"Node {i} (id={node.get('id', '?')!r}) has invalid file_type "
                        f"'{ft}' - must be one of {sorted(VALID_FILE_TYPES)}"
                    )

    # Edges - accept "links" (NetworkX <= 3.1) as fallback for "edges"
    edge_list = data.get("edges") if "edges" in data else data.get("links")
    if edge_list is None:
        errors.append("Missing required key 'edges'")
    elif not isinstance(edge_list, list):
        errors.append("'edges' must be a list")
    else:
        for i, edge in enumerate(edge_list):
            if not isinstance(edge, dict):
                errors.append(f"Edge {i} must be an object")
                continue
            if not REQUIRED_EDGE_FIELDS.issubset(edge):
                for field in REQUIRED_EDGE_FIELDS:
                    if field not in edge:
                        errors.append(f"Edge {i} missing required field '{field}'")
            if "confidence" in edge:
                conf = edge["confidence"]
                if not isinstance(conf, str) or conf not in VALID_CONFIDENCES:
                    errors.append(
                        f"Edge {i} has invalid confidence '{conf}' "
                        f"- must be one of {sorted(VALID_CONFIDENCES)}"
                    )
            if not isinstance(edge.get("relation", ""), str):
                errors.append(f"Edge {i} relation must be a string")
            if not isinstance(edge.get("source_file", ""), str):
                errors.append(f"Edge {i} source_file must be a string")
            for endpoint in ("source", "target"):
                if endpoint not in edge:
                    continue
                val = edge[endpoint]
                if isinstance(val, str):
                    if node_ids and val not in node_ids:
                        errors.append(f"Edge {i} {endpoint} '{val}' does not match any node id")
                    continue
                try:
                    hash(val)
                except TypeError:
                    errors.append(
                        f"Edge {i} {endpoint} {val!r} is non-hashable - must be a string"
                    )
                    continue
                errors.append(f"Edge {i} {endpoint} must be a string")

    return errors


def assert_valid(data: dict) -> None:
    """Raise ValueError with all errors if extraction is invalid."""
    errors = validate_extraction(data)
    if errors:
        msg = f"Extraction JSON has {len(errors)} error(s):\n" + "\n".join(f"  • {e}" for e in errors)
        raise ValueError(msg)
