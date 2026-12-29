"""Zig extractor (tree-sitter). Moved verbatim from graphify/extract.py."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from graphify.extractors.base import _file_stem, _make_id, _read_source_bytes, _read_text

# What a receiver resolves to when it is not a type declared in this file. Both
# mean "no method here can be the target". They differ only in what a call on them
# returns: std never hands back this file's types, another project module may.
_STD = "<std>"
_FOREIGN = "<foreign>"
_CONTAINER_TYPES = ("struct_declaration", "enum_declaration", "union_declaration",
                    "opaque_declaration")


def _is_tagged_union(node) -> bool:
    """True for a tagged union (`union(enum)` / `union(SomeTag)`), whose members
    are discriminant cases, not for a bare `union { ... }` whose members are typed
    data fields. A tagged union_declaration carries the tag in parentheses, so it
    has a `(` child; a bare union has none."""
    return node.type == "union_declaration" and any(
        child.type == "(" for child in node.children
    )


def extract_zig(path: Path) -> dict:
    """Extract functions, structs, enums, unions, and imports from a .zig file."""
    try:
        import tree_sitter_zig as tszig
        from tree_sitter import Language, Parser
    except ImportError:
        return {"nodes": [], "edges": [], "error": "tree_sitter_zig not installed"}

    try:
        language = Language(tszig.language())
        parser = Parser(language)
        source = _read_source_bytes(path)
        tree = parser.parse(source)
        root = tree.root_node
    except Exception as e:
        return {"nodes": [], "edges": [], "error": str(e)}

    stem = _file_stem(path)
    str_path = str(path)
    nodes: list[dict] = []
    edges: list[dict] = []
    seen_ids: set[str] = set()
    function_bodies: list[tuple[str, Any, str]] = []
    # Container-level names and fields, keyed by (scope id, name): a type id when
    # that is known outright, otherwise the node that gives the name its type/value.
    # The file is a scope too: a Zig file is itself a struct.
    decls: dict[tuple[str, str], Any] = {}
    fields: dict[tuple[str, str], Any] = {}
    parent_scope: dict[str, str] = {}
    methods: dict[tuple[str, str], str] = {}
    return_types: dict[tuple[str, str], Any] = {}

    def add_node(nid: str, label: str, line: int) -> None:
        if nid not in seen_ids:
            seen_ids.add(nid)
            nodes.append({"id": nid, "label": label, "file_type": "code",
                          "source_file": str_path, "source_location": f"L{line}"})

    def add_edge(src: str, tgt: str, relation: str, line: int,
                 confidence: str = "EXTRACTED", weight: float = 1.0,
                 context: str | None = None) -> None:
        edge = {"source": src, "target": tgt, "relation": relation,
                "confidence": confidence, "source_file": str_path,
                "source_location": f"L{line}", "weight": weight}
        if context:
            edge["context"] = context
        edges.append(edge)

    file_nid = _make_id(str(path))
    add_node(file_nid, path.name, 1)

    def _extract_import(node) -> None:
        for child in node.children:
            if child.type == "builtin_function":
                bi = None
                args = None
                for c in child.children:
                    if c.type == "builtin_identifier":
                        bi = _read_text(c, source)
                    elif c.type == "arguments":
                        args = c
                if bi in ("@import", "@cImport") and args:
                    for arg in args.children:
                        if arg.type in ("string_literal", "string"):
                            raw = _read_text(arg, source).strip('"')
                            module_name = raw.split("/")[-1].split(".")[0]
                            if module_name:
                                tgt_nid = _make_id(module_name)
                                add_edge(file_nid, tgt_nid, "imports_from",
                                         node.start_point[0] + 1)
                            return
            elif child.type == "field_expression":
                _extract_import(child)
                return

    def binding(node) -> tuple[str, Any] | None:
        """(name, type annotation or value) of a variable_declaration/parameter."""
        name_node = node.child_by_field_name("name")
        if name_node is None and node.type == "variable_declaration":
            name_node = next((c for c in node.named_children if c.type == "identifier"), None)
        if name_node is None:
            return None
        value = node.child_by_field_name("type") or node.named_children[-1]
        return _read_text(name_node, source), None if value == name_node else value

    def add_fields(container, nid: str) -> None:
        for child in container.children:
            if child.type != "container_field":
                continue
            name_node = child.child_by_field_name("name") or next(
                (c for c in child.children if c.type == "identifier"), None)
            type_node = child.child_by_field_name("type")
            if name_node is None:
                continue
            if container.type == "enum_declaration":
                fields[(nid, _read_text(name_node, source))] = nid
            elif type_node is not None and type_node.type not in _CONTAINER_TYPES:
                fields[(nid, _read_text(name_node, source))] = type_node

    def add_container(name: str, container, scope: str) -> str:
        """Declare a named container and return its id. Two types can each nest an
        `Inner`: a top-level type, else the first nested one, keeps the plain id and
        any other is qualified by its owner."""
        nid = _make_id(stem, name)
        if parent_scope.setdefault(nid, scope) != scope and scope != file_nid:
            nid = _make_id(scope, name)
            parent_scope.setdefault(nid, scope)
        decls[(scope, name)] = nid
        add_fields(container, nid)
        return nid

    def walk(node, parent_struct_nid: str | None = None) -> None:
        t = node.type
        scope = parent_struct_nid or file_nid

        # An enum's members are `container_field` nodes (`red`, `north = 0`)
        # directly under the enum_declaration. The recurse into the enum body
        # only emitted its methods, so the members were dropped and the enum was
        # left a memberless leaf. Emit a node plus a `case_of` edge per member,
        # the Zig parity of Java #1719 / Swift / Scala enums. A tagged union
        # (`union(enum) { circle: f64, point }`) is the same shape — its fields are
        # the discriminant cases — so it gets the same treatment. The gate keeps a
        # bare `struct`/`union`'s typed data fields (which share the container_field
        # shape but are not cases) untouched.
        if (t == "container_field"
                and parent_struct_nid
                and node.parent is not None
                and (node.parent.type == "enum_declaration"
                     or _is_tagged_union(node.parent))):
            name_node = node.child_by_field_name("name")
            if name_node is None:
                name_node = next(
                    (c for c in node.children if c.type == "identifier"), None
                )
            if name_node is not None:
                member_name = _read_text(name_node, source)
                if member_name:
                    line = node.start_point[0] + 1
                    member_nid = _make_id(parent_struct_nid, member_name)
                    add_node(member_nid, member_name, line)
                    add_edge(parent_struct_nid, member_nid, "case_of", line)
            return

        if t == "function_declaration":
            name_node = node.child_by_field_name("name")
            if name_node:
                func_name = _read_text(name_node, source)
                line = node.start_point[0] + 1
                if parent_struct_nid:
                    func_nid = _make_id(parent_struct_nid, func_name)
                    add_node(func_nid, f".{func_name}()", line)
                    add_edge(parent_struct_nid, func_nid, "method", line)
                else:
                    func_nid = _make_id(stem, func_name)
                    add_node(func_nid, f"{func_name}()", line)
                    add_edge(file_nid, func_nid, "contains", line)
                methods[(scope, func_name)] = func_nid
                body = node.child_by_field_name("body")
                if body:
                    function_bodies.append((func_nid, node, scope))
                return_types[(scope, func_name)] = node.child_by_field_name("type")
            return

        if t == "variable_declaration":
            bound = binding(node)
            if bound:
                decls.setdefault((scope, bound[0]), bound[1])
            name_node = None
            value_node = None
            for child in node.children:
                if child.type == "identifier":
                    name_node = child
                elif child.type in ("struct_declaration", "enum_declaration",
                                    "union_declaration", "error_set_declaration",
                                    "builtin_function", "field_expression"):
                    value_node = child

            if value_node and value_node.type == "struct_declaration":
                if name_node:
                    struct_name = _read_text(name_node, source)
                    line = node.start_point[0] + 1
                    struct_nid = add_container(struct_name, value_node, scope)
                    add_node(struct_nid, struct_name, line)
                    add_edge(file_nid, struct_nid, "contains", line)
                    for child in value_node.children:
                        walk(child, parent_struct_nid=struct_nid)
                return

            if value_node and value_node.type in ("enum_declaration", "union_declaration"):
                if name_node:
                    type_name = _read_text(name_node, source)
                    line = node.start_point[0] + 1
                    type_nid = add_container(type_name, value_node, scope)
                    add_node(type_nid, type_name, line)
                    add_edge(file_nid, type_nid, "contains", line)
                    # Zig enums and tagged unions can declare methods just like
                    # structs (`pub fn ...` inside the container). Recurse so those
                    # methods — and the calls made from their bodies — are captured
                    # rather than dropped along with the whole method layer.
                    for child in value_node.children:
                        walk(child, parent_struct_nid=type_nid)
                return

            if value_node and value_node.type == "error_set_declaration":
                if name_node:
                    type_name = _read_text(name_node, source)
                    line = node.start_point[0] + 1
                    type_nid = _make_id(stem, type_name)
                    add_node(type_nid, type_name, line)
                    add_edge(file_nid, type_nid, "contains", line)
                    # A Zig error set (`const E = error{ A, B };`) is a named
                    # enumeration of error values; each member is an `identifier`
                    # child of the error_set_declaration. Without this branch the
                    # whole type was dropped (its value node type was unrecognised),
                    # losing both the error type and its members. Emit a node plus a
                    # `case_of` edge per member — the Zig error-set parity of the
                    # enum members handled above (and Java #1719 / Swift / Scala).
                    for child in value_node.children:
                        if child.type != "identifier":
                            continue
                        member_name = _read_text(child, source)
                        if not member_name:
                            continue
                        member_line = child.start_point[0] + 1
                        member_nid = _make_id(type_nid, member_name)
                        add_node(member_nid, member_name, member_line)
                        add_edge(type_nid, member_nid, "case_of", member_line)
                return

            if value_node and value_node.type in ("builtin_function", "field_expression"):
                _extract_import(node)
            return

        for child in node.children:
            walk(child, parent_struct_nid)

    add_fields(root, file_nid)
    for child in root.children:
        if child.type == "variable_declaration":
            bound = binding(child)
            if bound and any(c.type in _CONTAINER_TYPES for c in child.children):
                parent_scope[_make_id(stem, bound[0])] = file_nid
    walk(root)

    seen_call_pairs: set[tuple[str, str]] = set()
    raw_calls: list[dict] = []

    resolved: dict[int, str | None] = {}

    def resolve_type(node, scope: str, local: dict[str, list]) -> str | None:
        """The type a receiver expression names or holds: a type id from this file,
        `_STD`/`_FOREIGN` when it is known to live elsewhere, None when unknown."""
        if node is None:
            return None
        if node.id not in resolved:
            resolved[node.id] = None  # a self-referential binding stays unknown
            resolved[node.id] = _resolve_type(node, scope, local)
        return resolved[node.id]

    def _resolve_type(node, scope: str, local: dict[str, list]) -> str | None:
        t = node.type
        if t == "identifier":
            name = _read_text(node, source)
            visible = [(block.start_byte, value) for block, value in local.get(name, ())
                       if block.start_byte <= node.start_byte < block.end_byte]
            if visible:
                # Sibling blocks may reuse a name: the innermost block wins.
                return resolve_type(max(visible, key=lambda b: b[0])[1], scope, local)
            at: str | None = scope
            while at is not None:
                if (at, name) in decls:
                    value = decls[(at, name)]
                    return value if isinstance(value, str) else resolve_type(value, at, {})
                at = parent_scope.get(at)
            return None
        if t == "builtin_function":
            text = _read_text(node, source)
            if text.startswith("@This"):
                return scope
            if text.startswith("@cImport"):
                return _STD
            if text.startswith("@import"):
                is_std = any(m in text for m in ('"std"', '"builtin"', '"std.zig"', '/std.zig"'))
                return _STD if is_std else _FOREIGN
            return None
        if t in _CONTAINER_TYPES:
            return _FOREIGN  # a function-local type: it has no nodes in the graph
        if t in ("pointer_type", "nullable_type", "error_union_type", "try_expression",
                 "parenthesized_expression", "null_coercion_expression",
                 "dereference_expression"):
            inner = node.child_by_field_name("ok") or (
                node.named_children[-1] if node.named_children else None)
            return resolve_type(inner, scope, local)
        if (t in ("struct_initializer", "catch_expression")
                or t == "binary_expression" and any(c.type == "orelse" for c in node.children)):
            return resolve_type(next(iter(node.named_children), None), scope, local)
        if t == "field_expression":
            owner = resolve_type(node.child_by_field_name("object"), scope, local)
            member_name = _read_text(node.child_by_field_name("member"), source)
            if owner == _FOREIGN and not member_name[:1].isupper():
                # `handle.parser`: a field of another module's value may hold this
                # file's type. `other.sub` is just a longer path into that module.
                root_name = _read_text(node, source).split(".")[0]
                return None if root_name in local else _FOREIGN
            if owner in (None, _STD, _FOREIGN):
                return owner
            member = decls.get((owner, member_name), fields.get((owner, member_name)))
            return member if isinstance(member, str) else resolve_type(member, owner, {})
        if t == "call_expression":
            fn = node.child_by_field_name("function")
            if fn is None:
                return None
            if fn.type == "identifier":
                owner, name = file_nid, _read_text(fn, source)
            elif fn.type == "field_expression":
                owner = resolve_type(fn.child_by_field_name("object"), scope, local)
                name = _read_text(fn.child_by_field_name("member"), source)
            else:
                return None
            if owner == _STD:
                # `allocator.create(Parser)` / `std.ArrayList(Parser)` can hand this
                # file's own type back, so a local type among the arguments = unknown.
                return None if mentions_local_type(node, fn, scope, local) else _STD
            if owner in (None, _FOREIGN):
                return None
            return resolve_type(return_types.get((owner, name)), owner, {})
        return None

    def mentions_local_type(call, fn, scope: str, local: dict[str, list]) -> bool:
        stack = [c for c in call.named_children if c != fn]
        while stack:
            n = stack.pop()
            if (n.type in ("identifier", "builtin_function", "field_expression")
                    and resolve_type(n, scope, local) not in (None, _STD, _FOREIGN)):
                return True
            if n.type != "field_expression":  # `self.gpa` says nothing about self's type
                stack.extend(n.named_children)
        return False

    def local_bindings(func_node) -> dict[str, list]:
        """Parameters, locals and `|captures|` of a function, by name, each with the
        node it is visible in."""
        found: dict[str, list] = {}
        stack = list(func_node.named_children)
        while stack:
            n = stack.pop()
            if n.type == "function_declaration":
                continue
            if n.type in ("parameter", "variable_declaration"):
                bound = binding(n)
                if bound:
                    block = n.parent.parent if n.type == "parameter" else n.parent
                    found.setdefault(bound[0], []).append((block, bound[1]))
            elif n.type == "payload":
                for c in n.named_children:
                    found.setdefault(_read_text(c, source), []).append((n.parent, None))
            stack.extend(n.named_children)
        return found

    def member_target(fn, callee: str, scope: str, local: dict[str, list]) -> str | None:
        receiver = fn.child_by_field_name("object")
        if receiver is None:
            # `var l: Lexer = try .init();` -- the annotation names the receiver.
            holder = fn.parent.parent
            if holder.type == "try_expression":
                holder = holder.parent
            if holder.type == "variable_declaration":
                receiver = holder.child_by_field_name("type")
        try:
            owner = resolve_type(receiver, scope, local)
        except RecursionError:  # an absurdly long chain; keep the rest of the file
            owner = None
        if owner is not None:
            return methods.get((owner, callee)), False
        # Receiver unknown: bind only a name that a single type in the file
        # declares. This is a guess (the receiver's type is not resolved), so
        # the edge is INFERRED, not an exact EXTRACTED resolution.
        candidates = {nid for (at, name), nid in methods.items()
                      if name == callee and at != file_nid}
        return (candidates.pop() if len(candidates) == 1 else None), True

    def walk_calls(node, caller_nid: str, scope: str, local: dict[str, list]) -> None:
        if node.type == "function_declaration":
            return
        if node.type == "call_expression":
            fn = node.child_by_field_name("function")
            if fn:
                fn_text = _read_text(fn, source)
                callee = fn_text.split(".")[-1]
                is_member_call = "." in fn_text
                # A dotted call (`obj.helper()`) names a method, never a free
                # function; a bare call (`helper()`) names a free function,
                # never a method. A dotted call must also reach a method of its
                # own receiver: nearly every Zig type has `init`/`deinit`, so
                # matching on the name alone bound `Lexer.init()` and even
                # `std.heap.ArenaAllocator.init()` to whichever type came first.
                if is_member_call:
                    tgt_nid, inferred = (
                        member_target(fn, callee, scope, local)
                        if fn.type == "field_expression" else (None, False))
                else:
                    tgt_nid, inferred = next(
                        (n["id"] for n in nodes if n["label"] == f"{callee}()"),
                        None), False
                if tgt_nid and tgt_nid != caller_nid:
                    pair = (caller_nid, tgt_nid)
                    if pair not in seen_call_pairs:
                        seen_call_pairs.add(pair)
                        add_edge(caller_nid, tgt_nid, "calls",
                                 node.start_point[0] + 1,
                                 confidence="INFERRED" if inferred else "EXTRACTED",
                                 weight=0.75 if inferred else 1.0)
                elif callee:
                    raw_calls.append({
                        "caller_nid": caller_nid,
                        "callee": callee,
                        "is_member_call": is_member_call,
                        "source_file": str_path,
                        "source_location": f"L{node.start_point[0] + 1}",
                    })
        for child in node.children:
            walk_calls(child, caller_nid, scope, local)

    for caller_nid, func_node, scope in function_bodies:
        walk_calls(func_node.child_by_field_name("body"), caller_nid, scope,
                   local_bindings(func_node))

    clean_edges = [e for e in edges if e["source"] in seen_ids and
                   (e["target"] in seen_ids or e["relation"] == "imports_from")]
    return {"nodes": nodes, "edges": clean_edges, "raw_calls": raw_calls}
