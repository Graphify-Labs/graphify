"""Static Qt metadata for the existing Python and QML extractors."""
from __future__ import annotations

import ast
from collections import defaultdict

from graphify.extractors.base import _make_id


_PACKAGES = {"PySide2", "PySide6", "PyQt5", "PyQt6"}
_MEMBERS = {"Signal": "signal", "pyqtSignal": "signal", "Slot": "slot",
            "pyqtSlot": "slot", "Property": "property", "pyqtProperty": "property"}


def _name(expr, imports):
    if isinstance(expr, ast.Name):
        return imports.get(expr.id, expr.id)
    if isinstance(expr, ast.Attribute):
        return f"{_name(expr.value, imports)}.{expr.attr}"
    return ""


def _qt_name(expr, imports):
    path = _name(expr.func if isinstance(expr, ast.Call) else expr, imports)
    return path.split(".")[-1] if path.partition(".")[0] in _PACKAGES else ""


def _literal(call, index):
    if isinstance(call, ast.Call) and len(call.args) > index:
        arg = call.args[index]
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            return arg.value
    return None


def _members(result, cls, owner, imports, nodes, methods):
    signals = {}
    notifications = []
    for stmt in cls.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            edge = methods.get(f".{stmt.name}()")
            if not edge:
                continue
            spec = next((d for d in stmt.decorator_list if _qt_name(d, imports) in _MEMBERS), None)
            if spec is None:
                continue
            member = nodes[edge["target"]]
        elif isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            target = stmt.targets[0] if isinstance(stmt, ast.Assign) else stmt.target
            spec = stmt.value
            if not isinstance(target, ast.Name) or not isinstance(spec, ast.Call):
                continue
            kind = _MEMBERS.get(_qt_name(spec, imports))
            if kind not in {"signal", "property"}:
                continue
            nid = _make_id(owner["id"], target.id)
            if nid in nodes:
                continue
            src = dict(source_file=owner["source_file"], source_location=f"L{stmt.lineno}")
            label = target.id + ("()" if kind == "signal" else "")
            member = dict(id=nid, label=label, file_type="code", **src)
            edge = dict(source=owner["id"], target=nid, relation="defines",
                        confidence="EXTRACTED", weight=1.0, **src)
            result["nodes"].append(member)
            nodes[nid] = member
            result["edges"].append(edge)
            if kind == "signal":
                signals[target.id] = nid
        else:
            continue
        member["type"] = edge["context"] = _MEMBERS[_qt_name(spec, imports)]
        if member["type"] == "property" and isinstance(spec, ast.Call):
            for kw in spec.keywords:
                if kw.arg == "notify" and isinstance(kw.value, ast.Name):
                    notifications.append((member, kw.value.id))
    for member, signal in notifications:
        if signal in signals:
            result["edges"].append(dict(
                source=member["id"], target=signals[signal], relation="references",
                context="property_notify", confidence="EXTRACTED", weight=1.0,
                source_file=owner["source_file"], source_location=member["source_location"],
            ))


def extract_python_qt(source: bytes, result: dict) -> None:
    if b"PySide" not in source and b"PyQt" not in source:
        return
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return
    imports = {}
    for stmt in tree.body:
        if isinstance(stmt, ast.ImportFrom):
            for a in stmt.names:
                imports[a.asname or a.name] = f"{stmt.module or ''}.{a.name}"
        elif isinstance(stmt, ast.Import):
            for a in stmt.names:
                root = a.name.split(".")[0]
                imports[a.asname or root] = a.name if a.asname else root
    if not any(path.partition(".")[0] in _PACKAGES for path in imports.values()):
        return

    nodes = {n["id"]: n for n in result["nodes"]}
    classes = {n["label"]: n for n in nodes.values() if n.get("_callable_class")}
    methods = defaultdict(dict)
    for edge in result["edges"]:
        if edge["relation"] == "method" and edge["target"] in nodes:
            methods[edge["source"]][nodes[edge["target"]]["label"]] = edge
    bindings = []
    for cls in tree.body:
        if not isinstance(cls, ast.ClassDef) or cls.name not in classes:
            continue
        owner = classes[cls.name]
        _members(result, cls, owner, imports, nodes, methods[owner["id"]])
        for decorator in cls.decorator_list:
            name = _qt_name(decorator, imports)
            if name in {"QmlElement", "QmlNamedElement"}:
                alias = cls.name if name == "QmlElement" else _literal(decorator, 0)
                if alias:
                    bindings.append(("type", alias, cls.name))

    def scan(block, instances):
        for stmt in block:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                scan(stmt.body, {})
            elif isinstance(stmt, ast.If):
                scan(stmt.body, instances.copy())
                scan(stmt.orelse, instances.copy())
            elif isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                target = stmt.targets[0] if isinstance(stmt, ast.Assign) else stmt.target
                if isinstance(target, ast.Name):
                    value = stmt.value
                    instances[target.id] = _name(value.func, imports) if isinstance(value, ast.Call) else ""
            if isinstance(stmt, (ast.Expr, ast.Assign, ast.AnnAssign)) and isinstance(stmt.value, ast.Call):
                call = stmt.value
                if _qt_name(call, imports) in {"qmlRegisterType", "qmlRegisterSingletonType",
                                               "qmlRegisterUncreatableType"}:
                    alias = _literal(call, 4)
                    if alias:
                        bindings.append(("type", alias, _name(call.args[0], imports)))
                elif (isinstance(call.func, ast.Attribute) and call.func.attr == "setContextProperty"
                      and len(call.args) == 2 and (alias := _literal(call, 0))):
                    value = call.args[1]
                    cls_name = (_name(value.func, imports) if isinstance(value, ast.Call)
                                else instances.get(value.id) if isinstance(value, ast.Name) else None)
                    if cls_name:
                        bindings.append(("context", alias, cls_name))

    scan(tree.body, {})
    if bindings:
        result["python_qml_bindings"] = bindings


def resolve_python_qt(per_file, nodes, edges, aliases):
    bindings = [(result, b) for result in per_file for b in result.get("python_qml_bindings", ())]
    if not bindings:
        return
    classes = defaultdict(set)
    for n in nodes:
        if n.get("_callable_class") and n.get("source_file", "").endswith(".py"):
            classes[n["label"]].add((n["id"], n["source_file"]))
    contexts = defaultdict(set)
    for result, (kind, alias, name) in bindings:
        module, _, label = name.rpartition(".")
        if module:
            suffix = "/" + module.replace(".", "/") + ".py"
            targets = {nid for nid, path in classes[label] if ("/" + path).endswith(suffix)}
        else:
            targets = {n["id"] for n in result["nodes"]
                       if n.get("_callable_class") and n.get("label") == label}
        if targets:
            index = aliases if kind == "type" else contexts
            index.setdefault(alias, set()).update(targets)
    if not contexts:
        return
    by_id = {n["id"]: n for n in nodes}
    members = {(e["source"], by_id[e["target"]]["label"].strip(".()")): e["target"]
               for e in edges if e.get("context") in {"slot", "property", "signal"}
               and e["target"] in by_id}
    for result in per_file:
        for src, receiver, member, line, is_call in result.get("qml_context_refs", ()):
            targets = contexts.get(receiver)
            if not targets or len(targets) != 1 or src not in by_id:
                continue
            owner = next(iter(targets))
            target = members.get((owner, member))
            relation = "calls" if target and is_call else "references"
            edges.append(dict(source=src, target=target or owner, relation=relation,
                              source_file=by_id[src]["source_file"], source_location=f"L{line}",
                              confidence="INFERRED", weight=1.0, context="qml_context"))
