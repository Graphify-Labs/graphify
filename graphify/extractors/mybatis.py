"""MyBatis mapper XML: statements, SQL fragments, and the link to the Mapper interface.

A mapper file names its Java interface in `<mapper namespace="...">`, and each
statement's `id` is the name of the interface method it backs. MyBatis binds the
two by that fully qualified name, so the link is a fact of the source, not a
guess. Only files whose root is `<mapper namespace=...>` are mappers; every
other XML file is declined (#5198).
"""
from __future__ import annotations

import re
from pathlib import Path

from graphify.extractors.base import _file_stem, _make_id

# Statement elements MyBatis binds to a Mapper method by `id`.
_STATEMENT_TAGS = frozenset({"select", "insert", "update", "delete"})
# Mapper files are small; refuse anything larger than the .NET project files cap.
_MAPPER_MAX_BYTES = 2 * 1024 * 1024
# The sniff reads only the prolog and root tag.
_SNIFF_BYTES = 4096

_MAPPER_ROOT_RE = re.compile(rb"<mapper\b(?:(?:[^>\"']|\"[^\"]*\"|'[^']*')*)\bnamespace\s*=", re.DOTALL)
# The one DTD a mapper carries: an external-ID reference with no internal
# subset (no `[`), so it can declare nothing.
_MAPPER_DOCTYPE_RE = re.compile(
    rb'<!DOCTYPE\s+mapper\s+(?:PUBLIC\s+"[^"\[\]<>]*"\s+"[^"\[\]<>]*"|SYSTEM\s+"[^"\[\]<>]*")\s*>'
)


def looks_like_mybatis_mapper(path: Path) -> bool:
    """True when the file's root element is `<mapper namespace=...>`.

    Reads only the first few KiB. Used by detect to admit a `.xml` file as code
    only when it is a mapper, so other XML (Spring config, Android layouts,
    build files) stays out of the graph exactly as before.
    """
    try:
        with open(path, "rb") as fh:
            head = fh.read(_SNIFF_BYTES)
    except OSError:
        return False
    # Strip comments and the prolog so a commented-out `<mapper ...>` or one
    # inside a processing instruction does not count.
    head = re.sub(rb"<!--.*?(?:-->|$)", b"", head, flags=re.DOTALL)
    head = re.sub(rb"<\?.*?\?>", b"", head, flags=re.DOTALL)
    head = _MAPPER_DOCTYPE_RE.sub(b"", head)
    first_tag = re.search(rb"<[A-Za-z_]", head)
    if first_tag is None:
        return False
    return _MAPPER_ROOT_RE.match(head, first_tag.start()) is not None


def _blank(match: re.Match) -> bytes:
    # Keep newlines so expat's line numbers still match the source.
    return re.sub(rb"[^\n]", b" ", match.group(0))


def extract_mybatis(path: Path) -> dict:
    """Extract a MyBatis mapper XML file.

    Nodes: the file, one per statement (`<select>`, `<insert>`, `<update>`,
    `<delete>`) and one per `<sql>` fragment. Edges: `contains` from the file,
    and `references` from a statement to a fragment it pulls in with
    `<include refid="..."/>` in the same file. The mapper's `namespace` is kept
    on the file node and each statement's `id` on its node, for
    `resolve_mybatis_mappers` to link them to the Java interface and methods.
    """
    from xml.parsers import expat

    try:
        src = path.read_bytes()
    except OSError:
        return {"nodes": [], "edges": [], "error": f"cannot read {path}"}
    if len(src) > _MAPPER_MAX_BYTES:
        return {"nodes": [], "edges": [], "error": "mapper file too large"}
    # Stdlib expat does not cap entity expansion. A mapper never declares an
    # entity, so refuse any, and allow only the plain mapper DOCTYPE.
    if b"<!entity" in src.lower():
        return {"nodes": [], "edges": [], "error": "refusing XML with ENTITY declaration"}
    src = _MAPPER_DOCTYPE_RE.sub(_blank, src, count=1)
    if b"<!doctype" in src.lower():
        return {"nodes": [], "edges": [], "error": "refusing XML with a non-mapper DOCTYPE"}

    str_path = str(path)
    stem = _file_stem(path)
    file_nid = _make_id(str_path)
    file_node = {"id": file_nid, "label": path.name, "file_type": "code",
                 "source_file": str_path, "source_location": None}
    nodes: list[dict] = [file_node]
    edges: list[dict] = []
    seen_ids = {file_nid}
    fragments: dict[str, str] = {}
    includes: list[tuple[str, str, int]] = []

    state = {"depth": 0, "root_ok": False, "statement": None}
    parser = expat.ParserCreate()
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)

    def start(tag: str, attrs: dict) -> None:
        depth = state["depth"]
        state["depth"] = depth + 1
        line = parser.CurrentLineNumber
        if depth == 0:
            namespace = (attrs.get("namespace") or "").strip()
            if tag == "mapper" and namespace:
                state["root_ok"] = True
                file_node["_mybatis_namespace"] = namespace
            return
        if not state["root_ok"]:
            return
        if depth == 1 and (tag in _STATEMENT_TAGS or tag == "sql"):
            sid = (attrs.get("id") or "").strip()
            if not sid:
                return
            nid = _make_id(stem, "mybatis", tag, sid)
            if nid in seen_ids:
                return
            seen_ids.add(nid)
            node = {"id": nid, "label": f"<{tag} id={sid}>", "file_type": "code",
                    "source_file": str_path, "source_location": f"L{line}"}
            if tag == "sql":
                fragments[sid] = nid
            else:
                node["_mybatis_statement"] = sid
            nodes.append(node)
            edges.append({"source": file_nid, "target": nid, "relation": "contains",
                          "confidence": "EXTRACTED", "source_file": str_path,
                          "source_location": f"L{line}", "weight": 1.0})
            state["statement"] = nid
        elif tag == "include" and state["statement"] is not None:
            refid = (attrs.get("refid") or "").strip()
            if refid:
                includes.append((state["statement"], refid, line))

    def end(_tag: str) -> None:
        state["depth"] -= 1
        if state["depth"] == 1:
            state["statement"] = None

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    try:
        parser.Parse(src, True)
    except expat.ExpatError as e:
        return {"nodes": [], "edges": [], "error": f"XML parse error: {e}"}

    if not state["root_ok"]:
        return {"nodes": [], "edges": [], "skipped": "not a MyBatis mapper"}

    # Only a fragment of this file: a `namespace.id` refid names another
    # mapper, which this per-file pass cannot see.
    for owner, refid, line in includes:
        target = fragments.get(refid)
        if target is None or target == owner:
            continue
        edges.append({"source": owner, "target": target, "relation": "references",
                      "confidence": "EXTRACTED", "source_file": str_path,
                      "source_location": f"L{line}", "weight": 1.0})
    return {"nodes": nodes, "edges": edges}


def _method_name(label: object) -> str:
    return str(label or "").strip().lstrip(".").removesuffix("()")


def resolve_mybatis_mappers(per_file: list[dict], nodes: list[dict], edges: list[dict]) -> None:
    """Link freshly extracted mappers to their Java interface and methods.

    `namespace` names the interface by its fully qualified name, matched to a
    Java type's package and type path. A statement links from every method of
    that interface named like its `id` (MyBatis binds all overloads of a name to
    the one statement). A namespace that matches no Java type, or more than one,
    gets no edge: a missing edge is visible, a wrong one is not.
    """
    fresh = [n for r in per_file for n in r.get("nodes", [])
             if n.get("_mybatis_namespace") or n.get("_mybatis_statement")]
    if not fresh:
        return

    types_by_fqn: dict[str, list[str]] = {}
    for n in nodes:
        identity = n.get("_java_type")
        if not isinstance(identity, dict) or not identity.get("path"):
            continue
        package = identity.get("package") or ""
        fqn = f"{package}.{identity['path']}" if package else str(identity["path"])
        types_by_fqn.setdefault(fqn, []).append(n["id"])
    if not types_by_fqn:
        return
    node_by_id = {n["id"]: n for n in nodes}
    methods_by_type: dict[str, list[str]] = {}
    for e in edges:
        if e.get("relation") == "method":
            methods_by_type.setdefault(e["source"], []).append(e["target"])

    # Statements belong to the mapper file that contains them.
    file_of: dict[str, str] = {}
    for r in per_file:
        for e in r.get("edges", []):
            if e.get("relation") == "contains":
                file_of[e["target"]] = e["source"]

    interface_of: dict[str, str] = {}
    for n in fresh:
        namespace = n.get("_mybatis_namespace")
        if not namespace:
            continue
        # A nested interface's binary name uses `$` (Outer$Inner).
        matches = list(dict.fromkeys(types_by_fqn.get(namespace.replace("$", "."), [])))
        if len(matches) != 1:
            continue
        interface_of[n["id"]] = matches[0]
        edges.append({"source": n["id"], "target": matches[0], "relation": "implements",
                      "confidence": "EXTRACTED", "source_file": n["source_file"],
                      "source_location": None, "weight": 1.0})

    for n in fresh:
        sid = n.get("_mybatis_statement")
        interface = interface_of.get(file_of.get(n["id"], ""))
        if not sid or interface is None:
            continue
        for method in dict.fromkeys(methods_by_type.get(interface, [])):
            if _method_name(node_by_id.get(method, {}).get("label")) != sid:
                continue
            edges.append({"source": method, "target": n["id"], "relation": "references",
                          "confidence": "EXTRACTED", "source_file": n["source_file"],
                          "source_location": n.get("source_location"), "weight": 1.0})
