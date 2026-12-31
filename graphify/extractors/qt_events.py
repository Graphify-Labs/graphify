"""C++ Qt macro annotations and signal relationships."""
from __future__ import annotations

import re

from graphify.cpp_resolution import CppTypeLookup
from graphify.extractors.base import _read_text


_MEMBER_KINDS = {b"Q_INVOKABLE": "invokable", b"Q_SIGNAL": "signal", b"Q_SLOT": "slot"}
QT_METHOD_KINDS = frozenset(_MEMBER_KINDS.values()) | {"qt_method"}
_COMMENT = rb"//[^\n]*\n|/\*(?:[^*]|\*(?!/))*\*/"
_MACRO = re.compile(
    rb"\b(?:(QML_NAMED_ELEMENT|Q_PROPERTY|Q_CLASSINFO|QML_UNCREATABLE|QML_FOREIGN|QML_ATTACHED)"
    rb"\s*\((?:[^();{}]|\([^();{}]*\))*\)"
    rb"|(Q_OBJECT|Q_GADGET|QML_ELEMENT|QML_ANONYMOUS|QML_SINGLETON|Q_INVOKABLE|Q_SCRIPTABLE|Q_SIGNAL|Q_SLOT)\b(?!\s*\()"
    rb"|(emit|Q_EMIT)\b(?:\s|" + _COMMENT + rb")+(?=[A-Za-z_]\w*(?:\s*(?:->|\.)\s*[A-Za-z_]\w*)?\s*\())"
)
_CONNECT = re.compile(r"(?:(?:::)?QObject\s*::\s*|this\s*->\s*)?(connect|disconnect)")
_POINTER = re.compile(r"&\s*((?:::)?[A-Za-z_]\w*(?:::[A-Za-z_]\w*)*)\s*::\s*([A-Za-z_]\w*)")
_LEGACY = re.compile(r"(SIGNAL|SLOT)\s*\(\s*([A-Za-z_]\w*)\s*\(\s*([^()]*)\)\s*\)")


def normalize_qt_macros(root, source: bytes) -> tuple[bytes, dict[int, str]]:
    """Isolate class macros and expose the call in `emit signal(args)`.

    Only rewrite parsed identifiers, never comments or literal contents. Empty
    declarations and inline specifiers keep the macro's exact byte/line anchor
    so the class walk still owns the annotation and the real type parses normally.
    """
    annotations: dict[int, str] = {}
    if b"Q_" not in source and b"QML_" not in source and b"emit" not in source:
        return source, annotations
    normalized = None
    class_macro_end = 0
    for match in _MACRO.finditer(source):
        name = match[1] or match[2] or match[3]
        start = match.start()
        token = root.descendant_for_byte_range(start, start + len(name))
        if (token is None or token.type not in {"identifier", "type_identifier", "field_identifier"}
                or token.start_byte != start or token.end_byte != start + len(name)):
            continue
        scope = token.parent
        while scope is not None and scope.type not in {
            "compound_statement", "field_declaration", "field_declaration_list",
            "preproc_def", "preproc_function_def", "preproc_call",
        }:
            scope = scope.parent
        if scope is None:
            # Recovery can split a contiguous class macro block across several ERROR nodes.
            gap = re.sub(_COMMENT, b"", source[class_macro_end:start] + b"\n")
            if match[3] or not class_macro_end or gap.strip():
                continue
        elif scope.type.startswith("preproc_") or (scope.type == "compound_statement") != bool(match[3]):
            continue
        if not match[3]:
            class_macro_end = match.end()
        if normalized is None:
            normalized = bytearray(source)
        replacement = b";"
        if match[3]:
            replacement = b""
            annotations[match.end()] = "emit"
        elif name in _MEMBER_KINDS:
            replacement = b"inline"
            annotations[start] = _MEMBER_KINDS[name]
        elif name == b"Q_SCRIPTABLE":
            replacement = b""
        elif name in {b"QML_ELEMENT", b"QML_SINGLETON"}:
            annotations[start] = name.decode()
        elif name in {b"QML_NAMED_ELEMENT", b"Q_PROPERTY"}:
            annotations[start] = re.sub(_COMMENT, b" ", match[0]).decode("utf-8", errors="replace")
        normalized[start:match.end()] = re.sub(rb"[^\r\n]", b" ", match[0])
        normalized[start:start + len(replacement)] = replacement
    return bytes(normalized) if normalized is not None else source, annotations


def qt_member_kind(node, annotations: dict[int, str], section: str | None) -> str | None:
    if annotations:
        for child in node.named_children:
            if child.type == "storage_class_specifier" and child.start_byte in annotations:
                return annotations[child.start_byte]
    return section


def reconcile_qt_members(nodes: list[dict], edges: list[dict]) -> None:
    """C++ overloads share a node and a membership edge, not a Qt signature."""
    roles = {}
    for member in nodes:
        if not (records := member.get("_cpp_member_records")):
            continue
        declarations = [r for r in records if "qt_kind" in r]
        if not declarations:
            continue
        kinds = {r["qt_kind"] for r in declarations}
        role = next(iter(kinds)) if len(kinds) == 1 else "qt_method"
        member.update(type=role, source_location=declarations[0]["source_location"])
        roles[member["id"]] = role
    if roles:
        for edge in edges:
            if edge["relation"] == "method" and edge["target"] in roles:
                edge["context"] = roles[edge["target"]]


def _qt_type(text: str) -> str:
    value = re.sub(r" ?(::|[<>,*&]) ?", r"\1", " ".join(text.split()))
    if value.startswith("const ") and value.endswith("&") and not value.endswith("&&"):
        return value[6:-1]
    return value


def qt_parameter_types(decl, source: bytes) -> list[str] | None:
    """Literal values and const references have the same Qt meta-object signature."""
    params = decl.child_by_field_name("parameters")
    if params is None or params.has_error or any(c.type == "..." for c in params.children):
        return None
    types = []
    for param in params.named_children:
        if param.is_extra:
            continue
        t = param.child_by_field_name("type")
        d = param.child_by_field_name("declarator")
        if t is None:
            return None
        if d is not None and d.type != "identifier":
            if (d.type not in {"reference_declarator", "abstract_reference_declarator"}
                    or d.children[0].type != "&"
                    or any(c.type != "identifier" for c in d.named_children)
                    or not any(c.type == "type_qualifier" and _read_text(c, source) == "const"
                               for c in param.named_children)):
                return None
        types.append(_qt_type(_read_text(t, source)))
    return types


def _binding(bindings: dict, name: str, at: int):
    return max((b for b in bindings.get(name, ()) if b[0] <= at < b[1]),
               key=lambda b: b[0], default=None)


def _instance(name: str, receiver: str, operator: str, bindings: dict, at: int) -> dict | None:
    if receiver == "this" and operator == "->":
        return {"name": name, "owner": "this"}
    binding = _binding(bindings, receiver, at)
    if not binding or not binding[2]:
        return None
    return {"name": name, "owner": binding[2], "operator": operator,
            "position": binding[0], "scope": binding[3]}


def _pointer(arg, source: bytes) -> dict | None:
    if arg.type == "pointer_expression" and (match := _POINTER.fullmatch(_read_text(arg, source))):
        return {"owner": match[1], "name": match[2]}
    return None


def _legacy(match: re.Match[str], receiver: str, bindings: dict, at: int) -> dict | None:
    operator = "." if receiver.startswith("&") else "->"
    ref = _instance(match[2], receiver.removeprefix("&").strip(), operator, bindings, at)
    if not ref:
        return None
    text = match[3].strip()
    parameters = []
    depth = start = 0
    for index, char in enumerate(text):
        if char == "<":
            depth += 1
        elif char == ">":
            depth -= 1
            if depth < 0:
                return None
        elif char == "," and not depth:
            parameters.append(_qt_type(text[start:index]))
            start = index + 1
    if text:
        parameters.append(_qt_type(text[start:]))
    if depth or any(not p or "<," in p or ",>" in p or ",," in p for p in parameters):
        return None
    ref["parameters"] = parameters
    return ref


def qt_call(node, source: bytes, annotations: dict[int, str], bindings: dict,
            owner: str | None, methods: dict) -> tuple[dict, list] | None:
    """Return a deferred event and the arguments that are real expressions.

    With primitive types in SIGNAL/SLOT the grammar can recover the whole
    statement as an ERROR containing a function_declarator.
    """
    recovered = node.type == "function_declarator"
    func = node.child_by_field_name("declarator" if recovered else "function")
    if func is None:
        return None
    if not recovered and annotations.get(node.start_byte) == "emit":
        signal = None
        if func.type == "identifier":
            name = _read_text(func, source)
            if not _binding(bindings, name, node.start_byte):
                signal = {"owner": "this", "name": name}
        elif func.type == "field_expression":
            receiver = func.child_by_field_name("argument")
            field = func.child_by_field_name("field")
            op = func.child_by_field_name("operator")
            if receiver and field and op:
                signal = _instance(_read_text(field, source), _read_text(receiver, source),
                                   _read_text(op, source), bindings, node.start_byte)
        return {"qt_event": "emit", "qt_signal": signal}, node.named_children

    if func.type not in {"identifier", "qualified_identifier", "field_expression"}:
        return None
    match = _CONNECT.fullmatch(_read_text(func, source))
    if not match:
        return None
    if func.type != "qualified_identifier" and (
            not owner or (owner, match[1]) in methods or _binding(bindings, match[1], node.start_byte)):
        return None
    arguments = node.child_by_field_name("parameters" if recovered else "arguments")
    args = [c for c in arguments.named_children if not c.is_extra] if arguments else []
    if len(args) not in (3, 4) and not (len(args) == 5 and match[1] == "connect"):
        return None
    implicit = len(args) == 3
    signal = _pointer(args[1], source)
    handler = None if implicit else _pointer(args[3], source)
    if not (signal and handler):
        sig = _LEGACY.fullmatch(_read_text(args[1], source))
        if not sig or sig[1] != "SIGNAL":
            return None
        slot = _LEGACY.fullmatch(_read_text(args[2 if implicit else 3], source))
        receiver = "this" if implicit else _read_text(args[2], source)
        signal = _legacy(sig, _read_text(args[0], source), bindings, node.start_byte)
        handler = None
        if slot and slot[1] == "SLOT" and (not implicit or match[1] == "connect"):
            handler = _legacy(slot, receiver, bindings, node.start_byte)
    expressions = [args[0]] if implicit else [args[0], args[2], *args[4:]]
    return {"qt_event": match[1], "qt_signal": signal, "qt_handler": handler}, expressions


def resolve_cpp_qt_event(call: dict, lookup: CppTypeLookup,
                         methods: dict[tuple[str, str], set[str]]) -> dict | None:
    """Resolve one parsed event against the C++ resolver's visible class/member indexes."""
    caller = call["caller_nid"]
    if caller not in lookup.nodes:
        return None
    path, at = call["source_file"], call["cpp_call_byte"]
    enclosing = lookup.nodes[caller].get("_cpp_qualified", "").rpartition("::")[0]
    scope = enclosing or call["cpp_call_scope"]

    def member(ref: dict | None, kind: str | None) -> str | None:
        if not ref:
            return None
        owner, name = ref["owner"], ref["name"]
        if owner == "this":
            if not enclosing:
                return None
            owner = "::" + enclosing
        cls = lookup.resolve(owner, ref.get("scope") or scope, path, ref.get("position", at),
                             ref.get("operator", "."), use_source=path, use_position=at)
        if cls is None:
            return None
        legacy = "parameters" in ref
        declaring = lookup.member_owner(cls, name, "method_set" if legacy else "method")
        if not isinstance(declaring, str):
            return None
        candidates = methods.get((declaring, name), set())
        if len(candidates) != 1:
            return None
        target = lookup.nodes[next(iter(candidates))]
        if legacy:
            matches = sum(r.get("qt_kind") == kind and r.get("qt_parameters") == ref["parameters"]
                          for r in target.get("_cpp_member_records", ()))
            if matches != 1:
                return None
        elif kind and target.get("type") != kind:
            return None
        return target["id"]

    event = call["qt_event"]
    signal = member(call["qt_signal"], "signal")
    if not signal:
        return None
    if event == "emit":
        src, dst = caller, signal
        inferred = "operator" in call["qt_signal"]
    else:
        inferred = "parameters" in call["qt_signal"]
        src, dst = signal, member(call["qt_handler"], "slot" if inferred else None)
        if inferred and dst:
            slot_params = call["qt_handler"]["parameters"]
            if call["qt_signal"]["parameters"][:len(slot_params)] != slot_params:
                return None
    if not dst or src == dst:
        return None
    return {"source": src, "target": dst, "relation": event + "s", "context": "qt_" + event,
            "source_file": path, "source_location": call["source_location"],
            "confidence": "INFERRED" if inferred else "EXTRACTED", "weight": 1.0}
