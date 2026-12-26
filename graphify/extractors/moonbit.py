"""Structural extraction for MoonBit source and generated interface files."""

from __future__ import annotations

import functools
from pathlib import Path

from graphify.extractors.base import _file_stem, _make_id, _read_source_bytes, _read_text
from graphify.ids import DeclIdRegistry

# Only root children are declarations. Local bindings and named lambdas
# belong to the containing function, test, impl or value initializer.
_DEFINITIONS = {
    "function_definition": ("fn", "function_identifier"),
    "struct_definition": ("struct", "identifier"),
    "tuple_struct_definition": ("struct", "identifier"),
    "enum_definition": ("enum", "identifier"),
    "extenum_definition": ("enum", "identifier"),
    "trait_definition": ("trait", "identifier"),
    "type_definition": ("type", "identifier"),
    "error_type_definition": ("type", "identifier"),
    "value_definition": ("let", "lowercase_identifier"),
    "const_definition": ("const", "uppercase_identifier"),
}


_COMMENTS = {"comment", "block_comment"}


def _structural(node) -> list:
    """Named children without comments, which may sit between any two of them."""
    return [c for c in node.named_children if c.type not in _COMMENTS]


def _child(node, kind):
    return next((c for c in node.named_children if c.type == kind), None)


def _first(node):
    children = _structural(node)
    return children[0] if children else None


def _declaration(node, source: bytes) -> tuple[str, str] | None:
    if node.type == "test_definition":
        title = _child(node, "string_literal")
        return "test", f"test {_read_text(title, source)}" if title else "test"
    if node.type in {"impl_declaration", "impl_definition"}:
        trait = _child(node, "type_name")
        if trait is None:
            return None
        name = "impl " + _read_text(trait, source)
        for token in node.children:
            if token.type == "for" and token.next_named_sibling:
                name += " for " + _read_text(token.next_named_sibling, source)
        method = _child(node, "function_identifier")
        if method:
            name += " with " + _read_text(method, source)
        return "impl", name
    if node.type == "type_alias_definition":
        # `typealias Id = Int` names the first target; `typealias Int as MyInt`
        # names the one after `as`.
        targets = _child(node, "type_alias_targets")
        if targets is None or not targets.named_child_count:
            return None
        named = targets.named_children
        alias = next((t.next_named_sibling for t in targets.children if t.type == "as"), None)
        ident = alias if alias is not None else named[0]
        if ident is None or ident.is_missing:
            return None
        if ident.type == "package_identifier":
            # `typealias @pkg.T` re-exports T under its own name.
            dotted = ident.next_named_sibling
            if dotted is None or dotted.type != "dot_identifier":
                return None
            return "type", _read_text(dotted, source).lstrip(".")
        name = _read_text(ident, source)
        return "type", name.rsplit(".", 1)[-1]
    if node.type in _DEFINITIONS:
        kind, identifier = _DEFINITIONS[node.type]
        child = _child(node, identifier)
        if child and not child.is_missing:
            name = _read_text(child, source)
            if kind == "fn" and "::" in name:
                kind = "method"
            return kind, name
    return None


def _annotation(node, source: bytes) -> str | None:
    annotation = _child(node, "type_annotation")
    typ = _first(annotation) if annotation else None
    if typ and typ.type == "apply_type":
        typ = _first(typ)
    if typ and typ.type == "qualified_type_identifier":
        return _read_text(typ, source)
    return None


def _bindings(node, source: bytes) -> dict[str, str | None]:
    """Track parameters so callbacks aren't linked to unrelated global functions.

    A simple annotated receiver also gives us a concrete Type::method target.
    Never guess a dot call from just the method's name.
    """
    bindings = {}
    params = _child(node, "parameters")
    if not params:
        return bindings
    for param in params.named_children:
        item = _first(param)
        if not item:
            continue
        identifier = _first(item)
        if not identifier or identifier.type not in {
            "lowercase_identifier",
            "label",
            "optional_label",
        }:
            continue
        name = _read_text(identifier, source).rstrip("~?")
        bindings[name] = _annotation(item, source)
    return bindings


def _pattern_names(pattern, source: bytes) -> set[str]:
    """Every lowercase name a pattern binds (over-approximated: a field label
    in `{ label: x }` counts too, which only suppresses a link)."""
    names = set()
    stack = [pattern]
    while stack:
        node = stack.pop()
        if node.type == "lowercase_identifier":
            names.add(_read_text(node, source))
        else:
            stack.extend(node.named_children)
    return names


_LAMBDAS = {"anonymous_lambda_expression", "named_lambda_expression", "arrow_function_expression"}
_LETS = {"let_expression", "let_mut_expression", "guard_let_expression"}


def _condition_names(condition, source: bytes) -> set[str]:
    """Names bound by `is` patterns anywhere in a condition (through `&&`,
    parentheses and the like), without entering nested lambdas or blocks.
    `||` is over-approximated: an extra local only suppresses a link."""
    names = set()
    stack = [condition]
    while stack:
        node = stack.pop()
        if node.type == "is_expression":
            for pattern in _structural(node)[1:]:
                names |= _pattern_names(pattern, source)
        elif node.type not in _LAMBDAS and node.type != "block_expression":
            stack.extend(node.named_children)
    return names


def _introduced(node, source: bytes) -> dict[str, str | None]:
    """Names a statement binds for the statements after it in its block."""
    kind = node.type
    if kind in _LETS:
        pattern = _first(node)
        if pattern is None:
            return {}
        # A plain annotated name gives a receiver type; a destructuring
        # pattern binds every name it holds.
        if pattern.type == "lowercase_identifier":
            return {_read_text(pattern, source): _annotation(node, source)}
        return dict.fromkeys(_pattern_names(pattern, source))
    if kind == "guard_expression":
        # `guard x is Some(v) else { ... }` binds v for the rest of the block.
        condition = _first(node)
        return dict.fromkeys(_condition_names(condition, source)) if condition else {}
    if kind == "named_lambda_expression":
        ident = _child(node, "lowercase_identifier")
        return {_read_text(ident, source): None} if ident else {}
    return {}


def _child_bindings(node, bindings: dict, source: bytes) -> list:
    """(child, bindings) pairs: what each child of ``node`` sees in scope."""
    kind = node.type
    children = _structural(node)
    if kind == "block_expression":
        out = []
        current = bindings
        for child in children:
            if child.type == "named_lambda_expression":
                current = current | _introduced(child, source)  # visible to itself
                out.append((child, current))
            else:
                # `let foo = foo()` still calls the outer foo in the initializer.
                out.append((child, current))
                current = current | _introduced(child, source)
        return out
    if kind in _LAMBDAS:
        inner = bindings | _bindings(node, source)
        if kind == "arrow_function_expression":
            inner |= {_read_text(c, source): None for c in children[:-1] if c.type == "lowercase_identifier"}
        return [(c, inner) for c in children]
    if kind in {"if_expression", "while_expression", "guard_expression"} and children:
        # The condition's `is` bindings hold in the condition (also after
        # `&&`) and the body, not in an else branch; a guard's hold after it
        # (see _introduced) but not in its own else.
        bound = bindings | dict.fromkeys(_condition_names(children[0], source))
        elses = {"else_clause", "guard_else_expression"}
        return [(c, bindings if c.type in elses else bound) for c in children]
    scoped: set[str] = set()
    if kind == "case_clause" and children:
        scoped = _pattern_names(children[0], source)
    elif kind == "for_in_expression":
        scoped = {_read_text(c, source) for c in children if c.type == "lowercase_identifier"}
    elif kind == "for_expression":
        for child in children:
            first = _first(child) if child.type == "for_binder" else None
            if first is not None and first.type == "lowercase_identifier":
                scoped.add(_read_text(first, source))
    inner = bindings | dict.fromkeys(scoped) if scoped else bindings
    return [(c, inner) for c in children]


def _walk(decl, source: bytes):
    """Visit in source order without recursion; each node with its scope."""
    stack = [(decl, _bindings(decl, source))]
    while stack:
        node, bindings = stack.pop()
        yield node, bindings
        stack.extend(reversed(_child_bindings(node, bindings, source)))


def _references(decl, source: bytes):
    """Yield relation, exact MoonBit spelling and 1-based location."""
    trait = _child(decl, "type_name") if decl.type.startswith("impl_") else None
    params = _child(decl, "type_parameters")
    generic = {"Self"}
    if params:
        for param in params.named_children:
            ident = _child(param, "identifier")
            if ident:
                generic.add(_read_text(ident, source))
    for node, bindings in _walk(decl, source):
        kind = node.type
        if kind == "package_identifier":
            yield "imports", _read_text(node, source), node.start_point[0] + 1
        elif kind == "qualified_type_identifier":
            name = _read_text(node, source)
            if name not in generic and not name.islower():
                relation = "implements" if trait and node.parent == trait else "references"
                yield relation, name, node.start_point[0] + 1
        elif kind in {"apply_expression", "binary_expression"}:
            callee = _first(node)
            if kind == "binary_expression":
                # Both f() and x |> f apply f. A pipe to f(...) already has
                # its own apply_expression and is handled on the next visit.
                if not callee or not any(c.type == "|>" for c in node.children):
                    continue
                callee = _structural(node)[-1]
            if callee and callee.type == "method_expression":
                owner = _child(callee, "type_name")
                if owner is not None and _read_text(owner, source) in generic:
                    continue  # `T::read(x)` dispatches on a type parameter
            if callee and callee.type in {"qualified_identifier", "method_expression"}:
                name = _read_text(callee, source)
                # The grammar's external scanner can consume a prefix of
                # "for" after an explicit semicolon (e.g. "; foo()" parses
                # as "o()"). Restore only the skipped bytes in that gap.
                if kind == "apply_expression" and callee.type == "qualified_identifier":
                    prev = node.prev_sibling
                    if prev and prev.type == ";":
                        prefix = source[prev.end_byte : callee.start_byte].lstrip()
                        if prefix in {b"f", b"fo", b"for"}:
                            name = prefix.decode("ascii") + name
                if name not in bindings:
                    yield "calls", name, callee.start_point[0] + 1
        elif kind in {"dot_apply_expression", "dot_dot_apply_expression"}:
            receiver = _first(node)
            method = _child(node, "dot_identifier") or _child(node, "dot_dot_identifier")
            if receiver and receiver.type == "qualified_identifier" and method:
                owner = bindings.get(_read_text(receiver, source))
                if owner and owner not in generic:
                    name = _read_text(method, source).lstrip(".")
                    yield "calls", f"{owner}::{name}", method.start_point[0] + 1
        elif kind == "import_item":
            path = node.child_by_field_name("path")
            if path:
                yield "imports", _read_text(path, source).strip('"'), path.start_point[0] + 1


# The tree-sitter-moonbit 1.0.0 release on PyPI (March 2025) predates the tree
# shape this extractor reads: it wraps every top-level item in
# ``structure_item`` and has no import, interface-impl or tuple-struct nodes.
# Such a grammar parses without errors yet yields no declarations, so refuse it
# instead of returning a silently empty file.
_REQUIRED_NODE_KINDS = ("import_declaration", "impl_declaration", "tuple_struct_definition")
_REQUIRED_FIELDS = ("path",)
_GRAMMAR_HINT = (
    "install it from git: pip install 'tree-sitter-moonbit @ "
    "git+https://github.com/moonbitlang/tree-sitter-moonbit@6cf40c41'; the PyPI 1.0.0 release is too old"
)


class GrammarUnavailable(RuntimeError):
    """The installed tree-sitter-moonbit lacks nodes this extractor reads."""


@functools.lru_cache(maxsize=1)
def _moonbit_language():
    """Load the MoonBit grammar once and check it has the nodes this extractor reads."""
    import tree_sitter_moonbit
    from tree_sitter import Language

    language = Language(tree_sitter_moonbit.language())
    missing = [
        kind for kind in _REQUIRED_NODE_KINDS if language.id_for_node_kind(kind, True) is None
    ]
    missing += [
        f"field {name}" for name in _REQUIRED_FIELDS if language.field_id_for_name(name) is None
    ]
    if missing:
        raise GrammarUnavailable(f"grammar lacks {', '.join(missing)} ({_GRAMMAR_HINT})")
    return language


def _first_error_line(root) -> int:
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type == "ERROR" or node.is_missing:
            return node.start_point[0] + 1
        stack.extend(reversed([c for c in node.children if c.has_error or c.is_missing]))
    return root.start_point[0] + 1


def extract_moonbit(path: Path) -> dict:
    """Declarations and contains edges; every call and type reference is deferred to the resolver."""
    if path.name in {"moon.pkg", "moon.pkg.json", "moon.mod", "moon.mod.json"}:
        from graphify.moonbit_resolution import extract_manifest

        return extract_manifest(path)

    try:
        language = _moonbit_language()
    except ImportError:
        return {
            "nodes": [],
            "edges": [],
            "error": f"tree-sitter-moonbit not installed ({_GRAMMAR_HINT})",
        }
    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        return {"nodes": [], "edges": [], "error": f"MoonBit grammar failed to load: {exc}"}

    try:
        from tree_sitter import Parser

        # The grammar rejects "\r\n" between items; line numbers are unchanged.
        source = _read_source_bytes(path).replace(b"\r\n", b"\n")
        root = Parser(language).parse(source).root_node
    except (OSError, ValueError, TypeError) as exc:
        return {"nodes": [], "edges": [], "error": str(exc)}
    if root.has_error:
        # Error recovery can drop or misname declarations; a partial result
        # would replace the file's last good graph and cache entry.
        line = _first_error_line(root)
        return {"nodes": [], "edges": [], "error": f"MoonBit syntax error near line {line}",
                "parse_errors": {"first_error_line": line}}

    stem = _file_stem(path)
    file_id = _make_id(str(path))
    nodes = []
    edges = []
    ids = {file_id}
    registry = DeclIdRegistry(reserved_ids=(file_id, _make_id(stem)))
    declarations = []

    def add_node(nid: str, name: str, kind: str, line: int) -> dict:
        node = {
            "id": nid,
            "label": f"{name}()" if kind in {"fn", "method"} else name,
            "file_type": "code",
            "source_file": str(path),
            "source_location": f"L{line}",
            "moonbit_name": name,
            "moonbit_kind": kind,
        }
        nodes.append(node)
        return node

    def add_edge(src: str, dst: str, relation: str, line: int) -> None:
        edges.append(
            {
                "source": src,
                "target": dst,
                "relation": relation,
                "confidence": "EXTRACTED",
                "source_file": str(path),
                "source_location": f"L{line}",
                "weight": 1.0,
            }
        )

    file_node = add_node(file_id, path.name, "file", 1)
    for decl in root.named_children:
        info = _declaration(decl, source)
        if info is None:
            if decl.type in {"import_declaration", "using_declaration"}:
                declarations.append((decl, file_node))
            continue
        kind, name = info
        line = decl.start_point[0] + 1
        nid = registry.resolve(_make_id(stem, name), name, kind, ids)
        if nid in ids:
            # Repeated anonymous tests and distinct titles can normalize alike.
            nid = _make_id(nid, str(line), str(decl.start_point[1]))
        ids.add(nid)
        node = add_node(nid, name, kind, line)
        add_edge(file_id, nid, "contains", line)
        declarations.append((decl, node))

    # Targets are bound later by graphify.moonbit_resolution, once every file of
    # the package is known: a same-file match can still be ambiguous package-wide.
    seen = set()
    for decl, node in declarations:
        for relation, name, line in _references(decl, source):
            owner = file_node if relation == "imports" else node
            key = owner["id"], relation, name
            if key in seen:
                continue
            seen.add(key)
            owner.setdefault("moonbit_refs", []).append([relation, name, line])

    return {"nodes": nodes, "edges": edges, "input_tokens": 0, "output_tokens": 0}
