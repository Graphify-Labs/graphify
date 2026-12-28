"""Go extractor. Moved verbatim from graphify/extract.py."""
from __future__ import annotations


import hashlib
from pathlib import Path
from typing import Any
from graphify.ids import DeclIdRegistry
from graphify.extractors.base import (
    _LANGUAGE_BUILTIN_GLOBALS,
    _file_stem,
    _make_id,
    _read_source_bytes,
    _read_text,
)
from graphify.extractors.resolution import _go_import_path_for_file


_GO_PREDECLARED_TYPES = frozenset({
    "bool", "byte", "complex64", "complex128", "error", "float32", "float64",
    "int", "int8", "int16", "int32", "int64", "rune", "string",
    "uint", "uint8", "uint16", "uint32", "uint64", "uintptr", "any", "comparable",
})

# Go predeclared functions, filtered only when the callee is a BARE identifier.
# The Go resolver looks a callee up by name, so an unexported method that happens
# to share a builtin's name (`func (h *history) append(...)`) absorbs every
# builtin call in the corpus: on an 8.9k-node Go codebase one such method
# collected 330 phantom inbound `calls` edges, inventing twelve database-layer ->
# service-layer edges — a layering violation absent from the source.
#
# Deliberately language-local (mirroring _RUST_TRAIT_METHOD_BLOCKLIST) rather
# than added to the shared _LANGUAGE_BUILTIN_GLOBALS: `new`, `close` and friends
# are ordinary method names in the ~11 other languages that consult the shared
# set — listing them there kills every in-file Rust `Type::new()` edge.
#
# Bare-identifier-only for the same reason within Go: `h.append(v)` and
# `pkg.Delete(x)` are selector_expression callees and are genuine calls, so the
# filter must not reach them. Builtin *types* stay out (see
# _GO_PREDECLARED_TYPES): Go conversions are call-shaped too, but they produced
# no phantom edges on that corpus and filtering them would suppress genuine
# constructor-like calls.
#
# The set is the Go spec's predeclared function list in full. Being Go-local and
# bare-identifier-only makes completeness safe here: `len`, `max`, `min` and
# `print` carry the same shadowing hazard as `append`, and a principled boundary
# (the spec list) beats a hand-picked subset.
_GO_PREDECLARED_FUNCS = frozenset({
    "append", "cap", "clear", "close", "complex", "copy", "delete", "imag",
    "len", "make", "max", "min", "new", "panic", "print", "println", "real",
    "recover",
})

# The tree-sitter-go nodes a type argument parses as (`new(T)`, `make([]pkg.T, n)`);
# an ordinary argument is an expression and never one of these.
_GO_TYPE_NODES = frozenset({
    "type_identifier", "qualified_type", "pointer_type", "generic_type", "slice_type",
    "array_type", "map_type", "channel_type", "parenthesized_type",
})

def _go_alias_re_exports(alias_node, source: bytes) -> bool:
    """Whether `type A = pkg.A` (or `pkg.A[...]`) re-exports another package's type
    under its own name. Such an alias denotes that very type and declares no new
    name, so it gets no node: references to `A` keep resolving to the original
    instead of tying between the two. Any other alias introduces a name."""
    target = alias_node.child_by_field_name("type")
    if target is not None and target.type == "generic_type":
        target = target.child_by_field_name("type")
    if target is None or target.type != "qualified_type":
        return False
    name, target_name = alias_node.child_by_field_name("name"), target.child_by_field_name("name")
    return (name is not None and target_name is not None
            and _read_text(name, source) == _read_text(target_name, source))


def _go_type_param_names(decl_node, source: bytes) -> frozenset[str]:
    """Names bound by a declaration's generic type parameters.

    Covers a function/type's own `[T any, R comparable]` list and, for a method,
    the receiver's `(b Box[T])` type arguments (Go methods cannot declare their
    own type parameters; they reuse the receiver's). These names are local
    bindings, not corpus symbols, so a signature's use of them must not mint a
    sourceless stub.
    """
    names: set[str] = set()
    for child in decl_node.children:
        if child.type != "type_parameter_list":
            continue
        for decl in child.children:
            if decl.type != "type_parameter_declaration":
                continue
            for c in decl.children:
                if c.type == "identifier":
                    text = _read_text(c, source)
                    if text:
                        names.add(text)
    receiver = decl_node.child_by_field_name("receiver")
    if receiver is not None:
        stack = [receiver]
        while stack:
            n = stack.pop()
            if n.type == "type_arguments":
                leaves = [n]
                while leaves:
                    leaf = leaves.pop()
                    if leaf.type == "type_identifier":
                        text = _read_text(leaf, source)
                        if text:
                            names.add(text)
                    leaves.extend(leaf.children)
                continue
            stack.extend(n.children)
    return frozenset(names)


def _go_collect_type_refs(node, source: bytes, generic: bool, out: list[tuple[str, str]],
                          skip: frozenset[str] = frozenset()) -> None:
    """Walk a Go type expression; append (name, role) tuples.

    Names in ``skip`` (the enclosing declaration's generic type parameters) are
    local bindings, not references, and are dropped.
    """
    if node is None:
        return
    t = node.type
    if t == "type_identifier":
        text = _read_text(node, source)
        if text and text not in _GO_PREDECLARED_TYPES and text not in skip:
            out.append((text, "generic_arg" if generic else "type"))
        return
    if t == "qualified_type":
        # Keep the package qualifier so the generic stub rewire cannot attach
        # `testing.T` to an unrelated local type or function named T.
        text = _read_text(node, source)
        if text:
            out.append((text, "generic_arg" if generic else "type"))
        return
    if t == "generic_type":
        type_field = node.child_by_field_name("type")
        if type_field is not None:
            sub: list[tuple[str, str]] = []
            _go_collect_type_refs(type_field, source, generic, sub, skip)
            out.extend(sub)
        for c in node.children:
            if c.type == "type_arguments":
                for arg in c.children:
                    if arg.is_named:
                        _go_collect_type_refs(arg, source, True, out, skip)
        return
    if t in ("pointer_type", "slice_type", "array_type", "map_type",
             "channel_type", "parenthesized_type"):
        for c in node.children:
            if c.is_named:
                _go_collect_type_refs(c, source, generic, out, skip)
        return
    if node.is_named:
        for c in node.children:
            if c.is_named:
                _go_collect_type_refs(c, source, generic, out, skip)

def _go_strip_generic_args(type_text: str) -> str:
    """Drop a generic instantiation's type arguments from a receiver type's text.

    ``(b *Box[T])`` reads its ``type`` field as ``*Box[T]`` verbatim (after the
    leading ``*`` is stripped, ``Box[T]``), but the type declaration's own id
    is keyed on the bare name alone: ``type Box[T any] struct {...}`` captures
    ``[T any]`` as a separate ``type_parameter_list``, never part of the name.
    Without stripping this before building an id from it, a generic receiver's
    id never matched its own type's id, so a generic type's methods attached
    to a node disconnected from the type itself (#3368) — this must run
    everywhere a receiver's raw type text turns into an id, not only one of
    them, or the two computations silently disagree.
    """
    return type_text.split("[", 1)[0].strip()


def _go_method_shape(node, source: bytes, type_params: frozenset[str]) -> list[int | str | None] | None:
    """Counts and variadic flag, then one type per parameter and result.

    Only record predeclared names and their pointer/slice forms. A named or
    qualified type could be an alias, so leave its slot unknown.
    """
    params = node.child_by_field_name("parameters")
    result = node.child_by_field_name("result")
    if params is None or params.has_error or (result is not None and result.has_error):
        return None

    def type_key(t) -> str | None:
        prefix = ""
        while t is not None and t.type in ("pointer_type", "slice_type", "parenthesized_type"):
            prefix += {"pointer_type": "*", "slice_type": "[]"}.get(t.type, "")
            t = next((c for c in t.named_children if not c.is_extra), None)
        if t is None or t.type != "type_identifier":
            return None
        name = _read_text(t, source)
        return prefix + name if name in _GO_PREDECLARED_TYPES and name not in type_params else None

    def slots(group) -> list[str | None]:
        if group is None:
            return []
        if group.type != "parameter_list":  # A single unnamed result.
            return [type_key(group)]
        types = []
        for child in group.named_children:
            if child.type in ("parameter_declaration", "variadic_parameter_declaration"):
                count = max(1, len(child.children_by_field_name("name")))  # (x, y int)
                types.extend([type_key(child.child_by_field_name("type"))] * count)
        return types

    inputs, outputs = slots(params), slots(result)
    variadic = any(c.type == "variadic_parameter_declaration" for c in params.named_children)
    return [len(inputs), len(outputs), variadic, *inputs, *outputs]


def _go_single_type_name(node, source: bytes) -> str | None:
    """The one declared type a Go type expression names, or None.

    `Greeter`, `*Greeter`, `pkg.Greeter` and `*pkg.Greeter` qualify, and generic
    arguments do not change the receiver's base type. A slice, map or channel
    element is not the receiver of `x.M()`. A qualified type keeps its package
    qualifier as written (`pkg.Greeter`): no bare local name can stand for it, so
    the resolver binds it only through the file's import of `pkg`.
    """
    while node is not None and node.type in ("pointer_type", "parenthesized_type", "generic_type"):
        node = node.child_by_field_name("type") or next(
            (c for c in node.children if c.is_named), None,
        )
    if node is not None and node.type == "qualified_type":
        package = node.child_by_field_name("package")
        name_node = node.child_by_field_name("name")
        if package is None or name_node is None:
            return None
        return f"{_read_text(package, source)}.{_read_text(name_node, source)}"
    if node is None or node.type != "type_identifier":
        return None
    name = _read_text(node, source)
    return name if name and name not in _GO_PREDECLARED_TYPES else None


def _go_literal_element_value(element):
    """Read just the value of a positional or keyed Go composite literal element."""
    if element.type == "keyed_element":
        element = element.child_by_field_name("value")
    if element is None or element.type != "literal_element" or element.has_error:
        return None
    # Only parentheses are transparent. The normal walk reaches nested literals
    # (including elided types) and handles actual calls such as `s.Build()`.
    while element is not None and element.type in ("literal_element", "parenthesized_expression"):
        element = next((child for child in element.named_children if not child.is_extra), None)
    return element


def _go_single_factory_return_type(
    result_node, source: bytes, go_imported_pkgs: dict[str, str],
) -> str | None:
    """Return the single non-error return type of a Go function, or None."""
    if result_node is None:
        return None
    type_node = None
    if result_node.type != "parameter_list":
        type_node = result_node
    else:
        params = [c for c in result_node.children if c.type == "parameter_declaration"]
        if len(params) == 1:
            type_node = params[0].child_by_field_name("type") or next(
                (c for c in params[0].children if c.is_named), None,
            )
        elif len(params) == 2:
            second_type = params[1].child_by_field_name("type") or next(
                (c for c in params[1].children if c.is_named), None,
            )
            if second_type is not None and _read_text(second_type, source) == "error":
                type_node = params[0].child_by_field_name("type") or next(
                    (c for c in params[0].children if c.is_named), None,
                )
    if type_node is None:
        return None
    ret = _go_single_type_name(type_node, source)
    if not ret:
        return None
    if "." in ret:
        alias, _, bare = ret.partition(".")
        imp = go_imported_pkgs.get(alias)
        return f"{imp}.{bare}" if imp else None
    return ret


def _go_call_factory_target(call_node, source: bytes) -> tuple[str | None, str] | None:
    """Extract ``(pkg_alias_or_None, func_name)`` from a Go call expression."""
    fn = call_node.child_by_field_name("function")
    if fn is None:
        return None
    if fn.type == "identifier":
        name = _read_text(fn, source)
        return (None, name) if name else None
    if fn.type == "selector_expression":
        operand = fn.child_by_field_name("operand")
        field = fn.child_by_field_name("field")
        if operand is not None and operand.type == "identifier" and field is not None:
            pkg = _read_text(operand, source)
            name = _read_text(field, source)
            if pkg and name:
                return (pkg, name)
    return None


def _go_inferred_factory_bindings(
    node, source: bytes,
) -> dict[str, tuple[str | None, str] | None]:
    """Bind ``x := pkg.NewFoo()`` / ``x, err := NewFoo()`` to ``(pkg_alias, func_name)``."""
    t = node.type
    if t == "short_var_declaration":
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        if left is None or right is None:
            return {}
        names = [c for c in left.children if c.type == "identifier"]
        values = [c for c in right.children if c.is_named]
    elif t == "var_spec":
        if node.child_by_field_name("type") is not None:
            return {}
        names = [c for c in node.children if c.type in ("field_identifier", "identifier")]
        value = node.child_by_field_name("value")
        values = [c for c in value.children if c.is_named] if value is not None else []
    elif t in ("range_clause", "receive_statement") and any(c.type == ":=" for c in node.children):
        left = node.child_by_field_name("left")
        return {
            _read_text(c, source): None
            for c in (left.named_children if left is not None else ())
            if c.type == "identifier"
        }
    else:
        return {}
    if len(values) == 1 and values[0].type == "call_expression" and len(names) in (1, 2):
        target = _go_call_factory_target(values[0], source)
        out: dict[str, tuple[str | None, str] | None] = {_read_text(names[0], source): target}
        if len(names) == 2:
            out[_read_text(names[1], source)] = None
        return out
    return {_read_text(n, source): None for n in names}


def _go_inferred_composite_bindings(names, values, source: bytes):
    """Pair same-position declared names with composite-literal values.

    Shared by `x := T{}` (`short_var_declaration`) and `var x = T{}` (a
    type-less `var_spec`): both bind a name to the type of a same-position
    `T{}` / `&T{}` value. Yields (name text, inferred type) for each pair
    that is in fact a composite literal.
    """
    for name_node, value in zip(names, values):
        if value.type == "unary_expression":
            value = value.child_by_field_name("operand") or value
        if value.type != "composite_literal":
            continue
        type_name = _go_single_type_name(value.child_by_field_name("type"), source)
        if type_name:
            yield _read_text(name_node, source), type_name


def _go_receiver_type_table(
    root, source: bytes, *, package_only: bool = False,
) -> dict[str, str | None]:
    """Collect declared or composite-literal receiver types, preserving unknown bindings.

    Unknown local bindings shadow package variables. Package-only tables exclude
    fields and function bodies so unrelated scopes cannot supply a receiver type.
    """
    table: dict[str, str | None] = {}
    stack = [root]
    while stack:
        n = stack.pop()
        t = n.type
        if t == "block" or (t == "func_literal" and n != root):
            continue
        if package_only and t in (
            "function_declaration", "method_declaration", "func_literal", "type_declaration",
        ):
            continue
        if t in (
            "field_declaration", "parameter_declaration",
            "variadic_parameter_declaration", "var_spec",
        ):
            names = [c for c in n.children if c.type in ("field_identifier", "identifier")]
            type_name = (None if t == "variadic_parameter_declaration"
                         else _go_single_type_name(n.child_by_field_name("type"), source))
            inferred = {}
            if t == "var_spec" and not type_name:
                value = n.child_by_field_name("value")
                if value is not None:
                    inferred = dict(_go_inferred_composite_bindings(
                        names, [c for c in value.children if c.is_named], source,
                    ))
            for name_node in names:
                name = _read_text(name_node, source)
                table.setdefault(name, type_name or inferred.get(name))
        elif t == "short_var_declaration":
            left, right = n.child_by_field_name("left"), n.child_by_field_name("right")
            if left is not None and right is not None:
                names = [c for c in left.children if c.type == "identifier"]
                values = [c for c in right.children if c.is_named]
                inferred = dict(_go_inferred_composite_bindings(names, values, source))
                for name_node in names:
                    name = _read_text(name_node, source)
                    table.setdefault(name, inferred.get(name))
        elif t in ("range_clause", "receive_statement") and any(c.type == ":=" for c in n.children):
            left = n.child_by_field_name("left")
            for name_node in left.named_children if left is not None else ():
                if name_node.type == "identifier":
                    table.setdefault(_read_text(name_node, source), None)
        stack.extend(reversed(n.children))
    return table


def _go_receiver_type_tables(
    root, source: bytes,
) -> tuple[dict[str, str | None], dict[str, str | None]]:
    """Both file-level receiver tables from one walk: ``(all, package_only)``.

    `extract_go` needs the whole-file table and the package-scope-only table at the
    same time, and each used to walk the tree itself. The two rules differ only by
    the node types `package_only` skips, so one pass can fill both: a skipped node
    contributes to ``all`` and not to ``package_only``. Every ``setdefault`` sees
    nodes in the same pre-order as before, so both dicts are identical.
    """
    all_table: dict[str, str | None] = {}
    package_table: dict[str, str | None] = {}
    stack: list[tuple[Any, bool]] = [(root, True)]
    while stack:
        n, package_visible = stack.pop()
        t = n.type
        if t == "block" or (t == "func_literal" and n != root):
            continue
        if package_visible and t in (
            "function_declaration", "method_declaration", "func_literal", "type_declaration",
        ):
            # The original package-only walk skipped these subtrees entirely, so the
            # flag turns "do not descend" into a per-branch state both tables share.
            package_visible = False
        package_ok = package_visible
        if t in (
            "field_declaration", "parameter_declaration",
            "variadic_parameter_declaration", "var_spec",
        ):
            names = [c for c in n.children if c.type in ("field_identifier", "identifier")]
            type_name = (None if t == "variadic_parameter_declaration"
                         else _go_single_type_name(n.child_by_field_name("type"), source))
            inferred = {}
            if t == "var_spec" and not type_name:
                value = n.child_by_field_name("value")
                if value is not None:
                    inferred = dict(_go_inferred_composite_bindings(
                        names, [c for c in value.children if c.is_named], source,
                    ))
            for name_node in names:
                name = _read_text(name_node, source)
                bound = type_name or inferred.get(name)
                all_table.setdefault(name, bound)
                if package_ok:
                    package_table.setdefault(name, bound)
        elif t == "short_var_declaration":
            left, right = n.child_by_field_name("left"), n.child_by_field_name("right")
            if left is not None and right is not None:
                names = [c for c in left.children if c.type == "identifier"]
                values = [c for c in right.children if c.is_named]
                inferred = dict(_go_inferred_composite_bindings(names, values, source))
                for name_node in names:
                    name = _read_text(name_node, source)
                    bound = inferred.get(name)
                    all_table.setdefault(name, bound)
                    if package_ok:
                        package_table.setdefault(name, bound)
        elif t in ("range_clause", "receive_statement") and any(c.type == ":=" for c in n.children):
            left = n.child_by_field_name("left")
            for name_node in left.named_children if left is not None else ():
                if name_node.type == "identifier":
                    name = _read_text(name_node, source)
                    all_table.setdefault(name, None)
                    if package_ok:
                        package_table.setdefault(name, None)
        stack.extend((child, package_visible) for child in reversed(n.children))
    return all_table, package_table


def _go_struct_field_types(
    root, source: bytes,
) -> tuple[dict[str, dict[str, str]], dict[str, list[str]]]:
    """``struct name -> {field name -> TypeName}`` for every struct this file declares,
    and ``struct name -> [field name]`` for every field whatever its type.

    Only a named field whose type `_go_single_type_name` accepts is typed, the same rule
    the flat receiver table applies. Unlike that table it stays keyed by the struct, so a
    method in another file of the package can read the fields of its own receiver. The
    untyped name list exists because any field (`Log func(string)`) hides a method of
    the same name promoted from an embedded type. An embedded type is a field too, under
    its bare type name: `*pkg.Log` declares the field `Log`.
    """
    fields_by_struct: dict[str, dict[str, str]] = {}
    names_by_struct: dict[str, list[str]] = {}
    stack = [root]
    while stack:
        n = stack.pop()
        if n.type in ("function_declaration", "method_declaration", "func_literal"):
            continue
        if n.type == "type_spec":
            name_node = n.child_by_field_name("name")
            body = n.child_by_field_name("type")
            if name_node is not None and body is not None and body.type == "struct_type":
                fields: dict[str, str] = {}
                names: set[str] = set()
                for fdl in body.children:
                    if fdl.type != "field_declaration_list":
                        continue
                    for field in fdl.children:
                        if field.type != "field_declaration":
                            continue
                        type_name = _go_single_type_name(field.child_by_field_name("type"), source)
                        named = [_read_text(c, source) for c in field.children
                                 if c.type == "field_identifier"]
                        names.update(named)
                        if type_name:
                            for name in named:
                                fields.setdefault(name, type_name)
                        embedded = None if named else field.child_by_field_name("type")
                        if embedded is not None:
                            bare = _read_text(embedded, source).partition("[")[0]
                            names.add(bare.rpartition(".")[2].strip("* \t"))
                if fields:
                    fields_by_struct[_read_text(name_node, source)] = fields
                if names:
                    names_by_struct[_read_text(name_node, source)] = sorted(names)
            continue
        stack.extend(n.children)
    return fields_by_struct, names_by_struct


def extract_go(path: Path) -> dict:
    """Extract functions, methods, type declarations, and imports from a .go file."""
    try:
        import tree_sitter_go as tsgo
        from tree_sitter import Language, Parser
    except ImportError:
        return {"nodes": [], "edges": [], "error": "tree-sitter-go not installed"}

    try:
        language = Language(tsgo.language())
        parser = Parser(language)
        source = _read_source_bytes(path)
        tree = parser.parse(source)
        root = tree.root_node
    except Exception as e:
        return {"nodes": [], "edges": [], "error": str(e)}

    stem = _file_stem(path)
    # Use directory name as package scope so methods on the same type across
    # multiple files in a package share one canonical type node.
    pkg_scope = path.parent.name or stem
    str_path = str(path)
    nodes: list[dict] = []
    edges: list[dict] = []
    seen_ids: set[str] = set()
    # The receiver name identifies `s.field` as an owned field; scope bindings keep
    # parameters and locals distinct from package variables, even with unknown types.
    function_bodies: list[tuple[str, object, str | None, str | None, dict[str, str | None]]] = []
    # Fed to the `_callable` / `_callable_class` stamp below (#2438): the indirect-call
    # guard and the cross-repo member-call pass both read them off the node.
    callable_nids: set[str] = set()
    callable_class_nids: set[str] = set()
    # Go interfaces are satisfied implicitly, so nothing else in the output tells an
    # interface's method requirements from a struct's methods; `graphify.go_dispatch`
    # reads this stamp to know which owners are interfaces.
    interface_nids: set[str] = set()
    # local package name (including aliases) -> written Go import path
    go_imported_pkgs: dict[str, str] = {}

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
                 confidence: str = "EXTRACTED", weight: float = 1.0,
                 context: str | None = None) -> None:
        edge = {
            "source": src,
            "target": tgt,
            "relation": relation,
            "confidence": confidence,
            "source_file": str_path,
            "source_location": f"L{line}",
            "weight": weight,
        }
        if context:
            edge["context"] = context
        edges.append(edge)

    file_nid = _make_id(str(path))
    add_node(file_nid, path.name, 1)
    # The stem id is what the file node becomes once ids are made repo-relative.
    # A blank `func _()` normalizes to it, so reserve it to salt the function apart.
    decl_registry = DeclIdRegistry(reserved_ids=(file_nid, _make_id(stem)))

    def ensure_named_node(name: str, line: int) -> str:
        nid = type_symbol_nid(name)
        if nid in seen_ids:
            return nid
        nid = _make_id(name)
        if nid not in seen_ids:
            # The name isn't declared in this file, so this is a cross-file reference
            # (e.g. a type defined in another file of the package). Emit a SOURCELESS
            # stub — like the inheritance-base path in the other extractors — so the
            # corpus-level rewire can collapse it onto the real definition. A sourced
            # stub here makes _disambiguate_colliding_node_ids bake the referencing
            # file's path (with extension) into the id and blocks the rewire, which is
            # the phantom-duplicate-node bug (#1402).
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

    def emit_go_method_refs(func_node, func_nid: str, line: int,
                            type_params: frozenset[str] = frozenset()) -> None:
        # The signature's own generic type parameters (and, for a method, those
        # bound by the receiver or an enclosing generic interface) are local
        # bindings, not references — dropping them keeps a `[T any]` signature
        # from minting a sourceless `T` god node every generic function shares.
        skip = type_params | _go_type_param_names(func_node, source)
        params = func_node.child_by_field_name("parameters")
        if params is not None:
            for p in params.children:
                # `opts ...Option` is a variadic_parameter_declaration, with
                # the same `type` field.
                if p.type not in ("parameter_declaration", "variadic_parameter_declaration"):
                    continue
                type_node = p.child_by_field_name("type")
                refs: list[tuple[str, str]] = []
                _go_collect_type_refs(type_node, source, False, refs, skip)
                for ref_name, role in refs:
                    ctx = "generic_arg" if role == "generic_arg" else "parameter_type"
                    tgt = ensure_named_node(ref_name, line)
                    if tgt != func_nid:
                        add_edge(func_nid, tgt, "references", line, context=ctx)
        result = func_node.child_by_field_name("result")
        if result is not None:
            if result.type == "parameter_list":
                for p in result.children:
                    if p.type != "parameter_declaration":
                        continue
                    type_node = p.child_by_field_name("type")
                    if type_node is None:
                        for c in p.children:
                            if c.is_named:
                                type_node = c
                                break
                    refs = []
                    _go_collect_type_refs(type_node, source, False, refs, skip)
                    for ref_name, role in refs:
                        ctx = "generic_arg" if role == "generic_arg" else "return_type"
                        tgt = ensure_named_node(ref_name, line)
                        if tgt != func_nid:
                            add_edge(func_nid, tgt, "references", line, context=ctx)
            else:
                refs = []
                _go_collect_type_refs(result, source, False, refs, skip)
                for ref_name, role in refs:
                    ctx = "generic_arg" if role == "generic_arg" else "return_type"
                    tgt = ensure_named_node(ref_name, line)
                    if tgt != func_nid:
                        add_edge(func_nid, tgt, "references", line, context=ctx)

    def emit_go_package_var_type_refs(var_decl) -> None:
        # The types a package-level `var` names, in its declared type (`var x T`), a
        # composite literal (`pkg.T{}`, `&T{}`) or a type argument (`new(*pkg.T)`,
        # `make(map[K]V)`), are referenced by the file, which owns the initialiser
        # (#2360). Without this a file holding only a dependency-injection set
        # (`wire.Bind(new(Iface), new(*Impl))`) referenced nothing. A closure body is
        # function code and is left to the call walk.
        stack = [var_decl]
        while stack:
            n = stack.pop()
            if n.type == "func_literal":
                continue
            type_nodes = []
            if n.type in ("var_spec", "composite_literal"):
                type_nodes.append(n.child_by_field_name("type"))
            elif n.type == "argument_list":
                type_nodes.extend(c for c in n.children if c.type in _GO_TYPE_NODES)
            for type_node in type_nodes:
                refs: list[tuple[str, str]] = []
                _go_collect_type_refs(type_node, source, False, refs)
                for ref_name, role in refs:
                    ctx = "generic_arg" if role == "generic_arg" else "variable_type"
                    line = type_node.start_point[0] + 1
                    add_edge(file_nid, ensure_named_node(ref_name, line), "references",
                             line, context=ctx)
            stack.extend(c for c in n.children if c not in type_nodes)

    # Node IDs are casefolded (ids.py), so `Run` and `run` declared in one file
    # produce the same id and add_node silently dropped the second — the unexported
    # half vanished from the graph and its call sites bound by bare name to a
    # same-named function in another package, which Go's visibility rules make
    # impossible (#2779). Salt the non-canonical member of a case-only collision
    # so both survive.
    #
    # The EXPORTED member keeps the plain id. Only exported symbols are reachable
    # across packages, so cross-package edges (and edges cached in graph.json from
    # files an incremental rebuild does not touch) target the exported one — keeping
    # its id stable means adding/removing an unexported sibling in an update never
    # re-points them. Docs likewise reference the exported API, so the casefolded id
    # a semantic node produces lands on the symbol it actually describes. Calls to
    # the unexported sibling can only come from the same package and only resolve
    # once the sibling exists, so salting it re-points nothing. When the collision
    # has no unique exported member (`Run`/`RUN`), every member is salted rather
    # than picking one arbitrarily, so the result never depends on declaration order.
    #
    # Type declarations follow the same rule: `type ResponseWriter interface` and
    # `type responseWriter struct` share an id too, and the struct used to vanish
    # with its methods hung off the interface. A salted type's methods, receivers
    # and in-file references go through the salted id. The census is per file, so a
    # pair split across two files of one package is not covered here.
    case_groups: dict[str, set[str]] = {}

    def _receiver_type_of(node) -> str | None:
        receiver = node.child_by_field_name("receiver")
        if not receiver:
            return None
        for param in receiver.children:
            if param.type == "parameter_declaration":
                type_node = param.child_by_field_name("type")
                if type_node:
                    return _go_strip_generic_args(
                        _read_text(type_node, source).lstrip("*").strip()
                    )
                break
        return None

    def _plain_symbol_nid(node) -> tuple[str, str] | None:
        name_node = node.child_by_field_name("name")
        if not name_node:
            return None
        name = _read_text(name_node, source)
        if node.type == "method_declaration":
            receiver_type = _receiver_type_of(node)
            base = type_symbol_nid(receiver_type) if receiver_type else stem
        else:
            base = stem
        return _make_id(base, name), name

    def _scan_type_names(node) -> None:
        # Types first: a method is keyed under its owner's final id, which is
        # salted when the owner's own name collides. An alias (`type A = B`) is a
        # `type_alias`, not a `type_spec`, and declares a type name all the same.
        if node.type == "type_spec" or (
            node.type == "type_alias" and not _go_alias_re_exports(node, source)
        ):
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                name = _read_text(name_node, source)
                case_groups.setdefault(_make_id(pkg_scope, name), set()).add(name)
        if node.type in ("function_declaration", "method_declaration"):
            return
        for child in node.children:
            _scan_type_names(child)

    def _scan_declarations(node) -> None:
        if node.type == "type_spec":
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                owner_nid = type_symbol_nid(_read_text(name_node, source))
                for body in node.children:
                    if body.type != "interface_type":
                        continue
                    for elem in body.children:
                        if elem.type != "method_elem":
                            continue
                        method_name = elem.child_by_field_name("name")
                        if method_name is not None:
                            name = _read_text(method_name, source)
                            plain_nid = _make_id(owner_nid, name)
                            case_groups.setdefault(plain_nid, set()).add(name)
        if node.type in ("function_declaration", "method_declaration"):
            found = _plain_symbol_nid(node)
            if found:
                case_groups.setdefault(found[0], set()).add(found[1])
            return
        for child in node.children:
            _scan_declarations(child)

    def symbol_nid(plain_nid: str, name: str, kind: str = "fn") -> str:
        nid = plain_nid
        names = case_groups.get(plain_nid) or set()
        if len(names) >= 2 and not (len([n for n in names if n[:1].isupper()]) == 1
                                    and name == [n for n in names if n[:1].isupper()][0]):
            salt = hashlib.sha1(name.encode("utf-8"), usedforsecurity=False).hexdigest()[:6]
            nid = _make_id(plain_nid, salt)
        return decl_registry.resolve(nid, name, kind, seen_ids)

    def type_symbol_nid(name: str) -> str:
        plain_nid = _make_id(pkg_scope, name)
        if name not in case_groups.get(plain_nid, ()):
            return decl_registry.resolve(plain_nid, name, "type", seen_ids)
        return symbol_nid(plain_nid, name, "type")

    func_returns: dict[str, str] = {}
    # Keep every method ID, even when its signature is unavailable.
    method_shapes: dict[str, list[int | str | None] | None] = {}

    def walk(node) -> None:
        t = node.type

        if t == "function_declaration":
            name_node = node.child_by_field_name("name")
            if name_node:
                func_name = _read_text(name_node, source)
                line = node.start_point[0] + 1
                func_nid = symbol_nid(_make_id(stem, func_name), func_name)
                add_node(func_nid, f"{func_name}()", line)
                callable_nids.add(func_nid)
                add_edge(file_nid, func_nid, "contains", line)
                emit_go_method_refs(node, func_nid, line)
                ret_type = _go_single_factory_return_type(
                    node.child_by_field_name("result"), source, go_imported_pkgs,
                )
                if ret_type:
                    func_returns[func_name] = ret_type
                body = node.child_by_field_name("body")
                if body:
                    function_bodies.append(
                        (func_nid, body, None, None,
                         _go_receiver_type_table(node, source)))
            return

        if t == "method_declaration":
            receiver = node.child_by_field_name("receiver")
            receiver_type: str | None = None
            receiver_name: str | None = None
            if receiver:
                for param in receiver.children:
                    if param.type == "parameter_declaration":
                        type_node = param.child_by_field_name("type")
                        if type_node:
                            receiver_type = _go_strip_generic_args(
                                _read_text(type_node, source).lstrip("*").strip()
                            )
                        name_node = param.child_by_field_name("name")
                        if name_node:
                            receiver_name = _read_text(name_node, source)
                        break
            name_node = node.child_by_field_name("name")
            if not name_node:
                return
            method_name = _read_text(name_node, source)
            line = node.start_point[0] + 1

            if receiver_type:
                parent_nid = type_symbol_nid(receiver_type)
                add_node(parent_nid, receiver_type, line)
                callable_class_nids.add(parent_nid)
                method_nid = symbol_nid(_make_id(parent_nid, method_name), method_name)
                add_node(method_nid, f".{method_name}()", line)
                add_edge(parent_nid, method_nid, "method", line)
                type_params = _go_type_param_names(node, source)
                method_shapes.setdefault(method_nid, _go_method_shape(node, source, type_params))
            else:
                method_nid = symbol_nid(_make_id(stem, method_name), method_name)
                add_node(method_nid, f"{method_name}()", line)
                add_edge(file_nid, method_nid, "contains", line)
            callable_nids.add(method_nid)

            emit_go_method_refs(node, method_nid, line)
            body = node.child_by_field_name("body")
            if body:
                function_bodies.append(
                    (method_nid, body, receiver_name, receiver_type,
                     _go_receiver_type_table(node, source)))
            return

        if t == "type_declaration":
            for child in node.children:
                if child.type not in ("type_spec", "type_alias"):
                    continue
                if child.type == "type_alias" and _go_alias_re_exports(child, source):
                    continue
                name_node = child.child_by_field_name("name")
                if not name_node:
                    continue
                type_name = _read_text(name_node, source)
                line = child.start_point[0] + 1
                type_nid = type_symbol_nid(type_name)
                add_node(type_nid, type_name, line)
                callable_class_nids.add(type_nid)
                add_edge(file_nid, type_nid, "contains", line)
                if child.type == "type_alias":
                    # `type A = B` is a declaration like `type A B`: references to
                    # it land here instead of minting a sourceless stub. Its
                    # right-hand side is not walked.
                    continue
                # A generic type's own parameters (`type Box[T any]`) are local
                # bindings; a field or method using `T` must not mint a stub.
                type_params = _go_type_param_names(child, source)
                # Type body: struct fields (with embeds) or interface embedding.
                type_body = None
                for tc in child.children:
                    if tc.type in ("struct_type", "interface_type"):
                        type_body = tc
                        break
                if type_body is None:
                    continue
                if type_body.type == "struct_type":
                    for fdl in type_body.children:
                        if fdl.type != "field_declaration_list":
                            continue
                        for field in fdl.children:
                            if field.type != "field_declaration":
                                continue
                            has_name = any(
                                fc.type == "field_identifier" for fc in field.children
                            )
                            type_node = field.child_by_field_name("type")
                            if type_node is None:
                                for fc in field.children:
                                    if fc.is_named and fc.type != "field_identifier":
                                        type_node = fc
                                        break
                            refs: list[tuple[str, str]] = []
                            _go_collect_type_refs(type_node, source, False, refs, type_params)
                            for ref_name, role in refs:
                                tgt = ensure_named_node(ref_name, field.start_point[0] + 1)
                                if tgt == type_nid:
                                    continue
                                if not has_name and role == "type":
                                    add_edge(type_nid, tgt, "embeds",
                                             field.start_point[0] + 1)
                                else:
                                    ctx = "generic_arg" if role == "generic_arg" else "field"
                                    add_edge(type_nid, tgt, "references",
                                             field.start_point[0] + 1, context=ctx)
                elif type_body.type == "interface_type":
                    interface_nids.add(type_nid)
                    for elem in type_body.children:
                        if elem.type == "method_elem":
                            # A method requirement declared in the interface body
                            # is part of the interface's contract. Emit it as a
                            # method node so the interface isn't left an empty
                            # shell and calls against the interface can resolve
                            # (mirrors receiver methods and the way the other
                            # extractors capture interface members).
                            m_name_node = elem.child_by_field_name("name")
                            if m_name_node is None:
                                for mc in elem.children:
                                    if mc.type == "field_identifier":
                                        m_name_node = mc
                                        break
                            if m_name_node is None:
                                continue
                            m_name = _read_text(m_name_node, source)
                            m_line = elem.start_point[0] + 1
                            m_nid = symbol_nid(_make_id(type_nid, m_name), m_name)
                            add_node(m_nid, f".{m_name}()", m_line)
                            add_edge(type_nid, m_nid, "method", m_line)
                            method_shapes.setdefault(m_nid, _go_method_shape(elem, source, type_params))
                            emit_go_method_refs(elem, m_nid, m_line, type_params)
                            continue
                        if elem.type != "type_elem":
                            continue
                        # A type_elem that is a generics type-set constraint -
                        # a union (`A | B`) or an approximation (`~T`) - is NOT
                        # interface embedding. Go only embeds a lone interface
                        # type; union/approximation terms can never be embedded,
                        # so they must not emit `embeds` heritage edges. Keep the
                        # type link as a `references` (type_constraint) edge.
                        is_type_set = any(
                            c.type == "|" or c.type == "negated_type"
                            for c in elem.children
                        )
                        refs = []
                        for sub in elem.children:
                            if sub.is_named:
                                _go_collect_type_refs(sub, source, False, refs, type_params)
                        for ref_name, role in refs:
                            tgt = ensure_named_node(ref_name, elem.start_point[0] + 1)
                            if tgt == type_nid:
                                continue
                            if is_type_set:
                                add_edge(type_nid, tgt, "references",
                                         elem.start_point[0] + 1, context="type_constraint")
                            elif role == "type":
                                add_edge(type_nid, tgt, "embeds",
                                         elem.start_point[0] + 1)
                            else:
                                add_edge(type_nid, tgt, "references",
                                         elem.start_point[0] + 1, context="generic_arg")
            return

        if t == "var_declaration" and node.parent is not None and node.parent.type == "source_file":
            # A package-level `var` initialiser runs at package init and has no enclosing
            # function, so its calls, including those inside a `var f = func() {...}`
            # closure, are credited to the file, the owner a module-level call already
            # gets elsewhere. Without this they were never walked and the callee lost the
            # caller (#2360).
            emit_go_package_var_type_refs(node)
            function_bodies.append(
                (file_nid, node, None, None, _go_receiver_type_table(node, source)))
            return

        if t == "import_declaration":
            for child in node.children:
                if child.type == "import_spec_list":
                    for spec in child.children:
                        if spec.type == "import_spec":
                            path_node = spec.child_by_field_name("path")
                            if path_node:
                                raw = _read_text(path_node, source).strip('"')
                                # Prefix with go_pkg_ so stdlib names (e.g. "context")
                                # don't collide with local files of the same basename.
                                tgt_nid = _make_id("go", "pkg", raw)
                                add_edge(file_nid, tgt_nid, "imports_from", spec.start_point[0] + 1, context="import")
                                # Track local name (alias or last path segment)
                                alias = spec.child_by_field_name("name")
                                local_name = _read_text(alias, source) if alias else raw.split("/")[-1]
                                if local_name and local_name != "_" and local_name != ".":
                                    go_imported_pkgs[local_name] = raw
                elif child.type == "import_spec":
                    path_node = child.child_by_field_name("path")
                    if path_node:
                        raw = _read_text(path_node, source).strip('"')
                        tgt_nid = _make_id("go", "pkg", raw)
                        add_edge(file_nid, tgt_nid, "imports_from", child.start_point[0] + 1, context="import")
                        alias = child.child_by_field_name("name")
                        local_name = _read_text(alias, source) if alias else raw.split("/")[-1]
                        if local_name and local_name != "_" and local_name != ".":
                            go_imported_pkgs[local_name] = raw
            return

        for child in node.children:
            walk(child)

    _scan_type_names(root)
    _scan_declarations(root)
    walk(root)

    # A type carries both markers, as in the tree-sitter engine: `_callable_class` is
    # the narrowing, not a separate kind. A type also carries its import path from go.mod:
    # a `pkg.T` receiver binds only to a `T` declared at the path the caller imports `pkg`
    # from, and on an incremental rebuild an unchanged declaring file reaches the resolver
    # only as its nodes.
    package_path = _go_import_path_for_file(path.absolute(), path.absolute().parent)
    for n in nodes:
        if n["id"] in callable_nids or n["id"] in callable_class_nids:
            n["_callable"] = True
            if n["id"] in callable_class_nids:
                n["_callable_class"] = True
                if package_path:
                    n["_go_package_path"] = package_path
        if n["id"] in interface_nids:
            n["metadata"] = {"language": "go", "kind": "interface"}

    # The field types of the structs this file declares ride on the file node, keyed by
    # struct id, so a method in a sibling file can type `s.field` (#3368). Not on the
    # struct node: every file holding a method of the struct emits that id too, so an
    # incremental rebuild of a method file would shadow the declaring file's copy.
    # A `pkg.T` field is stored as `<import path>.T`: the method file reading it may not
    # import `pkg` at all, so the qualifier is settled by this file's imports.
    struct_fields: dict[str, dict[str, str]] = {}
    field_types, field_names = _go_struct_field_types(root, source)
    for name, fields in field_types.items():
        typed: dict[str, str] = {}
        for field, type_name in fields.items():
            alias, dot, bare = type_name.partition(".")
            if not dot:
                typed[field] = type_name
            elif alias in go_imported_pkgs:
                typed[field] = f"{go_imported_pkgs[alias]}.{bare}"
        if typed:
            struct_fields[type_symbol_nid(name)] = dict(sorted(typed.items()))
    if struct_fields:
        file_node = next(n for n in nodes if n["id"] == file_nid)
        file_node["_go_fields"] = dict(sorted(struct_fields.items()))
    # Every field, typed or not, on the struct's own node (which graph.json
    # keeps, so an incremental rebuild gets it back): a field hides a method of the
    # same name that an embedded type would otherwise promote.
    names_by_nid = {type_symbol_nid(name): names for name, names in field_names.items()}
    for n in nodes:
        if n["id"] in names_by_nid:
            n["_go_field_names"] = names_by_nid[n["id"]]

    type_table, package_types = _go_receiver_type_tables(root, source)
    local_type_names = {n["label"] for n in nodes if n["id"] in callable_class_nids}

    label_to_nid: dict[str, str] = {}
    for n in nodes:
        if n["id"] in method_shapes:
            shape = method_shapes[n["id"]]
            if shape is not None:
                n["_go_method_shape"] = shape
            continue
        raw = n["label"]
        normalised = raw.strip("()").lstrip(".")
        label_to_nid[normalised] = n["id"]

    seen_call_pairs: set[tuple[str, str]] = set()
    raw_calls: list[dict] = []

    def walk_calls(node, caller_nid: str, self_name: str | None,
                   self_type: str | None, scope_types: dict[str, str | None],
                   scope_factories: dict[str, tuple[str | None, str] | None] | None = None) -> None:
        if scope_factories is None:
            scope_factories = {}
        if node.type in ("function_declaration", "method_declaration"):
            return
        if node.type in (
            "block", "if_statement", "for_statement", "expression_switch_statement",
            "type_switch_statement", "select_statement", "expression_case", "type_case",
            "communication_case", "default_case", "func_literal",
        ):
            scope_types = scope_types.copy()
            scope_factories = scope_factories.copy()
            if node.type == "func_literal":
                new_types = _go_receiver_type_table(node, source)
                scope_types.update(new_types)
                for k, v in new_types.items():
                    if v is not None:
                        scope_factories.pop(k, None)
                scope_factories.update(_go_inferred_factory_bindings(node, source))
            elif (node.type in ("type_case", "default_case") and node.parent is not None
                  and node.parent.type == "type_switch_statement"):
                # Each clause declares its own alias. A multi-type, nil or default
                # clause still hides the outer name but proves no concrete type.
                alias = node.parent.child_by_field_name("alias")
                if alias is not None:
                    types = node.children_by_field_name("type")
                    narrowed = _go_single_type_name(types[0], source) if len(types) == 1 else None
                    for name in alias.named_children:
                        if name.type == "identifier":
                            binding = _read_text(name, source)
                            scope_types[binding] = None if narrowed == "nil" else narrowed
                            # The alias is a fresh type-switch variable, so any factory
                            # binding the outer scope gave this name no longer applies.
                            scope_factories.pop(binding, None)
        if node.type == "call_expression":
            func_node = node.child_by_field_name("function")
            callee_name: str | None = None
            is_member_call: bool = False
            is_bare_identifier: bool = False
            package_receiver: str | None = None
            member_receiver: str | None = None
            member_receiver_type: str | None = None
            factory_receiver: tuple[str | None, str] | None = None
            field_owner: str | None = None
            import_path: str | None = None
            if func_node:
                if func_node.type == "identifier":
                    is_bare_identifier = True
                    callee_name = _read_text(func_node, source)
                elif func_node.type == "selector_expression":
                    field = func_node.child_by_field_name("field")
                    operand = func_node.child_by_field_name("operand")
                    receiver_name = _read_text(operand, source) if operand else ""
                    # A visible local binding takes precedence over a same-named
                    # import, even when its receiver type is unknown.
                    is_member_call = (
                        receiver_name in scope_types or receiver_name not in go_imported_pkgs
                    )
                    if not is_member_call:
                        package_receiver = receiver_name
                        import_path = go_imported_pkgs[receiver_name]
                    elif operand is not None and operand.type == "identifier":
                        member_receiver = receiver_name
                        member_receiver_type = scope_types.get(receiver_name)
                        if member_receiver_type is None:
                            factory_receiver = scope_factories.get(receiver_name)
                        if receiver_name not in scope_types and receiver_name in local_type_names:
                            member_receiver_type = receiver_name
                    elif operand is not None and operand.type == "composite_literal":
                        type_name = _go_single_type_name(
                            operand.child_by_field_name("type"), source
                        )
                        if type_name:
                            member_receiver = type_name
                            member_receiver_type = type_name
                    elif operand is not None and operand.type == "call_expression":
                        factory_receiver = _go_call_factory_target(operand, source)
                        if factory_receiver is not None:
                            member_receiver = factory_receiver[1]
                    elif operand is not None and operand.type == "parenthesized_expression":
                        expression = operand
                        while (expression.type == "parenthesized_expression"
                               and expression.named_children):
                            expression = expression.named_children[0]
                        if expression.type == "unary_expression":
                            op_text = _read_text(expression, source)
                            inner_op = expression.child_by_field_name("operand")
                            if op_text.startswith("*"):
                                name = _read_text(inner_op, source) if inner_op is not None else ""
                                if name in local_type_names and name not in scope_types:
                                    member_receiver = name
                                    member_receiver_type = name
                            elif (op_text.startswith("&") and inner_op is not None
                                  and inner_op.type == "composite_literal"):
                                type_name = _go_single_type_name(
                                    inner_op.child_by_field_name("type"), source
                                )
                                if type_name:
                                    member_receiver = type_name
                                    member_receiver_type = type_name
                    elif operand is not None and operand.type == "selector_expression":
                        # `s.logger.Log()` names the receiver by the field only when `s` is
                        # this method's own receiver; any other head could be a package or
                        # a variable whose type the flat table does not know.
                        inner = operand.child_by_field_name("operand")
                        if (self_name and inner is not None and inner.type == "identifier"
                                and _read_text(inner, source) == self_name
                                and scope_types.get(self_name) == self_type):
                            member_receiver = _read_text(
                                operand.child_by_field_name("field"), source)
                            field_owner = self_type
                    if field:
                        callee_name = _read_text(field, source)
            if is_bare_identifier and callee_name in _GO_PREDECLARED_FUNCS:
                # A bare `append(s, x)` is the builtin, never the same-named
                # method a sibling file happens to declare. Skipping before both
                # branches drops the in-file phantom edge and keeps the name out
                # of raw_calls, so the cross-file pass cannot bind it either.
                callee_name = None
            if callee_name and callee_name not in _LANGUAGE_BUILTIN_GLOBALS:
                # 成员调用必须按接收者类型解析；裸名不能证明方法属于该接收者。
                tgt_nid = (None if import_path or is_member_call
                           else label_to_nid.get(callee_name))
                if tgt_nid and tgt_nid != caller_nid:
                    pair = (caller_nid, tgt_nid)
                    if pair not in seen_call_pairs:
                        seen_call_pairs.add(pair)
                        line = node.start_point[0] + 1
                        edges.append({
                            "source": caller_nid,
                            "target": tgt_nid,
                            "relation": "calls",
                            "context": "call",
                            "confidence": "EXTRACTED",
                            "source_file": str_path,
                            "source_location": f"L{line}",
                            "weight": 1.0,
                        })
                elif callee_name:
                    rc_entry = {
                        "caller_nid": caller_nid,
                        "callee": callee_name,
                        "is_member_call": is_member_call,
                        "language": "go",
                        "receiver": package_receiver,
                        # A key of its own: `receiver` means "imported package" here, and
                        # the Swift/Python/Ruby member-call resolvers select on
                        # `is_member_call` plus `receiver` without checking the language,
                        # so a Go name placed there binds to their types in a mixed corpus.
                        "member_receiver": member_receiver,
                        "receiver_type": member_receiver_type,
                        "receiver_bound": not field_owner and member_receiver in scope_types,
                        # Field ownership remains explicit when the struct is declared
                        # in a sibling file of the package.
                        "field_owner": field_owner,
                        "import_path": import_path,
                        "source_file": str_path,
                        "source_location": f"L{node.start_point[0] + 1}",
                    }
                    if factory_receiver is not None:
                        rc_entry["_go_receiver_factory"] = list(factory_receiver)
                    raw_calls.append(rc_entry)
        # A method passed as an argument or stored in a handler table is an
        # indirect call (#1566). Both use the same scoped receiver and field
        # lookup. Never treat a map key as a stored handler.
        if node.type in ("call_expression", "literal_value"):
            literal = node.type == "literal_value"
            args = node if literal else node.child_by_field_name("arguments")
            for item in args.named_children if args is not None else ():
                arg = _go_literal_element_value(item) if literal else item
                if arg is None or arg.type != "selector_expression":
                    continue
                operand = arg.child_by_field_name("operand")
                field = arg.child_by_field_name("field")
                if operand is None or field is None:
                    continue
                arg_field_owner: str | None = None
                if operand.type == "identifier":
                    name = _read_text(operand, source)
                    if name in go_imported_pkgs and name not in scope_types:
                        continue
                    arg_receiver_type = scope_types.get(name)
                elif operand.type == "selector_expression":
                    inner = operand.child_by_field_name("operand")
                    if not (self_name and inner is not None and inner.type == "identifier"
                            and _read_text(inner, source) == self_name
                            and scope_types.get(self_name) == self_type):
                        continue
                    name = _read_text(operand.child_by_field_name("field"), source)
                    arg_receiver_type = None
                    arg_field_owner = self_type
                else:
                    continue
                raw_calls.append({
                    "caller_nid": caller_nid,
                    "callee": _read_text(field, source),
                    "is_member_call": True,
                    "indirect": True,
                    "context": "collection" if literal else "argument",
                    "language": "go",
                    "receiver": None,
                    "member_receiver": name,
                    "receiver_type": arg_receiver_type,
                    "receiver_bound": name in scope_types if not arg_field_owner else False,
                    "field_owner": arg_field_owner,
                    "import_path": None,
                    "source_file": str_path,
                    "source_location": f"L{arg.start_point[0] + 1}",
                })
        for child in node.children:
            walk_calls(child, caller_nid, self_name, self_type, scope_types, scope_factories)
            # A select receive declaration takes effect only after its channel
            # expression. Its element type is unknown to the receiver table.
            if child.type in ("short_var_declaration", "var_spec", "range_clause", "receive_statement"):
                new_types = _go_receiver_type_table(child, source)
                scope_types.update(new_types)
                for k, v in new_types.items():
                    if v is not None:
                        scope_factories.pop(k, None)
                scope_factories.update(_go_inferred_factory_bindings(child, source))

    for caller_nid, body_node, self_name, self_type, scope_types in function_bodies:
        walk_calls(body_node, caller_nid, self_name, self_type, scope_types)

    valid_ids = seen_ids
    clean_edges = []
    for edge in edges:
        src, tgt = edge["source"], edge["target"]
        if src in valid_ids and (tgt in valid_ids or edge["relation"] in ("imports", "imports_from")):
            clean_edges.append(edge)

    return {
        "nodes": nodes,
        "edges": clean_edges,
        "raw_calls": raw_calls,
        "go_imports": dict(go_imported_pkgs),
        "go_type_table": {
            "path": str_path, "table": type_table, "package_vars": package_types,
            "package_path": package_path, "func_returns": func_returns,
        },
    }
