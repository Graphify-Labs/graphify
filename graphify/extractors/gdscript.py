"""GDScript (Godot ``.gd``) extraction and cross-file resolution.

A script is a class. Its members (``func``, ``signal``, ``const``, ``enum``,
inner ``class``) hang off the file node, or off a class node when the script
declares ``class_name``, so the global name is what owns them.

The per-file pass only reads the file it is given. What it can settle there it
emits as edges: same-file calls, ``self.f()``, local signal ``connect``/``emit``,
and ``preload``/``load`` of another script or scene.
Lookup of a base class, a ``class_name``, an autoload, an inherited
method or signal, or a ``preload`` alias's members is left as a ``raw_calls``
entry with ``language: "gdscript"`` and resolved by
``resolve_gdscript_references`` against the whole corpus. That keeps a cached
per-file result valid when some other script changes, and lets an incremental
rebuild resolve against the unchanged scripts it receives as context.

A bare call is only ever matched to the script's own methods or to a method of
a script it inherits from: that is all GDScript itself allows. Engine methods
and builtins (``add_child``, ``print``) find no script and stay unresolved. All
entries are flagged ``is_member_call`` so the shared name-matching pass never
binds them to an unrelated script that happens to define the same name.
"""
from __future__ import annotations

import os
import re
from collections import defaultdict
from functools import cache
from pathlib import Path
from typing import Any

from graphify.extractors.base import _file_stem, _make_id, _read_source_bytes, _read_text
from graphify.ids import DeclIdRegistry

_LANGUAGE = "gdscript"
_SIGNAL_METHODS = frozenset({"connect", "disconnect", "emit", "is_connected"})
_LOADABLE_SUFFIXES = frozenset({".gd", ".tscn", ".tres"})
# Strings are matched first, so a `#` line inside one is not taken for a comment.
# Only group 1, a comment alone on its line, is ever replaced. An unclosed string
# runs to the end of the file: failing there instead would rescan it at every quote.
_STRING_OR_COMMENT = re.compile(
    rb"""'''(?:\\.|[^\\])*?(?:'''|\\?\Z)"""
    rb"""|\"\"\"(?:\\.|[^\\])*?(?:\"\"\"|\\?\Z)"""
    rb"""|"[^"\\]*(?:\\.[^"\\]*)*"?"""
    rb"""|'[^'\\]*(?:\\.[^'\\]*)*'?"""
    rb"""|((?m:^)[ \t]*#[^\r\n]*)"""
    rb"""|#[^\r\n]*""",
    re.DOTALL,
)


def godot_project_root(path: Path) -> Path | None:
    """The directory holding ``project.godot`` above ``path``, or None."""
    for parent in path.parents:
        if (parent / "project.godot").is_file():
            return parent
    return None


def resolve_res_path(ref: str, path: Path, project_root: Path | None) -> Path | None:
    """The file a ``res://`` or relative resource path names, or None.

    ``uid://`` and ``user://`` are left alone: neither names a file in the
    source tree that this pass can see.
    """
    if ref.startswith("res://"):
        if project_root is None:
            return None
        target = project_root / ref[len("res://"):]
    elif "://" in ref or not ref:
        return None
    else:
        target = path.parent / ref
    # Lexical, not resolved: the id must match the one the target's own
    # extraction mints from the same path form, even through a symlink.
    return Path(os.path.normpath(target))


def _blank_comment_lines(source: bytes) -> bytes:
    """``source`` with comment-only lines turned to spaces, byte offsets unchanged.

    The grammar closes a block early at a comment indented less than the block.
    """
    return _STRING_OR_COMMENT.sub(lambda m: b" " * len(m[1]) if m[1] else m[0], source)


def extract_gdscript(path: Path) -> dict:
    try:
        from tree_sitter import Parser
        from tree_sitter_language_pack import get_language
    except ImportError:
        return {"nodes": [], "edges": [], "error": "tree-sitter-language-pack not installed"}

    try:
        source = _read_source_bytes(path)
        root = Parser(get_language("gdscript")).parse(_blank_comment_lines(source)).root_node
    except Exception as exc:
        return {"nodes": [], "edges": [], "error": f"GDScript grammar failed to load: {exc}"}

    path = path.absolute()
    source_file = str(path)
    stem = _file_stem(path)
    file_id = _make_id(source_file)
    project_root = godot_project_root(path)
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    raw_calls: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_edges: set[tuple[str, str, str]] = set()
    decl_ids = DeclIdRegistry((file_id,))

    def text(node) -> str:
        return _read_text(node, source)

    def line_of(node) -> int:
        return node.start_point[0] + 1

    def add_node(nid: str, label: str, line: int, kind: str, name: str | None = None,
                 *, callable_node: bool = False) -> None:
        if nid in seen_ids:
            return
        seen_ids.add(nid)
        metadata = {"language": _LANGUAGE, "kind": kind}
        if name is not None:
            metadata["name"] = name
        item: dict[str, Any] = {
            "id": nid,
            "label": label,
            "file_type": "code",
            "source_file": source_file,
            "source_location": f"L{line}",
            "metadata": metadata,
        }
        if callable_node:
            item["_callable"] = True
        nodes.append(item)

    def add_edge(src: str, tgt: str, relation: str, line: int, *,
                 context: str | None = None, **extra: Any) -> None:
        key = (src, tgt, relation)
        if src == tgt or key in seen_edges:
            return
        seen_edges.add(key)
        edge: dict[str, Any] = {
            "source": src,
            "target": tgt,
            "relation": relation,
            "confidence": "EXTRACTED",
            "confidence_score": 1.0,
            "source_file": source_file,
            "source_location": f"L{line}",
            "weight": 1.0,
        }
        if context:
            edge["context"] = context
        edge.update(extra)
        edges.append(edge)

    def add_ref(caller: str, line: int, kind: str, **fields: Any) -> None:
        raw_calls.append({
            "caller_nid": caller,
            "callee": fields.pop("callee", fields.get("name", "")),
            "is_member_call": True,
            "language": _LANGUAGE,
            "gd_kind": kind,
            "source_file": source_file,
            "source_location": f"L{line}",
            **fields,
        })

    def string_value(node) -> str | None:
        if node is None or node.type != "string":
            return None
        return text(node)[1:-1]

    def plain_type(node) -> str | None:
        """``Foo`` from a ``type`` node that is a single identifier, else None."""
        if node is None:
            return None
        named = node.named_children
        if len(named) == 1 and named[0].type == "identifier":
            return text(named[0])
        return None

    add_node(file_id, path.name, 1, "file")

    owner_id = file_id
    for child in root.named_children:
        if child.type == "class_name_statement":
            name_node = child.child_by_field_name("name")
            if name_node is not None:
                name = text(name_node)
                owner_id = _make_id(stem, "class", name)
                add_node(owner_id, name, line_of(child), "class", name)
                add_edge(file_id, owner_id, "contains", line_of(child))
            break

    # One scope per class body: the script itself and each inner class.
    # members maps (kind, name) -> node id inside that scope.
    scopes: dict[str, dict[tuple[str, str], str]] = {owner_id: {}}
    bodies: list[tuple[str, Any, str, str, set[str]]] = []   # (caller, body, scope, func name, params)
    member_values: list[tuple[Any, str]] = []      # class-level var/const initialisers
    type_refs: list[tuple[str, str, int]] = []     # (scope, `var x: Name` type, line)
    enclosing: dict[str, str] = {}
    scope_names = {owner_id: ""}
    bindings: dict[str, dict[str, Path | None]] = defaultdict(dict)
    base_names: list[tuple[str, str, int]] = []

    def lexical_scopes(scope: str):
        while True:
            yield scope
            if scope not in enclosing:
                break
            scope = enclosing[scope]

    def inner_class(scope: str, name: str) -> str | None:
        return next((scopes[s][("class", name)] for s in lexical_scopes(scope)
                     if ("class", name) in scopes[s]), None)

    def emit_extends(node, owner: str) -> None:
        spec = node.named_children[0] if node.named_children else None
        if spec is None:
            return
        ref = string_value(spec)
        if ref is not None:
            add_ref(owner, line_of(node), "extends_path", resource=ref)
            return
        name = plain_type(spec) if spec.type == "type" else None
        if name is not None:
            base_names.append((owner, name, line_of(node)))

    def load_target(call) -> Path | None:
        """The script or scene a ``preload("…")`` / ``load("…")`` names."""
        kids = call.named_children
        if len(kids) < 2 or kids[0].type != "identifier" or text(kids[0]) not in ("preload", "load"):
            return None
        args = kids[1].named_children
        ref = string_value(args[0]) if args else None
        target = resolve_res_path(ref, path, project_root) if ref else None
        if target is None or target.suffix.lower() not in _LOADABLE_SUFFIXES:
            return None
        return target

    def declared(node) -> set[str]:
        """Names ``node`` brings into scope for the siblings that follow it."""
        found = []
        if node.type in ("parameters", "pattern_binding"):
            # Comments and `\` continuations are named nodes too, so pick the identifier.
            slots = node.named_children if node.type == "parameters" else [node]
            slots = [s for slot in slots
                     for s in (slot.named_children if slot.type == "variadic_parameter" else [slot])]
            found = [slot if slot.type == "identifier" else
                     next((c for c in slot.named_children if c.type == "identifier"), None) for slot in slots]
        elif node.type in ("variable_statement", "const_statement"):
            found = [node.child_by_field_name("name")]
        elif node.type in ("array", "dictionary", "pair"):   # `var x` inside a match pattern
            return set().union(*map(declared, node.named_children))
        return {text(n) for n in found if n is not None}

    def declare(node, scope: str, scope_stem: str) -> None:
        t = node.type
        name_node = node.child_by_field_name("name")
        name = "_init" if t == "constructor_definition" else text(name_node) if name_node is not None else None
        line = line_of(node)
        members = scopes[scope]
        if t == "extends_statement":
            emit_extends(node, scope)
            return
        if name is None:
            return
        if t in ("function_definition", "constructor_definition"):
            nid = decl_ids.resolve(_make_id(scope_stem, name), name, "function", seen_ids)
            add_node(nid, f".{name}()", line, "function", name, callable_node=True)
            add_edge(scope, nid, "method", line)
            members[("function", name)] = nid
            body = node.child_by_field_name("body")
            if body is not None:
                bodies.append((nid, body, scope, name, set().union(*map(declared, node.named_children))))
        elif t == "signal_statement":
            nid = _make_id(scope_stem, "signal", name)
            add_node(nid, f"signal {name}", line, "signal", name)
            add_edge(scope, nid, "contains", line)
            members[("signal", name)] = nid
        elif t == "enum_definition":
            nid = _make_id(scope_stem, "enum", name)
            add_node(nid, name, line, "enum", name)
            add_edge(scope, nid, "contains", line)
        elif t in ("const_statement", "variable_statement", "export_variable_statement", "onready_variable_statement"):
            if t == "const_statement":
                nid = _make_id(scope_stem, "const", name)
                add_node(nid, name, line, "constant", name)
                add_edge(scope, nid, "contains", line)
            type_name = plain_type(node.child_by_field_name("type"))
            if type_name is not None:
                type_refs.append((scope, type_name, line))
            value = node.child_by_field_name("value")
            if value is not None:
                member_values.append((value, scope))
            target = load_target(value) if t == "const_statement" and value is not None and value.type == "call" else None
            bindings[scope][name] = target if name not in bindings[scope] else None
        elif t == "class_definition":
            nid = decl_ids.resolve(_make_id(scope_stem, "class", name), name, "inner_class", seen_ids)
            add_node(nid, name, line, "inner_class", name)
            add_edge(scope, nid, "contains", line)
            members[("class", name)] = nid
            scopes[nid] = {}
            enclosing[nid] = scope
            scope_names[nid] = f"{scope_names[scope]}.{name}"
            ext = node.child_by_field_name("extends")
            if ext is not None:
                emit_extends(ext, nid)
            body = node.child_by_field_name("body")
            for member in body.named_children if body is not None else ():
                declare(member, nid, f"{scope_stem}/{name}")

    for child in root.named_children:
        if child.type == "class_name_statement":
            ext = child.child_by_field_name("extends")
            if ext is not None:
                emit_extends(ext, owner_id)
        else:
            declare(child, owner_id, stem)

    for scope, name, line in base_names:
        inner = inner_class(enclosing.get(scope, scope), name)
        if inner is not None:
            add_edge(scope, inner, "inherits", line, context="extends")
        else:
            add_ref(scope, line, "extends", name=name)

    # Member type annotations (`var weapon: Weapon`): an inner class of this
    # script, or another script's class_name for the resolver.
    for scope, type_name, line in type_refs:
        inner = inner_class(scope, type_name)
        if inner is not None:
            add_edge(scope, inner, "references", line, context="type")
        else:
            add_ref(scope, line, "type", name=type_name)

    # preload/load anywhere in the file: an import of that script or scene.
    # A const alias is tagged so the resolver can follow `Alias.method()`.
    alias_of: dict[Path, list[tuple[str, str]]] = defaultdict(list)
    for scope, names in bindings.items():
        for name, target in names.items():
            if target is not None:
                alias_of[target].append((scope_names[scope], name))

    def walk_loads(node) -> None:
        if node.type == "call":
            target = load_target(node)
            if target is not None:
                extra: dict[str, Any] = {"target_file": str(target)}
                if target in alias_of:
                    extra["_gd_alias"] = alias_of[target]
                add_edge(file_id, _make_id(str(target)), "imports_from", line_of(node),
                         context="preload", **extra)
        for c in node.named_children:
            walk_loads(c)

    walk_loads(root)

    def local_signal(scope: str, name: str, caller: str, line: int, context: str) -> None:
        nid = scopes[scope].get(("signal", name))
        if nid is not None:
            add_edge(caller, nid, "uses", line, context=context)
        else:
            add_ref(caller, line, "signal", name=name, context=context)

    def callback(args, scope: str, caller: str, line: int, bound: set[str]) -> None:
        first = args.named_children[0] if args is not None and args.named_children else None
        if first is None:
            return
        via_self = False
        if first.type == "attribute":
            parts = first.named_children
            if parts and parts[-1].type == "attribute_call":
                method = parts[-1].named_children[0]
                if method.type != "identifier" or text(method) != "bind":
                    return
                parts = parts[:-1]
            if len(parts) == 2 and parts[0].type == "identifier" and text(parts[0]) == "self":
                parts = parts[1:]
                via_self = True
        else:
            parts = [first]
        if len(parts) != 1 or parts[0].type != "identifier":
            return
        name = text(parts[0])
        # A variable holding a Callable is not the method; `self.x` skips locals.
        if name in bindings[scope] or (not via_self and name in bound):
            return
        nid = scopes[scope].get(("function", name))
        if nid is not None:
            add_edge(caller, nid, "references", line, context="connect")
        else:
            add_ref(caller, line, "callback", name=name, context="connect")

    def external_receiver(caller: str, scope: str, line: int, kind: str, head: str, **fields: Any) -> None:
        for lexical in lexical_scopes(scope):
            if head in bindings.get(lexical, {}):
                if bindings[lexical][head] is not None:
                    add_ref(caller, line, kind, receiver=head, alias_scope=scope_names[lexical], **fields)
                return
        add_ref(caller, line, kind, receiver=head, **fields)

    def handle_call(node, caller: str, scope: str, func_name: str) -> None:
        kids = node.named_children
        if not kids or kids[0].type != "identifier":
            return
        fn = text(kids[0])
        line = line_of(node)
        if fn in ("preload", "load"):
            return
        if fn == "emit_signal":
            args_node = node.child_by_field_name("arguments")
            args = args_node.named_children if args_node is not None else []
            name = string_value(args[0]) if args else None
            if name:
                local_signal(scope, name, caller, line, "emit")
            return
        if fn == "super":
            add_ref(caller, line, "call", callee=func_name, super=True)
            return
        nid = scopes[scope].get(("function", fn))
        if nid is not None:
            add_edge(caller, nid, "calls", line, context="call")
        else:
            add_ref(caller, line, "call", callee=fn)

    def handle_attribute(node, caller: str, scope: str, bound: set[str]) -> None:
        kids = node.named_children
        call_at = next((i for i, c in enumerate(kids) if c.type == "attribute_call"), None)
        if call_at is None:
            return
        chain = kids[:call_at]
        call = kids[call_at]
        method_node = next((c for c in call.named_children if c.type == "identifier"), None)
        if method_node is None:
            return
        method = text(method_node)
        args = call.child_by_field_name("arguments")
        line = line_of(node)
        if not chain or not all(c.type == "identifier" for c in chain):
            if method == "connect":
                callback(args, scope, caller, line, bound)
            return
        names = [text(c) for c in chain]
        head = names[0]
        if head == "self":
            names = names[1:]

        if head == "super":
            if len(names) == 1:
                add_ref(caller, line, "call", callee=method, super=True)
            return

        if method in _SIGNAL_METHODS and names:
            if method == "connect":
                callback(args, scope, caller, line, bound)
            if len(names) == 1 and (head == "self" or (
                    ("signal", head) in scopes[scope] and head not in bound)):
                local_signal(scope, names[0], caller, line, method)
                return
            if len(names) == 2 and head != "self":
                external_receiver(caller, scope, line, "receiver_signal", head, name=names[1], context=method)
            if len(names) != 1:
                return

        if head == "self":
            if not names:
                nid = scopes[scope].get(("function", method))
                if nid is not None:
                    add_edge(caller, nid, "calls", line, context="call")
                else:
                    add_ref(caller, line, "call", callee=method)
            return

        if len(names) == 1:
            inner = inner_class(scope, head)
            if inner is not None:
                if method == "new":
                    add_edge(caller, inner, "references", line, context="instantiates")
                else:
                    nid = scopes.get(inner, {}).get(("function", method))
                    if nid is not None:
                        add_edge(caller, nid, "calls", line, context="call")
                return
            external_receiver(caller, scope, line, "receiver_call", head, callee=method,
                              signal_fallback=method in _SIGNAL_METHODS and head not in bound)

    def walk_calls(node, caller: str, scope: str, func_name: str, bound: set[str]) -> None:
        if node.type == "call":
            handle_call(node, caller, scope, func_name)
        elif node.type == "attribute":
            handle_attribute(node, caller, scope, bound)
        # Accumulating along siblings gives lambda and block scope: a name ends with its parent.
        for c in node.named_children:
            if node.type == "for_statement" and c.type == "body":
                bound = bound | {text(node.child_by_field_name("left"))}
            walk_calls(c, caller, scope, func_name, bound)
            if names := declared(c):
                bound = bound | names

    for caller, body, scope, func_name, params in bodies:
        walk_calls(body, caller, scope, func_name, params)
    for value, scope in member_values:
        walk_calls(value, scope, scope, "", set())

    return {"nodes": nodes, "edges": edges, "raw_calls": raw_calls}


def resolve_gdscript_references(
    per_file: list[dict], all_nodes: list[dict], all_edges: list[dict]
) -> None:
    """Resolve the cross-file GDScript references the per-file pass left behind.

    A name binds only when exactly one candidate exists: one script with that
    ``class_name``, one autoload with that name. Every edge it adds is sourced by
    a re-extracted file; unchanged files only serve as targets.
    """
    refs = [
        rc for result in per_file for rc in result.get("raw_calls", [])
        if rc.get("language") == _LANGUAGE and rc.get("gd_kind")
    ]
    if not refs:
        return
    from graphify.build import _prune_identity

    root = refs[0].get("gd_root", Path.cwd())

    @cache
    def source_identity(source: str) -> Path:
        return Path(_prune_identity(source, str(root)) or source)

    def source_path(record: dict) -> Path:
        return source_identity(record.get("_gd_source_path") or record["source_file"])

    projects: dict[Path, Path | None] = {}

    def project(path: Path) -> Path | None:
        if path.parent not in projects:
            projects[path.parent] = godot_project_root(path)
        return projects[path.parent]

    gd: dict[str, dict] = {}
    names: dict[tuple[str, Path | None, str], set[str]] = defaultdict(set)
    files: dict[Path, set[str]] = defaultdict(set)
    for node in all_nodes:
        m = node.get("metadata")
        if not isinstance(m, dict) or m.get("language") not in (_LANGUAGE, "godot") or not node.get("source_file"):
            continue
        nid, kind = node["id"], m.get("kind")
        if m["language"] == _LANGUAGE:
            gd[nid] = m
        if kind == "file":
            files[source_path(node)].add(nid)
        elif kind in ("class", "autoload"):
            name = m["name"]
            names[(kind, project(source_path(node)), name)].add(nid)
            names[(kind, None, name)].add(nid)  # unrooted scripts retain corpus-wide lookup

    members: dict[str, dict[tuple[str, str], str]] = {}
    owner_of: dict[str, str] = {}
    class_of_file: dict[str, str] = {}
    autoload_target: dict[str, str] = {}
    aliases: dict[tuple[Path, str, str], set[str]] = defaultdict(set)
    for e in all_edges:
        rel, src, tgt = e.get("relation"), e.get("source"), e.get("target")
        if (
            isinstance(rel, str) and isinstance(src, str) and isinstance(tgt, str)
            and rel in ("method", "contains") and tgt in gd and src in gd
        ):
            kind = str(gd[tgt].get("kind"))
            if kind in ("function", "signal"):
                members.setdefault(src, {})[(kind, str(gd[tgt].get("name")))] = tgt
                owner_of[tgt] = src
            elif kind == "class":
                class_of_file[src] = tgt
        elif rel == "imports_from" and isinstance(src, str) and isinstance(tgt, str) and src in gd:
            if gd[src].get("kind") == "autoload":
                autoload_target[src] = tgt
            for scope, alias in e.get("_gd_alias", ()):
                aliases[(source_path(e), scope, alias)].add(tgt)

    def owner(nid: str) -> str:
        return class_of_file.get(nid, nid)

    def unique(hits: set[str]) -> str | None:
        return next(iter(hits)) if len(hits) == 1 else None

    def named(rc: dict, kind: str, name: str) -> set[str]:
        return names.get((kind, project(source_path(rc)), name), set())

    def script_file(rc: dict) -> str | None:
        path = source_path(rc)
        target = resolve_res_path(rc["resource"], path, project(path))
        if target is not None and target.suffix.lower() == ".gd":
            return unique(files.get(source_identity(str(target)), set()))
        return None

    existing = {(e.get("source"), e.get("target"), e.get("relation")) for e in all_edges}

    def add(rc: dict, src: str, tgt: str, relation: str, context: str | None = None) -> None:
        if src == tgt or (src, tgt, relation) in existing:
            return
        existing.add((src, tgt, relation))
        all_edges.append({
            "source": src,
            "target": tgt,
            "relation": relation,
            **({"context": context} if context else {}),
            "confidence": "EXTRACTED",
            "confidence_score": 1.0,
            "source_file": rc.get("source_file", ""),
            "source_location": rc.get("source_location"),
            "weight": 1.0,
        })

    # Inheritance first: the member lookups below walk it.
    for rc in refs:
        if rc["gd_kind"] == "extends":
            target = unique(named(rc, "class", rc["name"]))
            if target is not None:
                add(rc, rc["caller_nid"], target, "inherits", "extends")
        elif rc["gd_kind"] == "extends_path":
            target = script_file(rc)
            if target is not None:
                add(rc, rc["caller_nid"], target, "inherits")

    parents: dict[str, set[str]] = defaultdict(set)
    for e in all_edges:
        if e.get("relation") == "inherits" and e.get("source") in gd and e.get("target") in gd:
            parents[owner(e["source"])].add(owner(e["target"]))

    def lineage(start: str, include_self: bool) -> list[str]:
        out = [start] if include_self else []
        seen = {start}
        current = start
        while (base := unique(parents.get(current, set()))) is not None and base not in seen:
            current = base
            seen.add(current)
            out.append(current)
        return out

    def lookup(start: str, kind: str, name: str, include_self: bool = True) -> str | None:
        for scope in lineage(owner(start), include_self):
            hit = members.get(scope, {}).get((kind, name))
            if hit is not None:
                return hit
        return None

    def receiver(rc: dict) -> str | None:
        name = rc["receiver"]
        if "alias_scope" in rc:
            return unique(aliases.get((source_path(rc), rc["alias_scope"], name), set()))
        auto = named(rc, "autoload", name)
        if auto:
            nid = unique(auto)
            return autoload_target.get(nid) if nid is not None else None
        return unique(named(rc, "class", name))

    uid_refs = [rc for rc in refs if rc["gd_kind"] == "autoload_uid"]
    if uid_refs:
        wanted = {project(source_path(rc)) for rc in uid_refs}
        uids: dict[tuple[Path | None, str], set[str]] = defaultdict(set)
        for path, ids in files.items():
            if path.suffix.lower() not in (".gd", ".tscn"):
                continue
            scope = project(path)
            if scope is None or scope not in wanted:
                continue
            uid_path = path.with_name(f"{path.name}.uid") if path.suffix.lower() == ".gd" else path
            try:
                if not uid_path.is_file() or not uid_path.resolve().is_relative_to(root.resolve()):
                    continue
                with uid_path.open(encoding="utf-8-sig", errors="replace") as stream:
                    header = stream.readline(4096).strip()
            except (OSError, RuntimeError):
                continue
            match = re.fullmatch(r"(uid://[a-z0-9]+)", header) if path.suffix.lower() == ".gd" else (
                re.search(r'\buid="(uid://[a-z0-9]+)"', header) if header.startswith("[gd_scene ") else None
            )
            if match:
                uids[(scope, match[1])].update(ids)
        for rc in uid_refs:
            target = unique(uids.get((project(source_path(rc)), rc["resource"]), set()))
            if target is not None:
                caller = rc["caller_nid"]
                autoload_target[caller] = target
                add(rc, caller, target, "imports_from", "autoload")

    for rc in refs:
        kind = rc["gd_kind"]
        caller = str(rc["caller_nid"])
        scope = owner_of.get(caller, caller)
        if kind == "scene_handler":
            script = script_file(rc)
            target = lookup(script, "function", rc["name"]) if script is not None else None
            if target is not None:
                add(rc, caller, target, "references", rc["context"])
        elif kind == "type":
            target = unique(named(rc, "class", rc["name"]))
            if target is not None:
                add(rc, caller, target, "references", "type")
        elif kind == "call":
            target = lookup(scope, "function", str(rc.get("callee")),
                            include_self=not rc.get("super"))
            if target is not None:
                add(rc, caller, target, "calls", "call")
        elif kind == "callback":
            target = lookup(scope, "function", rc["name"])
            if target is not None:
                add(rc, caller, target, "references", "connect")
        elif kind == "signal":
            target = lookup(scope, "signal", str(rc.get("name")))
            if target is not None:
                add(rc, caller, target, "uses", str(rc.get("context")))
        elif kind in ("receiver_call", "receiver_signal"):
            if rc.get("signal_fallback"):
                signal = lookup(scope, "signal", rc["receiver"])
                if signal is not None:
                    add(rc, caller, signal, "uses", rc["callee"])
                    continue
            target_receiver = receiver(rc)
            if target_receiver is None:
                continue
            target_owner = owner(target_receiver)
            if kind == "receiver_signal":
                target = lookup(target_owner, "signal", str(rc.get("name")))
                if target is not None:
                    add(rc, caller, target, "uses", str(rc.get("context")))
            elif rc.get("callee") == "new":
                add(rc, caller, target_owner, "references", "instantiates")
            else:
                target = lookup(target_owner, "function", str(rc.get("callee")))
                if target is not None:
                    add(rc, caller, target, "calls", "call")
