"""OCaml extractor (own module, optional tree-sitter-ocaml dependency).

Handles implementation files (.ml, `language_ocaml`) and interface files
(.mli, `language_ocaml_interface`). Interfaces have no expression bodies, so
they contribute definitions and `open` imports but no `calls` edges.
"""
from __future__ import annotations


from pathlib import Path
from graphify.extractors.base import _file_stem, _make_id, _read_source_bytes, _read_text
from graphify.rcfile import effective_suffix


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

    # Same-file definition table for call resolution, keyed by the ENCLOSING
    # MODULE chain rather than globally by bare name: two modules of one file
    # may both define `create` (almost every OCaml submodule has its own `t`,
    # `create`, `compare` or `to_string`), and those are distinct definitions,
    # not duplicates to collapse (#6317).
    defs_by_scope: dict[tuple[str, ...], dict[str, str]] = {}
    # (module_chain, name) pairs whose name is defined more than once in the
    # same scope: never resolved locally, matching the old `ambiguous` rule.
    ambiguous: set[tuple[tuple[str, ...], str]] = set()
    all_def_names: set[str] = set()
    # Names of modules DEFINED in this file. Used to decide whether a qualified
    # call `M.f` may bind to a local `f`: if `M` is not a local module it is an
    # external library (e.g. `Reg_spec.create`), so binding to a same-named local
    # `f` would be a false edge (and a self-loop when the caller is that `f`).
    local_modules: set[str] = set()
    # (caller_nid, callee_name, qualifier_root_module_or_None, full_path_text,
    # line, module_chain) recorded on pass 1, resolved on pass 2 so that forward
    # references (e.g. `let rec ... and ...`) resolve correctly.
    call_sites: list[tuple[str, str, str | None, str, int, tuple[str, ...]]] = []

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

    def def_id(container_nid: str, name: str) -> str:
        """A definition's node id is qualified by its enclosing container:
        top-level names hang off the file stem, names inside a module (or a
        nested module chain) off that container's id -- so `Circle.create` and
        `Square.create` of one file get distinct nodes (#6317)."""
        if container_nid == file_nid:
            return _make_id(stem, name)
        return _make_id(container_nid, name)

    def type_id(container_nid: str, name: str) -> str:
        """A type shares its name space with values (`type t` / `let t` are two
        definitions in OCaml), so type ids carry a `type` kind segment."""
        return _make_id(def_id(container_nid, "type"), name)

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

    def path_root_module(path_node) -> str | None:
        """Leftmost (outermost) module segment qualifying a *_path node:
        `Reg_spec.create` -> `Reg_spec`, `Stdlib.List.map` -> `Stdlib`. Returns
        None when the path is unqualified (`create`), which has no child
        module_path."""
        mp = next((c for c in path_node.children if c.type == "module_path"), None)
        if mp is None:
            return None
        node = mp
        while True:
            inner = next((c for c in node.children if c.type == "module_path"), None)
            if inner is None:
                break
            node = inner
        mn = next((c for c in node.children if c.type == "module_name"), None)
        return _read_text(mn, source) if mn is not None else None

    def register_def(name: str, nid: str, scope: tuple[str, ...]) -> None:
        all_def_names.add(name)
        key = (scope, name)
        if key in ambiguous:
            return
        defs = defs_by_scope.setdefault(scope, {})
        if name in defs and defs[name] != nid:
            ambiguous.add(key)
            defs.pop(name, None)
            return
        defs[name] = nid

    def resolve_bare(name: str, scope: tuple[str, ...]) -> str | None:
        """Resolve an unqualified call: innermost enclosing module scope
        outward (OCaml lexical scoping), then the file scope. A name defined
        twice in one scope stays ambiguous; outside the caller's scope chain a
        definition only binds when it is unique in the file (a conservative
        stand-in for `open`ed modules)."""
        for i in range(len(scope), -1, -1):
            defs = defs_by_scope.get(scope[:i])
            if defs and name in defs:
                return defs[name]
        holders = [defs[name] for defs in defs_by_scope.values() if name in defs]
        return holders[0] if len(holders) == 1 else None

    def resolve_qualified(module: str, name: str, scope: tuple[str, ...]) -> str | None:
        """Resolve `M.f` where `M` is a module defined in this file: the member
        of THAT module, looked up from the caller's scope outward, so
        `Square.create` reaches Square's `create` (#6317)."""
        for i in range(len(scope), -1, -1):
            defs = defs_by_scope.get(scope[:i] + (module,))
            if defs and name in defs:
                return defs[name]
        return None

    def emit_type(binding, container_nid: str, scope: tuple[str, ...]) -> None:
        type_name = named_child_text(binding, "type_constructor")
        if not type_name:
            return
        line = line_of(binding)
        nid = type_id(container_nid, type_name)
        add_node(nid, type_name, line)
        add_edge(container_nid, nid, "defines" if container_nid == file_nid else "contains", line)
        register_def(type_name, nid, scope)
        # Variant constructors: variant_declaration -> constructor_declaration -> constructor_name
        for vd in binding.children:
            if vd.type != "variant_declaration":
                continue
            for cd in vd.children:
                if cd.type != "constructor_declaration":
                    continue
                cname = named_child_text(cd, "constructor_name")
                if not cname:
                    continue
                cnid = _make_id(nid, cname)
                add_node(cnid, cname, line_of(cd))
                add_edge(nid, cnid, "contains", line_of(cd))

    def walk(node, container_nid: str, enclosing_value: str,
             scope: tuple[str, ...]) -> None:
        t = node.type

        if t == "open_module":
            mp = next((c for c in node.children if c.type == "module_path"), None)
            name = last_name(mp) if mp is not None else None
            if name:
                add_edge(container_nid, ref_stub(name), "imports_from", line_of(node),
                         confidence="INFERRED")
            return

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
                    line = line_of(binding)
                    mnid = def_id(container_nid, mname)
                    add_node(mnid, mname, line)
                    add_edge(container_nid, mnid,
                             "defines" if container_nid == file_nid else "contains", line)
                    register_def(mname, mnid, scope)
                    local_modules.add(mname)
                    for child in binding.children:
                        walk(child, mnid, enclosing_value, scope + (mname,))
            return

        if t == "module_type_definition":  # .mli
            mname = named_child_text(node, "module_type_name")
            if mname:
                line = line_of(node)
                mnid = def_id(container_nid, mname)
                add_node(mnid, mname, line)
                add_edge(container_nid, mnid,
                         "defines" if container_nid == file_nid else "contains", line)
                register_def(mname, mnid, scope)
                local_modules.add(mname)
                for child in node.children:
                    walk(child, mnid, enclosing_value, scope + (mname,))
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
                    line = line_of(lb)
                    nid = def_id(container_nid, vname)
                    add_node(nid, vname, line)
                    add_edge(container_nid, nid,
                             "defines" if container_nid == file_nid else "contains", line)
                    register_def(vname, nid, scope)
                    new_scope = nid
                # Descend into the body (unit/pattern/local bindings keep the
                # outer scope) to collect nested definitions and call sites.
                for child in lb.children:
                    walk(child, container_nid, new_scope, scope)
            return

        if t == "value_specification":  # .mli
            vname = named_child_text(node, "value_name")
            if vname:
                line = line_of(node)
                nid = def_id(container_nid, vname)
                add_node(nid, vname, line)
                add_edge(container_nid, nid,
                         "defines" if container_nid == file_nid else "contains", line)
                register_def(vname, nid, scope)
            return

        if t == "type_definition":
            for binding in node.children:
                if binding.type == "type_binding":
                    emit_type(binding, container_nid, scope)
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
                line = line_of(binding)
                cnid = def_id(container_nid, cname)
                add_node(cnid, cname, line)
                add_edge(container_nid, cnid,
                         "defines" if container_nid == file_nid else "contains", line)
                register_def(cname, cnid, scope)
                body = _find_object_body(binding)
                if body is not None:
                    for member in body.children:
                        if member.type in ("method_definition", "method_specification"):
                            mname = named_child_text(member, "method_name")
                            if not mname:
                                continue
                            mline = line_of(member)
                            mnid = _make_id(cnid, mname)
                            add_node(mnid, mname, mline)
                            # A method is a callable class member, so use the
                            # "method" relation every other extractor emits
                            # (an instance `val` stays "contains" - it's a
                            # field). This keeps OCaml methods first-class in
                            # the call-flow view and caller/callee index,
                            # which key on "method" not "contains".
                            add_edge(cnid, mnid, "method", mline)
                            # Attribute calls in the method body to the
                            # method. Methods are NOT registered as local
                            # defs: they are only reachable through `obj#m`,
                            # never as a bare `m ...`, so binding a bare call
                            # to a same-named method would be a false edge.
                            for child in member.children:
                                walk(child, cnid, mnid, scope)
                        elif member.type in ("instance_variable_definition",
                                             "instance_variable_specification"):
                            vname = named_child_text(member, "instance_variable_name")
                            if not vname:
                                continue
                            vline = line_of(member)
                            vnid = _make_id(cnid, vname)
                            add_node(vnid, vname, vline)
                            add_edge(cnid, vnid, "contains", vline)
            return

        if t == "application_expression":
            fn = node.named_children[0] if node.named_children else None
            if fn is not None and fn.type == "value_path":
                callee = last_name(fn)
                if callee:
                    caller = enclosing_value if enclosing_value else file_nid
                    call_sites.append((caller, callee, path_root_module(fn),
                                       _read_text(fn, source), line_of(node), scope))
            # Fall through: arguments may contain further applications/definitions.

        for child in node.children:
            walk(child, container_nid, enclosing_value, scope)

    walk(root, file_nid, "", ())

    for caller, callee, qualifier, full_path, line, scope in call_sites:
        # A qualified call `M.f` where `M` is NOT a module defined in this file
        # is an external-library call (e.g. `Reg_spec.create`). Binding it to a
        # same-named local `f` would be a false edge (and a `create -> create`
        # self-loop when the caller is that local `f`), so keep it distinct: a
        # stub keyed by the FULL qualified name (`Reg_spec.create`) never
        # collapses onto the local `f` in the corpus rewire. Unqualified calls,
        # and qualified calls into a locally-defined module, resolve within the
        # caller's scope; a bare-name stub still allows the cross-file rewire
        # to collapse `Geo.area` onto another file's `area` (#hardcaml).
        if qualifier is not None and qualifier not in local_modules:
            if callee in all_def_names:
                add_edge(caller, ref_stub(full_path), "calls", line, confidence="INFERRED")
            else:
                add_edge(caller, ref_stub(callee), "calls", line, confidence="INFERRED")
            continue
        if qualifier is not None:
            target = resolve_qualified(qualifier, callee, scope)
            if target is not None:
                add_edge(caller, target, "calls", line)
                continue
        target = resolve_bare(callee, scope)
        if target is not None:
            add_edge(caller, target, "calls", line)
        else:
            add_edge(caller, ref_stub(callee), "calls", line, confidence="INFERRED")

    return {"nodes": nodes, "edges": edges}
