"""Static access from C++ Qt calls to the loaded QML object tree."""
import posixpath
from collections import defaultdict
from functools import cache
from typing import NamedTuple

from graphify.extractors.base import _read_text


_ENGINE_METHODS = {"load", "loadFromModule", "loadData", "rootObjects"}
_RELATIONS = {
    "load": ("loads", "qml_load"),
    "loadFromModule": ("loads", "qml_load_from_module"),
    "rootObjects": ("references", "qml_root"),
    "findChild": ("references", "qml_find_child"),
    "invokeMethod": ("calls", "qml_invoke"),
    "property": ("reads_from", "qml_property_read"),
    "setProperty": ("writes_to", "qml_property_write"),
}

_RECURSIVE_FIND = {"Qt::FindChildrenRecursively", "Qt::FindChildOption::FindChildrenRecursively"}


class _Target(NamedTuple):
    path_or_uri: str
    module_type: str = ""
    children: tuple[str, ...] = ()


def _args(node):
    return [c for c in node.named_children if not c.is_extra] if node else []


def _constructor(node, source):
    name = node.child_by_field_name("function") or node.child_by_field_name("type")
    return _read_text(name, source) if name else ""


def _local_literal(text):
    if text.startswith(("qrc:", ":/")):
        return ""
    if ":" in text.partition("/")[0] and text[1:3] not in (":/", ":\\"):
        return "./" + text
    return text


def _literal(node, source, *, url=False):
    local = False
    for _ in range(5):
        if not node or node.has_error:
            break
        if node.type == "user_defined_literal":
            parts = _args(node)
            if len(parts) != 2 or _read_text(parts[1], source) not in {"_qs", "_s", "_L1"}:
                break
            node = parts[0]
        if url and node.type == "raw_string_literal":
            text = next((_read_text(c, source) for c in node.named_children
                         if c.type == "raw_string_content"), "")
            return _local_literal(text) if local else text
        if node.type == "string_literal":
            parts = _args(node)
            if len(parts) == 1 and parts[0].type == "string_content":
                text = _read_text(parts[0], source)
            elif url and all(c.type == "string_content" or (
                c.type == "escape_sequence" and _read_text(c, source) == "\\\\"
            ) for c in parts):
                text = "".join(_read_text(c, source) for c in parts).replace("\\\\", "\\")
            else:
                break
            return _local_literal(text) if local else text
        if node.type in {"call_expression", "compound_literal_expression"}:
            fn = _constructor(node, source)
            if fn not in {"QStringLiteral", "QLatin1String"} and not (
                url and fn in {"QUrl", "QUrl::fromLocalFile"}
            ):
                break
            local |= fn == "QUrl::fromLocalFile"
            args = _args(node.child_by_field_name("arguments") or node.child_by_field_name("value"))
        elif url and node.type in {"argument_list", "initializer_list"}:
            args = _args(node)
        else:
            break
        if len(args) != 1:
            break
        node = args[0]
    return ""


def _first_root(call, source):
    parent = call.parent
    if parent.type == "subscript_expression":
        indices = _args(parent.child_by_field_name("indices"))
        if len(indices) == 1 and _read_text(indices[0], source) == "0":
            return parent
    elif parent.type == "field_expression" and parent.parent.type == "call_expression":
        name = _read_text(parent.child_by_field_name("field"), source)
        args = _args(parent.parent.child_by_field_name("arguments"))
        if (name in {"first", "front", "constFirst"} and not args) or (
            name in {"at", "value"} and len(args) == 1 and _read_text(args[0], source) == "0"
        ):
            return parent.parent
    return None


def _postorder(body):
    pending = [(body, False)]
    while pending:
        node, visited = pending.pop()
        if visited:
            yield node
        elif node.type not in {"lambda_expression", "function_definition", "ERROR"}:
            if node.type in {"call_expression", "init_declarator", "declaration",
                             "assignment_expression"}:
                pending.append((node, True))
            pending.extend((c, False) for c in reversed(node.named_children))


def _collect_body(owner, source, calls):
    from graphify.extractors.engine import _cpp_call_name, _cpp_local_binding_ranges

    body = owner.child_by_field_name("body")
    if not body:
        return
    bindings = _cpp_local_binding_ranges(body, source)
    engines, urls, objects = {}, {}, {}

    def binding(expr):
        if expr and expr.type == "identifier":
            ranges = bindings.get(_read_text(expr, source), ())
            return max((start for start, end, *_ in ranges if start <= expr.start_byte < end),
                       default=None)
        return expr

    for node in _postorder(body):
        if node.type == "assignment_expression":
            key = binding(node.child_by_field_name("left"))
            objects.pop(key, None)
            urls.pop(key, None)
            engines.pop(key, None)
            continue
        if node.type in {"declaration", "init_declarator"}:
            value = node.child_by_field_name("value")
            decl = node if node.type == "init_declarator" else node.child_by_field_name("declarator")
            if not value or not decl:
                continue
            typ = _constructor(decl.parent, source)
            if target := objects.get(binding(value)):
                objects[decl.start_byte] = target
            elif typ == "QUrl" or (typ == "auto" and _constructor(value, source) in {
                "QUrl", "QUrl::fromLocalFile"
            }):
                urls[decl.start_byte] = _literal(value, source, url=True)
            continue

        fn = node.child_by_field_name("function")
        if not fn or node.has_error:
            continue
        args = _args(node.child_by_field_name("arguments"))
        if fn.type == "field_expression":
            method = _cpp_call_name(fn.child_by_field_name("field"), source)
            receiver = fn.child_by_field_name("argument")
            if urls:
                urls.pop(binding(receiver), None)
        elif fn.type == "qualified_identifier" and args:
            method = _cpp_call_name(fn.child_by_field_name("name"), source)
            scope = fn.child_by_field_name("scope")
            if method != "invokeMethod" or not scope or _read_text(scope, source) != "QMetaObject":
                continue
            receiver = args.pop(0)
        else:
            continue
        sites = calls.get((node.start_byte, method))
        if not sites:
            continue
        site = sites.pop()
        member = ""
        if method in _ENGINE_METHODS:
            engine = site["cpp_receiver_byte"]
            if method == "rootObjects":
                target, end = engines.get(engine, (None, 0))
                root = _first_root(node, source)
                if not target or args or node.start_byte >= end or root is None:
                    continue
                objects[root] = target
            else:
                target = None
                if method == "load" and len(args) == 1:
                    url = urls.get(binding(args[0])) or _literal(args[0], source, url=True)
                    if url:
                        target = _Target(url)
                elif method == "loadFromModule" and len(args) == 2:
                    uri, name = (_literal(arg, source) for arg in args)
                    if uri and name:
                        target = _Target(uri, name)
                block = node.parent.parent
                known, end = engines.get(engine, (None, 0))
                same = target is not None and known == target
                if ((engine not in engines or same) and node.parent.type == "expression_statement"
                        and block.type == "compound_statement"
                        and (owner.type != "lambda_expression"
                             or owner.start_byte <= engine < owner.end_byte)):
                    engines[engine] = target, max(end, block.end_byte)
                elif not same:
                    engines[engine] = None, 0
                if not target:
                    continue
        else:
            target = objects.get(binding(receiver))
            if not target or not args:
                continue
            name = _literal(args[0], source)
            if method == "findChild" and name and (len(args) == 1 or (
                len(args) == 2 and _read_text(args[1], source) in _RECURSIVE_FIND
            )):
                target = target._replace(children=(*target.children, name))
                objects[node] = target
            elif (method in {"property", "setProperty"} and name.isidentifier()
                  and not name[0].isupper() and len(args) == (1 if method == "property" else 2)):
                member = name
            elif (method == "invokeMethod" and fn.type == "qualified_identifier"
                  and name.isidentifier()):
                member = name + "()"
            else:
                continue
        site["_qt_access"] = [*target, member]


def collect_qt_access(root, source: bytes, result: dict) -> None:
    """Keep facts on raw calls so caller ID remaps and cache relocation apply to them."""
    if b"QQmlApplicationEngine" not in source:
        return
    owners = {}
    calls = defaultdict(list)
    for site in result.get("raw_calls", ()):
        method, offset = site.get("callee"), site.get("cpp_call_byte")
        if offset is None or (method not in _RELATIONS and method != "loadData"):
            continue
        if method in _ENGINE_METHODS:
            chain = site.get("cpp_receiver_chain", ())
            if (site.get("cpp_receiver_byte") is None or len(chain) != 1
                    or (site.get("cpp_receiver_type"), chain[0][1]) not in {
                        ("QQmlApplicationEngine", "."), ("QQmlApplicationEngine*", "->")
                    }):
                continue
        calls[offset, method].append(site)
        if method in {"load", "loadFromModule"}:
            owner = root.descendant_for_byte_range(offset, offset)
            while owner and owner.type not in {"function_definition", "lambda_expression"}:
                owner = owner.parent
            if owner:
                owners[owner.start_byte] = owner
    for owner in owners.values():
        _collect_body(owner, source, calls)


def _unique(ids):
    return next(iter(ids)) if len(ids) == 1 else None


def _local_path(path: str, *, load=False) -> str:
    path = path.replace("\\", "/")
    if path.startswith("//") or "://" in path:
        return ""
    if path[1:3] == ":/" and path[0].isascii() and path[0].isalpha():
        if ":" in path[2:]:
            return ""
        return path[0].upper() + ":" + posixpath.normpath(path[2:])
    if load and ":" in path.partition("/")[0]:
        return ""
    return posixpath.normpath(path)


def resolve_qt_access(per_file, all_nodes, all_edges, resources, modules) -> None:
    """Resolve those facts against source-backed QML declarations."""
    sites = [site for result in per_file for site in result.get("raw_calls", ())
             if "_qt_access" in site]
    if not sites:
        return
    nodes = {n["id"]: n for n in all_nodes if n.get("source_file") and not n.get("_qml_stub")}
    files = defaultdict(set)
    for nid, node in nodes.items():
        path = _local_path(node["source_file"])
        if path.endswith(".qml") and node["label"] == posixpath.basename(path):
            files[path].add(nid)
    file_ids = {nid for ids in files.values() for nid in ids}
    children, members = defaultdict(set), defaultdict(set)
    for edge in all_edges:
        owner, child = edge["source"], edge["target"]
        if owner not in nodes or child not in nodes:
            continue
        path = nodes[owner]["source_file"]
        if not path.endswith(".qml") or nodes[child]["source_file"] != path:
            continue
        if edge["relation"] == "contains" and not nodes[child].get("_qml_inline"):
            children[owner].add(child)
        elif edge["relation"] == "defines" and edge.get("context") not in {"signal", "enum"}:
            members[owner, nodes[child]["label"]].add(child)

    @cache
    def descendants(owner):
        named = defaultdict(set)
        pending, seen = [owner], {owner}
        while pending:
            for child in children.get(pending.pop(), ()):
                if child not in seen:
                    seen.add(child)
                    pending.append(child)
                    if name := nodes[child].get("_qml_object_name"):
                        named[name].add(child)
        return named

    for site in sites:
        caller = site["caller_nid"]
        path, typ, names, member = site["_qt_access"]
        if typ:
            ids = modules.get((path, typ), ())
        elif path.startswith(("qrc:/", ":/")):
            ids = resources.get(posixpath.normpath(path.partition(":")[2]), ())
        else:
            path = _local_path(path, load=True)
            if not path:
                continue
            ids = files.get(path, set())
            if not path.startswith("/") and path[1:3] != ":/":
                base = posixpath.dirname(_local_path(site["source_file"]))
                ids = ids | files.get(_local_path(posixpath.join(base, path)), set())
        target = _unique(ids)
        if target not in file_ids or caller not in nodes:
            continue
        relation, context = _RELATIONS[site["callee"]]
        if relation != "loads":
            target = _unique(children.get(target, ()))
            for name in names:
                target = _unique(descendants(target).get(name, ()))
            if member:
                target = _unique(members.get((target, member), ()))
            if not target:
                continue
        all_edges.append(dict(
            source=caller, target=target, relation=relation, context=context,
            confidence="EXTRACTED" if relation == "loads" else "INFERRED", weight=1.0,
            source_file=site["source_file"], source_location=site["source_location"],
        ))
