"""Lexical JavaScript bindings and explicit script imports in QML."""
from __future__ import annotations

import os
import posixpath
import re
from collections import Counter, defaultdict, deque
from itertools import chain
from pathlib import Path

from graphify.extractors.base import _read_source_bytes, _read_text
from graphify.extractors.engine import (
    _JS_FUNCTION_VALUE_TYPES, _JS_SCOPE_BOUNDARY, _get_parser, _js_collect_pattern_idents,
)
from graphify.extractors.resolution import (
    _js_default_export_name, _js_default_import_name, _js_named_specifiers,
    _js_namespace_export_name, _js_namespace_import_name,
)


def is_script_import(entry: dict) -> bool:
    return entry["is_path"] and entry["source"].endswith((".js", ".mjs"))


def is_js_call(node) -> bool:
    while node.parent and node.parent.type == "parenthesized_expression":
        node = node.parent
    parent = node.parent
    return (parent is not None and parent.type == "call_expression"
            and parent.child_by_field_name("function") == node)


def js_bindings(root, source: bytes) -> dict:
    """Index lexical blocks and hoisted names before visiting uses, including bare QML handlers."""
    bindings = defaultdict(set)
    stack = [(root, root, root)]
    while stack:
        node, block, function = stack.pop()
        kind = node.type
        if kind in _JS_SCOPE_BOUNDARY:
            name = node.child_by_field_name("name")
            if name and kind != "method_definition":
                ident = _read_text(name, source)
                bindings[block if kind.endswith("_declaration") else node].add(ident)
            block = node
            function = node.child_by_field_name("body") or node
            params = node.child_by_field_name("parameters")
            if params:
                for param in params.named_children:
                    pattern = param.child_by_field_name("pattern") or param
                    _js_collect_pattern_idents(pattern, source, bindings[node])
            elif param := node.child_by_field_name("parameter"):
                _js_collect_pattern_idents(param, source, bindings[node])
        elif kind == "class_static_block":
            block = function = node
        elif kind in ("statement_block", "for_statement", "switch_body",
                      "catch_clause", "for_in_statement"):
            block = node
            if kind == "catch_clause" or node.child_by_field_name("kind"):
                field = "parameter" if kind == "catch_clause" else "left"
                pattern = node.child_by_field_name(field)
                if pattern:
                    scope = function if any(c.type == "var" for c in node.children) else block
                    _js_collect_pattern_idents(pattern, source, bindings[scope])
        elif kind == "variable_declarator":
            if name := node.child_by_field_name("name"):
                scope = function if node.parent.type == "variable_declaration" else block
                _js_collect_pattern_idents(name, source, bindings[scope])
        stack.extend((child, block, function) for child in node.named_children)
    return bindings


_HEADER = re.compile(
    rb"""\s*(?://[^\r\n]*|/\*.*?\*/|(?P<directive>
        \.pragma[ \t]+library |
        \.import[ \t]+(?P<source>"[^"\r\n]+"|'[^'\r\n]+'|[\w.]+)
        (?:[ \t]+\d+(?:\.\d+)?)?[ \t]+as[ \t]+(?P<alias>[A-Za-z_$][\w$]*)
    )(?:[ \t]*;)?[ \t]*(?=$|//|/\*|[\r\n]))""",
    re.VERBOSE | re.DOTALL,
)


def qml_js_header(source: bytes) -> tuple[bytes, list[dict]]:
    """Mask Qt directives only in the script preamble, preserving source positions."""
    imports = []
    pos = 3 if source.startswith(b"\xef\xbb\xbf") else 0
    line = 1
    end = 0
    while match := _HEADER.match(source, pos):
        start, pos = match.span()
        line += source.count(b"\n", start, pos)
        line += source.count(b"\r", start, pos) - source.count(b"\r\n", start, pos)
        if not match["directive"]:
            continue
        end = pos
        if match["source"]:
            raw = match["source"].decode("utf-8", errors="replace")
            quoted = raw.startswith(("'", '"'))
            imports.append({
                "source": raw[1:-1] if quoted else raw, "alias": match["alias"].decode(),
                "line": line, "is_path": quoted,
            })
    if end:
        source = re.sub(rb"[^\r\n]", b" ", source[:end]) + source[end:]
    return source, imports


def _damaged_binding(node, source: bytes):
    """Accept recovery evidence of a binding or write, never just a malformed read."""
    expr = next((c for c in node.named_children if c.type != "comment"), None)
    if expr and expr.type in _JS_FUNCTION_VALUE_TYPES:
        return expr.child_by_field_name("name")
    if any(c.type in ("function", "class", "var", "let", "const", "=")
           or (c.type == "ERROR" and _read_text(c, source) == "=") for c in node.children):
        return expr
    return None


def _binding_names(target, source: bytes) -> set[str]:
    names = set()
    if target and target.type in ("identifier", "array_pattern", "object_pattern"):
        _js_collect_pattern_idents(target, source, names)
    return names


def _script_writes(root, source: bytes, owners: dict, bindings: dict) -> set[str]:
    """Collect possible script-level replacements, excluding writes to block locals."""
    written = set()
    stack = [(root, frozenset())]
    while stack:
        node, bound = stack.pop()
        kind = node.type
        if kind == "import_statement":
            named = _js_named_specifiers(node, source, "import_specifier")
            written.update(alias for _, alias in named)
            for name in (_js_default_import_name(node, source),
                         _js_namespace_import_name(node, source)):
                if name:
                    written.add(name)
            continue
        target = None
        if kind == "variable_declarator" and node not in owners:
            if (node.parent.type == "lexical_declaration" or node.parent.has_error
                    or node.child_by_field_name("value")):
                target = node.child_by_field_name("name")
        elif kind == "for_in_statement":
            keyword = node.child_by_field_name("kind")
            if keyword is None or keyword.type == "var":
                target = node.child_by_field_name("left")
        elif kind in ("assignment_expression", "augmented_assignment_expression"):
            target = node.child_by_field_name("left")
        elif kind == "update_expression":
            target = node.child_by_field_name("argument")
        elif node.has_error and kind in ("ERROR", "expression_statement"):
            target = _damaged_binding(node, source)
        if target:
            written.update(_binding_names(target, source) - bound)
        if node != root and node in bindings:
            bound = bound.union(bindings[node])
        stack.extend((child, bound) for child in node.named_children)
    return written


_NESTED_OWNERS = frozenset({
    "function_declaration", "generator_function_declaration", "method_definition",
    "class_declaration",
})


def _nested_owner(node, source: bytes, owner, children: dict):
    """The extractor's own node for a nested declaration, found under its parent's node."""
    ident = node.child_by_field_name("property" if node.type == "field_definition" else "name")
    if ident is None:
        return None
    name = _read_text(ident, source)
    if node.type == "class_declaration":
        label = name
    elif node.type == "method_definition" and (
        node.parent.type == "object" or node.parent.parent.type == "class"
    ):
        label = f"{name}()"
    elif node.type in ("method_definition", "field_definition"):
        label = f".{name}()"
    else:
        label = f"{name}()"
    ids = children.get((owner, label, f"L{node.start_point[0] + 1}"), ())
    return ids[0] if len(ids) == 1 else None


def _script_uses(root, source: bytes, aliases: set[str], owners: dict, bindings: dict,
                 children: dict) -> list:
    if not aliases:
        return []
    refs = []
    stack = [(root, owners[root], frozenset())]
    while stack:
        node, owner, bound = stack.pop()
        if node in owners:
            owner = owners[node]
            if not owner:
                continue
        elif node.type in _NESTED_OWNERS or (
            node.type == "field_definition"
            and getattr(node.child_by_field_name("value"), "type", None) in _JS_FUNCTION_VALUE_TYPES
        ):
            nested = _nested_owner(node, source, owner, children)
            if nested:
                owner = nested
            elif node.type not in ("class_declaration", "field_definition"):
                continue
        if node in bindings:
            bound = bound.union(aliases.intersection(bindings[node]))
        if node.type == "member_expression":
            obj = node.child_by_field_name("object")
            prop = node.child_by_field_name("property")
            if obj and obj.type == "identifier" and prop:
                alias = _read_text(obj, source)
                if alias in aliases and alias not in bound:
                    context = "call" if is_js_call(node) else "value"
                    line = node.start_point[0] + 1
                    refs.append((owner, alias, _read_text(prop, source), line, context))
        stack.extend((child, owner, bound) for child in reversed(node.named_children))
    return refs


def _script_facts(result: dict) -> tuple[dict, list[dict], list]:
    """Check direct declarations against the real JS nodes; ES modules expose only exports."""
    file_node = result["nodes"][0]
    path = Path(file_node["source_file"])
    parser, error = _get_parser("tree_sitter_javascript", "language")
    if error or parser is None:
        return {}, [], []
    try:
        source = _read_source_bytes(path, warn=False)
    except OSError:
        return {}, [], []
    source, imports = qml_js_header(source)
    root = parser.parse(source).root_node

    direct = {e["target"] for e in result["edges"]
              if e["source"] == file_node["id"] and e["relation"] == "contains"}
    functions = {}
    for node in result["nodes"]:
        if node["id"] in direct and node.get("_callable") and not node.get("_callable_class"):
            key = (node["label"], node.get("source_location"))
            functions[key] = node["id"] if key not in functions else None
    owners = {root: file_node["id"]}
    locals_by_name = {}
    exports = defaultdict(list)
    for statement in root.named_children:
        # Damaged statements can block a name, but cannot supply a target or own uses.
        if statement.has_error:
            owners[statement] = None
        recovered_export = statement.type == "ERROR" and any(
            c.type == "export" for c in statement.children
        )
        exported = statement.type == "export_statement" or recovered_export
        declaration = statement.child_by_field_name("declaration") if exported else statement
        if exported and any(c.type == "default" for c in statement.children):
            default = None if statement.has_error else _js_default_export_name(statement, source)
            exports["default"].append(default)
            exported = False
        elif recovered_export:
            for name in _binding_names(_damaged_binding(statement, source), source):
                exports[name].append(None)
        if not declaration or (statement.has_error and statement.type == "expression_statement"):
            valid = not statement.has_error and not statement.child_by_field_name("source")
            for local, alias in _js_named_specifiers(statement, source, "export_specifier"):
                exports[alias].append(local if valid else None)
            if namespace := _js_namespace_export_name(statement, source):
                exports[namespace].append(None)
            continue
        if declaration.type in ("function_declaration", "generator_function_declaration",
                                "class_declaration"):
            definitions = [declaration]
        elif declaration.type in ("lexical_declaration", "variable_declaration"):
            definitions = [d for d in declaration.named_children if d.type == "variable_declarator"]
        else:
            continue
        for definition in definitions:
            ident = definition.child_by_field_name("name")
            if not ident:
                continue
            if exported:
                for name in _binding_names(ident, source):
                    exports[name].append(name if not statement.has_error else None)
            if ident.type != "identifier" or definition.type == "class_declaration":
                continue
            if definition.type == "variable_declarator":
                value = definition.child_by_field_name("value")
                if not value or value.type not in _JS_FUNCTION_VALUE_TYPES:
                    continue
            name = _read_text(ident, source)
            if name in locals_by_name:
                owners[definition] = owners[locals_by_name[name]] = None
                continue
            locals_by_name[name] = definition
            location = f"L{definition.start_point[0] + 1}"
            owner = functions.get((name + "()", location))
            owners[definition] = None if statement.has_error else owner

    aliases = {item["alias"] for item in imports if is_script_import(item)}
    bindings = js_bindings(root, source)
    overwritten = _script_writes(root, source, owners, bindings)
    visible = {name: owners[node] for name, node in locals_by_name.items()
               if name not in overwritten and owners[node]}
    if path.suffix == ".mjs":
        visible = {alias: visible[names[0]] for alias, names in exports.items()
                   if len(names) == 1 and names[0] in visible}
    labels = {n["id"]: n for n in result["nodes"]}
    children = defaultdict(list)
    for edge in result["edges"]:
        if edge["relation"] in ("contains", "method") and (child := labels.get(edge["target"])):
            children[edge["source"], child["label"], child.get("source_location")].append(child["id"])
    uses = _script_uses(root, source, aliases - overwritten, owners, bindings, children)
    return visible, imports, uses


def _path_key(path: str) -> str:
    return os.path.abspath(path).replace("\\", "/")


def resolve_qml_js(per_file: list[dict], all_nodes: list[dict], all_edges: list[dict],
                   resources: dict | None = None, module_uses: dict | None = None) -> None:
    """Resolve each script namespace against its importing file, never by basename.

    ``module_uses`` maps a QML file id to uses of module scripts, each naming
    the script path its import scope already selected.
    """
    module_uses = module_uses or {}
    pending = deque(
        (r, r["qml_imports"], r.get("qml_js_refs", ())) for r in per_file
        if r.get("nodes") and "qml_imports" in r
        and (r["nodes"][0]["id"] in module_uses or any(map(is_script_import, r["qml_imports"])))
    )
    if not pending:
        return

    scripts = defaultdict(list)
    for result in per_file:
        if result.get("nodes") and not result.get("error"):
            file_node = result["nodes"][0]
            path = file_node.get("source_file") or ""
            if path.endswith((".js", ".mjs")) and file_node["label"] == Path(path).name:
                scripts[_path_key(path)].append(result)

    sources: dict[str, str | None] = {}
    stubs = {}
    for node in all_nodes:
        nid = node["id"]
        if node.get("source_file"):
            sources[nid] = node["source_file"] if nid not in sources else None
        elif node.get("_qml_stub") == "import":
            stubs[nid] = node["label"]
    seen = {(e["source"], e["target"], e["relation"], e.get("context")) for e in all_edges
            if e["relation"] in ("calls", "references", "imports_from")
            and (sources.get(e["target"]) or "").endswith((".js", ".mjs"))}
    loaded = {}
    resolved = {}

    def link(src, target, relation, context, location):
        key = (src, target, relation, context)
        if key in seen or src == target or not sources.get(src) or not sources.get(target):
            return
        seen.add(key)
        all_edges.append({
            "source": src, "target": target, "relation": relation, "context": context,
            "confidence": "EXTRACTED", "weight": 1.0,
            "source_file": sources[src], "source_location": location,
        })

    def load(path):
        candidates = scripts.get(path, ())
        if len(candidates) != 1:
            return None
        script = candidates[0]
        target_id = script["nodes"][0]["id"]
        if sources.get(target_id) != script["nodes"][0]["source_file"]:
            return None
        if path not in loaded:
            loaded[path], nested, refs = _script_facts(script)
            if nested:
                pending.append((script, nested, refs))
        return target_id

    while pending:
        caller, imports, uses = pending.popleft()
        file_node = caller["nodes"][0]
        if sources.get(file_node["id"]) != file_node["source_file"]:
            continue
        directory = posixpath.dirname(_path_key(file_node["source_file"]))
        counts = Counter(item["alias"] for item in imports)
        aliases = {}
        for item in imports:
            spec = item["source"]
            if not is_script_import(item) or spec.startswith("/") or "\\" in spec:
                continue
            if spec.startswith(("qrc:/", ":/")):
                key = posixpath.normpath(spec.partition(":")[2])
                ids = resources.get(key, ()) if resources else ()
                target = sources.get(next(iter(ids))) if len(ids) == 1 else None
                if not target:
                    continue
                path = _path_key(target)
            elif ":" in spec:
                continue
            else:
                path = posixpath.normpath(posixpath.join(directory, spec))
            target_id = load(path)
            if not target_id:
                continue
            if "qml_imports" in caller:
                resolved[file_node["id"], spec] = target_id
            else:
                link(file_node["id"], target_id, "imports_from", "import", f"L{item['line']}")
            alias = item["alias"]
            if alias and counts[alias] == 1:
                aliases[alias] = loaded[path]

        module_refs = module_uses.get(file_node["id"], ())
        for src, path, member, line, context in module_refs:
            if path not in aliases and load(path):
                aliases[path] = loaded[path]
        for src, alias, member, line, context in chain(uses, module_refs):
            if sources.get(src) != file_node["source_file"]:
                continue
            if target := aliases.get(alias, {}).get(member):
                relation = "calls" if context == "call" else "references"
                link(src, target, relation, context, f"L{line}")

    replaced = set()
    for edge in all_edges:
        if edge["relation"] != "imports_from" or edge["target"] not in stubs:
            continue
        if target := resolved.get((edge["source"], stubs[edge["target"]])):
            replaced.add(edge["target"])
            edge["target"] = target
    if replaced:
        replaced.difference_update(nid for e in all_edges for nid in (e["source"], e["target"]))
        all_nodes[:] = [n for n in all_nodes
                        if n.get("_qml_stub") != "import" or n["id"] not in replaced]
