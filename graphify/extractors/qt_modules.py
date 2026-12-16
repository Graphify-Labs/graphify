"""Resolve Qt declarations against already admitted source files only."""
from __future__ import annotations

import os
import posixpath
from collections import defaultdict
from collections.abc import Callable
from functools import cache
from pathlib import Path

from graphify.extractors.python_qt import python_qt_bindings
from graphify.extractors.qml_js import resolve_qml_js
from graphify.extractors.qt_access import resolve_qt_access
from graphify.extractors.qt_events import QT_METHOD_KINDS
from graphify.rcfile import QT_METADATA_SUFFIXES, effective_suffix


_CPP_INPUTS = {".cpp", ".cc", ".cxx", ".hpp", ".h", ".cu", ".cuh", ".metal"}
_QT_INPUTS = QT_METADATA_SUFFIXES | _CPP_INPUTS | {".qml", ".py", ".js", ".mjs"}


def refresh_qt_paths(changed: list[Path], corpus: list[Path], invalidated=(), *,
                     stored_nodes=(), identity: Callable[[str], str | None] = str) -> list[Path]:
    """Replay local syntax facts together when a Qt consumer or provider changes."""
    edits = {effective_suffix(p).lower() for p in (*changed, *invalidated)}
    if not edits & _QT_INPUTS:
        return changed
    if ".qml" in edits or any(effective_suffix(p).lower() == ".qml" for p in corpus):
        inputs = (p for p in corpus if effective_suffix(p).lower() in _QT_INPUTS)
    else:
        affected = edits & {".py"}
        if edits & _CPP_INPUTS:
            affected.update(_CPP_INPUTS)
        if not affected:
            return changed
        sites = {key for n in stored_nodes if n.get("_qt_event_sites") and n.get("source_file")
                 and effective_suffix(n["source_file"]).lower() in affected
                 and (key := identity(n["source_file"]))}
        if not sites:
            return changed
        inputs = (p for p in corpus if identity(str(p)) in sites)
    return list(dict.fromkeys([*changed, *inputs]))


def _path(source: str) -> str:
    return os.path.abspath(source).replace("\\", "/")


def _version(value: str) -> tuple[int, ...]:
    parts = value.split(".")
    if len(parts) > 2 or not all(p.isdecimal() and len(p) <= 5 for p in parts):
        return ()
    return tuple(map(int, parts))


def _select(entries, version):
    """Pick the latest public version in the requested major, including missing files."""
    requested = _version(version)
    if version and not requested:
        return set()
    allowed = {v for v in entries if not v or not requested or (
        v[0] == requested[0] and (len(requested) == 1 or v <= requested)
    )}
    return entries[max(allowed)] if allowed else set()


def _cpp_bindings(per_file, nodes):
    cpp_classes = defaultdict(set)
    for node in nodes:
        for alias in node.get("_qml_exports", ()):
            kind = "singleton" if node.get("_qml_singleton") else "type"
            yield node["source_file"], kind, alias, "", "", {node["id"]}
        if node.get("_cpp_class_kind") and node.get("source_file") and node.get("_cpp_qualified"):
            cpp_classes[node["label"]].add(node["id"])
            cpp_classes[node["_cpp_qualified"]].add(node["id"])
    for result in per_file:
        for entry in result.get("cpp_qml_aliases", ()):
            if entry.get("class_label"):
                targets = cpp_classes.get(entry["class_label"]) or {None}
                kind = "singleton" if entry.get("singleton") else "type"
                yield "", kind, entry["alias"], entry["uri"], entry["version"], targets


def resolve_qt_modules(per_file, nodes, edges):
    """Link metadata, imports and component uses, keeping namespaces file-local."""
    if not any("qml_imports" in r or r.get("qt_metadata") for r in per_file):
        return
    files = {}
    qml = {}
    for result in per_file:
        if not result.get("nodes") or result.get("error"):
            continue
        file = result["nodes"][0]
        source = file.get("source_file")
        if not source or file["label"] != posixpath.basename(source.replace("\\", "/")):
            continue
        path = _path(source)
        files[path] = file["id"]
        if "qml_imports" in result:
            qml[path] = result

    stubs = {n["id"]: n for n in nodes if n.get("_qml_stub")}
    real = {n["id"]: n for n in nodes if n.get("source_file")}
    roots = {}
    members = defaultdict(set)
    inline = defaultdict(set)
    for edge in edges:
        if edge.get("relation") not in {"contains", "defines", "method"}:
            continue
        src, dst = edge["source"], edge["target"]
        child = real.get(dst)
        if not child:
            continue
        if not child["source_file"].endswith(".qml"):
            kind = child.get("type")
            if edge["relation"] != "contains" and (kind in QT_METHOD_KINDS or kind == "property"):
                for name in child.get("metadata", {}).get("qt_names", [child["label"].strip(".()")]):
                    members[src, name].add(dst)
            continue
        if edge["relation"] == "defines":
            members[src, child["label"]].add(dst)
        elif src == files.get(_path(child["source_file"])):
            roots[src] = dst
        elif child.get("_qml_inline"):
            inline[_path(child["source_file"]), child["label"]].add(dst)

    # Keys are either a module URI or an absolute directory (quoted imports).
    exports = defaultdict(lambda: defaultdict(set))
    script_exports = defaultdict(lambda: defaultdict(set))
    providers = defaultdict(set)
    membership = defaultdict(set)
    singletons = set()
    resources = defaultdict(set)
    modules = defaultdict(set)
    for result in per_file:
        if not result.get("qt_metadata"):
            continue
        file = result["nodes"][0]
        base = posixpath.dirname(_path(file["source_file"]))
        for group in result["qt_metadata"]:
            kind, uri = group["kind"], group.get("uri")
            if uri:
                providers[uri].add(file["id"])
            if kind == "qmldir":
                providers[base].add(file["id"])
            for item in group["files"]:
                rel = item["path"]
                path = posixpath.normpath(posixpath.join(base, rel))
                target = files.get(path)
                if uri and item["kind"] in {"source", "header", "qml"}:
                    membership[path].add((uri, group.get("version", "")))
                if target and target != file["id"]:
                    edges.append(dict(
                        source=file["id"], target=target, relation="references", context="qt_" + kind,
                        source_file=file["source_file"], source_location=f"L{item['line']}",
                        confidence="EXTRACTED", weight=1.0,
                    ))
                if path.endswith(".qml") and item["kind"] == "qml" and kind in {"qmldir", "qml_module"}:
                    name = item.get("name") or posixpath.basename(path)[:-4]
                    version = _version(item.get("version", group.get("version", "")))
                    if uri:
                        exports[uri, name][version].add(target)
                    if kind == "qmldir":
                        exports[base, name][version].add(target)
                    if item.get("singleton") and target:
                        singletons.add(target)
                elif kind == "qmldir" and path.endswith((".js", ".mjs")) and not item.get("singleton"):
                    version = _version(item.get("version", ""))
                    script_exports[base, item["name"]][version].add(target)
                    if uri:
                        script_exports[uri, item["name"]][version].add(target)
                if kind in {"qrc", "resources"} or (
                    kind == "qml_module" and "prefix" in group and item["kind"] in {"qml", "resource"}
                ):
                    prefix = group.get("prefix", "/")
                    if kind == "qml_module":
                        prefix = posixpath.join(prefix, uri.replace(".", "/"))
                    name = item.get("alias", rel)
                    if "base" in group:
                        name = posixpath.relpath(path, posixpath.join(base, group["base"]))
                    if ".." not in name.split("/"):
                        key = posixpath.normpath(posixpath.join("/", prefix, name))
                        resources[key].add(target)
    for (namespace, name), versions in exports.items():
        if "/" not in namespace and namespace in providers:
            modules[namespace, name].update(_select(versions, ""))

    native = defaultdict(lambda: defaultdict(set))
    contexts = defaultdict(set)
    for bindings in (_cpp_bindings(per_file, nodes), python_qt_bindings(per_file, nodes)):
        for source, kind, alias, uri, version, targets in bindings:
            if kind == "context":
                contexts[alias].update(targets)
                continue
            if uri:
                scopes = {(uri, version)}
            else:
                here = _path(source)
                scopes = membership.get(here) or {(posixpath.dirname(here), "")}
            for scope, revision in scopes:
                parsed = _version(revision)
                if revision and not parsed:
                    continue
                native[scope, alias][parsed].update((target, kind) for target in targets)
    imports = defaultdict(list)
    for path, result in qml.items():
        folder = posixpath.dirname(path)
        imports[path, ""].append((folder, ""))
        imports[path, ""].extend(membership.get(path, ()))
        for entry in result["qml_imports"]:
            spec = entry["source"]
            if entry["is_path"]:
                if spec.endswith((".js", ".mjs")) or spec.startswith("/") or ":" in spec:
                    continue
                spec = posixpath.normpath(posixpath.join(folder, spec))
            imports[path, entry["alias"]].append((spec, entry["version"]))

    @cache
    def lookup(path, qualified, *, expression=False):
        prefix, _, name = qualified.rpartition(".")
        if not prefix and (local := inline.get((path, name))):
            return (next(iter(local)) if len(local) == 1 else None), "type"
        choices = set()
        for namespace, version in imports.get((path, prefix), ()):
            entries = exports.get((namespace, name))
            if entries:
                for target in _select(entries, version):
                    choices.add((roots.get(target), "qml_singleton" if target in singletons else "type"))
            elif namespace not in providers and (candidate := files.get(
                posixpath.join(namespace, name + ".qml")
            )):
                choices.add((roots.get(candidate), "type"))
            registered = native.get((namespace, name))
            if registered:
                choices.update(_select(registered, version))
            if expression and (scripts := script_exports.get((namespace, name))):
                choices.update((target, "script") for target in _select(scripts, version))
        # Even a missing or ambiguous imported target shadows a same-named context property.
        if expression and not choices:
            choices.update((target, "context") for target in contexts.get(qualified, ()))
        return next(iter(choices)) if len(choices) == 1 else (None, None)

    script_uses = defaultdict(list)
    seen = set()
    for path, result in qml.items():
        qualifiers = {item["alias"] for item in result["qml_imports"] if item["alias"]}
        for src, name, member, line, context in result.get("qml_context_refs", ()):
            qualified = name in qualifiers
            owner, kind = lookup(path, f"{name}.{member}" if qualified else name, expression=True)
            if src not in real or owner not in real:
                continue
            if qualified:
                # A namespace exposes names, not free functions on the qualifier itself.
                target, relation = owner, "references"
                edge_context = "value" if kind == "script" else "type"
            elif kind == "script":
                script_uses[files[path]].append((src, _path(real[owner]["source_file"]), member, line, context))
                continue
            elif kind in {"singleton", "qml_singleton", "context"}:
                qml_owner = kind == "qml_singleton"
                call = context == "call"
                targets = members.get((owner, member + "()" if qml_owner and call else member), ())
                if len(targets) > 1 or (not targets and kind != "context"):
                    continue
                target = next(iter(targets), owner)
                callable_member = qml_owner or real[target].get("type") in QT_METHOD_KINDS
                relation = "calls" if call and callable_member else "references"
                edge_context = "qml_singleton" if qml_owner else "qml_context"
            else:
                continue
            key = src, target, line, relation
            if src == target or key in seen:
                continue
            seen.add(key)
            edges.append(dict(
                source=src, target=target, relation=relation, context=edge_context,
                source_file=real[src]["source_file"], source_location=f"L{line}",
                confidence="INFERRED", weight=1.0,
            ))
    resolve_qml_js(per_file, nodes, edges, resources, script_uses)

    for path, result in qml.items():
        for node in result["nodes"]:
            for name, (relation, line) in node.pop("_qml_builtin_uses", {}).items():
                target, _ = lookup(path, name)
                if target not in real or target == node["id"]:
                    continue
                edge = dict(source=node["id"], target=target, relation=relation,
                            source_file=node["source_file"], source_location=f"L{line}",
                            confidence="EXTRACTED", weight=1.0)
                if relation == "references":
                    edge["context"] = "type"
                edges.append(edge)

    replaced = set()
    for edge in edges:
        stub = stubs.get(edge["target"])
        if not stub:
            continue
        path = _path(edge["source_file"])
        if path not in qml:
            continue
        if stub["_qml_stub"] == "type":
            target, _ = lookup(path, stub["label"])
        else:
            line = edge["source_location"]
            entries = [e for e in qml[path]["qml_imports"] if line == f"L{e['line']}"]
            if len(entries) != 1:
                continue
            entry = entries[0]
            key = entry["source"]
            if entry["is_path"]:
                key = posixpath.normpath(posixpath.join(posixpath.dirname(path), key))
            candidates = providers.get(key, ())
            target = next(iter(candidates)) if len(candidates) == 1 else None
        if target in real and target != edge["source"]:
            replaced.add(edge["target"])
            edge["target"] = target
    if replaced:
        replaced.difference_update(e["target"] for e in edges)
        nodes[:] = [n for n in nodes if not n.get("_qml_stub") or n["id"] not in replaced]

    resolve_qt_access(per_file, nodes, edges, resources, modules)
