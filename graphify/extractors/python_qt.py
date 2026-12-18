"""Static Qt metadata for the existing Python and QML extractors."""
from __future__ import annotations

import ast
import posixpath
import re
from collections import Counter, defaultdict
from copy import copy
from functools import cache

from graphify.extractors.base import _make_id
from graphify.ids import DeclIdRegistry


_PACKAGES = {"PySide2", "PySide6", "PyQt5", "PyQt6"}
_ROOT_CONTEXT_TYPES = {
    "QQmlEngine": "QtQml", "QQmlApplicationEngine": "QtQml",
    "QQuickView": "QtQuick", "QQuickWidget": "QtQuickWidgets",
}
_MEMBERS = {"Signal": "signal", "pyqtSignal": "signal", "Slot": "slot",
            "pyqtSlot": "slot", "Property": "property", "pyqtProperty": "property"}
_REGISTRATIONS = {
    "qmlRegisterType", "qmlRegisterUncreatableType", "qmlRegisterUncreatableMetaObject",
    "qmlRegisterSingletonType", "qmlRegisterSingletonInstance",
}
_VERSION_ARGS = (("uri",), ("major", "version_major", "versionMajor", "majorVersion"),
                 ("minor", "version_minor", "versionMinor", "minorVersion"))
_INSTANCE_ARGS = ("instance", "singletonInstance", "singleton_instance")
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_ASSIGNMENTS = (ast.Assign, ast.AnnAssign)
_SCOPES = (*_FUNCTIONS, ast.ClassDef, ast.Lambda, ast.ListComp,
           ast.SetComp, ast.DictComp, ast.GeneratorExp)
_LOCAL = "local:"


def _path(expr):
    parts = []
    while isinstance(expr, ast.Attribute):
        parts.append(expr.attr)
        expr = expr.value
    return ".".join([expr.id, *reversed(parts)]) if isinstance(expr, ast.Name) else ""


def _qt_symbol(path):
    parts = path.split(".")
    if len(parts) != 3 or parts[0] not in _PACKAGES:
        return ""
    package, module, name = parts
    expected = "QtCore" if name in _MEMBERS else _ROOT_CONTEXT_TYPES.get(name, "QtQml")
    if module == expected or (module == "Qt" and package.startswith("PyQt")):
        return name
    return ""


def _argument(call, index, *names):
    if not isinstance(call, ast.Call) or any(isinstance(a, ast.Starred) for a in call.args):
        return None
    args = [call.args[index]] if index is not None and index < len(call.args) else []
    for kw in call.keywords:
        if kw.arg is None:
            return None
        if kw.arg in names:
            args.append(kw.value)
    return args[0] if len(args) == 1 else None


def _text(expr):
    value = expr.value if isinstance(expr, ast.Constant) else None
    if isinstance(value, bytes) and value.isascii():
        value = value.decode("ascii")
    return value if isinstance(value, str) else ""


def _literal(expr, *, dotted=False):
    value = _text(expr)
    parts = value.split(".") if dotted else [value]
    return value if all(part.isidentifier() for part in parts) else ""


def _qml_version(major, minor):
    if not isinstance(major, ast.Constant) or not isinstance(minor, ast.Constant):
        return ""
    if any(type(v) is not int or not 0 <= v <= 65535 for v in (major.value, minor.value)):
        return ""
    return f"{major.value}.{minor.value}"


def _imports(stmt):
    if isinstance(stmt, ast.Import):
        for item in stmt.names:
            root = item.name.partition(".")[0]
            yield item.asname or root, item.name if item.asname else root
    elif isinstance(stmt, ast.ImportFrom):
        prefix = "." * stmt.level + (stmt.module + "." if stmt.module else "")
        for item in stmt.names:
            yield item.asname or item.name, prefix + item.name


def _local_nodes(body):
    pending = list(reversed(body))
    while pending:
        node = pending.pop()
        yield node
        if not isinstance(node, _SCOPES):
            pending.extend(reversed(list(ast.iter_child_nodes(node))))


def _writes(node):
    writes = Counter()
    imports = set()
    if isinstance(node, _FUNCTIONS):
        args = ast.iter_child_nodes(node.args)
        writes.update(arg.arg for arg in args if isinstance(arg, ast.arg))
    for item in _local_nodes(node.body):
        if isinstance(item, (*_FUNCTIONS, ast.ClassDef)):
            if not any(_path(d) == f"{item.name}.setter" for d in item.decorator_list):
                writes[item.name] += 1
        elif isinstance(item, (ast.Name, ast.Attribute)) and not isinstance(item.ctx, ast.Load):
            if path := _path(item):
                writes[path] += 1
        elif isinstance(item, (ast.Import, ast.ImportFrom)):
            imports.update(_imports(item))
        elif isinstance(item, (ast.Global, ast.Nonlocal)):
            writes.update(item.names)
        elif isinstance(item, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and item.name:
            writes[item.name] += 1
        elif isinstance(item, ast.MatchMapping) and item.rest:
            writes[item.rest] += 1
    writes.update(name for name, _ in imports)
    return writes


class _Scope:
    """Only a single preceding binding can prove a name or an instance."""

    def __init__(self, node, outer=None):
        self.writes = _writes(node)
        self.names = {}
        self.instances = {}
        self.callbacks = {}
        self.texts = {}
        if outer is not None and "*" not in self.writes:
            self.names = {k: v for k, v in outer.names.items() if k not in self.writes}
            self.texts = {k: v for k, v in outer.texts.items() if k not in self.writes}
            self.instances = {k: v for k, v in outer.instances.items()
                              if k.partition(".")[0] not in self.writes and k not in self.writes}
            self.callbacks = {k: v for k, v in outer.callbacks.items() if k not in self.writes}
            if isinstance(node, _FUNCTIONS):
                args = node.args
                for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs):
                    if arg.annotation is None or self.writes[arg.arg] != 1:
                        continue
                    annotation = outer.name(arg.annotation)
                    symbol = _qt_symbol(annotation)
                    if symbol == "QQmlContext" or symbol in _ROOT_CONTEXT_TYPES:
                        self.instances[arg.arg] = annotation

    def branch(self):
        child = copy(self)
        child.names = self.names.copy()
        child.instances = self.instances.copy()
        child.callbacks = self.callbacks.copy()
        child.texts = self.texts.copy()
        return child

    def text(self, expr):
        return self.texts.get(expr.id, "") if isinstance(expr, ast.Name) else _text(expr)

    def name(self, expr):
        path = _path(expr)
        head, dot, tail = path.partition(".")
        if head not in self.names or (dot and path in self.writes):
            return ""
        return self.names[head] + dot + tail

    def qt(self, expr):
        return _qt_symbol(self.name(expr.func if isinstance(expr, ast.Call) else expr))

    def instance(self, expr):
        if isinstance(expr, ast.Call):
            if isinstance(expr.func, ast.Attribute) and expr.func.attr == "rootContext":
                if expr.args or expr.keywords or _path(expr.func) in self.writes:
                    return ""
                host = self.instance(expr.func.value)
                if _qt_symbol(host) in _ROOT_CONTEXT_TYPES:
                    return host.partition(".")[0] + ".QtQml.QQmlContext"
                return ""
            return self.name(expr.func)
        return self.instances.get(_path(expr), "")

    def bind(self, stmt):
        if "*" in self.writes:
            return
        for name, path in _imports(stmt):
            if self.writes[name] == 1:
                self.names[name] = path
        if not isinstance(stmt, _ASSIGNMENTS):
            return
        targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
        for target in targets:
            key = _path(target)
            if not key or self.writes[key] != 1:
                continue
            if isinstance(target, ast.Name) and (text := _text(stmt.value)):
                self.texts[key] = text
            elif isinstance(target, ast.Name) and (name := self.name(stmt.value)):
                self.names[key] = name
            elif isinstance(target, ast.Name) or (
                key.rpartition(".")[0] == "self" and "self" in self.instances
            ):
                if instance := self.instance(stmt.value):
                    self.instances[key] = instance


def _edge(source, target, context, line, relation="references", confidence="EXTRACTED"):
    return dict(source=source["id"], target=target, relation=relation, context=context,
                source_file=source["source_file"], source_location=f"L{line}",
                confidence=confidence, weight=1.0)


def _property_edges(member, spec, line, members):
    for index, arg, role in ((1, "fget", "read"), (2, "fset", "write"),
                             (3, "freset", "reset"), (4, "fdel", "delete"),
                             (None, "notify", "notify")):
        value = _argument(spec, index, arg)
        target = members.get(value.id) if isinstance(value, ast.Name) else None
        if not target or target.get("type") == "property":
            continue
        matches = target.get("type") == "signal" if role == "notify" else target.get("_callable")
        if matches:
            yield _edge(member, target["id"], f"property_{role}", line)


def _public_name(spec, default, scope):
    if isinstance(spec, ast.Call) and any(k.arg in {"name", None} for k in spec.keywords):
        return scope.text(_argument(spec, None, "name")) or default
    return default


def _members(result, cls, owner, scope, nodes, methods):
    members = {}
    for stmt in cls.body:
        scope.bind(stmt)
        if isinstance(stmt, _FUNCTIONS):
            name = stmt.name
            edge = methods.get(f"L{stmt.lineno}")
            if not edge:
                continue
            member = nodes[edge["target"]]
            if scope.writes[name] != 1:
                member["_qt_shadowed"] = True
                continue
            if (member["label"] != f".{name}()"
                    or member["source_location"] != edge["source_location"]):
                continue
            specs = [d for d in stmt.decorator_list
                     if _MEMBERS.get(scope.qt(d)) in {"slot", "property"}]
            if not specs:
                members[name] = member
                continue
        elif isinstance(stmt, _ASSIGNMENTS):
            targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
            if len(targets) != 1 or not isinstance(targets[0], ast.Name):
                continue
            name, spec = targets[0].id, stmt.value
            if scope.writes[name] != 1 or not isinstance(spec, ast.Call):
                continue
            kind = _MEMBERS.get(scope.qt(spec))
            if kind not in {"signal", "property"}:
                continue
            nid = _make_id(owner["id"], name)
            if nid in nodes:
                nid = DeclIdRegistry().resolve(nid, name, kind, nodes)
            label = name + ("()" if kind == "signal" else "")
            member: dict = dict(id=nid, label=label, file_type="code",
                                source_file=owner["source_file"], source_location=f"L{stmt.lineno}")
            edge = _edge(owner, nid, kind, stmt.lineno, "defines")
            nodes[nid] = member
            result["nodes"].append(member)
            result["edges"].append(edge)
            specs = [spec]
        else:
            continue
        kind = _MEMBERS[scope.qt(specs[0])]
        member["type"] = edge["context"] = kind
        if kind == "property":
            result["edges"].extend(_property_edges(member, specs[0], stmt.lineno, members))
        else:
            public = {_public_name(d, name, scope) for d in specs} - {""}
            if public != {name}:
                member.setdefault("metadata", {})["qt_names"] = sorted(public)
        members[name] = member
    return members


def _registration(call, api, scope):
    nargs = len(call.args) + len(call.keywords)
    if nargs not in (5, 6):
        return
    instance_only = api == "qmlRegisterSingletonInstance" and nargs == 5
    start = 0 if instance_only else 1
    module, major, minor = (_argument(call, i, *names) for i, names in enumerate(_VERSION_ARGS, start))
    uri = _literal(module, dotted=True)
    version = _qml_version(major, minor)
    if not uri or not version:
        return
    alias = _literal(_argument(call, start + 3, "qml_name", "qmlName", "typeName", "name"))
    if not alias:
        return
    if instance_only:
        ref = scope.instance(_argument(call, 4, *_INSTANCE_ARGS))
    elif api == "qmlRegisterUncreatableMetaObject":
        meta = _argument(call, 0, "staticMetaObject", "metaObject")
        if not isinstance(meta, ast.Attribute) or meta.attr != "staticMetaObject":
            return
        ref = scope.name(meta.value)
    else:
        ref = scope.name(_argument(call, 0, "type", "type_obj", "typeObject"))
        if api == "qmlRegisterSingletonInstance":
            instance = _argument(call, 5, *_INSTANCE_ARGS)
            if instance is None or scope.instance(instance) not in ("", ref):
                ref = ""
    kind = "singleton" if api.startswith("qmlRegisterSingleton") else "type"
    yield kind, alias, ref, uri, version


def _context_property(call, scope):
    if len(call.args) + len(call.keywords) != 2:
        return None
    if _path(call.func) in scope.writes or _qt_symbol(scope.instance(call.func.value)) != "QQmlContext":
        return None
    alias = _literal(_argument(call, 0, "name"))
    if alias:
        return "context", alias, scope.instance(_argument(call, 1, "value", "object", "obj")), "", ""
    return None


def _event_edge(signal, callback, operation, line, direct=False):
    if not signal or signal.get("type") != "signal" or not callback:
        return None
    if operation == "emit":
        source, target = callback, signal
    else:
        if not callback.get("_callable") or callback.get("type") == "property":
            return None
        source, target = signal, callback
    if source["id"] != target["id"]:
        return _edge(source, target["id"], "qt_" + operation, line, operation + "s",
                     "EXTRACTED" if direct else "INFERRED")


def _imported(path):
    return "." in path and not path.startswith(_LOCAL)


def _signal_edge(call, scope, caller, members, pending):
    operation = call.func.attr
    signal = call.func.value
    if isinstance(signal, ast.Subscript):
        signal = signal.value
    if not isinstance(signal, ast.Attribute) or _path(signal) in scope.writes:
        return None
    sender = scope.instance(signal.value)
    source = members.get(sender, {}).get(signal.attr)
    if not _imported(sender) and (not source or source.get("type") != "signal"):
        return None
    direct = _path(signal.value) == "self"
    receiver = name = ""
    if operation == "emit":
        target = caller
    else:
        slot = _argument(call, 0, "slot")
        if isinstance(slot, ast.Name):
            target = scope.callbacks.get(slot.id)
        elif isinstance(slot, ast.Attribute) and _path(slot) not in scope.writes:
            receiver = scope.instance(slot.value)
            name = slot.attr
            target = members.get(receiver, {}).get(name)
            direct = direct and _path(slot.value) == "self"
        else:
            return None
    if source and target:
        return _event_edge(source, target, operation, call.lineno, direct)
    if not target and not _imported(receiver):
        return None
    # Local node ids can change during corpus-wide collision resolution.
    if target:
        receiver, name = "", (target["label"], target["source_location"])
    pending.append((operation, call.lineno, sender, signal.attr, receiver, name))


def extract_python_qt(source: bytes, result: dict) -> None:
    if (b"PySide" not in source and b"PyQt" not in source
            and not re.search(rb"\.(?:connect|disconnect|emit)\s*\(", source)):
        # A plain Python class can supply an imported handler. Only inspect it
        # for shadowing if an assignment could replace one of its methods.
        if b"class" not in source or b"=" not in source:
            return
        names = {n["label"][1:-2].encode() for n in result["nodes"]
                 if n.get("_callable") and n["label"].startswith(".")}
        if not names or not any(m[1] in names for m in re.finditer(rb"\b(\w+)\s*[:=]", source)):
            return
    try:
        tree = ast.parse(source.decode("utf-8-sig"))
    except (SyntaxError, ValueError, RecursionError):
        return
    nodes = {n["id"]: n for n in result["nodes"]}
    classes = {(n["label"], n["source_location"]): n for n in nodes.values()
               if n.get("_callable_class")}
    functions = {n["source_location"]: n for n in nodes.values() if n.get("_callable")}
    methods = defaultdict(dict)
    for edge in result["edges"]:
        if edge["relation"] == "method" and edge["target"] in nodes:
            methods[edge["source"]][edge["source_location"]] = edge
    bindings = []
    events = []
    members = {}
    module = _Scope(tree)
    constants = {
        target.id: stmt.value
        for stmt in tree.body if isinstance(stmt, _ASSIGNMENTS)
        for target in (stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target])
        if isinstance(target, ast.Name) and module.writes[target.id] == 1
    }
    uri = _literal(constants.get("QML_IMPORT_NAME"), dotted=True)
    major = constants.get("QML_IMPORT_MAJOR_VERSION")
    minor = constants.get("QML_IMPORT_MINOR_VERSION", ast.Constant(0))
    version = _qml_version(major, minor)

    def scan_class(cls, outer, lexical):
        owner = classes.get((cls.name, f"L{cls.lineno}"))
        if not owner or outer.writes[cls.name] != 1:
            return
        path = _LOCAL + owner.get("metadata", {}).get("type_path", cls.name)
        decorators = {outer.qt(d): d for d in cls.decorator_list}
        named = decorators.get("QmlNamedElement")
        alias = _literal(_argument(named, 0, "name")) if named else ""
        if "QmlElement" in decorators and not named:
            alias = cls.name
        if alias and (uri or not module.writes["QML_IMPORT_NAME"]):
            kind = "singleton" if "QmlSingleton" in decorators else "type"
            bindings.append((kind, alias, path, uri, version))

        outer.names[cls.name] = path
        scope = _Scope(cls, lexical)
        members[path] = _members(result, cls, owner, scope, nodes, methods[owner["id"]])
        bodies = []
        fields = Counter()
        for stmt in cls.body:
            if isinstance(stmt, ast.ClassDef):
                scan_class(stmt, scope, lexical)
            elif isinstance(stmt, _FUNCTIONS):
                local = _Scope(stmt, lexical)
                args = stmt.args.posonlyargs + stmt.args.args
                method_decorators = {_path(d) for d in stmt.decorator_list}
                if (args and args[0].arg == "self" and local.writes["self"] == 1
                        and not method_decorators.intersection({"staticmethod", "classmethod"})):
                    local.instances["self"] = path
                    fields.update({k: v for k, v in local.writes.items() if k.startswith("self.")})
                bodies.append((stmt, local))
        for field in fields:
            if hidden := members[path].pop(field.removeprefix("self."), None):
                hidden["_qt_shadowed"] = True
        init_fields = {}
        for method, local in sorted(bodies, key=lambda pair: pair[0].name != "__init__"):
            if "self" in local.instances:
                local.instances.update(init_fields)
            edge = methods[owner["id"]].get(f"L{method.lineno}")
            scan(method.body, local, nodes[edge["target"]] if edge else None)
            if method.name == "__init__":
                init_fields = {k: v for k, v in local.instances.items() if fields[k] == 1}

    def scan_call(call, scope, caller):
        api = scope.qt(call)
        if api in _REGISTRATIONS:
            bindings.extend(_registration(call, api, scope))
        elif isinstance(call.func, ast.Attribute):
            if call.func.attr == "setContextProperty":
                if binding := _context_property(call, scope):
                    bindings.append(binding)
            elif call.func.attr in {"connect", "disconnect", "emit"}:
                if edge := _signal_edge(call, scope, caller, members, events):
                    result["edges"].append(edge)

    def scan(block, scope, caller):
        for stmt in block:
            if isinstance(stmt, ast.ClassDef):
                scan_class(stmt, scope, scope)
            elif isinstance(stmt, _FUNCTIONS):
                function = functions.get(f"L{stmt.lineno}")
                if function and scope.writes[stmt.name] == 1:
                    scope.callbacks[stmt.name] = function
                scan(stmt.body, _Scope(stmt, scope), function)
            elif isinstance(stmt, (ast.Try, ast.TryStar)):
                success = scope.branch()
                scan(stmt.body, success, caller)
                scan(stmt.orelse, success, caller)
                for handler in stmt.handlers:
                    scan(handler.body, scope.branch(), caller)
                scan(stmt.finalbody, scope.branch(), caller)
            elif isinstance(stmt, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith)):
                for expr in ast.iter_child_nodes(stmt):
                    if not isinstance(expr, ast.stmt):
                        for call in _local_nodes([expr]):
                            if isinstance(call, ast.Call):
                                scan_call(call, scope, caller)
                scan(stmt.body, scope.branch(), caller)
                if not isinstance(stmt, (ast.With, ast.AsyncWith)):
                    scan(stmt.orelse, scope.branch(), caller)
            else:
                for call in _local_nodes([stmt]):
                    if isinstance(call, ast.Call):
                        scan_call(call, scope, caller)
                scope.bind(stmt)

    scan(tree.body, module, result["nodes"][0] if result["nodes"] else None)
    if events and result["nodes"]:
        result["python_qt_events"] = events
        result["nodes"][0]["_qt_event_sites"] = True
    if bindings:
        result["python_qml_bindings"] = [
            (kind, alias, _binding_path(name), uri, version)
            for kind, alias, name, uri, version in bindings
        ]


def _binding_path(name):
    if "." in name:
        return name
    return name.removeprefix(_LOCAL) if name.startswith(_LOCAL) else ""


def _targets(name, here, classes, modules):
    """A nested class path is not an import of a same-named module."""
    if name.startswith(_LOCAL) or "." not in name:
        return classes.get((here, name.removeprefix(_LOCAL)), set())
    qualified = name.lstrip(".")
    level = len(name) - len(qualified)
    base = here
    for _ in range(level):
        if not base:
            return set()
        base = posixpath.dirname(base)
    parts = qualified.split(".")
    targets = set()
    for split in range(0 if level else 1, len(parts)):
        module = "/".join(parts[:split])
        if level:
            module = posixpath.join(base, module) if module else base
        files = {path for key, path in modules.get(posixpath.basename(module), ())
                 if key == module or not level and key.endswith("/" + module)}
        if len(files) == 1:
            type_path = ".".join(parts[split:])
            targets.update(classes.get((next(iter(files)), type_path), ()))
    return targets


def _python_type_index(nodes):
    classes, modules = defaultdict(set), defaultdict(set)
    files = set()
    for n in nodes:
        if not (n.get("source_file") or "").endswith(".py"):
            continue
        path = n["source_file"].replace("\\", "/")
        files.add(path)
        if n.get("_callable_class"):
            type_path = n.get("metadata", {}).get("type_path", n["label"])
            classes[path, type_path].add(n["id"])
    for path in files:
        module = path.removesuffix(".py")
        if posixpath.basename(module) == "__init__":
            module = posixpath.dirname(module)
        modules[posixpath.basename(module)].add((module, path))
    return classes, modules


def python_qt_bindings(per_file, nodes):
    bindings = [(result["nodes"][0]["source_file"].replace("\\", "/"), b)
                for result in per_file if result.get("nodes")
                for b in result.get("python_qml_bindings", ())]
    if not bindings:
        return
    classes, modules = _python_type_index(nodes)
    for here, (kind, alias, name, uri, version) in bindings:
        yield here, kind, alias, uri, version, _targets(name, here, classes, modules) or {None}


def resolve_python_qt_events(per_file, nodes, edges):
    """Resolve imported event endpoints after ids settle, keeping evidence at the wiring site."""
    pending = [r for r in per_file if r and r.get("python_qt_events")]
    if not pending:
        return
    wanted = set()
    for result in pending:
        for _, _, _, signal, receiver, name in result["python_qt_events"]:
            wanted.add(f"{signal}()")
            if receiver:
                wanted.add(f".{name}()")
    by_id = {n["id"]: n for n in nodes if n.get("label") in wanted
             and (n.get("source_file") or "").endswith(".py")
             and not n.get("_qt_shadowed") and not n.get("_py_property")}
    if not any(n.get("type") == "signal" for n in by_id.values()):
        return
    classes, modules = _python_type_index(nodes)
    members = defaultdict(set)
    for edge in edges:
        if edge.get("relation") not in {"defines", "method"}:
            continue
        node = by_id.get(edge["target"])
        if node and (edge["relation"] == "method" or node.get("type") == "signal"):
            name = node["label"].removeprefix(".").removesuffix("()")
            members[edge["source"], name].add(node["id"])

    @cache
    def member(here, path, name):
        owners = _targets(path, here, classes, modules)
        if len(owners) != 1:
            return None
        targets = members.get((next(iter(owners)), name), ())
        return by_id[next(iter(targets))] if len(targets) == 1 else None

    for result in pending:
        site = result["nodes"][0]["source_file"]
        here = site.replace("\\", "/")
        local = {(n["label"], n.get("source_location")): n for n in result["nodes"]}
        for operation, line, sender, signal, receiver, name in result["python_qt_events"]:
            source = member(here, sender, signal)
            target = member(here, receiver, name) if receiver else local.get(tuple(name))
            if event := _event_edge(source, target, operation, line):
                event["source_file"] = site
                edges.append(event)
