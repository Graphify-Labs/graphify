"""PowerBuilder DataWindow (``.srd``) extractor for graphify.

A ``.srd`` is the text export of a DataWindow object: one ``table(...)`` model
block carrying the SQL columns and the ``retrieve`` PBSELECT statement, plus
presentation blocks (``header``/``detail``/``column``) that carry no data
model.

The tree-sitter grammar supplies the structure (``datawindow_definition_method``
-> ``datawindow_property_list`` -> ``datawindow_property_assignment``), so the
model is read from the AST rather than by scanning text. The PBSELECT statement
inside ``retrieve="..."`` is a nested mini-language the grammar treats as an
opaque string, so its tables/columns are read off the string.

Node naming: the PowerBuilder object name comes from the ``$PBExportHeader$``
line, which is what ``DataObject = "..."`` references in ``.srw``/``.sru``
code use. Renamed exports (file name != header name) are common, so the header
wins and the file stem is kept as metadata.

Table references are emitted as sourceless name-only stubs -- the same
convention as the SQL extractor -- so graphify's ``_rewire_unique_stub_nodes``
collapses them onto the real table node from the T-SQL corpus, giving
DataWindow -> table -> column lineage across file types.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterator

from graphify.extractors.base import _file_stem, _make_id, _read_source_bytes

LANGUAGE = "datawindow"
SUFFIXES = frozenset({".srd"})

_BOM = "\ufeff"
_HEADER = re.compile(r"^\$PBExportHeader\$(?P<name>[^\r\n]+)$", re.MULTILINE)
_HEADER_BARE = re.compile(r"^\$PBExportHeader\$(?P<name>[^\r\n]+)$")
_COMMENTS = re.compile(r"^\$PBExportComments\$(?P<text>[^\r\n]*)$", re.MULTILINE)
_PBSELECT_TABLE = re.compile(r'TABLE\s*\(\s*NAME\s*=\s*~"([^~"]+)~"', re.IGNORECASE)
_PBSELECT_COLUMN = re.compile(r'COLUMN\s*\(\s*NAME\s*=\s*~"([^~"]+)~"', re.IGNORECASE)

_language = None
_language_import_error: str | None = None


def _get_language():
    global _language, _language_import_error
    if _language is not None:
        return _language
    try:
        import tree_sitter_datawindow

        from tree_sitter import Language

        _language = Language(tree_sitter_datawindow.language())
    except Exception as exc:  # pragma: no cover
        _language_import_error = f"tree_sitter_datawindow unavailable: {exc}"
    return _language


def _text(node, source: bytes) -> str:
    return source[node.start_byte:node.end_byte].decode("utf-8", errors="replace")


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        value = value[1:-1]
    return value.replace('~"', '"').replace("~~", "~")


def _walk(node) -> Iterator[Any]:
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.named_children))


def _assignments(list_node, source: bytes) -> Iterator[tuple[str, Any, str]]:
    """(property, value_node, inner_text) for each assignment in a property list."""
    for child in list_node.named_children:
        if child.type != "datawindow_property_assignment":
            continue
        prop = next((c for c in child.named_children if c.type == "property"), None)
        value = next((c for c in child.named_children if c.type == "value"), None)
        if prop is None:
            continue
        yield _text(prop, source).strip(), child, _unquote(_text(value, source)) if value else ""


def extract_datawindow(path: Path) -> dict:
    """Extract the DataWindow object, its columns and the tables it reads/writes."""
    source = _read_source_bytes(path)
    language = _get_language()
    if language is None:
        return {"nodes": [], "edges": [], "error": _language_import_error}

    from tree_sitter import Parser

    tree = Parser(language).parse(source)
    root = tree.root_node

    str_path = str(path)
    stem = _file_stem(path)
    text = source.decode("utf-8", errors="replace")

    nodes: list[dict] = []
    edges: list[dict] = []
    seen_ids: set[str] = set()
    seen_edges: set[tuple[str, str, str]] = set()

    def add_node(nid: str, label: str, line: int, *, kind: str,
                 metadata: dict | None = None) -> str:
        if nid and nid not in seen_ids:
            seen_ids.add(nid)
            nodes.append({
                "id": nid,
                "label": label,
                "file_type": "code",
                "source_file": str_path,
                "source_location": f"L{line}",
                "metadata": {"language": LANGUAGE, "kind": kind, **(metadata or {})},
            })
        return nid

    def add_stub(nid: str, label: str, line: int) -> None:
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

    def add_edge(src: str, tgt: str, relation: str, line: int, *,
                 context: str | None = None) -> None:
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
            "confidence": "EXTRACTED",
            "source_file": str_path,
            "source_location": f"L{line}",
            "weight": 1.0,
        }
        if context:
            edge["context"] = context
        edges.append(edge)

    # ---- object identity ---------------------------------------------------
    header = _HEADER.search(text)
    dw_name = (header.group("name").strip() if header else "")
    if dw_name.lower().endswith(".srd"):
        dw_name = dw_name[:-4]
    if not dw_name:
        dw_name = path.stem
    comment = _COMMENTS.search(text)
    line_of_header = text.count("\n", 0, header.start()) + 1 if header else 1

    file_nid = _make_id(str_path)
    add_node(file_nid, path.name, 1, kind="file")

    dw_nid = _make_id(stem, dw_name)
    metadata: dict[str, Any] = {"pb_object": dw_name}
    if path.stem.lower() != dw_name.lower():
        metadata["export_name"] = path.stem
    if comment:
        metadata["comment"] = comment.group("text").strip()[:200]
    add_node(dw_nid, dw_name, line_of_header, kind="datawindow", metadata=metadata)
    add_edge(file_nid, dw_nid, "contains", line_of_header, context="dataobject")

    # ---- table model -------------------------------------------------------
    tables_seen: dict[str, str] = {}

    def table_ref(name: str, line: int) -> str:
        table = name.split(".")[0] if "." in name else name
        table = table.strip()
        if not table:
            return ""
        if table.lower() not in tables_seen:
            nid = _make_id(table)
            add_stub(nid, table, line)
            tables_seen[table.lower()] = nid
        return tables_seen[table.lower()]

    table_statement = None
    for node in _walk(root):
        if node.type != "datawindow_definition_method":
            continue
        method = next((c for c in node.named_children if c.type == "method"), None)
        if method is not None and _text(method, source).strip().lower() == "table":
            table_statement = node
            break

    retrieve_text = ""
    if table_statement is not None:
        prop_lists = [c for c in table_statement.named_children
                      if c.type == "datawindow_property_list"]
        for prop_list in prop_lists:
            for prop, node, value in _assignments(prop_list, source):
                line = node.start_point[0] + 1
                lowered = prop.lower()
                if lowered == "column":
                    inner = next((c for c in node.named_children
                                  if c.type == "datawindow_property_list"), None)
                    if inner is None:
                        continue
                    fields = {name.lower(): val for name, _n, val in _assignments(inner, source)}
                    column_name = fields.get("name", "").strip()
                    dbname = fields.get("dbname", "").strip()
                    if not column_name:
                        continue
                    col_nid = _make_id(dw_nid, column_name)
                    col_meta = {
                        "pb_column": column_name,
                        "dbname": dbname,
                        "data_type": fields.get("type", ""),
                        "key": fields.get("key", "") == "yes",
                        "update": fields.get("update", "") == "yes",
                    }
                    add_node(col_nid, column_name, line, kind="column", metadata=col_meta)
                    add_edge(dw_nid, col_nid, "contains", line, context="column")
                    if dbname and "." in dbname:
                        ref = table_ref(dbname, line)
                        if ref:
                            add_edge(col_nid, ref, "references", line,
                                     context="column_table")
                elif lowered == "retrieve":
                    retrieve_text = value
                elif lowered == "update" and value:
                    ref = table_ref(value, line)
                    if ref:
                        add_edge(dw_nid, ref, "references", line, context="update_table")

    # ---- retrieve (PBSELECT) ----------------------------------------------
    if retrieve_text:
        line = text.count("\n", 0, table_statement.start_byte) + 1
        for match in _PBSELECT_TABLE.finditer(retrieve_text):
            ref = table_ref(match.group(1), line)
            if ref:
                add_edge(dw_nid, ref, "references", line, context="retrieve")
        for match in _PBSELECT_COLUMN.finditer(retrieve_text):
            table = match.group(1).split(".")[0]
            ref = table_ref(table, line)
            if ref:
                add_edge(dw_nid, ref, "references", line, context="retrieve_column")

    return {"nodes": nodes, "edges": edges}
