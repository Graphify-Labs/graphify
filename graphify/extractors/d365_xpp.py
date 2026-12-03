"""Structural extraction of X++ embedded in D365 Finance and Operations metadata.

The XML supplies symbol ownership. A small lexer recognizes simple X++ references
with explicit receivers or lexically declared types. It does not infer expressions'
types, expand macros, or resolve names outside the selected metadata.
"""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import re
from xml.etree.ElementTree import Element, TreeBuilder
from xml.parsers import expat

from graphify.extractors.base import _file_stem, _make_id


_KINDS = {
    "AxClass": "class",
    "AxTable": "table",
    "AxView": "view",
    "AxMap": "map",
    "AxTableExtension": "table_extension",
    "AxViewExtension": "view_extension",
    "AxService": "service",
    "AxServiceGroup": "service_group",
}
_EXTENSION_BASE = {"AxTableExtension": "table", "AxViewExtension": "view"}
_METADATA_EXTENSIONS = {_KINDS[root] for root in _EXTENSION_BASE}
_SYMBOL_KINDS = set(_KINDS.values()) - {"service", "service_group"}
_LANGUAGE = "xpp"
_NAME = re.compile(r"[^\W\d]\w*\Z")
_LEX = re.compile(
    r'''//[^\n]*|/\*[\s\S]*?(?:\*/|\Z)|\#[^\n]*|@"(?:""|[^"])*(?:"|\Z)|'''
    r'''"(?:\\[\s\S]|[^"\\\n])*"?|'(?:\\[\s\S]|[^'\\\n])*'?|'''
    r"[^\W\d]\w*|::|[=!<>+*/%-]=|\s+|."
)
_MODIFIERS = {"public", "private", "protected", "internal", "static", "const",
              "readonly", "final", "abstract", "server", "client"}
_NON_TYPES = {"return", "throw", "new", "case", "select", "from", "join", "next",
              "break", "continue", "while", "else", "if", "for", "do", "catch"}
_TABLE_MACROS = {"tablenum", "tablestr", "viewstr"}
_FIELD_MACROS = {"fieldnum", "fieldstr"}


class _RootFound(Exception):
    pass


def _reject_doctype(*_args):
    raise ValueError("DOCTYPE is not supported in D365 metadata")


def is_d365_xpp_metadata(path: Path) -> bool:
    """Probe only the first XML element, including BOMs and namespace prefixes."""
    if path.suffix.lower() != ".xml":
        return False
    parser = expat.ParserCreate(namespace_separator="}")
    root = ""

    def start(tag, _attrs):
        nonlocal root
        root = tag.rsplit("}", 1)[-1]
        raise _RootFound

    parser.StartElementHandler = start
    parser.StartDoctypeDeclHandler = _reject_doctype
    try:
        with path.open("rb") as source:
            parser.Parse(source.read(65536), False)
    except _RootFound:
        return root in _KINDS
    except (OSError, ValueError, LookupError, expat.ExpatError):
        return False
    return False


def _metadata(path: Path) -> tuple[Element, dict[Element, int], dict[Element, tuple[int, list[str]]]]:
    builder = TreeBuilder()
    parser = expat.ParserCreate(namespace_separator="}")
    lines: dict[Element, int] = {}
    sources: dict[Element, tuple[int, list[str]]] = {}
    cdata_end_line = 0
    stack: list[Element] = []

    def start(tag, attrs):
        element = builder.start(tag.rsplit("}", 1)[-1], attrs)
        lines[element] = parser.CurrentLineNumber
        stack.append(element)

    def end(tag):
        builder.end(tag.rsplit("}", 1)[-1])
        stack.pop()

    def start_cdata():
        # Expat reports the line of the CDATA opener, including when it starts
        # on a different line from <Source>. Capture only the embedded code.
        element = stack[-1]
        if element.tag in {"Declaration", "Source"}:
            _, fragments = sources.setdefault(element, (parser.CurrentLineNumber, []))
            if fragments:
                fragments.append("\n" * (parser.CurrentLineNumber - cdata_end_line))
            parser.CharacterDataHandler = fragments.append

    def end_cdata():
        nonlocal cdata_end_line
        cdata_end_line = parser.CurrentLineNumber
        parser.CharacterDataHandler = builder.data

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = builder.data
    parser.StartCdataSectionHandler = start_cdata
    parser.EndCdataSectionHandler = end_cdata
    parser.StartDoctypeDeclHandler = _reject_doctype
    with path.open("rb") as source:
        parser.ParseFile(source)
    return builder.close(), lines, sources


def _tokens(source: tuple[int, list[str]] | None) -> tuple[list[str], list[int]]:
    words, positions = [], []
    if source is None:
        return words, positions
    line, fragments = source
    for match in _LEX.finditer("".join(fragments)):
        word = match[0]
        if not word.isspace() and not word.startswith(("//", "/*", "#")):
            # Keep literals as opaque tokens so surrounding expressions stay intact.
            words.append("<literal>" if word.startswith(('"', "'", '@"')) else word)
            positions.append(line)
        line += word.count("\n")
    return words, positions


def _declaration(words: list[str], index: int, terminators: set[str]) -> tuple[str, str] | None:
    if index + 2 >= len(words):
        return None
    type_name, name, following = words[index:index + 3]
    if (following in terminators and type_name.lower() not in _NON_TYPES
            and _NAME.fullmatch(type_name) and _NAME.fullmatch(name)):
        return type_name, name
    return None


def _declarators(words: list[str], index: int):
    """Yield names in a declaration, including comma-separated buffer names."""
    yield index
    depth = 0
    for offset in range(index + 1, len(words)):
        word = words[offset]
        if depth == 0 and word in {";", "}"}:
            break
        if depth == 0 and word == "," and offset + 1 < len(words):
            if _NAME.fullmatch(words[offset + 1]):
                yield offset + 1
        depth += (word in {"(", "[", "{"}) - (word in {")", "]", "}"})


def _bind_parameters(words: list[str], start: int, end: int):
    after_comma = True
    depth = 0
    for index in range(start, end):
        if after_comma:
            declaration = _declaration(words, index, {",", ")", "=", "["})
            if declaration:
                yield index, declaration
            after_comma = False
        word = words[index]
        depth += (word in {"(", "[", "{"}) - (word in {")", "]", "}"})
        after_comma |= depth == 0 and word == ","


def _edge(source, target, relation, source_file, line, context):
    return {
        "source": source, "target": target, "relation": relation, "context": context,
        "confidence": "EXTRACTED", "confidence_score": 1.0, "weight": 1.0,
        "source_file": source_file, "source_location": f"L{line}",
    }


def _text(element: Element, tag: str) -> str:
    return element.findtext(tag, "").strip()


def extract_d365_xpp(path: Path) -> dict:
    root, xml_lines, sources = _metadata(path)
    out: dict = {"nodes": [], "edges": [], "raw_calls": []}
    if root.tag not in _KINDS or not (name := _text(root, "Name")):
        return out
    source_file = str(path)
    file_id = _make_id(_file_stem(path))
    owner_id = _make_id(file_id, "xpp", name)

    def line_of(element: Element, tag: str) -> int:
        child = element.find(tag)
        return xml_lines[child if child is not None else element]

    def source_tokens(element: Element, tag: str) -> tuple[list[str], list[int]]:
        child = element.find(tag)
        return _tokens(sources[child] if child is not None and child in sources else None)

    def node(nid, label, kind, line, **metadata):
        out["nodes"].append({
            "id": nid, "label": label, "file_type": "code", "source_file": source_file,
            "source_location": f"L{line}",
            "metadata": {"language": _LANGUAGE, "kind": kind, **metadata},
        })

    def reference(caller, target_owner, line, context, member="", *, kind="", relation="references"):
        if target_owner:
            # The extraction cache and ID rewriting already carry raw_calls through
            # to the resolver. is_member_call keeps the shared name-only pass away.
            out["raw_calls"].append({
                "language": _LANGUAGE, "is_member_call": True, "caller_nid": caller,
                "owner": target_owner, "target_kind": kind, "callee": member,
                "relation": relation, "context": context,
                "source_file": source_file, "source_location": f"L{line}",
            })

    kind = _KINDS[root.tag]
    words, positions = source_tokens(root, "SourceCode/Declaration")
    declaration = next((i for i, word in enumerate(words[:-1])
                        if word.lower() == "class" and words[i + 1].lower() == name.lower()), None)
    extension_base = ""
    if expected_kind := _EXTENSION_BASE.get(root.tag):
        extension_base, _, _ = name.partition(".")
        if extension_base != name:
            reference(owner_id, extension_base, line_of(root, "Name"),
                      "metadata_extension", kind=expected_kind, relation="inherits")
    if declaration is not None:
        lower = [word.lower() for word in words]
        for index in range(declaration):
            prefix = lower[index:index + 4]
            if (len(prefix) == 4 and prefix[:2] == ["extensionof", "("]
                    and prefix[2] in {"tablestr", "classstr", "viewstr", "mapstr"}
                    and prefix[3] == "(" and index + 6 < declaration
                    and lower[index + 5:index + 7] == [")", ")"]):
                extension_base = words[index + 4]
                reference(owner_id, extension_base, positions[index], "class_extension",
                          kind=prefix[2].removesuffix("str"), relation="inherits")
                break
        if lower[declaration + 2:declaration + 3] == ["extends"] and declaration + 3 < len(words):
            reference(owner_id, words[declaration + 3], positions[declaration + 3],
                      "class_declaration", kind=kind, relation="inherits")

    node(file_id, path.name, "file", 1)
    label = name if kind in _SYMBOL_KINDS else f"{name} ({kind.replace('_', ' ')})"
    node(owner_id, label, kind, line_of(root, "Name"), name=name,
         extension_base=extension_base)
    out["edges"].append(_edge(file_id, owner_id, "contains", source_file, xml_lines[root], "metadata"))

    if kind == "service":
        service_class = _text(root, "Class")
        if service_class:
            reference(owner_id, service_class, line_of(root, "Class"),
                      "service_class", kind="class")
            for operation in root.findall("ServiceOperations/AxServiceOperation"):
                if (operation_name := _text(operation, "Name")) and (method := _text(operation, "Method")):
                    line = line_of(operation, "Name")
                    nid = _make_id(owner_id, "operation", operation_name)
                    node(nid, f"{name}.{operation_name} (service operation)", "service_operation", line)
                    out["edges"].append(_edge(owner_id, nid, "contains", source_file, line, "service_operation"))
                    reference(nid, service_class, line_of(operation, "Method"),
                              "service_operation_method", method, kind="method")
    elif kind == "service_group":
        for entry in root.findall("Services/AxServiceGroupService"):
            if service := _text(entry, "Service"):
                reference(owner_id, service, line_of(entry, "Service"),
                          "service_group_member", kind="service")

    def field(field_name, line):
        nid = _make_id(owner_id, "field", field_name)
        node(nid, f"{name}.{field_name}", "field", line, name=field_name, owner=name)
        out["edges"].append(_edge(owner_id, nid, "contains", source_file, line, "field"))
        return nid

    data_sources: dict[str, set[str]] = defaultdict(set)
    for data_source in root.findall("ViewMetadata/DataSources//*"):
        table = data_source.find("Table")
        alias = _text(data_source, "Name")
        if table is not None and table.text and alias:
            table_name = table.text.strip()
            data_sources[alias.lower()].add(table_name)
            reference(owner_id, table_name, xml_lines[table], "view_data_source")
    for entry in root.findall("Fields/*"):
        if not (field_name := _text(entry, "Name")):
            continue
        nid = field(field_name, line_of(entry, "Name"))
        targets = data_sources.get(_text(entry, "DataSource").lower(), set())
        if len(targets) == 1 and (data_field := _text(entry, "DataField")):
            reference(nid, next(iter(targets)), line_of(entry, "DataField"),
                      "view_bound_field", data_field, kind="field")
        if view_method := _text(entry, "ViewMethod"):
            reference(nid, name, line_of(entry, "ViewMethod"),
                      "view_computed_field", view_method, kind="static_method")

    class_fields = {}
    if declaration is not None and "{" in words[declaration:]:
        start = words.index("{", declaration) + 1
        for index in range(start, len(words)):
            if words[index - 1] not in {"{", ";", "]"} | _MODIFIERS:
                continue
            if type_and_name := _declaration(words, index, {";", "=", ",", "["}):
                type_name, _ = type_and_name
                for offset in _declarators(words, index + 1):
                    field_name = words[offset]
                    class_fields[field_name.lower()] = type_name
                    nid = field(field_name, positions[offset])
                    reference(nid, type_name, positions[index], "field_type")

    for method in root.findall("SourceCode/Methods/Method"):
        method_name = _text(method, "Name")
        if not method_name:
            continue
        words, positions = source_tokens(method, "Source")
        lower_name = method_name.lower()
        # Attribute argument lists can also contain parentheses. Only consider
        # the method's authored name and a signature outside square brackets.
        signature = None
        depth = 0
        prefix_start = 0
        for index, word in enumerate(words[:-1]):
            depth += (word == "[") - (word == "]")
            if word == "]" and depth == 0:
                prefix_start = index + 1
            if depth == 0 and word.lower() == lower_name and words[index + 1] == "(":
                signature = index
                break
        line = positions[signature] if signature is not None else line_of(method, "Name")
        static = (_text(method, "IsStatic").lower() in {"true", "yes"}
                  or (signature is not None
                      and any(word.lower() == "static" for word in words[prefix_start:signature])))
        nid = _make_id(owner_id, "method", method_name)
        node(nid, f"{name}.{method_name}()", "method", line,
             name=method_name, owner=name, static=static)
        out["edges"].append(_edge(owner_id, nid, "method", source_file, line, "method"))
        if signature is not None:
            _method_references(words, positions, signature, nid, name, static,
                               class_fields, reference)

    return out


def _method_references(words, positions, signature, nid, owner, static, class_fields, reference):
    end = signature + 2
    depth = 1
    while end < len(words) and depth:
        depth += (words[end] == "(") - (words[end] == ")")
        end += 1
    if depth:
        return
    if signature and words[signature - 1].lower() not in _MODIFIERS:
        reference(nid, words[signature - 1], positions[signature - 1], "return_type")
    scopes = [{}]
    for index, (type_name, name) in _bind_parameters(words, signature + 2, end - 1):
        scopes[0][name.lower()] = type_name
        reference(nid, type_name, positions[index], "parameter_type")

    def receiver_type(name):
        if name == "this":
            return "" if static else owner
        for scope in reversed(scopes):
            if name in scope:
                return scope[name]
        return "" if static else class_fields.get(name, "")

    for index in range(end, len(words)):
        word = words[index]
        previous = words[index - 1]
        following = words[index + 1:index + 4]
        if word == "{":
            scopes.append({})
        elif word == "}" and len(scopes) > 1:
            scopes.pop()
        elif previous in {"{", ";", "}", "const"}:
            if declaration := _declaration(words, index, {";", "=", ",", "["}):
                type_name, _ = declaration
                for offset in _declarators(words, index + 1):
                    scopes[-1][words[offset].lower()] = type_name
                reference(nid, type_name, positions[index], "local_type")

        if not _NAME.fullmatch(word) or previous.lower() in {".", "::", "next", "new"}:
            continue
        line = positions[index]
        if len(following) >= 2 and following[0] in {".", "::"} and _NAME.fullmatch(following[1]):
            operator, member = following[:2]
            if following[2:] == ["("]:
                target = word if operator == "::" else receiver_type(word.lower())
                context = "static_call" if operator == "::" else "typed_member_call"
                kind = "static_method" if operator == "::" else "instance_method"
                reference(nid, target, line, context, member, kind=kind, relation="calls")
            elif operator == ".":
                context = "field_write" if following[2:] in (["="], ["+="], ["-="]) else "field_access"
                reference(nid, receiver_type(word.lower()), line, context, member, kind="field")
        elif following[:1] == ["("]:
            callee = word.lower()
            if (callee in _TABLE_MACROS and len(following) == 3
                    and _NAME.fullmatch(following[1]) and following[-1] == ")"):
                reference(nid, following[1], line, "metadata_type_macro")
            elif (callee in _FIELD_MACROS and len(following) == 3 and following[-1] == ","
                  and _NAME.fullmatch(following[1]) and index + 5 < len(words)
                  and _NAME.fullmatch(words[index + 4]) and words[index + 5] == ")"):
                reference(nid, following[1], line, "metadata_field_macro",
                          words[index + 4], kind="field")
            elif not receiver_type(callee) and callee not in _NON_TYPES:
                reference(nid, owner, line, "same_type_call", word,
                          kind="static_method" if static else "method", relation="calls")


def resolve_d365_xpp(per_file: list[dict], all_nodes: list[dict], all_edges: list[dict]) -> None:
    """Bind explicit X++ references only when the selected corpus has one target."""
    references = [r for result in per_file for r in result.get("raw_calls", [])
                  if r.get("language") == _LANGUAGE]
    if not references:
        return
    types = defaultdict(list)
    members = defaultdict(list)
    extension_fields = defaultdict(list)
    for node in all_nodes:
        metadata = node.get("metadata") or {}
        if metadata.get("language") != _LANGUAGE or "name" not in metadata:
            continue
        kind = metadata["kind"]
        name = metadata["name"].lower()
        if kind in _KINDS.values():
            types[name].append(node)
        elif kind in {"method", "field"} and metadata.get("owner"):
            members[(node["source_file"], metadata["owner"].lower(), name)].append(node)
    for owner_nodes in types.values():
        for node in owner_nodes:
            meta = node["metadata"]
            if meta["kind"] in _METADATA_EXTENSIONS and meta.get("extension_base"):
                extension_fields[meta["extension_base"].lower()].append(node)

    emitted = set()
    # Prefer a direct assignment site over the first read when the graph stores
    # only one edge between a method and a field.
    references.sort(key=lambda r: r["context"] != "field_write")
    for ref in references:
        owner = ref["owner"].lower()
        kind = ref["target_kind"]
        candidates = types.get(owner, [])
        if kind in _KINDS.values() and not ref["callee"]:
            candidates = [n for n in candidates if n["metadata"]["kind"] == kind]
        else:
            candidates = [n for n in candidates if n["metadata"]["kind"] in _SYMBOL_KINDS]
        if len(candidates) != 1:
            continue
        target = candidates[0]
        if ref["callee"]:
            name = ref["callee"].lower()
            candidates = members[(target["source_file"], owner, name)]
            if kind == "field":
                candidates = [n for n in candidates if n["metadata"]["kind"] == "field"]
                if not candidates and target["metadata"]["kind"] in {"table", "view"}:
                    for extension in extension_fields[owner]:
                        meta = extension["metadata"]
                        if meta["kind"] == target["metadata"]["kind"] + "_extension":
                            candidates.extend(
                                n for n in members[(extension["source_file"], meta["name"].lower(), name)]
                                if n["metadata"]["kind"] == "field"
                            )
            else:
                candidates = [
                    n for n in candidates if n["metadata"]["kind"] == "method"
                    and (kind == "method" or n["metadata"]["static"] == (kind == "static_method"))
                ]
            if len(candidates) != 1:
                continue
            target = candidates[0]
        pair = ref["caller_nid"], target["id"], ref["relation"]
        if pair[0] != pair[1] and pair not in emitted:
            emitted.add(pair)
            all_edges.append({
                "source": pair[0], "target": pair[1], "relation": pair[2],
                "source_file": ref["source_file"], "source_location": ref["source_location"],
                "confidence": "EXTRACTED", "confidence_score": 1.0, "weight": 1.0,
                "context": ref["context"],
            })
