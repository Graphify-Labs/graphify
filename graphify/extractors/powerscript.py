"""PowerBuilder PowerScript extractor for graphify.

Reads the AST produced by ``tree_sitter_powerscript`` (a symbols+calls subset
grammar) and emits graphify's node/edge dicts.

Model
-----
A PowerBuilder export file is ONE object: a window (``.srw``), user object
(``.sru``), menu (``.srm``), global function library (``.srf``), application
(``.sra``) or structure (``.srs``). The file is named after that object, and
the object's ``global type X from Y`` declaration carries its ancestor.

Inside a window/user object, ``type ... within ...`` declarations are the
embedded controls (DataWindow controls, tabs, ...), not independent objects.

Functions, subroutines and events appear at file scope in the export format,
after the type declarations -- they are members of the file's primary object.
``on <object>.<event>`` grammar nodes are system-event handlers and are scoped
to the named object (which may be an embedded control).

Everything PowerScript identifies is case-insensitive; graphify's ``make_id``
casefolds, so ids are naturally case-insensitive while labels keep source case.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterator

from graphify.extractors.base import _file_stem, _make_id, _read_source_bytes

LANGUAGE = "powerscript"

#: Extensions the grammar declares in ``tree-sitter.json`` plus ``.srs``
#: (structure exports use the same declaration syntax).
SUFFIXES = frozenset({".srw", ".sru", ".srf", ".srm", ".sra", ".srs"})

_CALLABLE_TYPES: dict[str, str] = {
    "function_body": "function",
    "subroutine_body": "subroutine",
    "event_body": "event",
    "on_body": "on_event",
}

_DATAOBJECT = re.compile(r'\b([\w$#]+)\.DataObject\s*=\s*"([^"]+)"', re.IGNORECASE)
_SUPER_CALL = re.compile(r"\bsuper\s*::\s*([\w$#]+)", re.IGNORECASE)

_language = None
_language_import_error: str | None = None


def _get_language():
    global _language, _language_import_error
    if _language is not None:
        return _language
    try:
        import tree_sitter_powerscript

        from tree_sitter import Language

        _language = Language(tree_sitter_powerscript.language())
    except Exception as exc:  # pragma: no cover - surfaced through ``error``
        _language_import_error = f"tree_sitter_powerscript unavailable: {exc}"
    return _language


def _text(node, source: bytes) -> str:
    return source[node.start_byte:node.end_byte].decode("utf-8", errors="replace")


def _walk(node) -> Iterator[Any]:
    """Depth-first walk over named nodes, iteratively (deep files exist)."""
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.named_children))


def _calls_in(node, source: bytes) -> Iterator[tuple[str, int]]:
    """Every ``call_expression`` inside ``node``, tracer calls included.

    Starts at the callable's CHILDREN: the node itself is a callable type, and
    skipping it would drop every call in the function it was asked about.
    """
    stack = list(node.named_children)
    while stack:
        current = stack.pop()
        if current.type in _CALLABLE_TYPES:
            # A nested callable (PowerBuilder does not nest them, but be safe)
            # owns its own calls; do not assign them to the outer scope.
            continue
        if current.type == "call_expression":
            fn = current.child_by_field_name("function")
            if fn is not None:
                yield _text(fn, source), current.start_point[0] + 1
        stack.extend(reversed(current.named_children))


def _split_member(name: str) -> tuple[str, str]:
    """``obj.sub.foo`` -> (``obj.sub``, ``foo``); ``foo`` -> (``""``, ``foo``)."""
    name = name.strip()
    if "::" in name:
        name = name.split("::", 1)[1]
    if "." in name:
        receiver, callee = name.rsplit(".", 1)
        return receiver, callee
    return "", name


def extract_powerscript(path: Path) -> dict:
    """Extract symbols, inheritance, scoping and calls from one PowerScript file."""
    source = _read_source_bytes(path)
    language = _get_language()
    if language is None:
        return {"nodes": [], "edges": [], "error": _language_import_error}

    from tree_sitter import Parser

    parser = Parser(language)
    tree = parser.parse(source)
    root = tree.root_node

    str_path = str(path)
    stem = _file_stem(path)

    nodes: list[dict] = []
    edges: list[dict] = []
    seen_ids: set[str] = set()
    seen_edges: set[tuple[str, str, str]] = set()

    def add_node(nid: str, label: str, line: int, *, kind: str,
                 callable_node: bool = False, metadata: dict | None = None) -> str:
        if nid and nid not in seen_ids:
            seen_ids.add(nid)
            node: dict[str, Any] = {
                "id": nid,
                "label": label,
                "file_type": "code",
                "source_file": str_path,
                "source_location": f"L{line}",
                "metadata": {"language": LANGUAGE, "kind": kind, **(metadata or {})},
            }
            if callable_node:
                node["_callable"] = True
            nodes.append(node)
        return nid

    def add_edge(src: str, tgt: str, relation: str, line: int,
                 *, context: str | None = None, confidence: str = "EXTRACTED") -> None:
        if not src or not tgt or src == tgt:
            return
        key = (src, tgt, relation)
        if key in seen_edges:
            return
        seen_edges.add(key)
        edge: dict[str, Any] = {
            "source": src,
            "target": tgt,
            "relation": relation,
            "confidence": confidence,
            "source_file": str_path,
            "source_location": f"L{line}",
            "weight": 1.0,
        }
        if context:
            edge["context"] = context
        edges.append(edge)

    def add_stub(nid: str, label: str, line: int) -> None:
        """Sourceless name-only node, rewireable onto the real definition."""
        if nid and nid not in seen_ids:
            seen_ids.add(nid)
            nodes.append({
                "id": nid,
                "label": label,
                "file_type": "code",
                "source_file": "",
                "source_location": "",
                "origin_file": str_path,
            })

    file_nid = _make_id(str_path)
    add_node(file_nid, path.name, 1, kind="file")

    # ---- declarations -------------------------------------------------------
    type_records: list[dict] = []
    callable_records: list[dict] = []

    for node in _walk(root):
        node_type = node.type
        if node_type == "type_definition":
            name_node = node.child_by_field_name("name")
            if name_node is None:
                continue
            ancestor_node = node.child_by_field_name("ancestor")
            body_text = _text(node, source)
            type_records.append({
                "name": _text(name_node, source),
                "ancestor": _text(ancestor_node, source) if ancestor_node is not None else "",
                "line": node.start_point[0] + 1,
                "nested": bool(re.search(r"\bwithin\b", body_text, re.IGNORECASE)),
            })
        elif node_type in _CALLABLE_TYPES:
            name_node = node.child_by_field_name("name")
            if name_node is None:
                continue
            callable_records.append({
                "kind": _CALLABLE_TYPES[node_type],
                "name": _text(name_node, source).strip(),
                "line": node.start_point[0] + 1,
                "node": node,
            })

    if not type_records and not callable_records:
        return {"nodes": nodes, "edges": edges}

    stem_lower = path.stem.lower()

    def _pick_primary() -> dict | None:
        own = [t for t in type_records if not t["nested"]]
        for candidate in own:
            if candidate["name"].lower() == stem_lower:
                return candidate
        return own[0] if own else None

    primary = _pick_primary()
    type_nid: dict[str, str] = {}

    # Primary object first so nested controls can hang off it.
    ordered = ([primary] if primary else []) + [t for t in type_records if t is not primary]
    for record in ordered:
        nid = _make_id(stem, record["name"])
        type_nid[record["name"].lower()] = nid
        add_node(nid, record["name"], record["line"], kind="type")
        if record is primary:
            add_edge(file_nid, nid, "contains", record["line"], context="object")
        elif record["nested"] and primary is not None:
            add_edge(type_nid[primary["name"].lower()], nid, "contains",
                     record["line"], context="control")
        else:
            add_edge(file_nid, nid, "contains", record["line"], context="object")

        ancestor = record["ancestor"]
        if ancestor:
            same = type_nid.get(ancestor.lower())
            if same and same != nid:
                add_edge(nid, same, "inherits", record["line"], context="extends")
            elif _make_id(stem, ancestor) in seen_ids:
                # Declared earlier in the same export (forward + definition).
                add_edge(nid, _make_id(stem, ancestor), "inherits", record["line"],
                         context="extends")
            else:
                base_nid = _make_id(ancestor)
                add_stub(base_nid, ancestor, record["line"])
                add_edge(nid, base_nid, "inherits", record["line"],
                         context="extends", confidence="EXTRACTED")

    primary_nid = type_nid.get(primary["name"].lower()) if primary else None

    # ---- callables ----------------------------------------------------------
    def _owner_for(on_name: str) -> str | None:
        owner_part = on_name.rsplit(".", 1)[0] if "." in on_name else ""
        if not owner_part:
            return primary_nid
        # The handler may be scoped to this file's object or to a control.
        return type_nid.get(owner_part.lower(), primary_nid)

    callables: list[dict] = []
    callables_by_owner: dict[str, list[dict]] = {}

    for record in callable_records:
        owner_nid = _owner_for(record["name"]) if record["kind"] == "on_event" else primary_nid
        display = record["name"].rsplit(".", 1)[-1]
        nid = _make_id(owner_nid, display) if owner_nid else _make_id(stem, display)
        add_node(nid, f"{display}()", record["line"], kind=record["kind"],
                 callable_node=True)
        if owner_nid:
            add_edge(owner_nid, nid, "method", record["line"], context=record["kind"])
        else:
            add_edge(file_nid, nid, "contains", record["line"], context=record["kind"])
        entry = {"nid": nid, "name": display.lower(), "owner": owner_nid,
                 "line": record["line"], "node": record["node"], "label": display}
        callables.append(entry)
        callables_by_owner.setdefault(owner_nid or "", []).append(entry)

    # ---- in-file call resolution -------------------------------------------
    ancestors: dict[str, str] = {}
    for record in type_records:
        if record["ancestor"]:
            src = type_nid.get(record["name"].lower())
            tgt = type_nid.get(record["ancestor"].lower())
            if src and tgt:
                ancestors[src] = tgt

    by_owner_name: dict[tuple[str, str], str] = {
        (entry["owner"] or "", entry["name"]): entry["nid"] for entry in callables
    }

    def _method_of(owner_nid: str, name: str) -> str | None:
        seen: set[str] = set()
        current = owner_nid
        while current and current not in seen:
            seen.add(current)
            hit = by_owner_name.get((current, name))
            if hit:
                return hit
            current = ancestors.get(current)
        return None

    raw_calls: list[dict] = []
    for entry in callables:
        for raw_name, line in _calls_in(entry["node"], source):
            receiver, callee = _split_member(raw_name)
            callee_key = callee.lower()
            if not callee_key or callee_key == "super":
                continue
            target: str | None = None
            if receiver:
                receiver_key = receiver.split(".")[-1].lower()
                if receiver_key in ("this", "parent", "parentwindow", "super"):
                    target = _method_of(entry["owner"] or primary_nid or "", callee_key)
                else:
                    control_nid = type_nid.get(receiver_key)
                    if control_nid:
                        target = by_owner_name.get((control_nid, callee_key))
            else:
                target = _method_of(entry["owner"] or primary_nid or "", callee_key)

            if target and target != entry["nid"]:
                add_edge(entry["nid"], target, "calls", line, context="call")
                continue
            raw_calls.append({
                "caller_nid": entry["nid"],
                "callee": callee,
                "language": LANGUAGE,
                "source_file": str_path,
                "source_location": f"L{line}",
                "is_member_call": bool(receiver),
                "receiver": receiver.split(".")[-1] if receiver else "",
            })

        # `call super::event` is a method dispatch on the ancestor, not a call
        # expression in the grammar's subset.
        body_text = _text(entry["node"], source)
        if "super" in body_text.lower():
            for match in _SUPER_CALL.finditer(body_text):
                callee_key = match.group(1).lower()
                base = ancestors.get(entry["owner"] or "")
                target = _method_of(base, callee_key) if base else None
                line = entry["line"] + body_text.count("\n", 0, match.start())
                if target and target != entry["nid"]:
                    add_edge(entry["nid"], target, "calls", line, context="super")
                else:
                    raw_calls.append({
                        "caller_nid": entry["nid"],
                        "callee": match.group(1),
                        "language": LANGUAGE,
                        "source_file": str_path,
                        "source_location": f"L{line}",
                        "is_member_call": True,
                        "receiver": "super",
                    })

    # ---- DataWindow references ---------------------------------------------
    text = source.decode("utf-8", errors="replace")
    for match in _DATAOBJECT.finditer(text):
        dw_name = match.group(2).strip()
        if not dw_name:
            continue
        line = text.count("\n", 0, match.start()) + 1
        dw_nid = _make_id(dw_name)
        add_stub(dw_nid, dw_name, line)
        add_edge(primary_nid or file_nid, dw_nid, "references", line, context="dataobject")

    return {"nodes": nodes, "edges": edges, "raw_calls": raw_calls}
