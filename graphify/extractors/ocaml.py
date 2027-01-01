"""OCaml extractor (own module, optional tree-sitter-ocaml dependency).

Handles implementation files (.ml, `language_ocaml`) and interface files
(.mli, `language_ocaml_interface`). Interfaces have no expression bodies, so
they contribute definitions and `open` imports but no `calls` edges.
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from graphify.extractors.base import _file_stem, _make_id, _read_source_bytes, _read_text
from graphify.ids import decl_salt
from graphify.rcfile import effective_suffix


# A name bound to something that has no node in this file (a parameter, a local,
# an alias of an external module). Falsy, but distinct from None = "not bound".
_OUTSIDE = ""
_MODULE_WRAPPERS = ("typed_module_expression", "parenthesized_module_expression", "functor")


def extract_ocaml(path: Path) -> dict:
    """Extract modules, values, functions, types, variant constructors, `open`
    imports, and (for .ml) function calls from an OCaml source file."""
    try:
        import tree_sitter_ocaml as tsocaml
        from tree_sitter import Language, Parser
    except ImportError:
        return {"nodes": [], "edges": [], "error": "tree-sitter-ocaml not installed"}

    try:
        if effective_suffix(path) == ".mli":
            language = Language(tsocaml.language_ocaml_interface())
        else:
            language = Language(tsocaml.language_ocaml())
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

    # What each node id stands for: (container id, kind, name).
    owners: dict[str, tuple[str, str, str]] = {}
    declared_names: set[str] = set()
    # Scope tables, filled on pass 1 and read on pass 2. `bindings` maps (kind,
    # container id, name) to every binding of that name, each with the byte
    # offsets it is visible from and until (infinity unless it is local to an
    # expression). Its target is a node id, `(module expression, container id)`
    # for an alias or functor application, or _OUTSIDE.
    bindings: dict[tuple[str, str, str], list[tuple[int, float, Any]]] = {}
    parent: dict[str, str] = {}
    # container id -> (visible from, visible until, module expression, included)
    opened: dict[str, list[tuple[int, float, Any, bool]]] = {}
    # (caller id, callee name, qualifying module_path or None, full path text,
    # line, container id, offset) recorded on pass 1, resolved on pass 2 so that
    # forward references (e.g. `let rec ... and ...`) resolve correctly.
    call_sites: list[tuple[str, str, Any, str, int, str, int]] = []

    def add_node(nid: str, label: str, line: int) -> None:
        if nid not in seen_ids:
            seen_ids.add(nid)
            nodes.append({
                "id": nid,
                "label": label,
                "file_type": "code",
                "source_file": str_path,
                "source_location": f"L{line}",
            })

    def add_edge(src: str, tgt: str, relation: str, line: int,
                 confidence: str = "EXTRACTED", weight: float = 1.0) -> None:
        edges.append({
            "source": src,
            "target": tgt,
            "relation": relation,
            "confidence": confidence,
            "source_file": str_path,
            "source_location": f"L{line}",
            "weight": weight,
        })

    file_nid = _make_id(str(path))
    add_node(file_nid, path.name, 1)

    def ref_stub(name: str) -> str:
        """Mint a SOURCELESS stub for a cross-file reference target (an `open`ed
        module or a call to a name not defined in this file). The corpus-level
        rewire collapses it onto the unique real definition of that name;
        external names (Stdlib, Core, ...) dangle and are pruned. A *sourced*
        stub here would bake this file's path into the id and block the rewire
        (the #1402 phantom-duplicate bug)."""
        nid = _make_id(name)
        if nid not in seen_ids:
            seen_ids.add(nid)
            nodes.append({
                "id": nid,
                "label": name,
                "file_type": "code",
                "source_file": "",
                "source_location": "",
                "origin_file": str_path,
            })
        return nid

    def line_of(node) -> int:
        return node.start_point[0] + 1

    def _find_object_body(binding):
        """Locate the `object ... end` body of a class binding. It is the
        `object_expression` in an implementation and the `class_body_type` in an
        interface; a parametric class (`class c x = object ... end`) nests it a
        level deeper, so search descendants rather than direct children."""
        stack = list(binding.children)
        while stack:
            n = stack.pop()
            if n.type in ("object_expression", "class_body_type"):
                return n
            stack.extend(n.children)
        return None

    def named_child_text(node, child_type: str) -> str | None:
        for child in node.children:
            if child.type == child_type:
                return _read_text(child, source)
        return None

    def module_operand(node):
        """The module expression a wrapper or functor application is built on."""
        for field in ("module", "functor", "body"):
            if node.child_by_field_name(field) is not None:
                return node.child_by_field_name(field)
        if node.type == "parenthesized_module_expression":
            return next(iter(node.named_children), None)
        return None

    def last_name(path_node) -> str | None:
        """Final component of a *_path node: `Geo.area` -> `area`,
        `Stdlib.List` -> `List`. The qualifier is nested under a child
        `module_path`, so the final name is always a *direct* child of the path
        node -- a deep search would wrongly return the module qualifier."""
        found: str | None = None
        for n in path_node.children:
            if n.type in ("value_name", "module_name", "constructor_name"):
                found = _read_text(n, source)
        return found

    def declare(container: str, name: str, kind: str, node, relation: str = "") -> str:
        """Add the node for a definition and link it to its container.

        The id carries the whole module path: nearly every OCaml submodule has
        its own `t`, `create` or `compare`, and an id built from the file and the
        bare name merged them all into one node. OCaml also keeps types, values
        and modules in separate namespaces (`type t` / `let t`, `Shape` / `shape`)
        and allows `f` next to `f'`; a later one of those is salted apart."""
        nid = _make_id(stem if container == file_nid else container, name)
        owner = (container, kind, name)
        if owners.setdefault(nid, owner) != owner:
            # Not salted with the container: its id holds this machine's path.
            nid = _make_id(nid, decl_salt(f"{kind} {name}"))
        declared_names.add(name)
        add_node(nid, name, line_of(node))
        add_edge(container, nid, relation or (
            "defines" if container == file_nid else "contains"), line_of(node))
        return nid

    def bind(kind: str, container: str, name: str, start: int, target,
             until: float = math.inf) -> None:
        bindings.setdefault((kind, container, name), []).append((start, until, target))

    def bind_locals(node, container: str, start: int, until: float) -> None:
        """Bind the names in the pattern of a parameter, match case or local
        `let`. They get no node, but hide any definition of the same name."""
        pattern = node.child_by_field_name("pattern")
        stack = [pattern] if pattern is not None else []
        while stack:
            n = stack.pop()
            kind, name = "value", None
            if n.type in ("value_name", "value_pattern"):
                name = _read_text(n, source)
            elif n.type == "field_pattern" and n.child_by_field_name("pattern") is None:
                name = named_child_text(n.named_children[0], "field_name")  # `{ f; _ }`
            elif n.type == "package_pattern":  # `(module M : S)`
                kind, name = "module", named_child_text(n, "module_name")
            if name:
                bind(kind, container, name, start, _OUTSIDE, until)
            stack.extend(n.named_children)

    def visible_from(definition) -> int:
        """`let` and `module` are in scope only after their definition, unless
        `rec`: in `let map t = map t` the inner `map` is an earlier one."""
        recursive = any(c.type == "rec" for c in definition.children)
        return definition.start_byte if recursive else definition.end_byte

    def visible_until(definition) -> float:
        """`let ... in e` ends with `e`; a structure item stays in scope."""
        outer = definition.parent
        return outer.end_byte if outer and outer.type == "let_expression" else math.inf

    def emit_type(binding, container_nid: str) -> None:
        type_name = named_child_text(binding, "type_constructor")
        if not type_name:
            return
        nid = declare(container_nid, type_name, "type", binding)
        # Variant constructors: variant_declaration -> constructor_declaration -> constructor_name
        for vd in binding.children:
            if vd.type != "variant_declaration":
                continue
            for cd in vd.children:
                if cd.type != "constructor_declaration":
                    continue
                cname = named_child_text(cd, "constructor_name")
                if cname:
                    declare(nid, cname, "constructor", cd)

    def walk(node, container_nid: str, enclosing_value: str) -> None:
        t = node.type

        if t == "open_module":
            mp = next((c for c in node.children if c.type == "module_path"), None)
            name = last_name(mp) if mp is not None else None
            if name:
                add_edge(container_nid, ref_stub(name), "imports_from", line_of(node),
                         confidence="INFERRED")
                opened.setdefault(container_nid, []).append(
                    (node.end_byte, visible_until(node), mp, False))
            return

        if t == "local_open_expression":  # M.(e), M.[e], M.{e}
            opened.setdefault(container_nid, []).append(
                (node.start_byte, node.end_byte, node.named_children[0], False))

        if t == "include_module":
            opened.setdefault(container_nid, []).append(
                (node.end_byte, math.inf, node.child_by_field_name("module"), True))

        if t == "module_definition":
            # `module A = ... and B = ...` (mutually recursive modules) nests
            # every binding under the ONE module_definition node, so taking
            # only the first `module_binding` silently dropped every module
            # after it, along with everything defined inside it. Walk every
            # binding, each with its own line (the node's own line is only
            # the first binding's), matching how type_definition already
            # walks every type_binding in a type ... and ... chain.
            for binding in node.children:
                if binding.type != "module_binding":
                    continue
                mname = named_child_text(binding, "module_name")
                if mname:
                    mnid = declare(container_nid, mname, "module", binding)
                    parent[mnid] = container_nid
                    body = binding.child_by_field_name("body")
                    params = list(binding.children)
                    while body is not None and body.type in _MODULE_WRAPPERS:
                        params.extend(body.children)
                        body = module_operand(body)
                    is_alias = body is not None and body.type in (
                        "module_path", "module_application")
                    bind("module", container_nid, mname, visible_from(node),
                         (body, container_nid) if is_alias else mnid, visible_until(node))
                    for param in params:
                        if param.type == "module_parameter":
                            pname = named_child_text(param, "module_name")
                            if pname:
                                bind("module", mnid, pname, param.end_byte, _OUTSIDE)
                    for child in binding.children:
                        walk(child, mnid, enclosing_value)
            return

        if t == "module_type_definition":  # .mli
            mname = named_child_text(node, "module_type_name")
            if mname:
                mnid = declare(container_nid, mname, "module type", node)
                parent[mnid] = container_nid
                for child in node.children:
                    walk(child, mnid, enclosing_value)
                return

        if t == "value_definition":  # .ml
            # Only structure/top-level bindings are real definitions. A local
            # `let x = e in body` is also a value_definition, but nested under a
            # let_expression; it must NOT mint a node or steal call attribution
            # from the enclosing named function.
            is_toplevel = node.parent is not None and node.parent.type in (
                "compilation_unit", "structure")
            for lb in node.children:
                if lb.type != "let_binding":
                    continue
                vname = named_child_text(lb, "value_name")
                new_scope = enclosing_value
                if vname and is_toplevel:
                    new_scope = declare(container_nid, vname, "value", lb)
                    bind("value", container_nid, vname, visible_from(node), new_scope)
                elif visible_until(node) < math.inf:
                    bind_locals(lb, container_nid, visible_from(node), visible_until(node))
                # Descend into the body (unit/pattern/local bindings keep the
                # outer scope) to collect nested definitions and call sites.
                for child in lb.children:
                    walk(child, container_nid, new_scope)
            return

        if t == "value_specification":  # .mli
            vname = named_child_text(node, "value_name")
            if vname:
                nid = declare(container_nid, vname, "value", node)
                bind("value", container_nid, vname, node.end_byte, nid)
            return

        if t == "type_definition":
            for binding in node.children:
                if binding.type == "type_binding":
                    emit_type(binding, container_nid)
            return

        if t == "class_definition":
            # OCaml classes: `class c = object ... end` (.ml) and class-type
            # signatures `class c : object ... end` (.mli). Without this branch
            # the whole class -- its methods and instance variables -- was
            # dropped, so a module made only of classes yielded no nodes at all.
            # tree-sitter nests the name and the `object` body under a
            # class_binding; the body is an `object_expression` in .ml and a
            # `class_body_type` in .mli.
            #
            # `class a = ... and b = ...` (mutually recursive classes) nests
            # every binding under the ONE class_definition node, so taking
            # only the first `class_binding` silently dropped every class
            # after it. Walk every binding, each with its own line (the
            # node's own line is only the first binding's).
            for binding in node.children:
                if binding.type != "class_binding":
                    continue
                cname = named_child_text(binding, "class_name")
                if not cname:
                    continue
                cnid = declare(container_nid, cname, "class", binding)
                parent[cnid] = container_nid
                header = binding  # `class c f = let g = ... in object ... end`
                while header is not None:
                    for child in header.children:
                        if child.type == "parameter":
                            bind_locals(child, cnid, child.end_byte, header.end_byte)
                        elif child.type == "value_definition":
                            for lb in child.children:
                                bind_locals(lb, cnid, visible_from(child), header.end_byte)
                    header = header.child_by_field_name("body")
                body = _find_object_body(binding)
                if body is not None:
                    for member in body.children:
                        if member.type in ("method_definition", "method_specification"):
                            mname = named_child_text(member, "method_name")
                            if not mname:
                                continue
                            # A method is a callable class member, so use the
                            # "method" relation every other extractor emits
                            # (an instance `val` stays "contains" - it's a
                            # field). This keeps OCaml methods first-class in
                            # the call-flow view and caller/callee index,
                            # which key on "method" not "contains".
                            mnid = declare(cnid, mname, "method", member, "method")
                            # Attribute calls in the method body to the
                            # method. Methods are NOT bound as values: they are only reachable through `obj#m`,
                            # never as a bare `m ...`, so binding a bare call
                            # to a same-named method would be a false edge.
                            for child in member.children:
                                walk(child, cnid, mnid)
                        elif member.type in ("instance_variable_definition",
                                             "instance_variable_specification"):
                            vname = named_child_text(member, "instance_variable_name")
                            if not vname:
                                continue
                            declare(cnid, vname, "field", member)
                            bind("value", cnid, vname, member.end_byte, _OUTSIDE, body.end_byte)
            return

        if t == "parameter" and node.parent:
            bind_locals(node, container_nid, node.end_byte, node.parent.end_byte)
        elif t == "match_case":
            bind_locals(node, container_nid, node.start_byte, node.end_byte)

        if t == "application_expression":
            fn = node.named_children[0] if node.named_children else None
            if fn is not None and fn.type == "value_path":
                callee = last_name(fn)
                if callee:
                    caller = enclosing_value if enclosing_value else file_nid
                    qualifier = next(
                        (c for c in fn.children if c.type == "module_path"), None)
                    call_sites.append((caller, callee, qualifier, _read_text(fn, source),
                                       line_of(node), container_nid, fn.start_byte))
            # Fall through: arguments may contain further applications/definitions.

        for child in node.children:
            walk(child, container_nid, enclosing_value)

    walk(root, file_nid, "")

    resolved_modules: dict[int, str] = {}
    members: dict[tuple[str, str, str], str | None] = {}

    def settle(target) -> str:
        return target if isinstance(target, str) else resolve_module(*target)

    def resolve_module(node, container: str) -> str:
        """Id of the module a module expression in `container` denotes. For a
        functor application that is the functor, whose body defines the members."""
        if node is None:
            return _OUTSIDE
        if node.id not in resolved_modules:
            resolved_modules[node.id] = _OUTSIDE  # a cyclic alias resolves to nothing
            if node.type != "module_path":
                found = resolve_module(module_operand(node), container)
            else:
                name = last_name(node) or ""
                prefix = next((c for c in node.children if c.type == "module_path"), None)
                if prefix is None:
                    found = lookup("module", container, name, node.start_byte)
                else:
                    outer = resolve_module(prefix, container)
                    found = member("module", outer, name) if outer else _OUTSIDE
            resolved_modules[node.id] = found or _OUTSIDE
        return resolved_modules[node.id]

    def member(kind: str, container: str, name: str) -> str | None:
        """What `container.name` denotes, including what `container` includes."""
        key = (kind, container, name)
        if key not in members:
            members[key] = None  # modules that include each other
            members[key] = find(kind, container, name, math.inf)
        return members[key]

    def find(kind: str, container: str, name: str, at: float) -> str | None:
        """The latest binding of `name` in one container that is visible at offset
        `at` (infinity = from outside): its own, one an `include` brings in, or one
        an `open` does, which ends before infinity as it exports nothing. None if
        there is none, _OUTSIDE if it is bound to something with no node here."""
        own = [b for b in bindings.get((kind, container, name), ()) if b[0] <= at <= b[1]]
        for start, end, module, included in reversed(opened.get(container, ())):
            if own and start <= own[-1][0]:
                break
            if start <= at and (included or at < end):
                source_module = resolve_module(module, container)
                found = member(kind, source_module, name) if source_module else None
                if found is not None:
                    return found
        return settle(own[-1][2]) if own else None

    def lookup(kind: str, container: str, name: str, at: int) -> str | None:
        scope: str | None = container
        while scope is not None:
            found = find(kind, scope, name, at)
            if found is not None:
                return found
            scope = parent.get(scope)
        return None

    for caller, callee, qualifier, full_path, line, container, at in call_sites:
        if qualifier is None:
            target = lookup("value", container, callee, at)
        else:
            module = resolve_module(qualifier, container)
            target = member("value", module, callee) if module else None
        if target == _OUTSIDE:
            continue  # a parameter or a local
        if target:
            add_edge(caller, target, "calls", line)
        elif callee not in declared_names:
            # A bare-name stub lets the cross-file rewire collapse `Geo.area`
            # onto another file's `area` (#hardcaml).
            add_edge(caller, ref_stub(callee), "calls", line, confidence="INFERRED")
        elif qualifier is not None:
            # An external call such as `Reg_spec.create` in a file with its own
            # `create`: a bare-name stub would be rewired onto that `create` (a
            # self-loop when it is the caller), so key it by the full path.
            add_edge(caller, ref_stub(full_path), "calls", line, confidence="INFERRED")
        # else: a name from an external `open`. The declaration this file has
        # under that name is not in scope here.

    return {"nodes": nodes, "edges": edges}
