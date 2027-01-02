"""engine — moved verbatim from graphify/extract.py."""
from __future__ import annotations

from collections import ChainMap
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
import hashlib
import importlib
import json
import re
import threading
from unicodedata import normalize
from graphify.extractors.base import (
    _LANGUAGE_BUILTIN_GLOBALS,
    _file_stem,
    _make_id,
    _read_source_bytes,
    _read_text,
)
from graphify.ids import DeclIdRegistry, decl_salt, normalize_id
from graphify.extractors.models import LanguageConfig
from graphify.extractors.python_scope import _python_param_names, _python_param_shadow_checker
from graphify.extractors.resolution import (
    _is_type_like_definition, _python_import_from_module, _python_imported_names,
    _resolve_js_import_target, _walk_js_tree,
)
from graphify.security import sanitize_metadata
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from tree_sitter import Node


def _csharp_namespace_id(dotted_name: str) -> str:
    digest = hashlib.sha1(dotted_name.encode("utf-8")).hexdigest()[:16]
    return f"csharp_namespace:{digest}"

# JSX tags that render a component (the closing tag repeats the name; not counted).
_JSX_ELEMENT_TYPES = frozenset({"jsx_opening_element", "jsx_self_closing_element"})

REFERENCE_CONTEXTS = frozenset({
    "field", "parameter_type", "return_type", "local_type", "generic_arg",
    "attribute", "value", "type",
})

def _source_location(line: int | str | None) -> str | None:
    if line is None:
        return None
    if isinstance(line, str):
        return line if line.startswith("L") else f"L{line}"
    return f"L{line}"

def _semantic_reference_edge(
    source: str,
    target: str,
    context: str,
    source_file: str,
    line: int | str | None,
) -> dict:
    if context not in REFERENCE_CONTEXTS:
        raise ValueError(f"unknown reference context: {context}")
    return {
        "source": source,
        "target": target,
        "relation": "references",
        "context": context,
        "confidence": "EXTRACTED",
        "source_file": source_file,
        "source_location": _source_location(line),
        "weight": 1.0,
    }

_PYTHON_TYPE_CONTAINERS = frozenset({
    "list", "dict", "set", "tuple", "frozenset", "type",
    "List", "Dict", "Set", "Tuple", "FrozenSet", "Type",
    "Optional", "Union", "Sequence", "Iterable", "Mapping", "MutableMapping",
    "Iterator", "Callable", "Awaitable", "AsyncIterable", "AsyncIterator", "Coroutine",
    "Generator", "AsyncGenerator", "ContextManager", "AsyncContextManager",
    "Annotated", "ClassVar", "Final", "Literal", "Concatenate", "ParamSpec", "TypeVar",
    "None", "Ellipsis",
    # PEP 673: `Self` names the enclosing class, not a corpus symbol. Emitting a
    # ref mints a sourceless stub with the bare id `self` that every `-> Self`
    # method in the corpus collapses onto (a god node), the same keyword-type
    # pitfall as Rust's `Self`. Dropping it matches how the `-> "ClassName"`
    # self forward-ref is already left unresolved. `typing.Self` resolves to the
    # same tail and is covered by the attribute branch below.
    "Self",
})

_PYTHON_ANNOTATION_NOISE = frozenset({
    # scalar builtins
    "str", "int", "float", "bool", "bytes", "bytearray", "complex", "object",
    "True", "False",
    # unittest.mock
    "MagicMock", "Mock", "AsyncMock", "NonCallableMock",
    "NonCallableMagicMock", "PropertyMock", "patch", "sentinel",
})

# Builtin/stdlib decorators (@property, @dataclass, @functools.wraps, …) are
# ambient vocabulary, not corpus symbols: emitting decorator edges for them
# fabricates sourceless stub nodes on nearly every class-heavy file, and the
# unique-function rewire can collapse them onto an unrelated local definition
# (a corpus defining its own `def wraps(...)` gets a false decorator edge).
# Same name-based tradeoff as `patch`/`Mock` in _PYTHON_ANNOTATION_NOISE.
_PYTHON_DECORATOR_NOISE = frozenset({
    "property", "staticmethod", "classmethod", "abstractmethod",
    "abstractproperty", "cached_property", "wraps", "lru_cache", "cache",
    "singledispatch", "singledispatchmethod", "total_ordering",
    "contextmanager", "asynccontextmanager", "overload", "override",
    "final", "no_type_check", "runtime_checkable", "dataclass",
})

# The annotations `java.lang` declares (`@Override`, `@Deprecated`, ...) are
# compiler markers every Java file sees without an import. Left unresolved, each
# is a sourceless stub that every overriding method in the corpus points at
# (#5920); `_drop_java_lang_annotation_stubs` removes those once resolution has
# run, so a project annotation of the same name that resolved keeps its edge.
_JAVA_ANNOTATION_NOISE = frozenset({
    "Override", "Deprecated", "SuppressWarnings", "FunctionalInterface",
    "SafeVarargs",
})

# `@x.setter` / `@x.getter` / `@x.deleter` are the property-descriptor protocol,
# not references to corpus symbols named setter/getter/deleter. Emitting a
# decorator edge for them fabricates a sourceless stub on nearly every file with
# a property setter, and the bare `deleter`/`getter` stub collapses into a
# cross-file god node. `_python_is_property` already excludes `.getter` for the
# read-semantics; the decorator-edge path mirrors it here.
_PYTHON_PROPERTY_ACCESSOR_SUFFIXES = (".setter", ".getter", ".deleter")

def _collect_python_type_param_names(tp_node, source: bytes, names: set[str]) -> None:
    """Extract declared PEP 695 type-parameter identifiers from a `type_parameter` list."""
    if tp_node is None:
        return
    for child in tp_node.children:
        node = child
        if node.type == "type":
            node = next((c for c in node.children if c.is_named), None)
            if node is None:
                continue
        nt = node.type
        if nt == "identifier":
            name = _read_text(node, source)
            if name:
                names.add(name)
        elif nt in ("constrained_type", "default_type"):
            first = next((c for c in node.children if c.is_named), None)
            if first is not None and first.type == "type":
                first = next((c for c in first.children if c.is_named), None)
            if first is not None and first.type == "identifier":
                name = _read_text(first, source)
                if name:
                    names.add(name)
        elif nt in ("splat_type", "dictionary_splat_type"):
            ident = next((c for c in node.children if c.type == "identifier"), None)
            if ident is not None:
                name = _read_text(ident, source)
                if name:
                    names.add(name)


def _python_type_parameters_in_scope(node, source: bytes) -> frozenset[str]:
    """Return PEP 695 generic type-parameter names lexically visible at ``node``."""
    names: set[str] = set()
    scope = node
    while scope is not None:
        if scope.type in ("function_definition", "class_definition"):
            tp = scope.child_by_field_name("type_parameters")
            if tp is None:
                tp = next((c for c in scope.children if c.type == "type_parameter"), None)
            _collect_python_type_param_names(tp, source, names)
        elif scope.type == "type_alias_statement":
            left = scope.child_by_field_name("left")
            if left is not None:
                inner = next((c for c in left.children if c.type == "generic_type"), left)
                tp = next((c for c in inner.children if c.type == "type_parameter"), None)
                _collect_python_type_param_names(tp, source, names)
        scope = scope.parent
    return frozenset(names)


class _PythonQualifiedName(str):
    """Keep the display name while retaining the written module path."""

    qualifier: str

    def __new__(cls, dotted: str) -> "_PythonQualifiedName":
        qualifier, _, tail = dotted.rpartition(".")
        obj = super().__new__(cls, tail)
        obj.qualifier = qualifier
        return obj


def _python_annotation_bindings(root, source: bytes) -> tuple[dict[str, str], dict[str, str]]:
    """Absolute module prefixes and simple replacements of imported names."""
    modules: dict[str, str] = {}
    replacements: dict[str, str] = {}
    for node in root.named_children:
        if node.type == "decorated_definition":
            node = node.child_by_field_name("definition")
            if node is None:
                continue
        if node.type in ("class_definition", "function_definition"):
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                name = _read_text(name_node, source)
                modules.pop(name, None)
                replacements.pop(name, None)
        elif node.type in ("import_statement", "import_from_statement"):
            prefix = ""
            if node.type == "import_from_statement":
                origin = _python_import_from_module(node, source)
                if not origin or origin[0]:
                    continue
                prefix = origin[1] + "."
            for imported, local in _python_imported_names(node, source):
                # An unaliased 'import a.b' binds a, not a.b.
                modules[local] = (
                    local if not prefix and imported.startswith(local + ".") else prefix + imported
                )
                replacements.pop(local, None)
        elif node.type == "expression_statement" and node.named_children:
            assignment = node.named_children[0]
            if assignment.type != "assignment":
                continue
            left = assignment.child_by_field_name("left")
            right = assignment.child_by_field_name("right")
            if left is None or left.type != "identifier" or right is None:
                continue
            name = _read_text(left, source)
            replacements.pop(name, None)
            if name in modules and right.type in ("identifier", "attribute"):
                value = _read_text(right, source)
                replacements[name] = _PythonQualifiedName(value) if "." in value else value
    return modules, replacements


def _python_collect_type_refs(
    node,
    source: bytes,
    generic: bool,
    out: list[tuple[str, str]],
    skip: frozenset[str] | None = None,
) -> None:
    """Walk a Python type annotation; append (name, role) where role is 'type' or 'generic_arg'.

    Builtin/typing containers (list, dict, Optional, Union, …) are not emitted as refs themselves,
    but their nested type arguments still count as generic_arg.
    """
    if node is None:
        return
    if skip is None:
        skip = _python_type_parameters_in_scope(node, source)
    t = node.type
    if t == "type":
        for c in node.children:
            if c.is_named:
                _python_collect_type_refs(c, source, generic, out, skip)
        return
    if t == "identifier":
        name = _read_text(node, source)
        if name and name not in _PYTHON_TYPE_CONTAINERS and name not in _PYTHON_ANNOTATION_NOISE and name not in skip:
            out.append((name, "generic_arg" if generic else "type"))
        return
    if t == "attribute":
        tail = _PythonQualifiedName(_read_text(node, source))
        if tail and tail not in _PYTHON_TYPE_CONTAINERS and tail not in _PYTHON_ANNOTATION_NOISE:
            out.append((tail, "generic_arg" if generic else "type"))
        return
    if t == "generic_type":
        for c in node.children:
            if c.type == "identifier":
                container = _read_text(c, source)
                if (
                    container
                    and container not in _PYTHON_TYPE_CONTAINERS
                    and container not in _PYTHON_ANNOTATION_NOISE
                    and container not in skip
                ):
                    out.append((container, "generic_arg" if generic else "type"))
            elif c.type == "type_parameter":
                for sub in c.children:
                    if sub.is_named:
                        _python_collect_type_refs(sub, source, True, out, skip)
        return
    if t == "subscript":
        value = node.child_by_field_name("value")
        if value is not None:
            _python_collect_type_refs(value, source, generic, out, skip)
        for c in node.children:
            # `==`, not `is`: py-tree-sitter hands back a new Node object on
            # every access, so `is` never matched and the value was walked a
            # second time as one of its own generic arguments.
            if c == value or not c.is_named:
                continue
            _python_collect_type_refs(c, source, True, out, skip)
        return
    if node.is_named:
        for c in node.children:
            if c.is_named:
                _python_collect_type_refs(c, source, generic, out, skip)

def _csharp_pre_scan_interfaces(root_node, source: bytes) -> set[str]:
    """Return names declared as `interface` in this C# compilation unit."""
    out: set[str] = set()
    stack = [root_node]
    while stack:
        n = stack.pop()
        if n.type == "interface_declaration":
            name_node = n.child_by_field_name("name")
            if name_node is not None:
                text = _read_text(name_node, source)
                if text:
                    out.add(text)
        stack.extend(n.children)
    return out

_CSHARP_TYPE_DECLARATIONS = frozenset({
    "class_declaration",
    "interface_declaration",
    "enum_declaration",
    "struct_declaration",
    "record_declaration",
})


def _csharp_type_name_for_id(node, class_name: str) -> str:
    """A C# type's name as its node id spells it: the arity folds in (#4249).

    `Effect` and `Effect<T>` are different types, so the generic one is named
    the way C# metadata names it (`` Effect`1 ``); arity 0 is the bare name.
    """
    arity = sum(
        1 for c in node.children if c.type == "type_parameter_list"
        for _p in c.children if _p.type in ("type_parameter", "identifier")
    )
    return f"{class_name}`{arity}" if arity else class_name


def _csharp_explicit_interface_name(specifier: str) -> str:
    """The interface's simple name from an explicit-implementation specifier.

    ``Ns.IStore<int>.`` -> ``IStore``: no namespace, no type arguments, the
    spelling an interface declaration's label has.
    """
    text = specifier.strip().rstrip(".")
    depth = 0
    out: list[str] = []
    for ch in text:
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth -= 1
        elif depth == 0:
            out.append(ch)
    return "".join(out).rsplit(".", 1)[-1].strip()


def _csharp_method_signature(node, source: bytes, params=None) -> tuple[str, dict]:
    """A C# method's parameter signature and the argument counts it accepts.

    The signature (``"`1:this Foo,ref int,params int[]"``) tells overloads
    apart; the metadata (``arity``, plus ``min_arity`` for optional, ``params``
    and extension parameters, and ``variadic`` for ``params``) lets a call site
    pick the overload its argument count fits (#4584).
    """
    parts: list[str] = []
    arity = required = 0
    variadic = extension = False
    # A primary constructor's parameter list is an unnamed child of its type
    # declaration, so the caller hands it over; the type's own type parameters
    # are not the constructor's (#5054).
    primary = params is not None
    if params is None:
        params = node.child_by_field_name("parameters")
    # The method's own type parameters, so `this T` can be told apart from a
    # method on a real class that happens to be named T (#4828).
    type_param_nodes = [
        p for c in node.children if c.type == "type_parameter_list"
        for p in c.children if p.type in ("type_parameter", "identifier")
    ]
    type_param_names = {
        "".join(_read_text(p, source).split()) for p in type_param_nodes
    }
    extended_type: str | None = None
    extended_arity = 0
    extended_is_type_param = False
    children = params.children if params is not None else []
    for i, c in enumerate(children):
        if c.type == "parameter":
            mods = [_read_text(m, source) for m in c.children if m.type == "modifier"]
            type_node = c.child_by_field_name("type")
            # No whitespace in a type, so `Dictionary<string, int>`, a line
            # break inside it, or CRLF never changes the id.
            type_text = "".join(_read_text(type_node, source).split()) if type_node is not None else ""
            parts.append(" ".join(mods + [type_text]))
            arity += 1
            if "this" in mods and arity == 1:
                extension = True
                # The extended type is the join key an extension call site
                # needs; record it here, where the declaration is still at
                # hand, instead of re-reading the parameter text downstream
                # (#4828). `_read_csharp_type_name` already strips the
                # namespace qualifier and the generic arguments, so this is
                # the same simple name a receiver is stamped with.
                ext_info = _read_csharp_type_name(type_node, source)
                if ext_info and ext_info[0]:
                    extended_type = ext_info[0]
                    extended_arity = sum(
                        1 for ch in (type_node.children if type_node is not None else [])
                        if ch.type == "type_argument_list"
                        for a in ch.children if a.is_named
                    )
                extended_is_type_param = bool(
                    extended_type and extended_type in type_param_names
                )
            if not any(x.type == "=" for x in c.children):
                required += 1
        elif c.type == "params":
            type_node = children[i + 1] if i + 1 < len(children) else None
            parts.append("params " + ("".join(_read_text(type_node, source).split()) if type_node is not None else ""))
            arity += 1
            variadic = True
    # A primary constructor contributes no type parameters of its own (#5054);
    # otherwise count the method's own type parameters (#4828).
    type_params = 0 if primary else len(type_param_nodes)
    signature = ",".join(parts)
    if type_params:
        signature = f"`{type_params}:{signature}"
    meta: dict = {"arity": arity}
    # An extension method is also called as `x.M(rest)`, one argument short.
    min_arity = required - 1 if extension else required
    if min_arity < arity:
        meta["min_arity"] = min_arity
    if variadic:
        meta["variadic"] = True
    if extension:
        # Call-side facts: a member-call resolver can index declarations by
        # `extended_type` and bind `recv.M(args)` against `[min_arity, arity]`
        # (#4828). Persisted on the node so a merged/sharded build keeps them.
        meta["extension"] = True
        if extended_type:
            meta["extended_type"] = extended_type
            meta["extended_type_arity"] = extended_arity
        if extended_is_type_param:
            meta["extended_is_type_param"] = True
    return signature, meta


def _csharp_argc(call_node) -> int | None:
    """Argument count of a C# invocation, or None for anything else."""
    if call_node.type != "invocation_expression":
        return None
    args = call_node.child_by_field_name("arguments")
    return sum(1 for c in args.children if c.type == "argument") if args is not None else 0


def _csharp_creation_argc(node) -> int:
    """Argument count of a C# `new X(...)` / `new X { ... }` / `: base(...)`.

    No argument list (`new X { A = 1 }`) runs the parameterless constructor.
    """
    args = node.child_by_field_name("arguments")
    if args is None:
        args = next((c for c in node.children if c.type == "argument_list"), None)
    return sum(1 for c in args.children if c.type == "argument") if args is not None else 0


def _csharp_pick_overload(overloads: list[dict], argc: int | None) -> dict | None:
    """The one overload a call with ``argc`` arguments can mean, or None.

    ``overloads`` are the method nodes of one name on one type. Only the
    argument count is known at the call site, so two overloads that both
    accept it (``M(int)`` / ``M(string)``, or ``M(int)`` / ``M(params int[])``)
    stay undecided; C# would pick by argument types, which are not known here
    (#4584).
    """
    if argc is None:
        return None
    fits = []
    for n in overloads:
        meta = n.get("metadata") or {}
        arity = meta.get("arity")
        if not isinstance(arity, int):
            return None
        low = meta.get("min_arity", arity)
        if low <= argc and (argc <= arity or meta.get("variadic")):
            fits.append(n)
    return fits[0] if len(fits) == 1 else None


def _first_fitting_overload(overloads: list[dict], argc: int | None) -> dict | None:
    """The first of ``overloads`` a call with ``argc`` arguments fits, or None.

    The fallback when ``_csharp_pick_overload`` cannot decide: the first
    declared overload stands for the name, but never one whose parameter count
    cannot take the call. ``build(a, b)`` against ``build(A)`` /
    ``build(A, B)`` / ``build(A, C)`` binds ``build(A, B)``, not ``build(A)``
    (#5920). ``overloads`` must be in declaration order.
    """
    if argc is None:
        return None
    for n in overloads:
        meta = n.get("metadata") or {}
        arity = meta.get("arity")
        if (isinstance(arity, int) and meta.get("min_arity", arity) <= argc
                and (argc <= arity or meta.get("variadic"))):
            return n
    return None


def _csharp_pre_scan_name_collisions(
    root_node, source: bytes, stem: str
) -> tuple[dict[str, set[str]], dict[str, set[str]], set[str]]:
    """Pre-scan a C# file for declared names that collapse to one node id.

    C# is case-sensitive and `_Name` is the usual spelling of a private member,
    but ``ids.py:make_id`` strips leading/trailing underscores and casefolds, so
    `Action()` / `_Action()`, `Size` / `_Size`, `Load()` / `load()` and the types
    `Pair` / `_Pair` each mint ONE id. ``add_node`` keeps the first declaration
    and drops the second; the dropped method's calls are credited to the
    survivor, and a type's members hang off the other type (#4415). This is
    the Python #3302 collision in C#; the outcome is the same rule
    (``_underscore_salted_nid``).

    Returns ``(type_groups, member_groups, member_ids)``: the first two are
    ``{plain_nid: {raw names}}`` for the ids two or more distinct names would
    share; ``member_ids`` is every member's plain id, which a constructor's or
    indexer's id must not take (a C# method may be spelled like its type in
    another case, and a member may be spelled `This`). Types are keyed the way
    the walk mints them (``_make_id(stem, namespace, name_for_id)``), members
    (methods, properties, enum members) by ``_make_id(type_nid, name)`` where
    ``type_nid`` is the type's FINAL id, already salted when the type itself
    collides. Same-file partial declarations of one type share an id, so their
    members are grouped together. Overloads are one name, never a collision.
    """
    member_names: dict[str, set[str]] = {}
    type_decls: list[tuple[object, str, str]] = []
    type_scopes: dict[tuple[str, tuple[str, ...]], list[tuple[object, str]]] = {}

    def _visit(n, ns: list[str], owners: tuple[str, ...] = ()) -> None:
        # Types are declared only at file level, in namespace and type bodies
        # and in #if wrappers around them, so only those are entered: the
        # recursion depth is the nesting depth of declarations, never of
        # expressions.
        scoped = list(ns)
        for c in n.children:
            if c.type == "namespace_declaration":
                ns_name = _csharp_namespace_name(c, source)
                body = c.child_by_field_name("body")
                if body is not None:
                    _visit(body, scoped + [ns_name] if ns_name else scoped, owners)
            elif c.type == "file_scoped_namespace_declaration":
                # Applies to the rest of the file, as in the walk.
                ns_name = _csharp_namespace_name(c, source)
                if ns_name:
                    scoped = scoped + [ns_name]
            elif c.type in _CSHARP_TYPE_DECLARATIONS:
                name_node = c.child_by_field_name("name")
                name = _read_text(name_node, source) if name_node is not None else ""
                if name:
                    type_scopes.setdefault((".".join(scoped), owners), []).append((c, name))
                    _visit(c, scoped, (*owners, _csharp_type_name_for_id(c, name)))
            elif c.type == "declaration_list" or c.type.startswith("preproc_"):
                _visit(c, scoped, owners)

    _visit(root_node, [])
    type_groups: dict[str, set[str]] = {}
    owner_ids: dict[tuple[str, tuple[str, ...]], str] = {}
    for (namespace, owners), declarations in sorted(
        type_scopes.items(), key=lambda item: len(item[0][1]),
    ):
        parent = owner_ids.get((namespace, owners))
        names_by_id: dict[str, set[str]] = {}
        proposed = []
        for decl, name in declarations:
            type_name = _csharp_type_name_for_id(decl, name)
            plain = _make_id(parent, type_name) if parent else _make_id(stem, namespace, type_name)
            names_by_id.setdefault(plain, set()).add(name)
            proposed.append((decl, plain, name, type_name))
        type_groups.update({nid: names for nid, names in names_by_id.items() if len(names) >= 2})
        for decl, plain, name, type_name in proposed:
            owner_ids[(namespace, (*owners, type_name))] = _underscore_salted_nid(
                plain, name, type_groups,
            )
            type_decls.append((decl, plain, name))

    def _members(n, type_nid: str) -> None:
        for c in n.children:
            if c.type in ("method_declaration", "property_declaration",
                          "enum_member_declaration"):
                name_node = c.child_by_field_name("name")
                name = _read_text(name_node, source) if name_node is not None else ""
                if name:
                    member_names.setdefault(_make_id(type_nid, name), set()).add(name)
            elif c.type in ("declaration_list", "enum_member_declaration_list") or (
                c.type.startswith("preproc_")
            ):
                # The body, and #if/#region wrappers the walk sees through (#2631).
                _members(c, type_nid)

    for decl, plain, name in type_decls:
        _members(decl, _underscore_salted_nid(plain, name, type_groups))
    member_groups = {nid: names for nid, names in member_names.items() if len(names) >= 2}
    return type_groups, member_groups, set(member_names)


def _csharp_classify_base(name: str, interface_names: set[str]) -> str:
    """`implements` if the base name is an interface (declared or by I-prefix convention), else `inherits`."""
    if name in interface_names:
        return "implements"
    if len(name) >= 2 and name[0] == "I" and name[1].isupper():
        return "implements"
    return "inherits"

_CSHARP_TYPE_PARAMETER_SCOPE_DECLARATIONS = frozenset({
    "class_declaration",
    "interface_declaration",
    "record_declaration",
    "struct_declaration",
    "method_declaration",
})

def _csharp_type_parameters_in_scope(node, source: bytes) -> frozenset[str]:
    """Return C# type-parameter names visible from ``node``."""
    names: set[str] = set()
    scope = node
    while scope is not None:
        if scope.type in _CSHARP_TYPE_PARAMETER_SCOPE_DECLARATIONS:
            for child in scope.children:
                if child.type != "type_parameter_list":
                    continue
                for param in child.children:
                    if param.type == "type_parameter":
                        name_node = next(
                            (sub for sub in param.children if sub.type == "identifier"),
                            None,
                        )
                        if name_node is not None:
                            name = _read_text(name_node, source)
                            if name:
                                names.add(name)
                    elif param.type == "identifier":
                        name = _read_text(param, source)
                        if name:
                            names.add(name)
        scope = scope.parent
    return frozenset(names)

def _csharp_collect_type_refs(
    node,
    source: bytes,
    generic: bool,
    out: list[tuple[str, str, bool, str]],
    skip: frozenset[str] | None = None,
) -> None:
    """Walk a C# type expression; append (name, role, qualified, qualifier) tuples."""
    if node is None:
        return
    if skip is None:
        skip = _csharp_type_parameters_in_scope(node, source)
    t = node.type
    if t == "predefined_type":
        return
    if t == "identifier":
        name = _read_text(node, source)
        if name and name not in skip:
            out.append((name, "generic_arg" if generic else "type", False, ""))
        return
    if t == "qualified_name":
        prefix, _, text = _read_text(node, source).rpartition(".")
        text = text.split("<", 1)[0]
        if text and text not in skip:
            out.append((text, "generic_arg" if generic else "type", True, prefix))
        return
    if t == "generic_name":
        name_child = node.child_by_field_name("name")
        if name_child is None:
            for sub in node.children:
                if sub.type == "identifier":
                    name_child = sub
                    break
        if name_child is not None:
            qualified = name_child.type == "qualified_name"
            prefix, _, name = _read_text(name_child, source).rpartition(".")
            if name and name not in skip:
                out.append((name, "generic_arg" if generic else "type", qualified, prefix if qualified else ""))
        for sub in node.children:
            if sub.type == "type_argument_list":
                for arg in sub.children:
                    if arg.is_named:
                        _csharp_collect_type_refs(arg, source, True, out, skip)
        return
    if t in ("nullable_type", "array_type", "pointer_type", "ref_type"):
        for c in node.children:
            if c.is_named:
                _csharp_collect_type_refs(c, source, generic, out, skip)
        return
    if t == "tuple_type":
        # A named tuple element carries both a `type` and a `name` field
        # (`(int mode, string label)`). Only the `type` field feeds
        # type-reference collection; the `name` is an identifier, not a type
        # reference, and minting it produces junk "type" nodes (#3796).
        for el in node.children:
            if el.type == "tuple_element":
                type_child = el.child_by_field_name("type")
                if type_child is not None:
                    _csharp_collect_type_refs(type_child, source, generic, out, skip)
        return
    if node.is_named:
        for c in node.children:
            if c.is_named:
                _csharp_collect_type_refs(c, source, generic, out, skip)

def _csharp_attribute_names(method_node, source: bytes) -> list[tuple[str, bool, str]]:
    """Collect attribute names from a C# method/declaration's attribute_list children."""
    names: list[tuple[str, bool, str]] = []
    skip = _csharp_type_parameters_in_scope(method_node, source)
    for child in method_node.children:
        if child.type != "attribute_list":
            continue
        for attr in child.children:
            if attr.type != "attribute":
                continue
            name_node = attr.child_by_field_name("name")
            if name_node is None:
                for sub in attr.children:
                    if sub.type in ("identifier", "qualified_name"):
                        name_node = sub
                        break
            if name_node is not None:
                qualified = name_node.type == "qualified_name"
                prefix, _, text = _read_text(name_node, source).rpartition(".")
                if text and text not in skip:
                    names.append((text, qualified, prefix if qualified else ""))
    return names

_JAVA_TYPE_PARAMETER_SCOPE_DECLARATIONS = frozenset({
    "class_declaration",
    "interface_declaration",
    "record_declaration",
    "method_declaration",
    "constructor_declaration",
})

def _java_type_parameters_in_scope(node, source: bytes) -> frozenset[str]:
    """Return Java type-parameter names visible from ``node``."""
    names: set[str] = set()
    scope = node
    while scope is not None:
        if scope.type in _JAVA_TYPE_PARAMETER_SCOPE_DECLARATIONS:
            params = scope.child_by_field_name("type_parameters")
            if params is not None:
                for param in params.children:
                    if param.type != "type_parameter":
                        continue
                    name_node = next(
                        (child for child in param.children if child.type == "type_identifier"),
                        None,
                    )
                    if name_node is not None:
                        names.add(_read_text(name_node, source))
        scope = scope.parent
    return frozenset(names)

_JAVA_BUILTIN_TYPES = frozenset({
    # java.lang — core
    "Object", "String", "CharSequence", "StringBuilder", "StringBuffer",
    "Number", "Byte", "Short", "Integer", "Long", "Float", "Double",
    "Boolean", "Character", "Void", "Class", "Enum", "Record", "Math",
    "System", "Thread", "Runnable", "Comparable", "Iterable", "Cloneable",
    "AutoCloseable", "Appendable", "Readable", "Process", "ProcessBuilder",
    "Runtime", "Package", "ThreadLocal", "InheritableThreadLocal",
    # java.lang — throwables
    "Throwable", "Exception", "RuntimeException", "Error",
    "IllegalArgumentException", "IllegalStateException", "NullPointerException",
    "IndexOutOfBoundsException", "ArrayIndexOutOfBoundsException",
    "ClassCastException", "NumberFormatException", "ArithmeticException",
    "UnsupportedOperationException", "InterruptedException",
    "CloneNotSupportedException", "SecurityException", "StackOverflowError",
    "OutOfMemoryError", "AssertionError",
    # java.util — collections & core
    "Collection", "List", "ArrayList", "LinkedList", "Vector", "Stack",
    "Set", "HashSet", "LinkedHashSet", "TreeSet", "SortedSet", "NavigableSet",
    "EnumSet", "Map", "HashMap", "LinkedHashMap", "TreeMap", "SortedMap",
    "NavigableMap", "Hashtable", "EnumMap", "Properties", "Queue", "Deque",
    "ArrayDeque", "PriorityQueue", "Iterator", "ListIterator", "Comparator",
    "Optional", "OptionalInt", "OptionalLong", "OptionalDouble", "Collections",
    "Arrays", "Objects", "Date", "Calendar", "Random", "UUID", "Scanner",
    "StringJoiner", "StringTokenizer", "BitSet", "Spliterator", "Locale",
    "NoSuchElementException", "ConcurrentModificationException",
    # java.util.stream
    "Stream", "IntStream", "LongStream", "DoubleStream", "Collector",
    "Collectors",
    # java.util.function
    "Function", "BiFunction", "Consumer", "BiConsumer", "Supplier",
    "Predicate", "BiPredicate", "UnaryOperator", "BinaryOperator",
    "IntFunction", "ToIntFunction", "ToLongFunction", "ToDoubleFunction",
    # java.util.concurrent
    "Callable", "Future", "CompletableFuture", "CompletionStage", "Executor",
    "ExecutorService", "Executors", "ScheduledExecutorService", "TimeUnit",
    "ConcurrentHashMap", "ConcurrentMap", "CopyOnWriteArrayList",
    "BlockingQueue", "CountDownLatch", "Semaphore", "CyclicBarrier",
    "AtomicInteger", "AtomicLong", "AtomicBoolean", "AtomicReference",
    # java.time
    "Instant", "Duration", "Period", "LocalDate", "LocalTime", "LocalDateTime",
    "ZonedDateTime", "OffsetDateTime", "ZoneId", "ZoneOffset", "DayOfWeek",
    "Month", "Year", "Clock", "DateTimeFormatter",
    # java.io / java.nio.file
    "IOException", "UncheckedIOException", "FileNotFoundException", "File",
    "InputStream", "OutputStream", "Reader", "Writer", "BufferedReader",
    "BufferedWriter", "InputStreamReader", "OutputStreamWriter", "FileReader",
    "FileWriter", "PrintStream", "PrintWriter", "ByteArrayInputStream",
    "ByteArrayOutputStream", "Serializable", "Closeable", "Path", "Paths",
    "Files",
    # java.math
    "BigDecimal", "BigInteger",
})

def _java_collect_type_refs(
    node,
    source: bytes,
    generic: bool,
    out: list[tuple[str, str]],
    skip: frozenset[str] | None = None,
    preserve_qualified: bool = False,
) -> None:
    """Walk a Java type expression; append (name, role) tuples."""
    if node is None:
        return
    if skip is None:
        skip = _java_type_parameters_in_scope(node, source)
    t = node.type
    if t in ("integral_type", "floating_point_type", "boolean_type", "void_type"):
        return
    if t == "type_identifier":
        name = _read_text(node, source)
        if name and name not in skip and name not in _JAVA_BUILTIN_TYPES:
            out.append((name, "generic_arg" if generic else "type"))
        return
    if t == "scoped_type_identifier":
        raw = _read_text(node, source)
        simple = raw.rsplit(".", 1)[-1]
        text = raw if preserve_qualified else raw.rsplit(".", 1)[-1]
        if text and simple not in _JAVA_BUILTIN_TYPES:
            out.append((text, "generic_arg" if generic else "type"))
        return
    if t == "generic_type":
        for c in node.children:
            if c.type in ("type_identifier", "scoped_type_identifier"):
                raw = _read_text(c, source)
                simple = raw.rsplit(".", 1)[-1]
                text = (
                    raw
                    if preserve_qualified and c.type == "scoped_type_identifier"
                    else simple
                )
                if (
                    text
                    and simple not in _JAVA_BUILTIN_TYPES
                    and (c.type == "scoped_type_identifier" or simple not in skip)
                ):
                    out.append((text, "generic_arg" if generic else "type"))
                break
        for c in node.children:
            if c.type == "type_arguments":
                for arg in c.children:
                    if arg.is_named:
                        _java_collect_type_refs(
                            arg, source, True, out, skip, preserve_qualified
                        )
        return
    if t == "array_type":
        for c in node.children:
            if c.is_named:
                _java_collect_type_refs(
                    c, source, generic, out, skip, preserve_qualified
                )
        return
    if node.is_named:
        for c in node.children:
            if c.is_named:
                _java_collect_type_refs(
                    c, source, generic, out, skip, preserve_qualified
                )


def _java_creation_type(node, source: bytes) -> str:
    """Read the type path in new Outer.Inner<T>(), ignoring comments and type arguments."""
    if node.type == "type_identifier":
        return _read_text(node, source)
    return ".".join(
        _java_creation_type(child, source)
        for child in node.named_children
        if child.type in ("type_identifier", "scoped_type_identifier", "generic_type")
    )


def _java_receiver_type_name(type_node, source: bytes) -> str | None:
    """Return the concrete declared type usable for Java receiver resolution."""
    if type_node is None:
        return None
    t = type_node.type
    if t == "type_identifier":
        name = _read_text(type_node, source)
    elif t == "scoped_type_identifier":
        name = _read_text(type_node, source)
    elif t == "generic_type":
        base = next(
            (
                child
                for child in type_node.children
                if child.type in ("type_identifier", "scoped_type_identifier")
            ),
            None,
        )
        return _java_receiver_type_name(base, source)
    else:
        return None
    if (
        not name
        or name in _JAVA_BUILTIN_TYPES
        or name in _java_type_parameters_in_scope(type_node, source)
    ):
        return None
    return name


def _java_receiver_chain(node, source: bytes, depth: int = 0) -> list | None:
    """Describe a Java receiver that is itself an expression, for the resolver
    to type from declared return types: `new T()` / `(T) x` -> ["type", "T"],
    `f()` -> ["call", "f", None, argc], `x.f()` -> ["call", "f", <x>, argc],
    `T.FIELD` -> ["field", "FIELD", <T>], and the leaves
    ["this"], ["super"], ["name", "x"]. None when any part is something else."""
    if node is None or depth > 16:
        return None
    t = node.type
    if t == "parenthesized_expression":
        inner = [c for c in node.named_children if c.type != "comment"]
        return _java_receiver_chain(inner[0], source, depth + 1) if len(inner) == 1 else None
    if t in ("object_creation_expression", "cast_expression"):
        name = _java_receiver_type_name(node.child_by_field_name("type"), source)
        return ["type", name] if name else None
    if t in ("this", "super"):
        return [t]
    if t == "identifier":
        return ["name", _read_text(node, source)]
    if t == "scoped_type_identifier":  # `demo.Box<String>::open`
        return ["type", _read_text(node, source)]
    if t == "field_access":
        owner, field = node.child_by_field_name("object"), node.child_by_field_name("field")
        if owner is not None and owner.type == "this" and field is not None:
            return ["name", f"this.{_read_text(field, source)}"]
        if owner is None or field is None:
            return None
        # `Service.INSTANCE`: the object is typed later, and only if it is a
        # class name. `this.field` stays the name leaf above.
        inner = _java_receiver_chain(owner, source, depth + 1)
        if inner is None:
            return None
        return ["field", _read_text(field, source), inner]
    if t == "method_invocation":
        name_node = node.child_by_field_name("name")
        if name_node is None:
            return None
        receiver = node.child_by_field_name("object")
        inner = None
        if receiver is not None:
            inner = _java_receiver_chain(receiver, source, depth + 1)
            if inner is None:
                return None
        # The argument count tells overloads apart when the resolver types
        # the next step from this call's declared return type (#5251).
        return ["call", _read_text(name_node, source), inner, _java_argc(node)]
    return None


def _java_member_receiver(receiver, source: bytes) -> tuple[str | None, bool, list | None]:
    """``(name, is_this_field, chain)`` of a Java member call's receiver: a plain
    name, `this`, `super` or `this.field`, else the chain that types it."""
    if receiver.type in ("identifier", "type_identifier"):
        return _read_text(receiver, source), False, None
    if receiver.type in ("this", "super"):
        return receiver.type, False, None
    if receiver.type == "field_access":
        owner = receiver.child_by_field_name("object")
        field = receiver.child_by_field_name("field")
        if owner is not None and owner.type == "this" and field is not None:
            return f"this.{_read_text(field, source)}", True, None
    # `Service.INSTANCE.get()` — typed from the static field, not as a bare `get()`.
    return None, False, _java_receiver_chain(receiver, source)


def _java_method_reference(node, source: bytes) -> tuple | None:
    """``(receiver node, method name)`` of `svc::run`, or None for `Type::new`."""
    parts = [c for c in node.named_children if c.type not in ("line_comment", "block_comment")]
    if len(parts) < 2 or parts[-1].type != "identifier":
        return None
    receiver = parts[0]
    if receiver.type == "generic_type":  # `Box<String>::get` names a method of `Box`
        receiver = receiver.named_children[0]
    return receiver, _read_text(parts[-1], source)


def _java_dotted_name(node, source: bytes) -> str | None:
    """`demo.Svc` when a `field_access` is only names, which a type can also be."""
    parts: list[str] = []
    while node.type == "field_access":
        owner, field = node.child_by_field_name("object"), node.child_by_field_name("field")
        if owner is None or field is None or field.type != "identifier":
            return None
        parts.append(_read_text(field, source))
        node = owner
    if not parts or node.type != "identifier":
        return None
    return ".".join([_read_text(node, source), *reversed(parts)])


class _JavaNameUnion:
    """Names bound by either of two sets, read in place instead of copied."""

    __slots__ = ("first", "second")

    def __init__(self, first, second) -> None:
        self.first = first
        self.second = second

    def __contains__(self, name: object) -> bool:
        return name in self.first or name in self.second


class _JavaFieldNames:
    """The field names a Java receiver can be: a class's fields minus the
    scope's own names, read in place instead of copied for every call."""

    __slots__ = ("fields", "shadowed")

    def __init__(self, fields: dict, shadowed: frozenset[str]) -> None:
        self.fields = fields
        self.shadowed = shadowed

    def __contains__(self, name: object) -> bool:
        return name in self.fields and name not in self.shadowed


def _java_type_chain_leaf(
    chain: list,
    receiver_types: dict,
    bound_names: set[str] | _JavaNameUnion | None = None,
    field_names: set[str] | _JavaFieldNames | None = None,
) -> list | None:
    """Replace the ["name", x] leaf of a receiver chain with x's declared type
    (["type", T]); a capitalized name nothing declares is a type itself
    (`Foo.create().run()`), as for a plain receiver. A ["field", name, owner]
    is kept only when that owner is such a class name: a local, parameter, or
    field that shadows it is not the class (`AuditLog Service; Service.INSTANCE`).
    Fields stay ["field_type", name] so their type is resolved in the declaring
    class's context. None when x is an untyped local."""
    bound = bound_names or set()
    if chain[0] == "call":
        if chain[2] is None:
            return chain
        inner = _java_type_chain_leaf(chain[2], receiver_types, bound, field_names)
        return ["call", chain[1], inner, *chain[3:]] if inner else None
    if chain[0] == "field":
        owner = chain[2]
        if not owner or owner[0] != "name":
            return None
        name = owner[1]
        if not name or name in receiver_types or name in bound or not name[:1].isupper():
            return None
        return ["field", chain[1], ["type", name]]
    if chain[0] == "name":
        name = chain[1]
        if (
            name in (field_names or ())
            or name.startswith("this.")
            or (name not in bound and name not in receiver_types and not name[:1].isupper())
        ):
            return ["field_type", name.removeprefix("this.")]
        declared = receiver_types.get(name)
        if declared:
            return ["type", declared]
        return ["type", chain[1]] if chain[1][:1].isupper() else None
    return chain


def _java_declarator_names(declaration_node, source: bytes) -> list[str]:
    names: list[str] = []
    for child in declaration_node.children:
        if child.type != "variable_declarator":
            continue
        name_node = child.child_by_field_name("name")
        if name_node is not None:
            name = _read_text(name_node, source)
            if name:
                names.append(name)
    return names


_JAVA_NAMED_BINDINGS = frozenset({
    "formal_parameter", "variable_declarator", "enhanced_for_statement",
    "resource", "catch_formal_parameter", "instanceof_expression",
})
_JAVA_LISTED_BINDINGS = frozenset({
    "inferred_parameters", "record_pattern_component", "type_pattern",
})


_JAVA_CALLABLE_DECLARATIONS = frozenset({
    "method_declaration", "constructor_declaration", "compact_constructor_declaration",
})


# What walk_calls leaves to a body of its own (the Java config's
# function_boundary_types). A compact constructor is not one: walk_calls walks
# it as part of the code around it, so its names belong to that scope.
_JAVA_WALK_BOUNDARIES = frozenset({"method_declaration", "constructor_declaration"})


def _java_scope_parts(scope_node):
    """``(parameters, body)`` of a Java method scope. A field initializer value
    or an initializer block is its own body and has no parameters."""
    if scope_node.type in _JAVA_CALLABLE_DECLARATIONS:
        return scope_node.child_by_field_name("parameters"), scope_node.child_by_field_name("body")
    return None, scope_node


def _java_in_anonymous_class(member_node) -> bool:
    """True for a member of an anonymous class body (`new Runnable() { ... }`).
    The code that creates the object already walks that body for calls, so its
    field values and `{ }` blocks are not initializers of their own."""
    body = member_node.parent
    return (body is not None and body.type == "class_body"
            and body.parent is not None and body.parent.type == "object_creation_expression")


def _java_bound_names(method_node, source: bytes) -> set[str]:
    """Every name a Java method binds for its whole body, typed or not:
    parameters, locals (`var` too), catch, for-each, resource and pattern
    variables.

    A receiver outside this set and the class's own fields can only be a field
    the class inherits (or one of an enclosing class), never a local. A method
    or constructor of an anonymous or local class declared inside is walked as
    a scope of its own: its parameters and locals are not in scope here. A
    lambda's parameters and a nested type body's fields are in scope only
    inside that lambda or body; walk_calls adds them there
    (`_java_subtree_names`)."""
    names: set[str] = set()
    stack = list(_java_scope_parts(method_node))
    while stack:
        node = stack.pop()
        if node is None or node.type in _JAVA_WALK_BOUNDARIES:
            continue
        if node.type == "lambda_expression":
            stack.append(node.child_by_field_name("body"))
            continue
        if node.type in ("field_declaration", "constant_declaration"):
            stack.extend(declarator.child_by_field_name("value")
                         for declarator in node.children_by_field_name("declarator"))
            continue
        names.update(_java_binding_names_at(node, source))
        stack.extend(node.children)
    return names


def _java_binding_names_at(node, source: bytes) -> list[str]:
    """The names one Java node itself binds (not its descendants)."""
    if node.type in _JAVA_NAMED_BINDINGS:
        name_node = node.child_by_field_name("name")
        if name_node is not None and name_node.type == "identifier":
            return [_read_text(name_node, source)]
    elif node.type in _JAVA_LISTED_BINDINGS:
        return [_read_text(c, source) for c in node.children if c.type == "identifier"]
    return []


# The bodies whose members a nested type declares: an anonymous or local
# class, record, enum or interface walked in place keeps its fields here.
_JAVA_TYPE_BODIES = frozenset({
    "class_body", "interface_body", "enum_body_declarations", "annotation_type_body",
})


def _java_subtree_names(node, source: bytes) -> frozenset[str]:
    """Names in scope only inside ``node``: a lambda's parameters, or the
    fields of a type body (an anonymous or local type walked in place)."""
    if node.type == "lambda_expression":
        params = node.child_by_field_name("parameters")
        if params is None:
            return frozenset()
        if params.type == "identifier":
            return frozenset({_read_text(params, source)})
        found: set[str] = set()
        stack = [params]
        while stack:
            current = stack.pop()
            found.update(_java_binding_names_at(current, source))
            stack.extend(current.children)
        return frozenset(found)
    if node.type in _JAVA_TYPE_BODIES:
        return frozenset(name for member in node.children
                         if member.type in ("field_declaration", "constant_declaration")
                         for name in _java_declarator_names(member, source))
    return frozenset()


def _java_lambda_parameters(
    lambda_node,
    source: bytes,
) -> list[tuple[str, str | None]]:
    parameters = lambda_node.child_by_field_name("parameters")
    if parameters is None:
        return []
    if parameters.type == "identifier":
        return [(_read_text(parameters, source), None)]
    if parameters.type == "inferred_parameters":
        return [
            (_read_text(child, source), None)
            for child in parameters.children
            if child.type == "identifier"
        ]
    bindings: list[tuple[str, str | None]] = []
    for parameter in parameters.children:
        if parameter.type not in ("formal_parameter", "spread_parameter"):
            continue
        name_node = parameter.child_by_field_name("name")
        if name_node is not None:
            bindings.append((
                _read_text(name_node, source),
                _java_receiver_type_name(
                    parameter.child_by_field_name("type"), source
                ),
            ))
    return bindings


def _java_method_receiver_types(
    method_node,
    source: bytes,
    field_types: dict[str, str],
    fields_only: dict[str, str] | None = None,
) -> dict[str, str]:
    """Build the receiver type table visible to one Java method.

    Current-class fields are the base scope, and parameters shadow them for the
    full method. Conflicting local declarations are omitted because raw call
    facts do not retain lexical scope. ``fields_only``, the table built from
    ``field_types`` alone, is returned as is when the scope binds nothing, so
    a class's many field initializers share one table instead of a copy each.
    """
    method_types: dict[str, str] = {}
    ambiguous: set[str] = set()

    def bind(name: str, type_name: str | None) -> None:
        if not name or not type_name or name in ambiguous:
            return
        previous = method_types.get(name)
        if previous is not None and previous != type_name:
            method_types.pop(name, None)
            ambiguous.add(name)
        else:
            method_types[name] = type_name

    params, body = _java_scope_parts(method_node)
    if params is not None:
        for param in params.children:
            if param.type not in ("formal_parameter", "spread_parameter"):
                continue
            type_name = _java_receiver_type_name(
                param.child_by_field_name("type"), source
            )
            name_node = param.child_by_field_name("name")
            if name_node is not None:
                names = [_read_text(name_node, source)]
            else:  # `Svc... svc` names itself in a declarator
                # An array: none of its type's methods can be called on it.
                names, type_name = _java_declarator_names(param, source), None
            for name in names:
                if type_name is None:
                    # `String svc`, `int svc`, `T svc`: no project type, but it
                    # still hides the field, whose type must not stand in.
                    ambiguous.add(name)
                else:
                    bind(name, type_name)

    if body is None:
        stack = []
    elif method_node.type in _JAVA_CALLABLE_DECLARATIONS:
        stack = list(body.children)
    else:  # an initializer: the value itself may be a lambda
        stack = [body]
    while stack:
        node = stack.pop()
        if node.type in (
            "class_declaration",
            "class_body",
            "interface_declaration",
            "record_declaration",
            "enum_declaration",
            "annotation_type_declaration",
        ):
            continue
        if node.type == "lambda_expression":
            # Raw calls are method-scoped, so a lambda-local binding cannot be
            # distinguished from an enclosing binding with the same name.
            for name, type_name in _java_lambda_parameters(node, source):
                if type_name is None or field_types.get(name) not in (None, type_name):
                    method_types.pop(name, None)
                    ambiguous.add(name)
                else:
                    bind(name, type_name)
        if node.type == "local_variable_declaration":
            type_name = _java_receiver_type_name(
                node.child_by_field_name("type"), source
            )
            for name in _java_declarator_names(node, source):
                if field_types.get(name) not in (None, type_name):
                    method_types.pop(name, None)
                    ambiguous.add(name)
                else:
                    bind(name, type_name)
        stack.extend(node.children)

    if fields_only is not None and not method_types and not ambiguous:
        return fields_only
    table = dict(field_types)
    table.update(method_types)
    for name in ambiguous:
        table.pop(name, None)
    table.update({f"this.{name}": type_name for name, type_name in field_types.items()})
    return table


def _java_local_type_refs(
    method_node,
    source: bytes,
) -> list[tuple[str, str, int]]:
    """``(name, role, line)`` for Java local declaration types.

    Covers ordinary locals, enhanced-for variables, try-with-resources
    resources, and catch formal parameters (including multi-catch). A lambda
    has no method node of its own, so locals declared in a lambda body are
    credited to the enclosing method. Locals in a nested or anonymous type's
    methods are left to those methods, which are walked as scopes of their
    own.
    """
    body = method_node.child_by_field_name("body")
    if body is None:
        return []
    refs: list[tuple[str, str, int]] = []
    stack = list(reversed(body.children))
    while stack:
        node = stack.pop()
        if node.type in (
            "method_declaration",
            "constructor_declaration",
            "compact_constructor_declaration",
            "class_declaration",
            "interface_declaration",
            "record_declaration",
            "enum_declaration",
            "annotation_type_declaration",
            "class_body",
            "interface_body",
            "enum_body_declarations",
            "annotation_type_body",
        ):
            continue
        if node.type in (
            "local_variable_declaration",
            "enhanced_for_statement",
            "resource",
            "catch_formal_parameter",
        ):
            if node.type == "catch_formal_parameter":
                # Multi-catch types sit under catch_type rather than a
                # `type` field; collecting from it yields one ref per
                # alternative.
                type_node = next(
                    (child for child in node.children
                     if child.type == "catch_type"),
                    None,
                )
            else:
                # An existing-variable resource (`try (existing)`) has no
                # type field and declares nothing new.
                type_node = node.child_by_field_name("type")
            if type_node is not None:
                declared: list[tuple[str, str]] = []
                # `var` is an inferred type, not a reference to a type named
                # var; type parameters in scope are likewise not references.
                skip = _java_type_parameters_in_scope(type_node, source) | {"var"}
                _java_collect_type_refs(type_node, source, False, declared, skip)
                line = node.start_point[0] + 1
                refs.extend((name, role, line) for name, role in declared)
        stack.extend(reversed(node.children))
    return refs


def _java_has_modifier(declaration_node, modifier: str) -> bool:
    """True when a Java declaration's `modifiers` child contains `modifier`
    (`static`, `final`, ...). Those keywords are unnamed nodes."""
    for child in declaration_node.children:
        if child.type == "modifiers":
            return any(mod.type == modifier for mod in child.children)
    return False


def _java_annotation_nodes(declaration_node) -> list:
    """Return annotations from a Java declaration's `modifiers` child."""
    modifiers = None
    for child in declaration_node.children:
        if child.type == "modifiers":
            modifiers = child
            break
    if modifiers is None:
        return []
    return [
        child
        for child in modifiers.children
        if child.type in ("marker_annotation", "annotation")
    ]


def _java_annotation_names(declaration_node, source: bytes) -> list[tuple[str, str]]:
    """Collect ``(simple, raw)`` annotation names from a Java declaration's
    `modifiers` child. ``raw`` keeps the dotted qualifier of an inline-qualified
    annotation (``@org.pkg.Foo``); it equals ``simple`` when unqualified."""
    names: list[tuple[str, str]] = []
    for anno in _java_annotation_nodes(declaration_node):
        name_node = anno.child_by_field_name("name")
        if name_node is None:
            for sub in anno.children:
                if sub.type in ("identifier", "scoped_identifier", "type_identifier"):
                    name_node = sub
                    break
        if name_node is not None:
            raw = _read_text(name_node, source)
            text = raw.rsplit(".", 1)[-1]
            if text:
                names.append((text, raw))
    return names


def _java_annotation_class_literal_refs(
    declaration_node,
    source: bytes,
) -> list[str]:
    """Collect Java type names used as class literals in annotation arguments."""
    names: list[str] = []
    for anno in _java_annotation_nodes(declaration_node):
        arguments = anno.child_by_field_name("arguments")
        if arguments is None:
            continue
        stack = [arguments]
        while stack:
            current = stack.pop()
            if current.type == "class_literal":
                type_node = next(
                    (child for child in current.children if child.is_named),
                    None,
                )
                refs: list[tuple[str, str]] = []
                _java_collect_type_refs(
                    type_node, source, False, refs, preserve_qualified=True
                )
                names.extend(name for name, _role in refs)
                continue
            stack.extend(child for child in current.children if child.is_named)
    return names


def _php_name_text(node, source: bytes) -> str | None:
    """Return the unqualified name text from a PHP `name`/`qualified_name` node."""
    if node is None:
        return None
    return _read_text(node, source).rsplit("\\", 1)[-1] or None

def _php_collect_type_refs(node, source: bytes, generic: bool, out: list[tuple[str, str]],
                           raws: list[str] | None = None) -> None:
    """Walk a PHP type expression; append (name, role) tuples.

    ``raws``, when given, receives the name as written (``\\App\\Models\\X``) in step
    with ``out``, so the corpus-level resolver can apply PHP name resolution to it
    instead of the namespace-stripped bare name.
    """
    if node is None:
        return
    t = node.type
    if t == "primitive_type":
        return
    if t == "named_type":
        for c in node.children:
            if c.type in ("name", "qualified_name"):
                text = _php_name_text(c, source)
                if text:
                    out.append((text, "generic_arg" if generic else "type"))
                    if raws is not None:
                        raws.append(_read_text(c, source).strip())
                return
        return
    if t in ("name", "qualified_name"):
        text = _php_name_text(node, source)
        if text:
            out.append((text, "generic_arg" if generic else "type"))
            if raws is not None:
                raws.append(_read_text(node, source).strip())
        return
    if t in ("nullable_type", "union_type", "intersection_type", "optional_type"):
        for c in node.children:
            if c.is_named:
                _php_collect_type_refs(c, source, generic, out, raws)
        return
    if node.is_named:
        for c in node.children:
            if c.is_named:
                _php_collect_type_refs(c, source, generic, out, raws)

def _php_declared_type_name(node, source: bytes) -> str | None:
    """The single class name a PHP type annotation names, or None.

    Only `Greeter` and `?Greeter` qualify: a union, an intersection or a primitive names
    no one class, and binding a receiver to the first arm of `A|B` would be a guess.
    """
    if node is None:
        return None
    if node.type == "optional_type":
        node = next((c for c in node.children if c.is_named), None)
        if node is None:
            return None
    if node.type != "named_type":
        return None
    return next((_php_name_text(c, source) for c in node.children
                 if c.type in ("name", "qualified_name")), None)


def _php_variable_text(node, source: bytes) -> str | None:
    """The bare name a PHP `variable_name` binds: `$greeter` -> `greeter`."""
    if node is None or node.type != "variable_name":
        return None
    return next((_read_text(c, source) for c in node.children if c.type == "name"), None)


def _php_first_declared_type(node, source: bytes) -> str | None:
    """The first single-class type annotation among ``node``'s direct children."""
    return next((name for name in (_php_declared_type_name(c, source) for c in node.children)
                 if name), None)


_PHP_CALLABLE_TYPES = frozenset({
    "function_definition", "method_declaration", "anonymous_function", "arrow_function",
})
_PHP_CLASS_SCOPE_TYPES = frozenset({
    "class_declaration", "trait_declaration", "enum_declaration",
    "interface_declaration", "anonymous_class",
})
_PHP_MEMBER_CALL_TYPES = ("member_call_expression", "nullsafe_member_call_expression")


# An untyped property is typed from its class's own assignments only where no
# code outside that class body can write it: `public` can be written anywhere, and
# `protected` by any parent or subclass, in files this one never sees.
_PHP_ASSIGN_TYPED_VISIBILITY = frozenset({"private"})


class _PhpScope:
    """One PHP variable scope: a function, method, closure, arrow fn or the file."""
    __slots__ = ("kind", "parent", "vars", "params", "uses", "ref_uses")

    def __init__(self, kind: str, parent: "_PhpScope | None") -> None:
        self.kind, self.parent = kind, parent
        self.vars: dict[str, str | None] = {}
        self.params: set[str] = set()
        self.uses: set[str] = set()
        self.ref_uses: set[str] = set()


class _PhpClassProps:
    """A class's property types: declared ones, else what its own methods assign."""
    __slots__ = ("declared", "untyped", "assigned", "closed")

    def __init__(self, closed: bool) -> None:
        self.declared: dict[str, str | None] = {}
        # Untyped, non-static properties declared here that only this class body can write.
        self.untyped: set[str] = set()
        # (property, `new` class or None, variable name or None, scope of the write)
        self.assigned: list[tuple[str, str | None, str | None, "_PhpScope"]] = []
        # A trait, or a class using one: trait code writes properties unseen here.
        self.closed = closed


def _php_bind(table: dict[str, str | None], name: str | None, type_name: str | None) -> None:
    # Two different bindings of one name make it untyped: fail closed.
    if not name or name == "this":
        return
    if name in table and table[name] != type_name:
        table[name] = None
    else:
        table.setdefault(name, type_name)


def _php_new_class_name(node, source: bytes) -> str | None:
    """`Foo` for `new Foo(...)`; None for `new self`, `new $cls`, `new class {}`."""
    if node is None or node.type != "object_creation_expression":
        return None
    for c in node.children:
        if c.type in ("name", "qualified_name"):
            text = _php_name_text(c, source)
            return None if not text or text.lower() in ("self", "static", "parent") else text
        if c.type == "anonymous_class":
            return None
    return None


def _php_property_name(node, source: bytes) -> tuple[str, bool] | None:
    """``(p, is $this)`` for `$x->p` / `$x?->p`; None for anything else (`$x->{$p}`)."""
    if node is None or node.type not in ("member_access_expression", "nullsafe_member_access_expression"):
        return None
    inner, field = node.child_by_field_name("object"), node.child_by_field_name("name")
    if field is None or field.type != "name":
        return None
    return _read_text(field, source), (
        inner is not None and inner.type == "variable_name"
        and _php_variable_text(inner, source) == "this")


def _php_receiver_types_at_calls(root, source: bytes) -> dict[int, tuple[str, str | None]]:
    """``call start byte -> (receiver name, declared type or None)``, scoped like PHP.

    A per-file table keyed by bare name typed a name by its first binding
    anywhere in the file, so `a(Foo $g)` typed the `$g` of `b(Other $g)`, and a
    parameter named like a property typed `$this->prop`. Here a `$var` receiver
    is typed only by the bindings of its own function (parameters, `$v = new
    T()`). An arrow fn also sees its parent's variables and a closure the ones
    its `use` clause lists; a write inside either still counts against the
    imported type, and a `use (&$v)` write counts in the parent too.

    A `$this->prop` receiver is typed by the enclosing class's property
    declaration or promoted constructor parameter. An untyped `private`
    property declared in that class is typed by what the class body
    assigns to it (`$this->p = new T()`, or `$this->p = $v` with `$v` typed in
    that function), unless the class is a trait or uses one, or the file writes
    it any other way (`$other->p = ...`, a destructuring or foreach target,
    `&$this->p`, a call argument the callee may take by reference) or writes any
    property by a computed name (`$this->$k = $v`).

    A name bound to two types, or to anything but `new T()` (a call result, a
    foreach value, a catch, a destructuring, `global`, `static`, `.=`, `=&`), is
    untyped. Flow-insensitive by design: one answer for every call in the scope.
    """
    out: dict[int, tuple[str, str | None]] = {}
    pending: list[tuple[int, str, str, _PhpScope, _PhpClassProps | None]] = []
    closures: list[_PhpScope] = []
    # Property names the file writes other than by `$this->p = ...` in a class body,
    # and whether it writes a property by a computed name (`$this->$k = $v`).
    foreign_writes: set[str] = set()
    dynamic_write = False

    def untype_targets(node, scope: _PhpScope) -> None:
        # Everything a destructuring or foreach target writes is untyped.
        walk = [node]
        while walk:
            w = walk.pop()
            if w.type == "variable_name":
                _php_bind(scope.vars, _php_variable_text(w, source), None)
                continue
            prop = _php_property_name(w, source)
            if prop:
                foreign_writes.add(prop[0])
            walk.extend(w.named_children)

    def write(left, right, props: _PhpClassProps | None, scope: _PhpScope, plain: bool) -> None:
        nonlocal dynamic_write
        if left is None:
            return
        if left.type == "variable_name":
            _php_bind(scope.vars, _php_variable_text(left, source),
                      _php_new_class_name(right, source) if plain else None)
        elif left.type in ("list_literal", "array_creation_expression"):
            untype_targets(left, scope)
        else:
            prop = _php_property_name(left, source)
            if prop is None:
                if left.type in ("member_access_expression", "nullsafe_member_access_expression"):
                    dynamic_write = True
                return
            if not prop[1] or props is None or not plain:
                foreign_writes.add(prop[0])
            else:
                props.assigned.append((
                    prop[0], _php_new_class_name(right, source),
                    _php_variable_text(right, source) if right is not None
                    and right.type == "variable_name" else None, scope))

    file_scope = _PhpScope("file", None)
    stack: list[tuple[object, _PhpScope, _PhpClassProps | None]] = [(root, file_scope, None)]
    while stack:
        n, scope, props = stack.pop()
        t = n.type  # type: ignore[attr-defined]
        if t in _PHP_CLASS_SCOPE_TYPES:
            body = next((c for c in n.named_children if c.type == "declaration_list"), None)  # type: ignore[attr-defined]
            uses_trait = body is not None and any(c.type == "use_declaration" for c in body.named_children)
            outer_props = props
            props = _PhpClassProps(closed=t == "trait_declaration" or uses_trait)
            # `new class($this->p)`: the arguments run in the enclosing method.
            stack.extend((c, scope, outer_props if c.type == "arguments" else props)
                         for c in reversed(n.named_children))  # type: ignore[attr-defined]
            continue
        if t in _PHP_CALLABLE_TYPES:
            kind = {"arrow_function": "arrow", "anonymous_function": "closure"}.get(t, "function")
            # A named function or method sees nothing of the code around it.
            scope = _PhpScope(kind, scope if kind != "function" else None)
            if kind == "closure":
                closures.append(scope)
            for c in n.children:  # type: ignore[attr-defined]
                if c.type == "formal_parameters":
                    for param in c.children:
                        name = next((_php_variable_text(v, source) for v in param.children
                                     if v.type == "variable_name"), None)
                        if not name:
                            continue
                        # A variadic `Foo ...$xs` is an array: a parameter, never typed.
                        scope.params.add(name)
                        if param.type in ("simple_parameter", "property_promotion_parameter"):
                            type_name = _php_first_declared_type(param, source)
                            _php_bind(scope.vars, name, type_name)
                            if param.type == "property_promotion_parameter" and props is not None:
                                _php_bind(props.declared, name, type_name)
                elif c.type == "anonymous_function_use_clause":
                    for v in c.children:
                        target = v if v.type == "variable_name" else next(
                            (x for x in v.children if x.type == "variable_name"), None)
                        name = _php_variable_text(target, source)
                        if name:
                            scope.uses.add(name)
                            if v.type == "by_ref":
                                scope.ref_uses.add(name)
        elif t == "property_declaration" and props is not None:
            type_name = _php_first_declared_type(n, source)
            modifiers = {c.type: _read_text(c, source) for c in n.children}  # type: ignore[attr-defined]
            visibility = modifiers.get("visibility_modifier", "public")
            for element in n.children:  # type: ignore[attr-defined]
                if element.type != "property_element":
                    continue
                name = next((_php_variable_text(c, source) for c in element.children
                             if c.type == "variable_name"), None)
                if type_name:
                    _php_bind(props.declared, name, type_name)
                elif name and visibility in _PHP_ASSIGN_TYPED_VISIBILITY and "static_modifier" not in modifiers:
                    props.untyped.add(name)
        elif t == "assignment_expression":
            write(n.child_by_field_name("left"), n.child_by_field_name("right"), props, scope, True)  # type: ignore[attr-defined]
        elif t in ("augmented_assignment_expression", "reference_assignment_expression"):
            write(n.child_by_field_name("left"), None, props, scope, False)  # type: ignore[attr-defined]
            if t == "reference_assignment_expression":
                # `$r = &$this->p`: every later write to `$r` writes `p`.
                untype_targets(n.child_by_field_name("right"), scope)  # type: ignore[attr-defined]
        elif t in ("by_ref", "argument"):
            # `&$this->p` (`[&$this->p] = ...`, `foreach (... as &$this->p)`), and
            # `fill($this->p)`: the callee may take it by reference (`fill(&$x)`)
            # and the signature is usually in another file.
            for c in n.named_children:  # type: ignore[attr-defined]
                while c.type == "parenthesized_expression" and c.named_children:
                    c = c.named_children[0]  # `fill(($this->p))` still passes it by reference
                prop = _php_property_name(c, source)
                if prop:
                    foreign_writes.add(prop[0])
        elif t == "foreach_statement":
            after_as = False
            for c in n.children:  # type: ignore[attr-defined]
                if c.type == "as":
                    after_as = True
                elif c.type == ")":
                    break
                elif after_as and c.is_named:
                    untype_targets(c, scope)
        elif t in ("catch_clause", "global_declaration", "static_variable_declaration"):
            for c in n.children:  # type: ignore[attr-defined]
                if c.type == "variable_name":
                    _php_bind(scope.vars, _php_variable_text(c, source), None)
        elif t in _PHP_MEMBER_CALL_TYPES:
            obj = n.child_by_field_name("object")  # type: ignore[attr-defined]
            start = n.start_byte  # type: ignore[attr-defined]
            if obj is not None and obj.type == "variable_name":
                name = _php_variable_text(obj, source)
                if name and name != "this":
                    pending.append((start, "var", name, scope, props))
            else:
                prop = _php_property_name(obj, source)
                if prop and prop[1]:
                    pending.append((start, "prop", prop[0], scope, props))
        stack.extend((c, scope, props) for c in reversed(n.named_children))  # type: ignore[attr-defined]

    # A `use (&$v)` closure writes the parent's `$v`: innermost first, so a
    # write two closures deep reaches every scope that shares the variable.
    for closure in reversed(closures):
        for name in closure.ref_uses:
            if name in closure.vars and closure.parent is not None:
                _php_bind(closure.parent.vars, name, closure.vars[name])

    def var_type(scope: _PhpScope | None, name: str) -> str | None:
        if scope is None:
            return None
        inherits = name not in scope.params and (
            scope.kind == "arrow" or (scope.kind == "closure" and name in scope.uses))
        if not inherits:
            return scope.vars.get(name)
        outer = var_type(scope.parent, name)
        if name not in scope.vars:
            return outer
        return outer if scope.vars[name] == outer else None

    prop_types: dict[int, dict[str, str | None]] = {}

    def prop_type(props: _PhpClassProps | None, name: str) -> str | None:
        if props is None:
            return None
        if name in props.declared:
            return props.declared[name]
        if props.closed or name not in props.untyped or name in foreign_writes or dynamic_write:
            return None
        table = prop_types.get(id(props))
        if table is None:
            table = {}
            for prop, new_class, var, scope in props.assigned:
                _php_bind(table, prop, new_class or (var_type(scope, var) if var else None))
            prop_types[id(props)] = table
        return table.get(name)

    for start, kind, name, scope, props in pending:
        out[start] = (name, prop_type(props, name) if kind == "prop" else var_type(scope, name))
    return out


def _php_method_return_type_node(method_node):
    """Return the named_type/primitive_type node sitting after formal_parameters."""
    saw_params = False
    for c in method_node.children:
        if c.type == "formal_parameters":
            saw_params = True
            continue
        if saw_params and c.is_named and c.type not in ("compound_statement",):
            if c.type in ("named_type", "primitive_type", "nullable_type",
                          "union_type", "intersection_type", "optional_type"):
                return c
    return None

# Kotlin stdlib scalar/collection/core types that appear constantly as type
# annotations but carry no useful semantic meaning as graph nodes (mirrors
# _JAVA_BUILTIN_TYPES / _PYTHON_ANNOTATION_NOISE / _GO_PREDECLARED_TYPES).
# Kotlin compiles to the JVM and freely references java.* types too, so this
# is combined with _JAVA_BUILTIN_TYPES at the call site rather than duplicated.
_KOTLIN_BUILTIN_TYPES = frozenset({
    # kotlin — scalars & core
    "Any", "Unit", "Nothing", "Boolean", "Byte", "Short", "Int", "Long",
    "Float", "Double", "Char", "String", "CharSequence", "Number",
    "Comparable", "Enum", "Annotation", "Pair", "Triple", "Lazy",
    "Function",
    # kotlin — throwables
    "Throwable", "Exception", "RuntimeException", "Error",
    "IllegalArgumentException", "IllegalStateException", "NullPointerException",
    "IndexOutOfBoundsException", "ClassCastException", "NumberFormatException",
    "ArithmeticException", "UnsupportedOperationException",
    "NoSuchElementException", "ConcurrentModificationException",
    "StackOverflowError", "OutOfMemoryError", "AssertionError",
    "InterruptedException",
    # kotlin.collections
    "Array", "List", "MutableList", "ArrayList", "Set", "MutableSet",
    "HashSet", "LinkedHashSet", "Map", "MutableMap", "HashMap",
    "LinkedHashMap", "Collection", "MutableCollection", "Iterable",
    "MutableIterable", "Iterator", "MutableIterator", "ListIterator",
    "MutableListIterator", "Sequence", "Comparator",
    # kotlin.text
    "Regex", "MatchResult", "StringBuilder",
})

def _kotlin_user_type_name(user_type_node, source: bytes) -> str | None:
    """Return the tail identifier text from a Kotlin user_type node (without generics).

    A qualified supertype like `com.example.Base` lists its segments as flat
    `identifier` children (`com`, `example`, `Base`) separated by `.` tokens, so
    the real type is the LAST segment, not the first — returning the head yielded
    the package root (`com`). Type arguments live in a separate `type_arguments`
    child, so scanning direct children and keeping the last identifier/
    type_identifier segment ignores generics correctly (mirrors the C++ qualified
    base handling, which uses the unqualified tail)."""
    if user_type_node is None:
        return None
    name: str | None = None
    for c in user_type_node.children:
        if c.type in ("type_identifier", "identifier"):
            text = _read_text(c, source)
            if text:
                name = text
        elif c.type == "simple_user_type":
            for sub in c.children:
                if sub.type in ("identifier", "type_identifier"):
                    text = _read_text(sub, source)
                    if text:
                        name = text
                    break
    return name

def _kotlin_annotation_names(declaration_node, source: bytes) -> list[tuple[str, str]]:
    """Collect ``(simple, raw)`` annotation names from a Kotlin declaration's
    `modifiers` child, safely handling `use_site_target` and parameters."""
    names: list[tuple[str, str]] = []
    modifiers = None
    if declaration_node is None:
        return names
    for child in declaration_node.children:
        if child.type == "modifiers":
            modifiers = child
            break
    if modifiers is None:
        return names
    for anno in modifiers.children:
        if anno.type != "annotation":
            continue
        # Support bracketed lists: @[Inject VisibleForTesting]
        for sub in anno.children:
            user_type_node = None
            if sub.type == "user_type":
                user_type_node = sub
            elif sub.type == "constructor_invocation":
                for inner in sub.children:
                    if inner.type == "user_type":
                        user_type_node = inner
                        break
            if user_type_node is not None:
                name = _kotlin_user_type_name(user_type_node, source)
                if name:
                    raw = _read_text(user_type_node, source)
                    names.append((name, raw))
    return names


def _kotlin_annotation_class_literal_refs(
    declaration_node,
    source: bytes,
) -> list[str]:
    """Collect Kotlin type names used as class literals in annotation arguments (e.g. ``Customer::class``)."""
    names: list[str] = []
    if declaration_node is None:
        return names
    modifiers = None
    for child in declaration_node.children:
        if child.type == "modifiers":
            modifiers = child
            break
    if modifiers is None:
        return names
    seen: set[str] = set()
    for anno in modifiers.children:
        if anno.type != "annotation":
            continue
        for sub in anno.children:
            ci = sub if sub.type == "constructor_invocation" else None
            if ci is None:
                continue
            args_node = None
            for c in ci.children:
                if c.type == "value_arguments":
                    args_node = c
                    break
            if args_node is None:
                continue
            stack = [args_node]
            while stack:
                curr = stack.pop()
                if curr.type == "navigation_expression":
                    has_double_colon = False
                    rhs_is_class = False
                    lhs_node = None
                    for ch in curr.children:
                        ch_text = _read_text(ch, source)
                        if ch.type == "::" or ch_text == "::":
                            has_double_colon = True
                        elif has_double_colon and ch.type in ("identifier", "simple_identifier") and ch_text == "class":
                            rhs_is_class = True
                        elif not has_double_colon and ch.is_named:
                            lhs_node = ch
                    if has_double_colon and rhs_is_class and lhs_node is not None:
                        raw = _read_text(lhs_node, source)
                        text = raw.rsplit(".", 1)[-1]
                        if text and text not in seen and text not in _KOTLIN_BUILTIN_TYPES and text not in _JAVA_BUILTIN_TYPES:
                            names.append(text)
                            seen.add(text)
                        continue
                stack.extend(child for child in curr.children if child.is_named)
    return names


def _kotlin_type_parameters_in_scope(node, source: bytes) -> frozenset[str]:
    """Return Kotlin type-parameter names visible from ``node``.

    A `class Box<T>` or `fun <R> map(...)` binds `T`/`R` as local names, not
    corpus symbols. Walking up to every enclosing declaration's `type_parameters`
    list (the use site is `type_arguments`, a different node, so this never
    collects an instantiation argument) collects them for the scope skip set.
    """
    names: set[str] = set()
    scope = node
    while scope is not None:
        for child in scope.children:
            if child.type != "type_parameters":
                continue
            for param in child.children:
                if param.type != "type_parameter":
                    continue
                for sub in param.children:
                    if sub.type in ("identifier", "type_identifier"):
                        name = _read_text(sub, source)
                        if name:
                            names.add(name)
                        break
        scope = scope.parent
    return frozenset(names)


def _kotlin_collect_type_refs(node, source: bytes, generic: bool, out: list[tuple[str, str]],
                              skip: frozenset[str] | None = None) -> None:
    """Walk a Kotlin type expression; append (name, role) tuples.

    Generic type parameters in scope (``skip``) are local bindings, not
    references; emitting one mints a sourceless stub (the bare `t` god node a
    `<T>` class or function would otherwise share corpus-wide).
    """
    if node is None:
        return
    if skip is None:
        skip = _kotlin_type_parameters_in_scope(node, source)
    t = node.type
    if t in ("integral_literal", "boolean_literal"):
        return
    if t == "user_type":
        for c in node.children:
            if c.type in ("identifier", "type_identifier"):
                text = _read_text(c, source)
                if text and text not in _KOTLIN_BUILTIN_TYPES and text not in _JAVA_BUILTIN_TYPES and text not in skip:
                    out.append((text, "generic_arg" if generic else "type"))
                break
            if c.type == "simple_user_type":
                for sub in c.children:
                    if sub.type in ("identifier", "type_identifier"):
                        text = _read_text(sub, source)
                        if text and text not in _KOTLIN_BUILTIN_TYPES and text not in _JAVA_BUILTIN_TYPES and text not in skip:
                            out.append((text, "generic_arg" if generic else "type"))
                        break
                break
        for c in node.children:
            if c.type == "type_arguments":
                for arg in c.children:
                    if arg.type == "type_projection":
                        for sub in arg.children:
                            if sub.is_named:
                                _kotlin_collect_type_refs(sub, source, True, out, skip)
                    elif arg.is_named:
                        _kotlin_collect_type_refs(arg, source, True, out, skip)
        return
    if t in ("identifier", "type_identifier"):
        text = _read_text(node, source)
        if text and text not in _KOTLIN_BUILTIN_TYPES and text not in _JAVA_BUILTIN_TYPES and text not in skip:
            out.append((text, "generic_arg" if generic else "type"))
        return
    if t in ("nullable_type", "parenthesized_type", "type_reference"):
        for c in node.children:
            if c.is_named:
                _kotlin_collect_type_refs(c, source, generic, out, skip)
        return
    if node.is_named:
        for c in node.children:
            if c.is_named:
                _kotlin_collect_type_refs(c, source, generic, out, skip)

def _kotlin_property_type_node(property_node):
    """Find the user_type node within a Kotlin property_declaration."""
    for c in property_node.children:
        if c.type == "variable_declaration":
            for sub in c.children:
                if sub.type in ("user_type", "nullable_type", "type_reference"):
                    return sub
        if c.type in ("user_type", "nullable_type", "type_reference"):
            return c
    return None

def _kotlin_function_return_type_node(func_node):
    """Find the return-type node of a Kotlin function_declaration (the type after `: ` post-params)."""
    saw_params = False
    saw_colon = False
    for c in func_node.children:
        if c.type == "function_value_parameters":
            saw_params = True
            continue
        if saw_params and c.type == ":":
            saw_colon = True
            continue
        if saw_colon:
            if c.is_named:
                return c
    return None

def _swift_declaration_keyword(node) -> str | None:
    """Return the leading kind token for a Swift class_declaration: class/struct/enum/extension/actor."""
    for c in node.children:
        if not c.is_named and c.type in ("class", "struct", "enum", "extension", "actor"):
            return c.type
    return None

_PY_TYPE_ALIAS_ANNOTATIONS = frozenset({
    "TypeAlias", "typing.TypeAlias", "typing_extensions.TypeAlias",
})
_PY_NEW_TYPE_CALLEES = frozenset({"NewType", "typing.NewType", "typing_extensions.NewType"})


def _python_alias_name(stmt, source: bytes) -> str | None:
    """The type name a module-level statement declares as an explicit alias.

    `type Vector = ...` / `type Pair[T] = ...` (PEP 695), `Matrix: TypeAlias = ...`
    and `UserId = NewType("UserId", int)` each declare one. A bare
    `JsonValue = Union[...]` is an alias by convention only and is not one.
    A same-name re-export (`Field: TypeAlias = core.Field`, `type Field =
    core.Field[int]`, or `Field: TypeAlias = Field` after `from core import
    Field`) denotes the original type and declares no new name, so it
    returns None: references keep resolving to the one real `Field`.
    """
    if stmt.type == "type_alias_statement":
        left, right = stmt.child_by_field_name("left"), stmt.child_by_field_name("right")
        name = _read_text(left, source).split("[", 1)[0].strip() if left is not None else ""
    elif stmt.type == "expression_statement" and len(stmt.named_children) == 1:
        assign = stmt.named_children[0]
        left = assign.child_by_field_name("left") if assign.type == "assignment" else None
        if left is None or left.type != "identifier":
            return None
        name, right = _read_text(left, source), assign.child_by_field_name("right")
        annotation = assign.child_by_field_name("type")
        if annotation is None:
            callee = right.child_by_field_name("function") if right is not None and right.type == "call" else None
            # NewType always mints a new type, even under its own name.
            return name if callee is not None and _read_text(callee, source) in _PY_NEW_TYPE_CALLEES else None
        if _read_text(annotation, source).strip() not in _PY_TYPE_ALIAS_ANNOTATIONS:
            return None
    else:
        return None
    if not name.isidentifier():
        return None
    target = _read_text(right, source).split("[", 1)[0].strip() if right is not None else ""
    if target.rsplit(".", 1)[-1] == name:
        return None
    return name


def _python_pre_scan_underscore_collisions(root_node, source: bytes, stem: str) -> dict[str, set[str]]:
    """Pre-scan a Python module for name-only differences that collapse to one node id.

    ``ids.py:make_id`` strips leading/trailing underscores from every part before
    normalizing, so ``_get_connection`` and ``get_connection`` mint the SAME id.
    ``add_node`` then silently drops whichever declaration is walked second — no
    warning, exit 0 — so a public method can be entirely absent from the graph
    while its private-by-convention sibling (or a dunder, which strips the same
    way: ``__x``/``__x__``/``x`` all collapse too) occupies the public name (#3302).

    Returns ``{plain_nid: {raw names that would collide on it}}`` for every
    module-level function, module-level class, and direct method of a
    module-level class — the cases the id-minting code actually distinguishes
    via ``parent_class_nid``. Module-level classes share the functions' scope, so
    ``class Session`` / ``def session()`` and ``class Foo`` / ``class FOO``
    (casefold) collide there too (#2810). Methods are keyed under their class's
    *resolved* id: a salted class mints its methods under the salted id, so
    keying them under the plain one would miss every method collision inside it.
    Deliberately does not recurse into nested classes or nested functions: this
    keeps the scope key trivially exact (matching ``_make_id(stem, class_name)``,
    which only holds because Python never populates ``namespace_stack``) rather
    than replicating the corpus-wide id-computation rules for every nesting shape.
    A collision entirely inside an unhandled nested scope is simply not caught
    here — a strict miss, never a false positive, since the map is only ever
    consulted for a nid this same scan actually computed.
    """
    groups: dict[str, set[str]] = {}

    def _record(plain_nid: str, name: str) -> None:
        groups.setdefault(plain_nid, set()).add(name)

    def _undecorated(node):
        # `@dataclass class X` / `@property def x` wrap the definition in a
        # decorated_definition; the walker mints the wrapped one's id unchanged.
        if node.type == "decorated_definition":
            return node.child_by_field_name("definition") or node
        return node

    classes: list = []  # (class_name, body) for the method pass below
    for child in map(_undecorated, root_node.children):
        alias_name = _python_alias_name(child, source)
        if alias_name:
            _record(_make_id(stem, alias_name), alias_name)
        elif child.type == "function_definition":
            name_node = child.child_by_field_name("name")
            if name_node is not None:
                name = _read_text(name_node, source)
                if name:
                    _record(_make_id(stem, name), name)
        elif child.type == "class_definition":
            class_name_node = child.child_by_field_name("name")
            body = child.child_by_field_name("body")
            if class_name_node is None or body is None:
                continue
            class_name = _read_text(class_name_node, source)
            if not class_name:
                continue
            _record(_make_id(stem, class_name), class_name)
            classes.append((class_name, body))

    module_groups = {nid: names for nid, names in groups.items() if len(names) >= 2}
    for class_name, body in classes:
        class_nid = _underscore_salted_nid(_make_id(stem, class_name), class_name, module_groups)
        for member in map(_undecorated, body.children):
            if member.type != "function_definition":
                continue
            name_node = member.child_by_field_name("name")
            if name_node is None:
                continue
            name = _read_text(name_node, source)
            if name:
                _record(_make_id(class_nid, name), name)

    return {nid: names for nid, names in groups.items() if len(names) >= 2}


def _underscore_salted_nid(plain_nid: str, name: str, groups: dict[str, set[str]],
                           private_prefixes: tuple[str, ...] = ("_",),
                           private_suffixes: tuple[str, ...] = (),
                           leaf=None) -> str:
    """Resolve a declaration's real node id against the collision map.

    Shared by the Python and C# pre-scans (#3302, #4415). A name with no
    leading underscore at all is "public" per PEP 8 convention.
    When a collision group has exactly one public member, that member keeps the
    plain id — cross-file/documentation references overwhelmingly target the
    public name, and keeping it stable means an incremental rebuild that adds or
    removes a private-by-convention sibling re-points nothing. Every other
    member of the group (including the public one when it is NOT unique, e.g.
    `_x`/`__x` colliding with no public member at all) is salted, so the outcome
    never depends on declaration order — mirrors the exported/unexported rule
    the Go extractor uses for its own case-only collision (#2779).
    ``private_prefixes`` widens what counts as non-public: JS/TS also marks
    members private with ``$`` and ``#`` (#4475).
    ``private_suffixes`` does the same for a trailing mark: C++ spells a
    private member ``find_`` as often as ``_find``.
    ``leaf`` maps a name to the part whose spelling decides that (Lua judges
    ``M._load`` by ``_load``).
    """
    names = groups.get(plain_nid)
    if not names or len(names) < 2:
        return plain_nid
    public = [n for n in names
              for part in [leaf(n) if leaf is not None else n]
              if not part.startswith(private_prefixes) and not part.endswith(private_suffixes)]
    if len(public) == 1 and name == public[0]:
        return plain_nid
    salt = hashlib.sha1(name.encode("utf-8"), usedforsecurity=False).hexdigest()[:6]
    return _make_id(plain_nid, salt)


_JS_PRIVATE_MEMBER_PREFIXES = ("_", "$", "#")
_JS_MEMBER_METHOD_TYPES = ("method_definition", "method_signature", "abstract_method_signature")


_JS_SIMPLE_ESCAPES = {
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "v": "\v",
    "0": "\0",
    "'": "'",
    '"': '"',
    "\\": "\\",
}
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


def _ts_unwrap_type(node: Node | None) -> Node | None:
    while node is not None and node.type in ("type_annotation", "parenthesized_type"):
        named = [child for child in node.named_children if not child.is_extra]
        node = named[0] if len(named) == 1 else None
    return node


def _ts_function_property(member: Node) -> bool:
    """Recognize a property with an explicit function type."""
    if member.type != "property_signature":
        return False
    annotation = _ts_unwrap_type(member.child_by_field_name("type"))
    return annotation is not None and annotation.type == "function_type"


def _ts_decode_escape_unit(esc: str) -> str | int | None:
    if not esc.startswith("\\") or len(esc) < 2:
        return None
    body = esc[1:]
    if body in ("\n", "\r", "\r\n", "\u2028", "\u2029"):
        return ""
    if body in _JS_SIMPLE_ESCAPES:
        return _JS_SIMPLE_ESCAPES[body]
    if body.startswith("x"):
        if len(body) != 3 or not all(ch in _HEX_DIGITS for ch in body[1:]):
            return None
        return chr(int(body[1:], 16))
    if body.startswith("u{") and body.endswith("}"):
        hex_digits = body[2:-1]
        if not hex_digits or not all(ch in _HEX_DIGITS for ch in hex_digits):
            return None
        cp = int(hex_digits, 16)
        if cp > 0x10FFFF:
            return None
        if 0xD800 <= cp <= 0xDFFF:
            return cp
        return chr(cp)
    if body.startswith("u"):
        hex_digits = body[1:]
        if len(hex_digits) != 4 or not all(ch in _HEX_DIGITS for ch in hex_digits):
            return None
        cp = int(hex_digits, 16)
        if 0xD800 <= cp <= 0xDFFF:
            return cp
        return chr(cp)
    if body[0].isdigit():
        return None
    if len(body) == 1:
        return body
    return None


def _ts_decode_escape_sequence(esc: str) -> str | None:
    unit = _ts_decode_escape_unit(esc)
    return unit if isinstance(unit, str) else None


def _ts_decode_string_literal(node: Node, source: bytes) -> str | None:
    if node.type != "string" or node.has_error:
        return None
    parts: list[str] = []
    pending_high: int | None = None
    for child in node.named_children:
        if child.is_extra:
            continue
        if child.type == "string_fragment":
            frag = _read_text(child, source)
            if frag:
                if pending_high is not None:
                    return None
                parts.append(frag)
        elif child.type == "escape_sequence":
            unit = _ts_decode_escape_unit(_read_text(child, source))
            if unit is None:
                return None
            if isinstance(unit, int):
                if 0xD800 <= unit <= 0xDBFF:
                    if pending_high is not None:
                        return None
                    pending_high = unit
                else:
                    if pending_high is None:
                        return None
                    cp = 0x10000 + ((pending_high - 0xD800) << 10) + (unit - 0xDC00)
                    parts.append(chr(cp))
                    pending_high = None
            else:
                if unit:
                    if pending_high is not None:
                        return None
                    parts.append(unit)
        else:
            return None
    if pending_high is not None:
        return None
    return "".join(parts) or None


def _ts_lookup_key_name(key_node: Node, source: bytes) -> str | None:
    key = _ts_unwrap_type(key_node)
    if key is None or key.type != "literal_type":
        return None
    named = [child for child in key.named_children if not child.is_extra]
    if len(named) != 1 or named[0].type != "string" or named[0].has_error:
        return None
    return _ts_decode_string_literal(named[0], source)


_TsTypeEnv = dict[str, tuple["Node", dict[str, Any]]]


def _ts_bind_type_arguments(
    decl: Node,
    type_args_node: Node | None,
    caller_env: _TsTypeEnv,
    source: bytes,
) -> _TsTypeEnv | None:
    """Bind supplied type arguments onto a generic TS declaration's type parameters."""
    type_params_node = decl.child_by_field_name("type_parameters")
    if (
        type_params_node is None
        or type_args_node is None
        or type_params_node.has_error
        or type_args_node.has_error
    ):
        return None
    params = [p for p in type_params_node.named_children if p.type == "type_parameter"]
    args = [a for a in type_args_node.named_children if not a.is_extra]
    if not params or not args or len(args) > len(params):
        return None
    bound: _TsTypeEnv = {}
    for i, param in enumerate(params):
        name_node = param.child_by_field_name("name")
        pname = _read_text(name_node, source) if name_node is not None else ""
        if not pname:
            return None
        if i < len(args):
            bound[pname] = (args[i], caller_env)
        else:
            default_node = param.child_by_field_name("value")
            if default_node is None or default_node.has_error:
                return None
            default_children = [c for c in default_node.named_children if not c.is_extra]
            if len(default_children) != 1:
                return None
            # Snapshot earlier bound parameters before inserting pname to avoid self-capture.
            bound[pname] = (default_children[0], dict(bound))
    return bound


def _ts_lookup_member_in_target(
    target: Node,
    key_name: str,
    source: bytes,
    object_literal_type,
    config: LanguageConfig,
    seen: set[int],
    type_env: _TsTypeEnv | None = None,
) -> tuple[bool, tuple[Node, _TsTypeEnv] | None]:
    env: _TsTypeEnv = type_env if type_env is not None else {}
    if target.type == "interface_declaration":
        if target.has_error or len(seen) >= 16 or id(target) in seen:
            return (False, None)
        next_seen = seen | {id(target)}
        body = target.child_by_field_name("body")
        if body is not None:
            found, resolved = _ts_lookup_member_in_target(
                body, key_name, source, object_literal_type, config, next_seen, env,
            )
            if found:
                return (True, resolved)
        inherited_results: list[tuple[Node, _TsTypeEnv] | None] = []
        for child in target.children:
            if child.type != "extends_type_clause":
                continue
            for base_type in child.named_children:
                if base_type.is_extra:
                    continue
                resolved_base = _ts_resolve_indexed_target(
                    base_type, source, object_literal_type, config, next_seen, env,
                )
                if resolved_base is None:
                    continue
                base_node, base_env = resolved_base
                found, resolved = _ts_lookup_member_in_target(
                    base_node, key_name, source, object_literal_type, config, next_seen, base_env,
                )
                if found:
                    inherited_results.append(resolved)
        if not inherited_results:
            return (False, None)
        if any(r is None for r in inherited_results):
            return (True, None)
        if len(inherited_results) == 1:
            return (True, inherited_results[0])
        if all(r is not None and r[0].type in ("method_signature", "function_type") for r in inherited_results):
            return (True, inherited_results[0])
        return (True, None)
    if target.type in ("interface_body", "object_type"):
        if target.has_error:
            return (False, None)
        matches = []
        for m in target.named_children:
            if m.type not in ("method_signature", "property_signature"):
                continue
            ident = m.child_by_field_name("name")
            if ident is None:
                continue
            if ident.type == "property_identifier":
                member_name: str | None = _read_text(ident, source)
            elif ident.type == "string":
                member_name = _ts_decode_string_literal(ident, source)
            else:
                member_name = None
            if member_name == key_name:
                matches.append(m)
        if not matches:
            return (False, None)
        if any(m.type == "property_signature" for m in matches):
            if len(matches) != 1:
                return (True, None)
            return (True, _ts_resolve_indexed_target(
                matches[0].child_by_field_name("type"), source, object_literal_type, config, seen, env,
            ))
        return (True, (matches[0], env))
    return (False, None)


def _ts_resolve_indexed_target(
    type_node: Node | None,
    source: bytes,
    object_literal_type,
    config: LanguageConfig,
    seen: set[int],
    type_env: _TsTypeEnv | None = None,
) -> tuple[Node, _TsTypeEnv] | None:
    env: _TsTypeEnv = type_env if type_env is not None else {}
    node = _ts_unwrap_type(type_node)
    if node is None or node.has_error or len(seen) >= 16 or id(node) in seen:
        return None
    next_seen = seen | {id(node)}
    if node.type == "type_identifier":
        name = _read_text(node, source)
        if name in env:
            arg_node, arg_env = env[name]
            return _ts_resolve_indexed_target(
                arg_node, source, object_literal_type, config, next_seen, arg_env,
            )
        decl = _ts_receiver_type_binding(node, name, source, config)
        if decl is None or decl.child_by_field_name("type_parameters") is not None:
            return None
        if decl.type == "interface_declaration":
            return (decl, {})
        if decl.type == "type_alias_declaration":
            val = decl.child_by_field_name("value")
            body = object_literal_type(val)
            return (body, {}) if body is not None else _ts_resolve_indexed_target(
                val, source, object_literal_type, config, next_seen, {},
            )
        return None
    body = object_literal_type(node)
    if body is not None:
        return (body, env)
    if node.type == "generic_type":
        name_node = node.child_by_field_name("name")
        if name_node is None or name_node.type != "type_identifier":
            return None
        name = _read_text(name_node, source)
        if name in env:
            return None
        decl = _ts_receiver_type_binding(name_node, name, source, config)
        if decl is None:
            return None
        bound_env = _ts_bind_type_arguments(
            decl, node.child_by_field_name("type_arguments"), env, source,
        )
        if bound_env is None:
            return None
        if decl.type == "interface_declaration":
            return (decl, bound_env)
        if decl.type == "type_alias_declaration":
            val = decl.child_by_field_name("value")
            alias_body = object_literal_type(val)
            return (alias_body, bound_env) if alias_body is not None else _ts_resolve_indexed_target(
                val, source, object_literal_type, config, next_seen, bound_env,
            )
        return None
    if node.type in ("interface_body", "function_type"):
        return (node, env)
    if node.type != "lookup_type":
        return None
    parts = [child for child in node.named_children if not child.is_extra]
    if len(parts) != 2:
        return None
    resolved_target = _ts_resolve_indexed_target(
        parts[0], source, object_literal_type, config, next_seen, env,
    )
    key_name = _ts_lookup_key_name(parts[1], source)
    if resolved_target is None or key_name is None:
        return None
    target_node, target_env = resolved_target
    _, resolved = _ts_lookup_member_in_target(
        target_node, key_name, source, object_literal_type, config, next_seen, target_env,
    )
    return resolved


def _ts_indexed_callable_property(
    member: Node, source: bytes, object_literal_type, config: LanguageConfig,
) -> bool:
    """Recognize a property typed via same-file indexed access to a callable member (#5599)."""
    if member.type != "property_signature":
        return False
    type_node = _ts_unwrap_type(member.child_by_field_name("type"))
    if type_node is None or type_node.type != "lookup_type":
        return False
    resolved = _ts_resolve_indexed_target(type_node, source, object_literal_type, config, set())
    return resolved is not None and resolved[0].type in ("method_signature", "function_type")


def _js_member_nid(class_nid: str, member_node, name: str, source: bytes,
                   groups_cache: dict, *, include_function_properties: bool = False,
                   extra_member_predicate=None) -> str:
    """Node id for a JS/TS class member, salted when a sibling collides (#4475).

    ``make_id`` drops ``_``, ``$`` and ``#``, so ``updateHash`` / ``_updateHash``,
    ``close`` / ``#close`` and ``set`` / ``$set`` in one class body mint one id
    and the second declaration vanished. The member names of the enclosing
    class body are grouped by the id they would get (methods, signatures and
    function-valued fields, the members the walk turns into ``.name()`` nodes),
    then ``_underscore_salted_nid`` applies the Python/C# rule: a unique public
    name keeps the plain id, every other colliding name gets a salted one.
    Members that collide with nothing keep their old id. Getter/setter pairs
    and overloads share one name, so they are not a collision.
    """
    body = member_node.parent
    if body is None:
        return _make_id(class_nid, name)
    key = (class_nid, body.start_byte, body.end_byte)
    groups = groups_cache.get(key)
    if groups is None:
        names: dict[str, set[str]] = {}
        for c in body.children:
            if c.type in _JS_MEMBER_METHOD_TYPES or (
                include_function_properties and _ts_function_property(c)
            ) or (extra_member_predicate is not None and extra_member_predicate(c)):
                name_node = c.child_by_field_name("name")
            elif c.type in ("field_definition", "public_field_definition"):
                value = c.child_by_field_name("value")
                if value is None or value.type not in _JS_FUNCTION_VALUE_TYPES:
                    continue
                name_node = c.child_by_field_name("property") or c.child_by_field_name("name")
            else:
                continue
            text = _read_text(name_node, source) if name_node is not None else ""
            if text:
                names.setdefault(_make_id(class_nid, text), set()).add(text)
        groups = {nid: ns for nid, ns in names.items() if len(ns) >= 2}
        groups_cache[key] = groups
    return _underscore_salted_nid(_make_id(class_nid, name), name, groups,
                                  _JS_PRIVATE_MEMBER_PREFIXES)


def _php_member_nid(class_nid: str, member_node, name: str, source: bytes,
                    groups_cache: dict) -> str:
    """Node id for a PHP method, salted when a sibling differs only by ``_``.

    ``make_id`` drops leading/trailing ``_``, so ``_x()`` / ``x()`` in one
    class, trait, interface or enum body minted one id and the second
    declaration vanished, taking its calls with it (#2810). Sibling
    ``method_declaration`` names are grouped by the id they would get and
    ``_underscore_salted_nid`` applies the Python/C#/JS rule: a unique public
    name keeps the plain id, every other colliding name gets a salted one.
    PHP method names are case-insensitive, so names are casefolded first:
    ``Foo()`` / ``foo()`` are one method, never a collision, and the salt does
    not depend on how a name is cased.
    """
    folded = name.casefold()
    body = member_node.parent
    if body is None or body.type not in ("declaration_list", "enum_declaration_list"):
        return _make_id(class_nid, name)
    key = (class_nid, body.start_byte, body.end_byte)
    groups = groups_cache.get(key)
    if groups is None:
        names: dict[str, set[str]] = {}
        for c in body.children:
            if c.type != "method_declaration":
                continue
            name_node = c.child_by_field_name("name")
            text = _read_text(name_node, source) if name_node is not None else ""
            if text:
                names.setdefault(_make_id(class_nid, text), set()).add(text.casefold())
        groups = {nid: ns for nid, ns in names.items() if len(ns) >= 2}
        groups_cache[key] = groups
    return _underscore_salted_nid(_make_id(class_nid, name), folded, groups)


_JAVA_MEMBER_CALLABLE_TYPES = ("method_declaration", "constructor_declaration")


_JAVA_LOMBOK_IMPORT_RE = re.compile(
    rb"^\s*import\s+lombok\s*\.\s*(?:Getter|\*)\s*;", re.MULTILINE
)


def _java_lombok_getter_annotation(declaration_node, source: bytes):
    """The ``@Getter`` annotation on a declaration when it is Lombok's.

    ``@lombok.Getter`` always is; a bare ``@Getter`` only when the file
    imports ``lombok.Getter`` or ``lombok.*``. ``@Getter(AccessLevel.NONE)``
    asks for no getter, so it returns None.
    """
    for anno in _java_annotation_nodes(declaration_node):
        name_node = anno.child_by_field_name("name")
        raw = _read_text(name_node, source) if name_node is not None else ""
        if raw == "Getter" and not _JAVA_LOMBOK_IMPORT_RE.search(source):
            continue
        if raw not in ("Getter", "lombok.Getter"):
            continue
        args = anno.child_by_field_name("arguments")
        if args is not None and re.search(r"\bNONE\b", _read_text(args, source)):
            return None
        return anno
    return None


def _java_lombok_getters(field_node, source: bytes) -> list[str]:
    """Names of the getters Lombok ``@Getter`` writes for a field (#5148).

    A field annotation covers static and instance fields; a class annotation
    covers instance fields only. The name is ``get`` + the capitalised field
    name, or ``is`` for a primitive ``boolean`` (a ``boolean isX`` keeps its
    own name). Lombok skips a getter when the class already declares a
    zero-argument method of that name, ignoring case.
    """
    body = field_node.parent
    owner = body.parent if body is not None else None
    if owner is None:
        return []
    own = _java_lombok_getter_annotation(field_node, source)
    if own is None:
        if any(
            a.child_by_field_name("name") is not None
            and _read_text(a.child_by_field_name("name"), source) in ("Getter", "lombok.Getter")
            for a in _java_annotation_nodes(field_node)
        ):
            return []  # @Getter(AccessLevel.NONE) on the field wins over the class
        if (_java_has_modifier(field_node, "static")
                or _java_lombok_getter_annotation(owner, source) is None):
            return []
    type_node = field_node.child_by_field_name("type")
    is_boolean = type_node is not None and _read_text(type_node, source) == "boolean"
    declared = set()
    for c in body.children:
        if c.type != "method_declaration":
            continue
        params = c.child_by_field_name("parameters")
        name_node = c.child_by_field_name("name")
        if name_node is not None and params is not None and not any(
            p.type in ("formal_parameter", "spread_parameter") for p in params.children
        ):
            declared.add(_read_text(name_node, source).lower())
    names = []
    for field in _java_declarator_names(field_node, source):
        if is_boolean and field.startswith("is") and field[2:3].isupper():
            getter = field
        else:
            getter = ("is" if is_boolean else "get") + field[:1].upper() + field[1:]
        if getter.lower() not in declared:
            names.append(getter)
    return names


def _java_member_nid(class_nid: str, member_node, name: str, source: bytes,
                     groups_cache: dict) -> str:
    """Node id for a Java method or constructor, salted when a sibling collides.

    ``make_id`` drops a leading ``_`` and folds case, so ``_testFoo()`` /
    ``testFoo()``, ``getId()`` / ``getID()`` and a constructor ``HashCode()`` /
    method ``hashCode()`` in one class body minted one id: the second
    declaration vanished and its calls were credited to the survivor. Group
    the methods and constructors of the enclosing body (a class, interface or
    record body, or an enum's ``enum_body_declarations``) by the id they
    would get, then apply ``_underscore_salted_nid``, the Python/C#/Solidity
    rule (#3302, #4415, #5058): a unique public name keeps the plain id, every
    other colliding name is salted. Members that collide with nothing keep
    their old id; overloads share one name, so they are not a collision.
    """
    body = member_node.parent
    if body is None:
        return _make_id(class_nid, name)
    key = (class_nid, body.start_byte, body.end_byte)
    groups = groups_cache.get(key)
    if groups is None:
        names: dict[str, set[str]] = {}
        for c in body.children:
            if c.type not in _JAVA_MEMBER_CALLABLE_TYPES:
                continue
            name_node = c.child_by_field_name("name")
            text = _read_text(name_node, source) if name_node is not None else ""
            if text:
                names.setdefault(_make_id(class_nid, text), set()).add(text)
        groups = {nid: ns for nid, ns in names.items() if len(ns) >= 2}
        groups_cache[key] = groups
    return _underscore_salted_nid(_make_id(class_nid, name), name, groups)


def _java_erase_type(text: str) -> str:
    """A Java type as written, minus generic arguments and whitespace.

    ``List<String>`` and ``List<Integer>`` are one signature after erasure, as
    they are in Java itself (two such methods cannot coexist), and a line break
    inside a type never changes an id.
    """
    out: list[str] = []
    depth = 0
    for ch in text:
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth = max(0, depth - 1)
        elif depth == 0 and not ch.isspace():
            out.append(ch)
    return "".join(out)


_JAVA_TYPE_PARAM_OWNERS = frozenset({
    "class_declaration", "interface_declaration", "record_declaration",
    "enum_declaration", "method_declaration", "constructor_declaration",
})


def _java_type_var_bounds(node, source: bytes) -> dict[str, str]:
    """``{type variable: its erased bound}`` in scope at a Java method.

    A type variable erases to its first bound (``<T extends Number & Comparable<T>>``
    -> ``Number``) or ``Object`` when it has none, so ``<T extends Number> run(T)``
    and ``<T extends CharSequence> run(T)`` are different overloads (#5251). The
    method's own variables and those of every enclosing type count; an inner
    declaration shadows an outer one.
    """
    scopes = []
    cur = node
    while cur is not None:
        if cur.type in _JAVA_TYPE_PARAM_OWNERS:
            scopes.append(cur)
        cur = cur.parent
    bounds: dict[str, str] = {}
    for owner in reversed(scopes):  # outermost first
        tparams = next((c for c in owner.children if c.type == "type_parameters"), None)
        if tparams is None:
            continue
        local: dict[str, str] = {}
        for tp in tparams.children:
            if tp.type != "type_parameter":
                continue
            name_node = next((c for c in tp.children if c.type == "type_identifier"), None)
            if name_node is None:
                continue
            bound = next((c for c in tp.children if c.type == "type_bound"), None)
            first = next((c for c in bound.children if c.is_named), None) if bound is not None else None
            erased = _java_erase_type(_read_text(first, source)) if first is not None else "Object"
            local[_read_text(name_node, source)] = erased or "Object"
        # Resolve this scope's bounds now, against this scope's own variables
        # (a bound may name a later one: `<A extends B, B extends Number>`) and
        # the enclosing scopes' already resolved ones, before an inner scope can
        # shadow a name: `U extends T` in the class means the class's `T` even
        # when a method declares its own `T`.
        resolved: dict[str, str] = {}
        for name in local:
            erased, seen = local[name], {name}
            while erased not in seen and (erased in local or erased in bounds):
                seen.add(erased)
                erased = local[erased] if erased in local else bounds[erased]
            resolved[name] = erased
        bounds.update(resolved)  # inner scopes shadow outer ones from here on
    return bounds


def _java_erase_type_var(text: str, bounds: dict[str, str]) -> str:
    """``text`` with a type variable (or an array of one) replaced by its bound."""
    base = text.rstrip("[].")
    suffix = text[len(base):]
    return bounds.get(base, base) + suffix


def _java_method_signature(node, source: bytes) -> tuple[str, dict]:
    """A Java method's erased parameter signature and the argument counts it accepts.

    The signature (``"String,int[]"``) tells overloads apart; type variables are
    replaced by their erased bounds, as the compiler does. The metadata
    (``arity``, plus ``min_arity`` and ``variadic`` for a ``T...`` parameter)
    lets a call site pick the overload its argument count fits (#5251).
    """
    bounds = _java_type_var_bounds(node, source)
    params = node.child_by_field_name("parameters")
    parts: list[str] = []
    arity = 0
    variadic = False
    for c in (params.children if params is not None else []):
        if c.type == "formal_parameter":
            type_node = c.child_by_field_name("type")
            text = _java_erase_type(_read_text(type_node, source)) if type_node is not None else ""
            dims = c.child_by_field_name("dimensions")
            if dims is not None:
                text += "".join(_read_text(dims, source).split())
            parts.append(_java_erase_type_var(text, bounds))
            arity += 1
        elif c.type == "spread_parameter":
            type_node = next(
                (x for x in c.children
                 if x.is_named and x.type not in ("modifiers", "variable_declarator")),
                None,
            )
            text = _java_erase_type(_read_text(type_node, source)) if type_node is not None else ""
            parts.append(_java_erase_type_var(text, bounds) + "...")
            arity += 1
            variadic = True
    meta: dict = {"arity": arity}
    if variadic:
        meta["variadic"] = True
        meta["min_arity"] = arity - 1
    return ",".join(parts), meta


def _java_argc(call_node) -> int | None:
    """Argument count of a Java ``method_invocation``, or None for anything else."""
    if call_node.type != "method_invocation":
        return None
    args = call_node.child_by_field_name("arguments")
    return sum(1 for c in args.children if c.is_named and c.type not in ("line_comment", "block_comment")) if args is not None else 0



def _kotlin_function_signature(node, source: bytes) -> tuple[str, dict]:
    """A Kotlin function's parameter-type signature and the argument counts it accepts.

    The signature (``"String,Int,vararg Int"``, prefixed with ``"Recv."`` for an
    extension function and ``"companion "`` for a companion object member) tells overloads of one name apart. The metadata (``arity``, plus ``min_arity`` for parameters with a
    default value and ``variadic`` for a ``vararg``) lets a call site pick the
    overload its argument count fits, as for Java (#5251) and C# (#4584).
    """
    params = next((c for c in node.children if c.type == "function_value_parameters"), None)
    parts: list[str] = []
    arity = 0
    required = 0
    variadic = False
    pending_vararg = False
    children = list(params.children) if params is not None else []
    for i, c in enumerate(children):
        if c.type == "parameter_modifiers":
            pending_vararg = any(
                _read_text(m, source).strip() == "vararg"
                for m in c.children if m.type == "parameter_modifier"
            )
        elif c.type == "parameter":
            type_node = next(
                (x for x in c.children if x.is_named and x.type not in ("identifier", "simple_identifier")),
                None,
            )
            text = "".join(_read_text(type_node, source).split()) if type_node is not None else ""
            # The default follows the parameter node; accept it inside too.
            has_default = ((i + 1 < len(children) and children[i + 1].type == "=")
                           or any(x.type == "=" for x in c.children))
            if pending_vararg:
                parts.append("vararg " + text)
                variadic = True
            else:
                parts.append(text)
                if not has_default:
                    required += 1
            arity += 1
            pending_vararg = False
    meta: dict = {"arity": arity}
    if variadic:
        meta["variadic"] = True
    if variadic or required != arity:
        meta["min_arity"] = required
    signature = ",".join(parts)
    # An extension function's receiver is part of what tells it apart:
    # ``fun String.greet()`` and ``fun Int.greet()`` can sit side by side.
    kids = list(node.children)
    dot = next((i for i, c in enumerate(kids) if c.type == "."), None)
    if dot is not None and dot > 0 and kids[dot - 1].is_named:
        receiver = "".join(_read_text(kids[dot - 1], source).split())
        signature = receiver + "." + signature
    # A companion object's members take the class's id, and a companion
    # ``fun clear()`` may sit beside the class's own ``fun clear()``.
    body = node.parent
    if (body is not None and body.type in _KOTLIN_MEMBER_BODY_TYPES
            and body.parent is not None and body.parent.type == "companion_object"):
        signature = "companion " + signature
    return signature, meta


def _kotlin_argc(call_node) -> int | None:
    """Argument count of a Kotlin ``call_expression``, or None for anything else.

    A trailing lambda (``run(a) { }``) is one more argument. A spread
    (``run(*items)``) passes an unknown number, so it gives None.
    """
    if call_node.type != "call_expression":
        return None
    # `run(a) { }` parses as a call_expression wrapping `run(a)`; the walk
    # meets the inner one, so count from the outermost. Only a bare trailing
    # lambda wraps a call that way: in `f(1)(2)` the outer call passes its
    # arguments to whatever `f(1)` returns, not to `f`.
    while (call_node.parent is not None and _kotlin_is_lambda_wrapper(call_node.parent)
           and call_node.parent.children[0] == call_node):
        call_node = call_node.parent
    argc = 0
    while call_node is not None:
        inner = None
        for c in call_node.children:
            if c.type == "call_expression":
                if _kotlin_is_lambda_wrapper(call_node):
                    inner = c
            elif c.type == "value_arguments":
                for a in c.children:
                    if a.type != "value_argument":
                        continue
                    if any(x.type in ("*", "spread_expression") for x in a.children):
                        return None
                    argc += 1
            elif c.type == "annotated_lambda":
                argc += 1
        call_node = inner
    return argc


def _kotlin_is_lambda_wrapper(node) -> bool:
    """True for the ``call_expression`` a bare trailing lambda adds around a call."""
    kids = node.children
    return (node.type == "call_expression" and len(kids) == 2
            and kids[0].type == "call_expression" and kids[1].type == "annotated_lambda")


def _kotlin_in_companion(node) -> bool:
    """True when ``node`` sits in a companion object rather than its class."""
    n = node.parent
    while n is not None:
        if n.type == "companion_object":
            return True
        if n.type in ("class_declaration", "object_declaration", "object_literal"):
            return False
        n = n.parent
    return False


def _kotlin_param_types(node, source: bytes) -> list[str]:
    """Parameter types of a Kotlin function in order, ``vararg`` ones prefixed."""
    params = next((c for c in node.children if c.type == "function_value_parameters"), None)
    types: list[str] = []
    pending_vararg = False
    for c in (params.children if params is not None else []):
        if c.type == "parameter_modifiers":
            pending_vararg = any(
                _read_text(m, source).strip() == "vararg"
                for m in c.children if m.type == "parameter_modifier"
            )
        elif c.type == "parameter":
            type_node = next(
                (x for x in c.children if x.is_named and x.type not in ("identifier", "simple_identifier")),
                None,
            )
            text = "".join(_read_text(type_node, source).split()) if type_node is not None else ""
            types.append(("vararg " if pending_vararg else "") + text)
            pending_vararg = False
    return types


def _kotlin_param_names(node, source: bytes) -> list[str]:
    """Parameter names of a Kotlin function in order."""
    params = next((c for c in node.children if c.type == "function_value_parameters"), None)
    names: list[str] = []
    for c in (params.children if params is not None else []):
        if c.type == "parameter":
            name = next((x for x in c.children if x.type in ("identifier", "simple_identifier")), None)
            names.append(_read_text(name, source).strip() if name is not None else "")
    return names


def _kotlin_param_required(node, source: bytes) -> list[bool]:
    """Whether each parameter of a Kotlin function must be passed (no default, not ``vararg``)."""
    params = next((c for c in node.children if c.type == "function_value_parameters"), None)
    children = list(params.children) if params is not None else []
    required: list[bool] = []
    vararg = False
    for i, c in enumerate(children):
        if c.type == "parameter_modifiers":
            vararg = any(_read_text(m, source).strip() == "vararg"
                         for m in c.children if m.type == "parameter_modifier")
        elif c.type == "parameter":
            has_default = ((i + 1 < len(children) and children[i + 1].type == "=")
                           or any(x.type == "=" for x in c.children))
            required.append(not has_default and not vararg)
            vararg = False
    return required


def _kotlin_call_args(call_node, source: bytes) -> tuple[list[tuple[str | None, object]], int] | None:
    """The value arguments of a Kotlin call as ``(name, expression)`` and its trailing lambda count.

    ``name`` is None for a positional argument; a spread (``*items``) has
    ``"*"`` as its expression. None for anything but a ``call_expression``.
    """
    if call_node.type != "call_expression":
        return None
    while (call_node.parent is not None and _kotlin_is_lambda_wrapper(call_node.parent)
           and call_node.parent.children[0] == call_node):
        call_node = call_node.parent
    levels = []
    while call_node is not None:
        levels.append(call_node)
        call_node = (call_node.children[0] if _kotlin_is_lambda_wrapper(call_node) else None)
    args: list[tuple[str | None, object]] = []
    lambdas = 0
    for level in reversed(levels):
        for c in level.children:
            if c.type == "annotated_lambda":
                lambdas += 1
            elif c.type == "value_arguments":
                for a in c.children:
                    if a.type != "value_argument":
                        continue
                    kids = a.children
                    if any(x.type in ("*", "spread_expression") for x in kids):
                        args.append((None, "*"))
                    elif (len(kids) >= 3 and kids[1].type == "="
                          and kids[0].type in ("identifier", "simple_identifier")):
                        args.append((_read_text(kids[0], source).strip(), kids[2]))
                    else:
                        args.append((None, next((x for x in kids if x.is_named), None)))
    return args, lambdas


def _kotlin_bind_args(args: list[tuple[str | None, object]], lambdas: int,
                      params: tuple[list[str], list[str], list[bool]]) -> list[int] | None:
    """The parameter each argument of a call lands on, or None when the overload cannot take it.

    Positional arguments fill the free parameters in order (a ``vararg`` takes
    all the rest), named ones go to their parameter and a trailing lambda to the
    last. Every parameter without a default must end up with an argument:
    ``f(1)`` cannot skip a defaulted first parameter to reach a required
    second one.
    """
    names, types, required = params
    n = len(types)
    vararg = next((i for i, t in enumerate(types) if t.startswith("vararg ")), None)
    bound = [False] * n
    out: list[int] = []
    pos = 0
    for name, _ in args:
        if name is None:
            # A named argument in its own position lets positional ones follow it.
            while pos < n and bound[pos] and pos != vararg:
                pos += 1
        if name is not None:
            if name not in names:
                return None
            i = names.index(name)
            if bound[i]:
                return None
        elif vararg is not None and pos >= vararg:
            i = vararg
        elif pos < n:
            i = pos
            pos += 1
        else:
            return None
        bound[i] = True
        out.append(i)
    if lambdas:
        if lambdas > 1 or n == 0 or (bound[n - 1] and n - 1 != vararg):
            return None
        # A lambda cannot be an Int or a String; other types may be function types.
        last = types[n - 1].removeprefix("vararg ").removesuffix("?").removeprefix("kotlin.")
        if last in _KOTLIN_LITERAL_TYPES:
            return None
        bound[n - 1] = True
    if any(r and not b for r, b in zip(required, bound)):
        return None
    return out


def _kotlin_named_args(call_node, source: bytes) -> list[str]:
    """Names used by the named arguments (``flag = true``) of a Kotlin call."""
    args = next((c for c in call_node.children if c.type == "value_arguments"), None)
    names: list[str] = []
    for a in (args.children if args is not None else []):
        if a.type != "value_argument":
            continue
        kids = a.children
        if len(kids) >= 3 and kids[1].type == "=" and kids[0].type in ("identifier", "simple_identifier"):
            names.append(_read_text(kids[0], source).strip())
    return names


# Integer literals also fit the narrower and wider integer types when that is
# the expected type, but Kotlin prefers the exact one.
_KOTLIN_LITERAL_FITS = {
    "Int": ("Int", "Long", "Short", "Byte"),
    "Long": ("Long",),
    "Double": ("Double",),
    "Float": ("Float",),
    "String": ("String",),
    "Char": ("Char",),
    "Boolean": ("Boolean",),
}
_KOTLIN_LITERAL_TYPES = {"Int", "Long", "Short", "Byte", "Double", "Float",
                         "String", "Char", "Boolean"}


_KOTLIN_INT_RANGES = {
    "Byte": (-(2 ** 7), 2 ** 7 - 1),
    "Short": (-(2 ** 15), 2 ** 15 - 1),
    "Int": (-(2 ** 31), 2 ** 31 - 1),
}


def _kotlin_int_value(text: str) -> int | None:
    """Value of a Kotlin integer literal (``1_000``, ``0x7F``, ``0b101``, ``2L``)."""
    t = text.replace("_", "").replace(" ", "").rstrip("lL").lower()
    sign = -1 if t.startswith("-") else 1
    t = t.lstrip("+-")
    try:
        if t.startswith("0x"):
            return sign * int(t[2:], 16)
        if t.startswith("0b"):
            return sign * int(t[2:], 2)
        return sign * int(t, 10)
    except ValueError:
        return None


def _kotlin_literal_type(arg, source: bytes) -> str | None:
    """The type of a literal argument (``"s"``, ``1``, ``-2L``, ``true``), else None."""
    t = arg.type
    text = _read_text(arg, source).strip()
    if t == "unary_expression" and arg.child_count == 2 and arg.children[0].type in ("-", "+"):
        # `-1000`: a signed number literal has the type of the number.
        operand = arg.children[1]
        if operand.type not in ("number_literal", "float_literal"):
            return None
        at = _kotlin_literal_type(operand, source)
        value = _kotlin_int_value(text) if at == "Int" else None
        if value is not None and value < _KOTLIN_INT_RANGES["Int"][0]:
            return "Long"
        return at
    if t in ("string_literal", "multiline_string_literal"):
        return "String"
    if t == "character_literal":
        return "Char"
    if t == "number_literal":
        if text.rstrip("lL").endswith(("u", "U")):
            return None  # unsigned
        if text.endswith(("L", "l")):
            return "Long"
        value = _kotlin_int_value(text)
        # A literal past Int's range is a Long literal even without `L`.
        if value is not None and value > _KOTLIN_INT_RANGES["Int"][1]:
            return "Long"
        return "Int"
    if t == "float_literal":
        return "Float" if text.endswith(("f", "F")) else "Double"
    if t == "boolean_literal" or (t == "identifier" and text in ("true", "false")):
        return "Boolean"
    return None


def _kotlin_applicable(overloads: list[dict], call_node, source: bytes,
                       params: dict[str, tuple[list[str], list[str], list[bool]]]) -> list[dict]:
    """The overloads whose parameters can take the arguments of a call.

    Empty when the call cannot be read or none fit (the target may then live
    outside the file); the caller falls back to the argument count.
    """
    call = _kotlin_call_args(call_node, source)
    if call is None:
        return []
    args, lambdas = call
    return [n for n in overloads
            if n["id"] in params and _kotlin_bind_args(args, lambdas, params[n["id"]]) is not None]


def _kotlin_pick_by_literals(overloads: list[dict], call_node, source: bytes,
                             params: dict[str, tuple[list[str], list[str], list[bool]]]) -> dict | None:
    """The one overload the literal arguments of a call fit, or None.

    Same-arity overloads (``show(Int)`` / ``show(String)``) differ only by
    type. Where an argument is a literal its type is known, which rules out
    overloads whose parameter there is a different basic type. A named
    argument (``show(flag = true)``) is checked against the parameter it
    names. Anything else (a variable, an expression) is not judged.
    """
    call = _kotlin_call_args(call_node, source)
    if call is None:
        return None
    args, lambdas = call
    arg_types: list[str | None] = []
    arg_values: list[int | None] = []
    for _, expr in args:
        at = _kotlin_literal_type(expr, source) if expr not in (None, "*") else None
        arg_types.append(at)
        arg_values.append(_kotlin_int_value(_read_text(expr, source).strip()) if at == "Int" else None)
    if not any(arg_types) and not any(name for name, _ in args):
        return None

    def fit(n: dict, exact: bool) -> bool:
        info = params.get(n["id"])
        if info is None:
            return False
        slots = _kotlin_bind_args(args, lambdas, info)
        if slots is None:
            return False
        types = info[1]
        for i, at in enumerate(arg_types):
            if at is None:
                continue
            pt = types[slots[i]].removeprefix("vararg ").removesuffix("?").removeprefix("kotlin.")
            if pt not in _KOTLIN_LITERAL_TYPES:
                continue  # Any, generics, own types: not judged
            if pt != at if exact else pt not in _KOTLIN_LITERAL_FITS[at]:
                return False
            # `pick(1000)` cannot mean pick(Byte): the value has to fit.
            low_high = _KOTLIN_INT_RANGES.get(pt)
            if low_high and arg_values[i] is not None and not low_high[0] <= arg_values[i] <= low_high[1]:
                return False
        return True

    fits = [n for n in overloads if fit(n, False)]
    if len(fits) > 1:
        fits = [n for n in fits if fit(n, True)]
    return fits[0] if len(fits) == 1 else None

_KOTLIN_MEMBER_BODY_TYPES = ("class_body", "enum_class_body")


def _kotlin_function_name(node, source: bytes) -> str:
    name_node = node.child_by_field_name("name")
    if name_node is None:
        name_node = next((c for c in node.children if c.type == "simple_identifier"), None)
    return _read_text(name_node, source) if name_node is not None else ""


def _kotlin_member_nid(class_nid: str, member_node, name: str, source: bytes,
                       groups_cache: dict) -> str:
    """Node id for a Kotlin method, salted when a sibling collides.

    ``make_id`` drops a leading ``_`` and folds case, so ``_bar()`` / ``bar()``
    or ``run()`` / ``Run()`` of one class minted one id: the second declaration
    vanished and its calls were credited to the survivor. A ``companion
    object``'s members take the enclosing class's id, so group the functions of
    the class body and its companion body by the id they would get, then apply
    ``_underscore_salted_nid``, the Python/C#/Solidity/Java rule (#3302, #4415,
    #5058, #5151): a unique public name keeps the plain id, every other
    colliding name is salted. Members that collide with nothing keep their old
    id; overloads share one name, so they are not a collision.
    """
    body = member_node.parent
    if body is None or body.type not in _KOTLIN_MEMBER_BODY_TYPES or body.parent is None:
        return _make_id(class_nid, name)
    owner = body.parent
    if owner.type == "companion_object" and owner.parent is not None \
            and owner.parent.type in _KOTLIN_MEMBER_BODY_TYPES:
        body = owner.parent
    key = (class_nid, body.start_byte, body.end_byte)
    groups = groups_cache.get(key)
    if groups is None:
        names: dict[str, set[str]] = {}
        bodies = [body]
        while bodies:
            for c in bodies.pop().children:
                if c.type == "function_declaration":
                    text = _kotlin_function_name(c, source)
                    if text and normalize_id(text):
                        names.setdefault(_make_id(class_nid, text), set()).add(text.strip("`"))
                elif c.type == "companion_object":
                    bodies.extend(b for b in c.children if b.type in _KOTLIN_MEMBER_BODY_TYPES)
        groups = {nid: ns for nid, ns in names.items() if len(ns) >= 2}
        groups_cache[key] = groups
    # A backticked name (`` `_case works` ``) is public or not by its text.
    return _underscore_salted_nid(_make_id(class_nid, name), name.strip("`"), groups)


_SWIFT_TYPE_DECL_TYPES = ("class_declaration", "protocol_declaration")
_SWIFT_TYPE_NAME_TYPES = ("simple_identifier", "type_identifier", "user_type")
_SWIFT_MEMBER_CALLABLE_TYPES = ("function_declaration", "protocol_function_declaration")


def _swift_type_decl_name(decl, source: bytes) -> str:
    """The name the class branch reads for a Swift type or extension."""
    name_node = decl.child_by_field_name("name")
    if name_node is None:
        name_node = next((c for c in decl.children if c.type in _SWIFT_TYPE_NAME_TYPES), None)
    return _read_text(name_node, source) if name_node is not None else ""


def _swift_member_nid(class_nid: str, member_node, name: str, source: bytes,
                      groups_cache: dict) -> str:
    """Node id for a Swift method, salted when a sibling collides.

    ``make_id`` drops a leading ``_`` and folds case, so ``_flatMap()`` /
    ``flatMap()`` or ``run()`` / ``Run()`` of one type minted one id: the
    second declaration vanished and its calls were credited to the survivor.
    A type's id is its file stem plus its name, so its class body and every
    ``extension`` of it in the file share that id; group the methods of all of
    them by the id they would get, then apply ``_underscore_salted_nid``, the
    Python/C#/Solidity/Java rule (#3302, #4415, #5058, #5151): a unique public
    name keeps the plain id, every other colliding name is salted. Members
    that collide with nothing keep their old id; overloads share one name, so
    they are not a collision.
    """
    owner = member_node.parent
    while owner is not None and owner.type not in _SWIFT_TYPE_DECL_TYPES:
        owner = owner.parent
    if owner is None:
        return _make_id(class_nid, name)
    owner_name = _swift_type_decl_name(owner, source)
    key = (class_nid, owner_name)
    groups = groups_cache.get(key)
    if groups is None:
        by_owner = groups_cache.get(None)
        if by_owner is None:
            # One pass over the file: method names under each type name.
            by_owner = {}
            root = owner
            while root.parent is not None:
                root = root.parent
            stack = [(root, None)]
            while stack:
                n, decl = stack.pop()
                if n.type in _SWIFT_MEMBER_CALLABLE_TYPES:
                    name_node = n.child_by_field_name("name")
                    if name_node is None:
                        name_node = next(
                            (c for c in n.children if c.type == "simple_identifier"), None)
                    text = _read_text(name_node, source) if name_node is not None else ""
                    if decl is not None and text and normalize_id(text):
                        by_owner.setdefault(_swift_type_decl_name(decl, source), set()).add(text)
                    continue
                if n.type in _SWIFT_TYPE_DECL_TYPES:
                    decl = n
                stack.extend((c, decl) for c in n.children)
            groups_cache[None] = by_owner
        names: dict[str, set[str]] = {}
        for text in by_owner.get(owner_name, ()):
            names.setdefault(_make_id(class_nid, text), set()).add(text)
        groups = {nid: ns for nid, ns in names.items() if len(ns) >= 2}
        groups_cache[key] = groups
    return _underscore_salted_nid(_make_id(class_nid, name), name, groups)


_RUBY_MEMBER_CALLABLE_TYPES = ("method", "singleton_method")


def _ruby_member_nid(class_nid: str, member_node, name: str, source: bytes,
                     groups_cache: dict, sanitize) -> str:
    """Node id for a Ruby method, salted when a sibling collides.

    ``make_id`` drops a leading ``_`` and folds case, so ``_read_attribute`` /
    ``read_attribute`` or ``_where!`` / ``where!`` of one class or module
    minted one id: the second declaration vanished and its calls were credited
    to the survivor. Group the methods of the enclosing class/module body (its
    own ``def``s and those of a ``class << self`` in it) by the id they would
    get, then apply ``_underscore_salted_nid``, the Python/C#/Solidity/Java
    rule (#3302, #4415, #5058, #5151): a unique public name keeps the plain
    id, every other colliding name is salted. ``name`` is the sanitized name
    (``foo!`` -> ``foo_bang``, #3077), so ``foo`` / ``foo!`` / ``foo?`` never
    collide. Members that collide with nothing keep their old id; an
    instance and a singleton method of one name share one name, so they are
    not a collision.
    """
    body = member_node.parent
    if body is not None and body.parent is not None and body.parent.type == "singleton_class":
        body = body.parent.parent
    if body is None:
        return _make_id(class_nid, name)
    key = (class_nid, body.start_byte, body.end_byte)
    groups = groups_cache.get(key)
    if groups is None:
        names: dict[str, set[str]] = {}
        stack = list(body.children)
        while stack:
            c = stack.pop()
            if c.type == "singleton_class":
                inner = c.child_by_field_name("body")
                if inner is not None:
                    stack.extend(inner.children)
                continue
            if c.type not in _RUBY_MEMBER_CALLABLE_TYPES:
                continue
            name_node = c.child_by_field_name("name")
            text = sanitize(_read_text(name_node, source)) if name_node is not None else ""
            if text and normalize_id(text):
                names.setdefault(_make_id(class_nid, text), set()).add(text)
        groups = {nid: ns for nid, ns in names.items() if len(ns) >= 2}
        groups_cache[key] = groups
    return _underscore_salted_nid(_make_id(class_nid, name), name, groups)


def _lua_field_name(name: str) -> str:
    """``M:load`` and ``M.load`` name one table field; spell both with ``.``."""
    return name.replace(":", ".")


def _lua_field_leaf(name: str) -> str:
    return name.rsplit(".", 1)[-1]


def _lua_key_name(table: str | None, key, source: bytes) -> str | None:
    """Name of one table entry: `M.load` for `M.load`, `M["load"]` and
    `{ load = ... }`, `M["a/b"]` for a string that is no identifier. None for a
    computed key (`M[k]`, `{ [k] = ... }`)."""
    if not table or key is None:
        return None
    text = _read_text(key, source).strip("\"'")
    if not text:
        return None
    if key.type == "string" and not text.isidentifier():
        return f'{table}["{text}"]'
    computed = key.type != "string" and key.prev_sibling is not None and key.prev_sibling.type == "["
    return None if computed else f"{table}.{text}"


def _lua_target_name(target, source: bytes) -> str | None:
    if target.type == "identifier":
        return _read_text(target, source)
    table = target.child_by_field_name("table")
    if table is None:
        return None
    return _lua_key_name(_lua_target_name(table, source),
                         target.child_by_field_name("field"), source)


def _lua_named_functions(statement, source: bytes) -> list[tuple[Any, str]]:
    """The functions an `assignment_statement` names: `f = function() end`,
    `M.f = function() end` and `M = { f = function() end }`."""
    lists = {c.type: c for c in statement.children}
    pending = [
        (value, _lua_target_name(target, source))
        for target, value in zip(lists["variable_list"].children_by_field_name("name"),
                                 lists["expression_list"].children_by_field_name("value"))
    ]
    found = []
    for value, name in pending:  # grows while tables are opened
        if name and value.type == "function_definition":
            found.append((value, name))
        elif name and value.type == "table_constructor":
            for item in value.named_children:
                entry = item.child_by_field_name("value")
                if entry is not None and entry.type in ("function_definition", "table_constructor"):
                    key = item.child_by_field_name("name")
                    pending.append((entry, _lua_key_name(name, key, source)))
    return found


def _lua_pre_scan_function_names(root, source: bytes) -> dict[Any, str]:
    names: dict[Any, str] = {}
    stack = [root]
    while stack:
        n = stack.pop()
        if n.type == "assignment_statement":
            names.update(_lua_named_functions(n, source))
        stack.extend(n.children)
    return names


def _lua_pre_scan_field_collisions(root, source: bytes, stem: str,
                                   assigned: Iterable[str] = ()) -> dict[str, set[str]]:
    """Group a Lua file's table-field functions by the id they would get.

    ``make_id`` drops ``_`` and folds case, so ``function M._load()`` /
    ``function M.load()`` (or ``Runner:_start()`` / ``Runner:start()``) in one
    file minted one id: the second declaration vanished and its calls were
    credited to its twin. Only dotted/colon names are grouped; a bare
    ``_x`` / ``x`` pair is the module-level rule's (#2810). ``assigned`` holds
    the names of the functions written as `M.load = function() end`.
    """
    names: dict[str, set[str]] = {}
    for text in map(_lua_field_name, assigned):
        if not text.isidentifier() and normalize_id(_lua_field_leaf(text)):
            names.setdefault(_make_id(stem, text), set()).add(text)
    stack = [root]
    while stack:
        n = stack.pop()
        if n.type == "function_declaration":
            name_node = n.child_by_field_name("name")
            if name_node is not None and name_node.type in (
                    "dot_index_expression", "method_index_expression"):
                text = _lua_field_name(_read_text(name_node, source))
                if normalize_id(_lua_field_leaf(text)):
                    names.setdefault(_make_id(stem, text), set()).add(text)
        stack.extend(n.children)
    return {nid: ns for nid, ns in names.items() if len(ns) >= 2}


_SCALA_OWNER_TYPES = ("class_definition", "object_definition", "trait_definition",
                      "enum_definition", "given_definition")
_SCALA_MEMBER_CALLABLE_TYPES = ("function_definition", "function_declaration")
# A setter `def size_=(v)` is the companion of the getter `def size`: the
# getter is the name callers read, so it keeps the plain id.
_SCALA_PRIVATE_MEMBER_SUFFIXES = ("_=",)


def _scala_member_nid(class_nid: str, member_node, name: str, source: bytes,
                      groups_cache: dict) -> str:
    """Node id for a Scala method, salted when a sibling collides.

    ``make_id`` drops a leading ``_``, a trailing ``_=`` and folds case, so
    ``_enter`` / ``enter``, a getter ``size`` / setter ``size_=`` or
    ``forEach`` / ``foreach`` of one type minted one id: the second
    declaration vanished and its calls were credited to the survivor. A class
    and its companion object share one id, so group the methods of the
    type's body and of its same-named companions in the same scope by the id
    they would get, then apply ``_underscore_salted_nid``, the
    Python/C#/Solidity/Java rule (#3302, #4415, #5058, #5151): a unique public
    name keeps the plain id, every other colliding name is salted. Members
    that collide with nothing keep their old id; overloads share one name, so
    they are not a collision.
    """
    body = member_node.parent
    owner = body.parent if body is not None else None
    if owner is None or owner.type not in _SCALA_OWNER_TYPES or owner.parent is None:
        return _make_id(class_nid, name)
    name_node = owner.child_by_field_name("name")
    owner_name = _read_text(name_node, source) if name_node is not None else ""
    scope = owner.parent
    key = (class_nid, scope.start_byte, scope.end_byte, owner_name)
    groups = groups_cache.get(key)
    if groups is None:
        names: dict[str, set[str]] = {}
        for decl in scope.children:
            if decl.type not in _SCALA_OWNER_TYPES:
                continue
            decl_name = decl.child_by_field_name("name")
            if decl is not owner and (
                    decl_name is None or _read_text(decl_name, source) != owner_name):
                continue
            for b in decl.children:
                if b.type not in ("template_body", "enum_body", "with_template_body"):
                    continue
                for c in b.children:
                    if c.type not in _SCALA_MEMBER_CALLABLE_TYPES:
                        continue
                    member_name = c.child_by_field_name("name")
                    text = _read_text(member_name, source) if member_name is not None else ""
                    if text and normalize_id(text):
                        names.setdefault(_make_id(class_nid, text), set()).add(text)
        groups = {nid: ns for nid, ns in names.items() if len(ns) >= 2}
        groups_cache[key] = groups
    return _underscore_salted_nid(_make_id(class_nid, name), name, groups,
                                  private_suffixes=_SCALA_PRIVATE_MEMBER_SUFFIXES)


_CPP_PRIVATE_MEMBER_PREFIXES = ("_", "~")
_CPP_PRIVATE_MEMBER_SUFFIXES = ("_",)


def _cpp_is_method_declarator(decl) -> bool:
    return decl.type == "function_declarator" or (
        decl.type in ("pointer_declarator", "reference_declarator")
        and any(c.type == "function_declarator" for c in decl.children))


def _cpp_member_nid(class_nid: str, member_node, name: str, source: bytes,
                    groups_cache: dict) -> str:
    """Node id for a C++ member function, salted when a sibling collides.

    ``make_id`` drops a leading or trailing ``_`` and ``~`` and folds case, so
    ``find()`` / ``find_()``, ``_bar()`` / ``bar()``, ``Run()`` / ``run()`` and a
    constructor ``Foo()`` / destructor ``~Foo()`` declared in one class body
    minted one id: the second declaration vanished and its calls were credited
    to the survivor. Group the member functions of the class body (the inline
    definitions and the prototypes the walk turns into ``.name()`` nodes, also
    under ``template``) by the id they would get, then apply
    ``_underscore_salted_nid``, the Python/C#/Solidity/Java rule (#3302, #4415,
    #5058, #5151): a unique public name keeps the plain id, every other
    colliding name is salted. Members that collide with nothing keep their old
    id; overloads share one name, so they are not a collision. Operators are
    left alone.
    """
    body = member_node.parent
    while body is not None and body.type == "template_declaration":
        body = body.parent
    if body is None or body.type != "field_declaration_list":
        return _make_id(class_nid, name)
    key = (class_nid, body.start_byte, body.end_byte)
    groups = groups_cache.get(key)
    if groups is None:
        names: dict[str, set[str]] = {}
        stack = list(body.children)
        while stack:
            c = stack.pop()
            texts: list[str] = []
            if c.type == "function_definition":
                d = c.child_by_field_name("declarator")
                text = _get_cpp_func_name(d, source) if d is not None else None
                texts = [text] if text else []
            elif c.type == "field_declaration" or (
                    c.type == "declaration" and c.parent is not None
                    and c.parent.type == "template_declaration"):
                texts = [t for d in c.children_by_field_name("declarator")
                         if _cpp_is_method_declarator(d)
                         for t in [_get_cpp_func_name(d, source)] if t]
            elif c.type == "template_declaration":
                stack.extend(c.children)
            for text in texts:
                if "::" not in text and not text.startswith("operator") and normalize_id(text):
                    names.setdefault(_make_id(class_nid, text), set()).add(text)
        groups = {nid: ns for nid, ns in names.items() if len(ns) >= 2}
        groups_cache[key] = groups
    return _underscore_salted_nid(_make_id(class_nid, name), name, groups,
                                  _CPP_PRIVATE_MEMBER_PREFIXES, _CPP_PRIVATE_MEMBER_SUFFIXES)


def _swift_pre_scan(root_node, source: bytes) -> tuple[set[str], set[str]]:
    """Pre-scan a Swift compilation unit and return (protocol_names, class_like_names)."""
    protocols: set[str] = set()
    classes: set[str] = set()
    stack = [root_node]
    while stack:
        n = stack.pop()
        if n.type == "protocol_declaration":
            name_node = n.child_by_field_name("name")
            if name_node is None:
                for c in n.children:
                    if c.type == "type_identifier":
                        name_node = c
                        break
            if name_node is not None:
                text = _read_text(name_node, source)
                if text:
                    protocols.add(text)
        elif n.type == "class_declaration":
            kw = _swift_declaration_keyword(n)
            if kw in ("class", "struct", "enum", "actor"):
                name_node = n.child_by_field_name("name")
                if name_node is not None:
                    text = _read_text(name_node, source)
                    if text:
                        classes.add(text)
        stack.extend(n.children)
    return protocols, classes

def _swift_classify_base(name: str, kind: str | None, is_first: bool,
                          protocols: set[str], classes: set[str]) -> str:
    """Classify a Swift inheritance_specifier entry as `inherits` or `implements`."""
    if name in protocols:
        return "implements"
    if name in classes:
        return "inherits"
    # struct/enum/extension/actor cannot inherit a class — all conformances are protocols.
    if kind in ("struct", "enum", "extension", "actor"):
        return "implements"
    # `class`: first entry is conventionally the base class; subsequent are protocols.
    return "inherits" if is_first else "implements"

def _swift_user_type_name(user_type_node, source: bytes) -> str | None:
    """Return the head type_identifier text from a Swift user_type node (without generics)."""
    if user_type_node is None:
        return None
    for c in user_type_node.children:
        if c.type == "type_identifier":
            text = _read_text(c, source)
            return text or None
    return None


def _swift_receiver_type_name(node, source: bytes) -> str | None:
    if node is None:
        return None
    if node.type == "user_type":
        names = [_read_text(child, source) for child in node.children
                 if child.type == "type_identifier"]
        return ".".join(names) or None
    if node.type in ("type_annotation", "optional_type", "implicitly_unwrapped_optional_type"):
        for child in node.named_children:
            if name := _swift_receiver_type_name(child, source):
                return name
    return None

def _swift_type_parameters_in_scope(node, source: bytes) -> frozenset[str]:
    """Return Swift generic type-parameter names visible from ``node``.

    A `struct Stack<Element>` / `func map<R>(...)` binds `Element`/`R` as local
    names, not corpus symbols. Walking up to every enclosing declaration's
    `type_parameters` list collects them; a parameter's name is the first
    `type_identifier` of its `type_parameter` node (a constraint like
    `T: Equatable` is a separate `user_type` and is left to reference).
    """
    names: set[str] = set()
    scope = node
    while scope is not None:
        for child in scope.children:
            if child.type != "type_parameters":
                continue
            for param in child.children:
                if param.type != "type_parameter":
                    continue
                for sub in param.children:
                    if sub.type == "type_identifier":
                        name = _read_text(sub, source)
                        if name:
                            names.add(name)
                        break
        scope = scope.parent
    return frozenset(names)


def _swift_collect_type_refs(node, source: bytes, generic: bool, out: list[tuple[str, str]],
                             skip: frozenset[str] | None = None) -> None:
    """Walk a Swift type expression; append (name, role) tuples (role 'type' or 'generic_arg').

    Generic type parameters in scope (``skip``) are local bindings, not
    references; emitting one mints a sourceless stub (the bare `t` god node a
    `<T>` type or function would otherwise share corpus-wide)."""
    if node is None:
        return
    if skip is None:
        skip = _swift_type_parameters_in_scope(node, source)
    t = node.type
    if t == "type_annotation":
        for c in node.children:
            if c.is_named:
                _swift_collect_type_refs(c, source, generic, out, skip)
        return
    if t == "user_type":
        for c in node.children:
            if c.type == "type_identifier":
                text = _read_text(c, source)
                if text and text != "Self" and text not in skip:
                    out.append((text, "generic_arg" if generic else "type"))
                break
        for c in node.children:
            if c.type == "type_arguments":
                for arg in c.children:
                    if arg.is_named:
                        _swift_collect_type_refs(arg, source, True, out, skip)
        return
    if t == "type_identifier":
        text = _read_text(node, source)
        # `Self` names the enclosing type, not a corpus symbol. Emitting a ref
        # mints a sourceless stub with the bare id `self` that every `-> Self`
        # method collapses onto (a god node), the same keyword-type pitfall as
        # Rust's `Self`. A genuine type (including `Int`/`String` builtin hubs)
        # is unaffected.
        if text and text != "Self" and text not in skip:
            out.append((text, "generic_arg" if generic else "type"))
        return
    if t in ("optional_type", "implicitly_unwrapped_optional_type", "array_type",
             "dictionary_type", "tuple_type"):
        for c in node.children:
            if c.is_named:
                _swift_collect_type_refs(c, source, generic, out, skip)
        return
    if node.is_named:
        for c in node.children:
            if c.is_named:
                _swift_collect_type_refs(c, source, generic, out, skip)

def _swift_property_type_node(property_node):
    """Return the type_annotation child of a Swift property_declaration, if any."""
    for c in property_node.children:
        if c.type == "type_annotation":
            return c
    return None

def _swift_attribute_type_name(property_node, source: bytes) -> str | None:
    """Return the type named by an ``@Environment(Type.self)`` attribute argument.

    Structural, whitelist-gated (#2561): only the ``Environment`` wrapper names
    the property's OWN type in its argument — ``@Query(Item.self)`` properties
    hold a *collection* of the argument type, so typing them as the element type
    fabricates member-call edges (measured false edge in the report). The
    argument must be a navigation_expression of exactly
    ``[simple_identifier (uppercase), navigation_suffix ".self"]``; the keypath
    form (``@Environment(\\.dismiss)``, key_path_expression head) and the
    module-dotted form (``@Environment(MyModule.Store.self)``, nested
    navigation_expression head) are skipped — a missed edge, never a wrong one.
    """
    for c in property_node.children:
        if c.type != "modifiers":
            continue
        for attr in c.children:
            if attr.type != "attribute":
                continue
            head = next((a for a in attr.children if a.type == "user_type"), None)
            if head is None or _read_text(head, source) != "Environment":
                continue
            arg = next((a for a in attr.children
                        if a.type == "navigation_expression"), None)
            if arg is None:
                continue
            named = [a for a in arg.children if a.is_named]
            if len(named) != 2:
                continue
            ident, suffix = named
            if ident.type != "simple_identifier" or suffix.type != "navigation_suffix":
                continue
            if _read_text(suffix, source) != ".self":
                continue
            name = _read_text(ident, source)
            if name and name[:1].isupper():
                return name
    return None

def _swift_factory_call(call_node, source: bytes) -> tuple[str, str] | None:
    """If a Swift call expression is a static factory call (``Factory.make()``),
    return ``(factory_type, method_name)``; else None (#2561).

    Only the exact depth-1 shape is accepted: a navigation_expression of
    ``[simple_identifier (uppercase), navigation_suffix]``. Deeper chains
    (``A.B.make()``, ``Singleton.shared.make()``) stay untyped — the resolver
    would have to guess the intermediate hop.
    """
    first = call_node.children[0] if call_node.children else None
    if first is None or first.type != "navigation_expression":
        return None
    named = [c for c in first.children if c.is_named]
    if len(named) != 2:
        return None
    head, suffix = named
    if head.type != "simple_identifier" or suffix.type != "navigation_suffix":
        return None
    htext = _read_text(head, source)
    if not htext or not htext[:1].isupper():
        return None
    mname = next((_read_text(sc, source) for sc in suffix.children
                  if sc.type == "simple_identifier"), None)
    if not mname:
        return None
    return htext, mname

def _swift_property_name(property_node, source: bytes) -> str | None:
    """Return the bound name of a Swift property (``let x``/``var x = ...``)."""
    for c in property_node.children:
        if c.type == "pattern":
            for sc in c.children:
                if sc.type == "simple_identifier":
                    return _read_text(sc, source)
        if c.type == "simple_identifier":
            return _read_text(c, source)
    return None

def _swift_constructor_type(call_node, source: bytes) -> str | None:
    """If a Swift call expression is a constructor (``Foo()``), return the type name.

    Only upper-cased callees are treated as types so a free-function call like
    ``configure()`` in an initializer is not mistaken for a constructor.
    """
    return _swift_constructed_type(call_node.children[0] if call_node.children else None, source)


def _swift_constructed_type(first, source: bytes) -> str | None:
    """The type a call's callee names (``Foo`` or ``Outer.Inner``), or None."""
    if first is not None and first.type == "simple_identifier":
        text = _read_text(first, source)
        if text and text[:1].isupper():
            return text
    if first is not None and first.type == "navigation_expression":
        name = _swift_receiver_name(first, source)
        if name and "." in name:
            return name
    return None

def _swift_receiver_name(recv_node, source: bytes) -> str | None:
    """Return the depth-1 receiver name of a Swift member call (``recv.method()``).

    ``vm.update()`` -> ``vm``; ``Type.staticMethod()`` -> ``Type``;
    ``Outer.Builder.method()`` -> ``Outer.Builder``;
    ``Singleton.shared.method()`` -> ``Singleton`` (head of the chain);
    ``self.svc.fetch()`` -> ``svc`` (the property the call is reached through).
    Returns None for anything deeper, so resolution stays depth-1.
    """
    if recv_node is None:
        return None
    if recv_node.type == "simple_identifier":
        return _read_text(recv_node, source)
    if recv_node.type == "navigation_expression":
        names: list[str] = []
        stack = [recv_node]
        while stack:
            child = stack.pop()
            if child.type == "simple_identifier":
                names.append(_read_text(child, source))
            elif child.type in ("navigation_expression", "navigation_suffix"):
                stack.extend(reversed(child.named_children))
            else:
                break
        else:
            if names and all(name[:1].isupper() for name in names):
                return ".".join(names)
        head = recv_node.children[0] if recv_node.children else None
        if head is not None and head.type == "simple_identifier":
            return _read_text(head, source)
        if head is not None and head.type == "self_expression":
            for child in recv_node.children:
                if child.type == "navigation_suffix":
                    for sc in child.children:
                        if sc.type == "simple_identifier":
                            return _read_text(sc, source)
    return None


def _swift_operand_tail(node):
    """Return the operand a misplaced Swift call suffix really applies to.

    tree-sitter-swift parses ``a + f()`` as ``(a + f)()`` and ``!f()`` as
    ``(!f)()``: the call's callee slot (or a member call's receiver) holds the
    whole operator expression. The call belongs to its last operand. An
    implicit member ``.make()`` is also a ``prefix_expression``; it names no
    receiver, so it is left as is.
    """
    while node is not None:
        if node.type in ("additive_expression", "multiplicative_expression"):
            node = node.child_by_field_name("rhs")
        elif node.type == "prefix_expression" and node.children and node.children[0].type != ".":
            node = node.child_by_field_name("target")
        else:
            break
    return node

_C_PRIMITIVE_TYPE_NODES = frozenset({
    "primitive_type", "sized_type_specifier", "auto", "placeholder_type_specifier",
})

# GPU C++ dialects (Metal, CUDA) route through the C++ extractor, but their
# address-space / execution-space / function qualifiers are not part of the C++
# grammar. tree-sitter-cpp parses a leading qualifier (`kernel`, `__global__`,
# ...) as the declaration's `type_identifier` (the real type is pushed into an
# ERROR node), and the type-ref collector would emit it. Each one then becomes a
# sourceless, corpus-shared god node that every shader/kernel `references` — a
# provenance violation (a node with no source_file) that also pollutes god-node
# rankings. These words are legal identifiers in plain C++, so the filter is
# keyed by file extension and never applied to `.cpp`/`.cc`/`.h`/etc.
_METAL_TYPE_QUALIFIER_KEYWORDS = frozenset({
    "kernel", "vertex", "fragment",
    "device", "constant", "threadgroup", "threadgroup_imageblock",
    "thread", "ray_data", "object_data",
})
_CUDA_TYPE_QUALIFIER_KEYWORDS = frozenset({
    "__global__", "__device__", "__host__", "__shared__", "__constant__",
    "__managed__", "__restrict__", "__forceinline__", "__noinline__",
    "__grid_constant__", "__launch_bounds__",
})
_CPP_DIALECT_TYPE_QUALIFIERS: dict[str, frozenset[str]] = {
    ".metal": _METAL_TYPE_QUALIFIER_KEYWORDS,
    ".cu": _CUDA_TYPE_QUALIFIER_KEYWORDS,
    ".cuh": _CUDA_TYPE_QUALIFIER_KEYWORDS,
}

def _c_collect_type_refs(node, source: bytes, generic: bool, out: list[tuple[str, str]]) -> None:
    """Walk a C type expression; append (name, role) tuples for user-defined types.
    Skips primitive types and qualifiers; recognises type_identifier."""
    if node is None or node.type in _C_PRIMITIVE_TYPE_NODES:
        return
    t = node.type
    if t == "type_identifier":
        text = _read_text(node, source)
        if text:
            out.append((text, "generic_arg" if generic else "type"))
        return
    if t in ("pointer_declarator", "reference_declarator", "array_declarator",
             "type_qualifier", "type_descriptor", "abstract_pointer_declarator",
             "abstract_reference_declarator", "abstract_array_declarator"):
        for c in node.children:
            if c.is_named:
                _c_collect_type_refs(c, source, generic, out)

def _cpp_type_parameters_in_scope(node, source: bytes) -> frozenset[str]:
    """Return C++ template type-parameter names visible from ``node``.

    A `template<typename T, class U>` binds `T`/`U` as local names, not corpus
    symbols. Walking up to every enclosing `template_declaration`'s
    `template_parameter_list` collects the names from its
    type-parameter children, including a template-template parameter's own name.
    A non-type parameter (`int N`) is a value, not a type, and is left alone.
    """
    names: set[str] = set()
    parameter_types = (
        "type_parameter_declaration", "optional_type_parameter_declaration",
        "variadic_type_parameter_declaration",
    )
    scope = node
    while scope is not None:
        for child in scope.children:
            if child.type != "template_parameter_list":
                continue
            for param in child.children:
                if param.type == "template_template_parameter_declaration":
                    param = next((c for c in param.children if c.type in parameter_types), None)
                if param is None or param.type not in parameter_types:
                    continue
                for sub in param.children:
                    if sub.type == "type_identifier":
                        name = _read_text(sub, source)
                        if name:
                            names.add(name)
                        break
        scope = scope.parent
    return frozenset(names)


class _CppStdName(str):
    """A type name that was written `std::`-qualified (`std::chrono::seconds` ->
    ``seconds``). The reference keeps its tail as its label, but it names the
    standard library, so ``ensure_named_node`` gives it a stub of its own that
    the corpus-wide rewire never maps onto a project symbol (#5219)."""
    __slots__ = ()


class _CppQualifiedName(str):
    """A type name written with a project qualifier (`Clock::duration` ->
    ``duration``, qualifier ``Clock``). The reference keeps its tail as its label;
    when no local declaration matches, ``ensure_named_node`` gives it a stub
    carrying the qualifier, and the corpus-wide rewire binds that stub only to a
    definition whose qualified name ends with ``Clock::duration`` (#5219)."""

    qualifier: str

    def __new__(cls, text: str, qualifier: str) -> "_CppQualifiedName":
        obj = super().__new__(cls, text)
        obj.qualifier = qualifier
        return obj


def _cpp_qualified_matches(qualified: str, qualifier: str, name: str) -> bool:
    """Whether a definition's qualified name `ns::Clock::duration` is what
    `Clock::duration` names: equal, or ending with it at a `::` boundary."""
    wanted = f"{qualifier}::{name}"
    return qualified == wanted or qualified.endswith("::" + wanted)


def _cpp_scope_path(scope_node, source: bytes) -> str | None:
    """`a::b` for the plain identifier scopes of a qualified name; a template scope
    contributes its base name (`Box<T>::item` -> ``Box``). None for any other form."""
    if scope_node.type in ("namespace_identifier", "type_identifier"):
        return _read_text(scope_node, source) or None
    if scope_node.type == "template_type":
        base = scope_node.child_by_field_name("name")
        return (_read_text(base, source) or None) if base is not None else None
    return None


def _cpp_namespace_aliases(root, source: bytes) -> dict[str, str]:
    """`namespace N = outer::net;` declared anywhere in a file -> ``{"N": "outer::net"}``.
    An alias bound to different targets within the file is left out: which one a
    use means depends on scope, so it stays unresolved rather than guessed (#5219)."""
    found: dict[str, set[str]] = {}
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type == "namespace_alias_definition":
            name = node.child_by_field_name("name")
            target = next((c for c in node.named_children
                           if c.start_byte > name.end_byte and c.type in (
                               "namespace_identifier", "nested_namespace_specifier")),
                          None) if name is not None else None
            if name is not None and target is not None:
                text = re.sub(r"\s+", "", _read_text(target, source)).lstrip(":")
                if text:
                    found.setdefault(_read_text(name, source), set()).add(text)
            continue
        stack.extend(node.children)
    return {alias: next(iter(targets)) for alias, targets in found.items() if len(targets) == 1}


def _cpp_expand_namespace_alias(qualifier: str, aliases: dict[str, str]) -> str:
    """`N::sub` with ``N`` an alias of ``outer::net`` -> ``outer::net::sub``. Chained
    aliases expand in turn; a cycle stops after a bounded number of steps."""
    for _ in range(8):
        head, sep, rest = qualifier.partition("::")
        target = aliases.get(head)
        if target is None:
            break
        qualifier = target + sep + rest
    return qualifier


def _cpp_collect_type_refs(node, source: bytes, generic: bool, out: list[tuple[str, str]],
                           skip: frozenset[str] | None = None,
                           dialect_quals: frozenset[str] = frozenset()) -> None:
    """Walk a C++ type expression; append (name, role) tuples.
    Resolves qualified_identifier tails (std::string → string) and template_type
    base + arguments (std::vector<HttpClient> → vector + HttpClient as generic_arg).

    Template type parameters in scope (``skip``) are local bindings, not
    references; emitting one mints a sourceless stub (the bare `t` god node a
    `template<typename T>` class or function would otherwise share corpus-wide).

    ``dialect_quals`` holds GPU C++-dialect qualifiers (Metal/CUDA; only non-empty
    for those file extensions) that tree-sitter-cpp misparses as a leading
    `type_identifier`; they are language keywords, not corpus symbols."""
    if node is None or node.type in _C_PRIMITIVE_TYPE_NODES:
        return
    if skip is None:
        skip = _cpp_type_parameters_in_scope(node, source)
    t = node.type
    if t == "type_identifier":
        text = _read_text(node, source)
        if text and text not in skip and text not in dialect_quals:
            out.append((text, "generic_arg" if generic else "type"))
        return
    if t == "qualified_identifier":
        name_node = node.child_by_field_name("name")
        scope_node = node.child_by_field_name("scope")
        if scope_node is not None and _read_text(scope_node, source) == "std":
            # `std::chrono::seconds`, `std::vector<HttpClient>`: the name is the
            # standard library's, never a project symbol; its template
            # arguments are still the project's own types.
            while name_node is not None and name_node.type == "qualified_identifier":
                name_node = name_node.child_by_field_name("name")
            if name_node is None:
                return
            role = "generic_arg" if generic else "type"
            if name_node.type == "type_identifier":
                text = _read_text(name_node, source)
                if text and text not in dialect_quals:
                    out.append((_CppStdName(text), role))
            elif name_node.type == "template_type":
                base = name_node.child_by_field_name("name")
                text = _read_text(base, source) if base is not None else ""
                if text and text not in dialect_quals:
                    out.append((_CppStdName(text), role))
                args_node = name_node.child_by_field_name("arguments")
                if args_node is not None:
                    for c in args_node.children:
                        if c.is_named:
                            _cpp_collect_type_refs(c, source, True, out, skip, dialect_quals)
            return
        # `Clock::duration`, `net::Conn`, `a::b::C<int>`: keep the written
        # qualifier with the tail, so a bare-name match elsewhere in the corpus
        # (a field `duration` in an unrelated struct) cannot claim it (#5219).
        scopes: list[str] = []
        while scope_node is not None and name_node is not None:
            part = _cpp_scope_path(scope_node, source)
            if part is None or part in skip:
                scopes = []
                break
            scopes.append(part)
            if name_node.type != "qualified_identifier":
                break
            scope_node = name_node.child_by_field_name("scope")
            name_node = name_node.child_by_field_name("name")
        if scopes and name_node is not None and name_node.type in ("type_identifier", "template_type"):
            role = "generic_arg" if generic else "type"
            qualifier = "::".join(scopes)
            base = name_node if name_node.type == "type_identifier" else name_node.child_by_field_name("name")
            text = _read_text(base, source) if base is not None else ""
            if text and text not in dialect_quals:
                out.append((_CppQualifiedName(text, qualifier), role))
            args_node = name_node.child_by_field_name("arguments") if name_node.type == "template_type" else None
            if args_node is not None:
                for c in args_node.children:
                    if c.is_named:
                        _cpp_collect_type_refs(c, source, True, out, skip, dialect_quals)
            return
        name_node = node.child_by_field_name("name")
        if name_node is not None:
            _cpp_collect_type_refs(name_node, source, generic, out, skip, dialect_quals)
        return
    if t == "template_type":
        name_node = node.child_by_field_name("name")
        if name_node is not None:
            text = _read_text(name_node, source)
            if text and text not in skip and text not in dialect_quals:
                out.append((text, "generic_arg" if generic else "type"))
        args_node = node.child_by_field_name("arguments")
        if args_node is not None:
            for c in args_node.children:
                if c.is_named:
                    _cpp_collect_type_refs(c, source, True, out, skip, dialect_quals)
        return
    if t in ("type_descriptor", "pointer_declarator", "reference_declarator",
             "array_declarator", "type_qualifier", "abstract_pointer_declarator",
             "abstract_reference_declarator", "abstract_array_declarator"):
        for c in node.children:
            if c.is_named:
                _cpp_collect_type_refs(c, source, generic, out, skip, dialect_quals)

def _scala_given_synthetic_name(node, source: bytes) -> str | None:
    """A stable label for an anonymous Scala 3 given (`given Show[Int] with`).

    Derived from the implemented type's base name so the given instance gets its
    own scope (`given Show` -> id `..._given_show`), distinct from the trait type
    node `Show` (`..._show`); otherwise its members would be dropped or leak to
    file scope (#4130). Deterministic (no line numbers): two anonymous givens for
    the same type in one file are a Scala ambiguity error, so no real collision.
    """
    for c in node.children:
        base = None
        if c.type == "generic_type":
            base = next(
                (cc for cc in c.children
                 if cc.type in ("type_identifier", "stable_type_identifier", "identifier")),
                None,
            )
        elif c.type in ("type_identifier", "stable_type_identifier"):
            base = c
        if base is not None:
            text = _read_text(base, source).strip()
            if text:
                return f"given {text}"
    return "given"


def _scala_type_parameters_in_scope(node, source: bytes) -> frozenset[str]:
    """Return Scala type-parameter names visible from ``node``.

    A `class Box[T]` / `def map[R](...)` binds `T`/`R` as local names, not
    corpus symbols. Walking up to every enclosing declaration's `type_parameters`
    list (the use site is `type_arguments`, a distinct node, so an instantiation
    argument is never collected) collects them for the scope skip set. A
    variance-annotated parameter (`[+A]`/`[-B]`) wraps its name one level
    deeper. A bound (`[A: Ordering]`, `[T <: Base]`) names a real type, not a
    parameter, so its `context_bound`/`upper_bound`/`lower_bound` node is skipped.
    """
    names: set[str] = set()
    scope = node
    while scope is not None:
        for child in scope.children:
            if child.type != "type_parameters":
                continue
            for param in child.children:
                if param.type in ("identifier", "type_identifier"):
                    name = _read_text(param, source)
                    if name:
                        names.add(name)
                elif param.type in ("covariant_type_parameter", "contravariant_type_parameter"):
                    for sub in param.children:
                        if sub.type in ("identifier", "type_identifier"):
                            name = _read_text(sub, source)
                            if name:
                                names.add(name)
                            break
        scope = scope.parent
    return frozenset(names)


def _scala_collect_type_refs(node, source: bytes, generic: bool, out: list[tuple[str, str]],
                             skip: frozenset[str] | None = None) -> None:
    """Walk a Scala type expression; append (name, role) tuples.
    Handles type_identifier, generic_type (List[T]), and common type wrappers.

    Generic type parameters in scope (``skip``) are local bindings, not
    references; emitting one mints a sourceless stub (the bare `t` god node a
    `[T]` class or method would otherwise share corpus-wide)."""
    if node is None:
        return
    if skip is None:
        skip = _scala_type_parameters_in_scope(node, source)
    t = node.type
    if t == "type_identifier":
        text = _read_text(node, source)
        if text and text not in skip:
            out.append((text, "generic_arg" if generic else "type"))
        return
    if t == "generic_type":
        base = node.child_by_field_name("type")
        if base is None:
            for c in node.children:
                if c.type == "type_identifier":
                    base = c
                    break
        if base is not None and base.type == "type_identifier":
            text = _read_text(base, source)
            if text and text not in skip:
                out.append((text, "generic_arg" if generic else "type"))
        for c in node.children:
            if c.type == "type_arguments":
                for arg in c.children:
                    if arg.is_named:
                        _scala_collect_type_refs(arg, source, True, out, skip)
        return
    # `os: Opt*` and the by-name `o: => Opt` wrap the parameter type.
    if t in ("compound_type", "infix_type", "function_type", "tuple_type",
             "annotated_type", "projected_type", "repeated_parameter_type",
             "lazy_parameter_type"):
        for c in node.children:
            if c.is_named:
                _scala_collect_type_refs(c, source, generic, out, skip)
    # A `match type` (`type Elem[X] = X match { case String => Char }`) names a
    # real type in every case clause -- both the type it discriminates on and
    # the type it yields. Without these two the walker returned nothing for a
    # match type even when correctly dispatched (#2049). Recursing over named
    # children matches how `compound_type` is already handled above.
    if t in ("match_type", "type_case_clause"):
        for c in node.children:
            if c.is_named:
                _scala_collect_type_refs(c, source, generic, out, skip)


def _scala_collect_context_bounds(
    tp_node, source: bytes, out: list[tuple[str, str]]
) -> None:
    """Collect the types named by a ``type_parameters`` node's context bounds.

    ``def sort[A: Ordering]`` desugars to an implicit ``Ordering[A]``, so the
    bound is a real dependency the function has on that typeclass -- but
    ``context_bound`` was not referenced anywhere in the extractor, so the
    dependency was invisible wherever it appeared (#2046).

    A ``context_bound`` is a direct child of ``type_parameters``, one per bound.
    A higher-kinded parameter nests a further ``type_parameters`` for its own
    arity brackets (``def program[F[_]: Async: Temporal]``), so this recurses
    rather than reading direct children only -- otherwise both bounds on
    ``program`` are missed.

    ``upper_bound`` (``[T <: Comparable[T]]``) is a distinct node type and is
    deliberately not matched here: a subtype constraint is not a dependency, so
    emitting an edge for it would assert something the source does not say.
    """
    if tp_node is None:
        return
    for c in tp_node.children:
        if c.type == "type_parameters":
            _scala_collect_context_bounds(c, source, out)
        elif c.type == "context_bound":
            bound_type = c.child_by_field_name("type")
            if bound_type is not None:
                _scala_collect_type_refs(bound_type, source, False, out)


def _python_collect_param_refs(params_node, source: bytes) -> list[tuple[str, str]]:
    """Collect type refs from each typed parameter under a `parameters` node."""
    out: list[tuple[str, str]] = []
    if params_node is None:
        return out
    skip = _python_type_parameters_in_scope(params_node, source)
    for child in params_node.children:
        if child.type in ("typed_parameter", "typed_default_parameter"):
            type_node = child.child_by_field_name("type")
            _python_collect_type_refs(type_node, source, False, out, skip)
    return out

# pytest fixtures (#ISSUE). A test or fixture names a fixture as a parameter:
# `def test_x(runner): runner.invoke(cli)`, with `runner` defined in the same
# file or a conftest.py above it. The parameter has no annotation, so it is
# typed from what the fixture returns.
_PYTEST_FIXTURE_DECORATORS = frozenset({"pytest.fixture", "fixture", "pytest_asyncio.fixture"})
_PYTHON_ITERATOR_WRAPPERS = frozenset({
    "Iterator", "Iterable", "Generator", "AsyncIterator", "AsyncIterable", "AsyncGenerator",
})
# A fixture whose returned type is unknown still shadows one further up.
PYTEST_FIXTURE_UNTYPED = "?"


def _python_is_pytest_fixture(func_node, source: bytes) -> bool:
    parent = func_node.parent
    if parent is None or parent.type != "decorated_definition":
        return False
    for dec in parent.children:
        if dec.type != "decorator":
            continue
        expr = next(iter(dec.named_children), None)
        if expr is not None and expr.type == "call":
            expr = expr.child_by_field_name("function")
        if expr is not None and _read_text(expr, source) in _PYTEST_FIXTURE_DECORATORS:
            return True
    return False


def _python_base_name_node(arg):
    """The `identifier` a Python class base names, or None.

    A parameterized base (`Base[T]`, `Repo[User]`) parses as a `subscript`
    whose `value` field is the base itself; the `[...]` holds only type
    arguments. `mod.Base`, `mod.Base[T]` and calls stay None.

    Known limitation: a subscript whose value is a plain identifier that is not
    a type (`class Dyn(registry['k'])`) is indistinguishable from `Base[int]`
    at the AST level, so it yields the identifier (`registry`) here and may emit
    a spurious `inherits` edge. Harmless unless a corpus class is literally named
    `registry`; the common generic case dominates.
    """
    if arg.type == "subscript":
        arg = arg.child_by_field_name("value")
    return arg if arg is not None and arg.type == "identifier" else None


def _python_annotation_class(type_node, source: bytes) -> str | None:
    """`Client`, `mod.Client`, or the item of `Iterator[Client]` /
    `Generator[Client, None, None]` (a yield fixture); anything else is None."""
    node = type_node
    while node is not None and node.type == "type":
        node = next(iter(node.named_children), None)
    if node is None:
        return None
    if node.type == "generic_type":
        head = next((c for c in node.named_children if c.type in ("identifier", "attribute")), None)
        params = next((c for c in node.named_children if c.type == "type_parameter"), None)
        if head is None or params is None:
            return None
        if _read_text(head, source).rsplit(".", 1)[-1] not in _PYTHON_ITERATOR_WRAPPERS:
            return None
        return _python_annotation_class(next(iter(params.named_children), None), source)
    if node.type not in ("identifier", "attribute"):
        return None
    name = _read_text(node, source).rsplit(".", 1)[-1]
    return name if name[:1].isupper() else None


def _python_fixture_type(func_node, source: bytes, local_types: dict[str, str | None]) -> str:
    """The class a fixture returns or yields: its return annotation, else every
    `return` / `yield` naming one class (`return CliRunner()`, `yield client`
    after `client = Client()`). Anything else is PYTEST_FIXTURE_UNTYPED."""
    ret = func_node.child_by_field_name("return_type")
    if ret is not None:
        return _python_annotation_class(ret, source) or PYTEST_FIXTURE_UNTYPED
    found: set[str | None] = set()
    body = func_node.child_by_field_name("body")
    stack = list(body.children) if body is not None else []
    while stack:
        node = stack.pop()
        if node.type in ("function_definition", "class_definition", "lambda"):
            continue
        value = None
        if node.type == "return_statement":
            value = next(iter(node.named_children), None)
        elif node.type == "yield":
            value = next(iter(node.named_children), None)
        else:
            stack.extend(node.children)
            continue
        if value is None:
            continue
        if value.type == "call":
            fn = value.child_by_field_name("function")
            name = _read_text(fn, source).rsplit(".", 1)[-1] if fn is not None and fn.type in ("identifier", "attribute") else ""
            found.add(name if name[:1].isupper() else None)
        elif value.type == "identifier":
            found.add(local_types.get(_read_text(value, source)))
        else:
            found.add(None)
    if len(found) == 1:
        only = next(iter(found))
        if only:
            return only
    return PYTEST_FIXTURE_UNTYPED


def _python_untouched_params(func_node, source: bytes) -> set[str]:
    """Parameters with no annotation and no default that the body never rebinds:
    the ones pytest may fill with a fixture."""
    params = func_node.child_by_field_name("parameters")
    names: set[str] = set()
    if params is not None:
        for child in params.children:
            if child.type == "identifier":
                names.add(_read_text(child, source))
    rebound: set[str] = set()
    body = func_node.child_by_field_name("body")
    stack = list(body.children) if body is not None else []
    while stack:
        node = stack.pop()
        if node.type in ("function_definition", "class_definition", "lambda"):
            continue
        if node.type in ("assignment", "augmented_assignment", "for_statement", "for_in_clause"):
            _python_collect_assignment_targets(node.child_by_field_name("left"), source, rebound)
        elif node.type == "named_expression":
            _python_collect_assignment_targets(node.child_by_field_name("name"), source, rebound)
        elif node.type in ("as_pattern_target", "global_statement", "nonlocal_statement", "delete_statement"):
            stack_ids = [node]
            while stack_ids:
                cur = stack_ids.pop()
                if cur.type == "identifier":
                    rebound.add(_read_text(cur, source))
                stack_ids.extend(cur.children)
        stack.extend(node.children)
    return names - rebound - {"self", "cls"}


def _python_is_test_module(str_path: str) -> bool:
    name = str_path.replace("\\", "/").rsplit("/", 1)[-1]
    return name == "conftest.py" or (name.startswith("test_") and name.endswith(".py")) or name.endswith("_test.py")



def _python_collect_assignment_targets(node, source: bytes, out: set[str]) -> None:
    """Identifiers bound as `pattern` targets under a Python AST subtree.

    Recurses through `pattern_list` / `tuple_pattern` / `list_pattern` so tuple
    unpacking (`a, b = ...`, `for a, b in ...`) contributes every bound name.
    """
    if node is None:
        return
    if node.type == "identifier":
        out.add(_read_text(node, source))
        return
    if node.type in ("pattern_list", "tuple_pattern", "list_pattern"):
        for c in node.children:
            _python_collect_assignment_targets(c, source, out)


def _python_import_bound_names(node, source: bytes) -> list[str]:
    """Local names an `import_statement`/`import_from_statement` node binds.

    A plain `import x` binds `x`; `import x as y` binds `y`; `from m import
    x` binds `x`; `from m import x as y` binds `y`. `from m import *` binds
    no name graphify can see without resolving the imported module, so the
    wildcard contributes nothing here, same convention as the receiver
    shadow checker's own `import_names` this mirrors.
    """
    names: list[str] = []
    past_import = False
    for item in node.children:
        if item.type == "import":
            past_import = True
            continue
        if not past_import:
            continue
        if item.type == "aliased_import":
            alias = item.child_by_field_name("alias")
            if alias is not None:
                names.append(_read_text(alias, source))
        elif item.type == "dotted_name":
            names.append(_read_text(item, source).split(".")[0])
    return names


def _python_local_import_names(func_def_node, source: bytes) -> frozenset[str]:
    """Names a Python function body's OWN `import`/`from ... import` statements
    bind, not descending into nested `function_definition`/`class_definition`/
    `lambda` subtrees (their imports belong to a different scope).

    A narrower, import-only analogue of `_python_local_bound_names`: kept
    separate so the bare-call lexical resolution guard built on it (#5421)
    does not also start suppressing the parameter-shadowing case, which is a
    distinct, already-tracked issue (#5418).

    Memoized per (scope byte range) for the file being extracted, exactly like
    `_js_local_bound_names`. The guard asks for the ENCLOSING scope's set once
    per bare call site, so a function holding N call sites walked its whole body
    N times — quadratic in function size, and the dominant cost of a cold Python
    extraction (49 M walk frames, 38% of the per-file CPU on graphify's own
    source, concentrated in the handful of big files that set the pool's tail:
    one 318 KB module took 61 s of a 385 s serial run). Byte ranges are unique
    only within one file, so `_extract_generic` clears the memo per file.
    """
    key = (func_def_node.start_byte, func_def_node.end_byte)
    cached = _PYTHON_LOCAL_IMPORT_CACHE.get(key)
    if cached is None:
        cached = frozenset(_python_local_import_names_uncached(func_def_node, source))
        _PYTHON_LOCAL_IMPORT_CACHE[key] = cached
    return cached


# (scope start, scope end) -> the names its own import statements bind, for the
# file currently being extracted (see _python_local_import_names).
_PYTHON_LOCAL_IMPORT_CACHE: dict[tuple[int, int], frozenset[str]] = {}


def _python_local_import_cache_clear() -> None:
    _PYTHON_LOCAL_IMPORT_CACHE.clear()


def _python_local_import_names_uncached(func_def_node, source: bytes) -> set[str]:
    bound: set[str] = set()

    def walk(n) -> None:
        for child in n.children:
            t = child.type
            if t in ("function_definition", "class_definition", "lambda"):
                continue
            if t in ("import_statement", "import_from_statement"):
                bound.update(_python_import_bound_names(child, source))
            walk(child)

    body = func_def_node.child_by_field_name("body")
    if body is not None:
        walk(body)
    return bound


def _python_call_shadowed_by_local_import(node, callee_name: str, source: bytes) -> bool:
    """Does an enclosing Python function body, or a directly enclosing class
    body, bind `callee_name` via its OWN `import`/`from ... import` statement?

    A function-local import is only valid in its own lexical scope: `from m
    import x` inside `caller()` binds `x` there, so a bare `x()` call in that
    body names the imported symbol, not a same-named module-level function or
    class elsewhere in the file (#5421). A closure keeps this binding visible
    to a nested `def` too, so a miss at the nearest enclosing function climbs
    to the next enclosing function, same as a captured parameter would be
    (#5421's deep, nested closure case). A class body is not part of that
    chain: its own bindings are invisible to its methods without `self`/the
    class name, so a class is checked only when `node` sits directly in its
    body (not inside one of its methods), and climbing past a class (from a
    nested method, or from the class's own decorator/base list, evaluated
    before the class exists) never counts that class's own imports, though it
    still continues on to whatever scope encloses the class. Requires the
    walk to have arrived through a function's own body, not its
    parameters/decorators or a default/annotation value (which evaluate in
    the scope around it): a call reached that way is left unshadowed and the
    walk stops there rather than climbing further, a narrow gap this
    conservative check accepts rather than risk suppressing a real edge.
    """
    n = node
    own_scope = True
    while (parent := n.parent) is not None:
        if parent.type == "class_definition" and not own_scope:
            # A class scope never propagates its own bindings to a nested
            # method or a nested class, whether climbing up from one or
            # reached through this class's own decorator/base list: skip it
            # and keep climbing to whatever encloses it, which a nested
            # method CAN still close over.
            n = parent
            continue
        if parent.type in ("function_definition", "class_definition"):
            body = parent.child_by_field_name("body")
            if body is not None and n == body:
                if callee_name in _python_local_import_names(parent, source):
                    return True
                own_scope = False
                n = parent
                continue
            return False
        n = parent
    return False

# Languages whose `self`/`this` member calls bind through _self_call_target.
_SELF_CALL_LANGUAGES = frozenset({
    "tree_sitter_python", "tree_sitter_javascript", "tree_sitter_typescript",
    "tree_sitter_swift", "tree_sitter_ruby", "tree_sitter_php",
})

def _self_call_target(
    caller_nid: str,
    callee: str,
    receiver: str,
    label_to_nid: dict[str, str],
    scope_parents: dict[str, str],
    method_owner: dict[str, str],
    methods_by_owner: dict[tuple[str, str], str],
    class_bases: dict[str, list[str]],
    walk_bases: bool = True,
    require_method_owner: bool = False,
) -> str | None:
    """In-file target of a known current-instance or base-instance method call.

    ``walk_bases=False`` stops after the caller's own class and otherwise keeps
    the plain lookup: JS/TS `extends` edges come from the later symbol pass, so
    the chain is unknown here and an inherited `this.m()` must not be refused.

    The receiver is the caller's own instance, so the lookup starts at the
    enclosing class (skipped for `super`) and walks its in-file bases one level
    at a time, nearest first, the order the ObjC resolver already uses for
    `self`. Two hits on one level are a multiple-inheritance tie this pass
    cannot order, so neither is bound. A method of a class outside that chain is
    never the target: the file-wide name map used to hand `self.save()` in one
    class to whichever class declared save() last. A file-wide hit that is not
    a method (a module-level callable stored on the instance) still binds, as
    before.
    """
    scope: str | None = caller_nid
    while scope and scope not in method_owner:
        scope = scope_parents.get(scope)
    fallback = label_to_nid.get(callee)
    if not scope:
        return None if (require_method_owner or receiver == "super") else fallback
    level = [method_owner[scope]]
    seen: set[str] = set()
    skip_own = receiver == "super"
    while level:
        seen.update(level)
        if not skip_own:
            hits = {methods_by_owner[(c, callee)] for c in level if (c, callee) in methods_by_owner}
            if hits:
                return hits.pop() if len(hits) == 1 else None
        if not walk_bases:
            # JS/TS: the `extends` chain is unknown at this pass. An inherited
            # `this.m()` must keep the plain lookup, but `super.m()` can never
            # mean the caller's own method, so a file-wide fallback here is just
            # a wrong self-loop onto the overriding method — fail closed instead.
            return None if skip_own else fallback
        skip_own = False
        level = list(dict.fromkeys(
            base for c in level for base in class_bases.get(c, ()) if base not in seen
        ))
    return None if (fallback in method_owner or receiver == "super") else fallback

# Languages whose unqualified `m()` call binds through _lexical_call_target, with
# the relations that bring a supertype's methods into a class: a Java interface's
# and a Scala trait's are inherited, a C# interface's are not (_lexical_class_bases
# skips those by name, so a class called IOBase is still a base). Kotlin is left
# out: it falls back to a top-level function when a member's parameters do not fit.
_LEXICAL_CALL_LANGUAGES = {
    "tree_sitter_java": ("inherits", "implements"),
    "tree_sitter_c_sharp": ("inherits", "implements"),
    "tree_sitter_scala": ("inherits", "mixes_in"),
    "tree_sitter_cpp": ("inherits",),
}

def _lexical_class_bases(
    edges: list[dict],
    relations: tuple[str, ...],
    label_by_nid: dict[str, str],
    nid_to_sf: dict[str, str],
    method_owner: dict[str, str],
    methods_by_owner: dict[tuple[str, str], str],
    class_parent: dict[str, str],
    interfaces: set[str],
) -> dict[str, list[str]]:
    """Supertypes of each class, in declaration order, for _lexical_call_target.

    Targets named in ``interfaces`` (C#: those the file declares) are left out. A
    base declared further down the file is still a sourceless stub during the call
    walk, so it is read as the one class of this file that bears its name; two such
    classes, or none, leave it a stub. An anonymous class (a class inside a method)
    is labelled with the type after its ``new``, which is read the same way.
    """
    supers = [e for e in edges if e["relation"] in relations and label_by_nid.get(e["target"]) not in interfaces]
    by_name: dict[str, list[str]] = {}
    for nid in dict.fromkeys([owner for owner, _ in methods_by_owner] + [e["source"] for e in supers]):
        if class_parent.get(nid) not in method_owner:   # an anonymous class is labelled with its base
            by_name.setdefault(label_by_nid.get(nid, ""), []).append(nid)
    bases: dict[str, list[str]] = {}
    for e in supers:
        target = e["target"]
        if not nid_to_sf.get(target):
            named = by_name.get(label_by_nid.get(target, ""), [])
            if len(named) == 1:
                target = named[0]
        bases.setdefault(e["source"], []).append(target)
    for nid, outer in class_parent.items():
        if outer in method_owner:
            named = by_name.get(label_by_nid.get(nid, "").split("<", 1)[0].strip(), [])
            if len(named) == 1:
                bases.setdefault(nid, []).append(named[0])
    return bases

def _lexical_call_target(
    caller_nid: str,
    callee: str,
    label_to_nid: dict[str, str],
    method_owner: dict[str, str],
    methods_by_owner: dict[tuple[str, str], str],
    class_bases: dict[str, list[str]],
    class_parent: dict[str, str],
) -> str | None:
    """In-file target of an unqualified call ``m()`` made from a method.

    The nearest class that has an ``m``: the caller's own class and its in-file
    bases (nearest first, as _self_call_target walks them), then the class around
    it, and so on outward; an anonymous class steps out through the method that
    holds it. Two hits on one level are a tie this pass cannot order: neither is
    bound. A name no class on that path declares (a free function, a constructor
    call) keeps the file-wide lookup, as does a walk that reaches a nested class
    shared by several classes of one name, since which class lies around it is
    unknown. A supertype outside this file is invisible, so a method inherited
    from it can lose to an enclosing class that declares the same name.
    """
    cls: str | None = method_owner.get(caller_nid, caller_nid)
    visited: set[str] = set()
    while cls and cls not in visited:
        visited.add(cls)
        level = [cls]
        seen: set[str] = set()
        while level:
            seen.update(level)
            hits = {methods_by_owner[(c, callee)] for c in level if (c, callee) in methods_by_owner}
            if hits:
                return hits.pop() if len(hits) == 1 else None
            level = list(dict.fromkeys(
                base for c in level for base in class_bases.get(c, ()) if base not in seen
            ))
        outer = class_parent.get(cls)
        cls = method_owner.get(outer, outer) if outer else None
    fallback = label_to_nid.get(callee)
    return None if fallback in method_owner else fallback

def _scala_linearization(
    cls: str, class_bases: dict[str, list[str]], orders: dict[str, list[str]],
) -> list[str]:
    """``cls`` and its in-file bases, in the order Scala looks a member up.

    The rightmost base comes first, and a base reached twice counts where it
    comes last, so an override precedes what it overrides. ``orders`` keeps the
    results for the file.
    """
    pending = [] if cls in orders else [cls]
    while pending:
        current = pending[-1]
        bases = class_bases.get(current, ())
        if current not in orders:
            orders[current] = []  # a cycle, which only broken source has, ends here
            pending += [base for base in bases if base not in orders]
            continue
        order = [current, *(c for base in reversed(bases) for c in orders[base])]
        orders[current] = list(reversed(dict.fromkeys(reversed(order))))
        pending.pop()
    return orders[cls]

def _scala_member_target(
    owner: str,
    callee: str,
    methods_by_owner: dict[tuple[str, str], str],
    class_bases: dict[str, list[str]],
    concrete: set[str],
    orders: dict[str, list[str]],
    *,
    inherited: bool = False,
) -> str | None:
    """The ``callee`` that ``owner`` declares or inherits in this file.

    ``inherited`` (``super.m()``) skips the owner's own. A method with a body
    wins over one a later trait only declares.
    """
    if not inherited and (owner, callee) in methods_by_owner:
        return methods_by_owner[owner, callee]
    found = [methods_by_owner[c, callee] for c in _scala_linearization(owner, class_bases, orders)[1:]
             if (c, callee) in methods_by_owner]
    return next((nid for nid in found if nid in concrete), found[0] if found else None)

_PYTHON_COMPREHENSIONS = (
    "list_comprehension", "set_comprehension", "dictionary_comprehension", "generator_expression",
)


def _python_receiver_bound_locally(
    call, name: str, source: bytes, cache: dict[int, tuple[set[str], set[str]]],
) -> bool:
    """Check comprehension targets and function locals in scope at ``call``."""
    node = call
    while (parent := node.parent) is not None:
        if parent.type in _PYTHON_COMPREHENSIONS:
            clauses = [child for child in parent.named_children if child.type == "for_in_clause"]
            if clauses and node == clauses[0]:
                iterable = node.child_by_field_name("right")
                # Python evaluates the first iterable in the enclosing scope.
                if iterable is not None and iterable.start_byte <= call.start_byte < iterable.end_byte:
                    node = parent
                    continue
            names: set[str] = set()
            for clause in clauses:
                _python_collect_assignment_targets(clause.child_by_field_name("left"), source, names)
            if name in names:
                return True
        elif parent.type == "function_definition" and node == parent.child_by_field_name("body"):
            if parent.id not in cache:
                cache[parent.id] = (
                    _python_local_bound_names(parent, source, comprehension_targets=False),
                    _python_global_names(parent, source),
                )
            locals_, globals_ = cache[parent.id]
            if name in globals_:
                return False
            if name in locals_:
                return True
        # A class body can still close over a surrounding function's locals.
        node = parent
    return False


def _python_collect_as_target(node, source: bytes, out: set[str]) -> None:
    """Names bound by the `as` target of a `with_item` or `except_clause`.

    tree-sitter-python puts the target on a nested `as_pattern` (`with_item ->
    as_pattern[alias] -> as_pattern_target`), not on the item itself, so reading
    an `alias` field off the item finds nothing (#6159).
    """
    alias = node.child_by_field_name("alias")
    if alias is None:
        for child in node.named_children:
            if child.type == "as_pattern":
                alias = child.child_by_field_name("alias")
                break
    if alias is None:
        return
    pending = [alias]
    while pending:
        node = pending.pop()
        if node.type == "identifier":
            out.add(_read_text(node, source))
        elif node.type in ("as_pattern_target", "tuple", "list", "list_splat",
                           "parenthesized_expression", "pattern_list",
                           "tuple_pattern", "list_pattern"):
            # `as (a, b)` / `as [a, *b]` parse as expression nodes here.
            pending.extend(node.named_children)


def _python_collect_case_captures(node, source: bytes, out: set[str]) -> None:
    """Names a `match` case pattern captures.

    A bare name (`case x`, `[x, *rest]`, `{"k": x}`, `P(a=x)`, `... as x`)
    binds a local. A dotted name (`case Color.RED`) is a value pattern, a class
    pattern's class name is a reference, and a keyword pattern's keyword names
    an attribute; none of those bind anything.
    """
    t = node.type
    if t == "dotted_name":
        parts = [c for c in node.named_children if c.type == "identifier"]
        if len(parts) == 1:
            out.add(_read_text(parts[0], source))
        return
    if t in ("splat_pattern", "as_pattern"):
        for child in node.named_children:
            if child.type == "identifier":
                out.add(_read_text(child, source))
            else:
                _python_collect_case_captures(child, source, out)
        return
    if t == "class_pattern":
        for child in node.named_children:
            if child.type != "dotted_name":
                _python_collect_case_captures(child, source, out)
        return
    if t == "keyword_pattern":
        for child in node.named_children[1:]:
            _python_collect_case_captures(child, source, out)
        return
    if t == "dict_pattern":
        for child in node.children_by_field_name("value"):
            _python_collect_case_captures(child, source, out)
        for child in node.named_children:
            if child.type == "splat_pattern":
                _python_collect_case_captures(child, source, out)
        return
    for child in node.named_children:
        _python_collect_case_captures(child, source, out)


def _python_local_bound_names(
    func_def_node, source: bytes, *, comprehension_targets: bool = True
) -> set[str]:
    """Names bound LOCALLY inside a Python function: parameters plus assignment,
    `for`, `with ... as`, `except ... as`, `match` capture, walrus and
    comprehension targets.

    Used by the indirect-dispatch guard to reject a call-argument identifier that
    is a parameter or a local binding — it names a local value, not the module-
    level function/class that happens to share the name. Nested `function_definition`
    and `class_definition` subtrees are NOT descended into: their bindings belong
    to a different scope.

    `comprehension_targets=False` leaves out comprehension `for` targets, which
    Python binds in the comprehension's own scope: a function nested in this one
    does not see them (#5658).
    """
    bound: set[str] = set()
    bound |= _python_param_names(func_def_node.child_by_field_name("parameters"), source)
    loop_types = ("for_statement", "for_in_clause") if comprehension_targets else ("for_statement",)

    def walk(n) -> None:
        for child in n.children:
            t = child.type
            if t in ("function_definition", "class_definition", "lambda"):
                continue  # inner scope — its bindings are not this function's locals
            if t == "assignment":
                _python_collect_assignment_targets(
                    child.child_by_field_name("left"), source, bound
                )
            elif t in loop_types:
                _python_collect_assignment_targets(
                    child.child_by_field_name("left"), source, bound
                )
            elif t == "with_statement":
                for item in child.children:
                    if item.type == "with_clause":
                        for wi in item.children:
                            if wi.type == "with_item":
                                _python_collect_as_target(wi, source, bound)
            elif t == "except_clause":  # `except E as e` and `except* E as e`
                _python_collect_as_target(child, source, bound)
            elif t == "case_clause":  # `match` capture patterns (#6159)
                for pattern in child.children:
                    if pattern.type == "case_pattern":
                        _python_collect_case_captures(pattern, source, bound)
            elif t == "named_expression":  # walrus :=
                _python_collect_assignment_targets(
                    child.child_by_field_name("name"), source, bound
                )
            walk(child)

    body = func_def_node.child_by_field_name("body")
    if body is not None:
        walk(body)
    return bound


def _python_global_names(func_def_node, source: bytes) -> set[str]:
    """Names a Python function declares `global` (not in nested scopes)."""
    names: set[str] = set()

    def walk(n) -> None:
        for child in n.children:
            t = child.type
            if t in ("function_definition", "class_definition", "lambda"):
                continue
            if t == "global_statement":
                names.update(
                    _read_text(c, source) for c in child.children if c.type == "identifier"
                )
                continue
            walk(child)

    body = func_def_node.child_by_field_name("body")
    if body is not None:
        walk(body)
    return names

def _python_module_bound_names(
    root, source: bytes, *, comprehension_targets: bool = True
) -> set[str]:
    """Names rebound by assignment at MODULE scope (top-level `x = ...`, `for`, walrus).

    The module-scope analogue of the per-function shadow set: a dispatch-table value
    whose name is reassigned to data at module level (`handler = build()`) names that
    value, not a same-named function, so it must not manufacture an indirect edge.
    Function and class bodies are not descended into — their bindings are local.

    `comprehension_targets=False` leaves out comprehension `for` targets, which a
    function of the module does not see.
    """
    bound: set[str] = set()
    loop_types = ("for_statement", "for_in_clause") if comprehension_targets else ("for_statement",)

    def walk(n) -> None:
        for child in n.children:
            t = child.type
            if t in ("function_definition", "class_definition", "lambda"):
                continue  # inner scope — not a module-level binding
            if t == "assignment":
                _python_collect_assignment_targets(
                    child.child_by_field_name("left"), source, bound
                )
            elif t in loop_types:
                _python_collect_assignment_targets(
                    child.child_by_field_name("left"), source, bound
                )
            elif t == "named_expression":  # walrus :=
                _python_collect_assignment_targets(
                    child.child_by_field_name("name"), source, bound
                )
            walk(child)

    walk(root)
    return bound


# Names that can rebind an import without leaving an assignment in the AST, as
# the raw source bytes (see the scan in _python_receiver_shadow_checker).
_PYTHON_DYNAMIC_BINDING_NAMES: frozenset[bytes] = frozenset(
    (b"exec", b"eval", b"globals", b"locals", b"vars", b"setattr", b"delattr")
)
_PYTHON_DYNAMIC_BINDING_LENGTHS: frozenset[int] = frozenset(
    len(name) for name in _PYTHON_DYNAMIC_BINDING_NAMES
)


def _python_receiver_shadow_checker(root, source: bytes, *, module_bindings=None):
    """Conservative lexical guard for a module or proved module-instance receiver.

    A module-root plain import is the only eligible binding. Other bindings in
    any enclosing scope make the receiver unsafe, regardless of statement order.
    Cache each scope scan because every member call in that scope asks again.
    """
    scope_types = {"module", "function_definition", "class_definition", "lambda"}
    scopes: dict[int, tuple[set[str], dict[str, int], bool]] = {}
    # A nested function can mutate module/captured bindings later. Dynamic
    # namespace operations can also replace an import without an assignment AST.
    dynamic_binding = False
    pending = [root]
    while pending:
        candidate = pending.pop()
        # Namespace mutators can be called directly, qualified, or saved under
        # an alias. Reject references as well as calls, including imported aliases.
        if candidate.type in {"global_statement", "nonlocal_statement"}:
            dynamic_binding = True
            break
        if candidate.type == "identifier":
            # Matched as bytes, and only for an identifier whose length is one
            # of the seven names': this scan visits every named node in the
            # file, and decoding each identifier to compare seven ASCII names
            # was all it cost. Same answer either way -- a replacement
            # character cannot equal an ASCII name, and no non-ASCII text
            # decodes to one.
            start, end = candidate.start_byte, candidate.end_byte
            if (end - start) in _PYTHON_DYNAMIC_BINDING_LENGTHS and \
                    source[start:end] in _PYTHON_DYNAMIC_BINDING_NAMES:
                dynamic_binding = True
                break
        pending.extend(candidate.named_children)

    def target_names(node, names: set[str]) -> bool:
        if node is None:
            return False
        if node.type == "identifier":
            names.add(_read_text(node, source))
            return True
        if node.type in {"tuple_pattern", "list_pattern", "pattern_list",
                         "parenthesized_expression", "as_pattern_target"}:
            return all(target_names(c, names) for c in node.named_children)
        if node.type in {"attribute", "subscript"}:
            return target_names(node.child_by_field_name("object") or node.named_children[0], names)
        return False

    def import_names(node) -> list[str] | None:
        names: list[str] = []
        past_import = False
        for item in node.children:
            if item.type == "import":
                past_import = True
                continue
            if not past_import:
                continue
            if item.type == "aliased_import":
                alias = item.child_by_field_name("alias")
                if alias is None:
                    return None
                names.append(_read_text(alias, source))
            elif item.type == "dotted_name":
                names.append(_read_text(item, source).split(".")[0])
            elif item.type == "wildcard_import":
                return None
        return names

    def facts(scope):
        key = scope.id
        if key in scopes:
            return scopes[key]
        bound: set[str] = set()
        plain_imports: dict[str, int] = {}
        unsafe = bool(scope.has_error or scope.child_by_field_name("type_parameters")
                      or (scope.type == "module" and dynamic_binding))
        if scope.type in {"function_definition", "lambda"}:
            bound.update(_python_param_names(scope.child_by_field_name("parameters"), source))

        def bind_names(node, names) -> None:
            # A module-instance query supplies the exact declaration/assignment
            # nodes it has proved. Every other binding still shadows the name.
            bound.update(name for name in names if not (
                scope.type == "module" and module_bindings is not None
                and node.id in module_bindings.get(name, ())
            ))

        def walk(node) -> None:
            nonlocal unsafe
            for child in node.named_children:
                kind = child.type
                if kind in {"function_definition", "class_definition"}:
                    name = child.child_by_field_name("name")
                    if name is None:
                        unsafe = True
                    else:
                        bind_names(child, [_read_text(name, source)])
                    continue
                if kind == "lambda":
                    continue
                if kind in {"global_statement", "nonlocal_statement", "match_statement", "ERROR"}:
                    unsafe = True
                    continue
                if kind in {"import_statement", "import_from_statement"}:
                    names = import_names(child)
                    if names is None:
                        unsafe = True
                    elif kind == "import_statement" and scope.type == "module" and node == scope:
                        for name in names:
                            plain_imports[name] = plain_imports.get(name, 0) + 1
                    else:
                        bind_names(child, names)
                    continue
                if kind in {"assignment", "augmented_assignment", "for_statement", "for_in_clause"}:
                    assigned_names: set[str] = set()
                    if not target_names(child.child_by_field_name("left"), assigned_names):
                        unsafe = True
                    bind_names(child, assigned_names)
                elif kind == "type_alias_statement":
                    left = child.child_by_field_name("left")
                    name = _read_text(left, source).split("[", 1)[0].strip() if left is not None else ""
                    if name.isidentifier():
                        bound.add(name)
                    else:
                        unsafe = True
                elif kind == "named_expression":
                    if not target_names(child.child_by_field_name("name"), bound):
                        unsafe = True
                elif kind == "with_item":
                    alias = child.child_by_field_name("alias")
                    value = child.child_by_field_name("value")
                    if alias is None and value is not None and value.type == "as_pattern":
                        alias = value.child_by_field_name("alias")
                    if alias is not None and not target_names(alias, bound):
                        unsafe = True
                elif kind == "as_pattern" and node.type == "except_clause":
                    if not target_names(child.child_by_field_name("alias"), bound):
                        unsafe = True
                elif kind == "delete_statement":
                    for item in child.named_children:
                        if not target_names(item, bound):
                            unsafe = True
                walk(child)

        body = scope if scope.type == "module" else scope.child_by_field_name("body")
        if body is None:
            unsafe = True
        else:
            walk(body)
        scopes[key] = (bound, plain_imports, unsafe)
        return scopes[key]

    def is_shadowed(call, receiver: str, *, package_root: bool = False) -> bool:
        # `package_root`: the receiver is the root of a dotted module path
        # (`pkg` in `pkg.sub.f()`). `import pkg.a` and `import pkg.b` both bind
        # `pkg` to the same package, so repeated plain imports are fine (#6161).
        node = call
        found_module = False
        while node is not None:
            if node.type in scope_types:
                bound, plain_imports, unsafe = facts(node)
                if unsafe or receiver in bound:
                    return True
                if node.type == "module":
                    found_module = True
                    if module_bindings is not None:
                        if receiver not in module_bindings or plain_imports.get(receiver):
                            return True
                    elif package_root:
                        if not plain_imports.get(receiver):
                            return True
                    elif plain_imports.get(receiver) != 1:
                        return True
            node = node.parent
        return not found_module

    return is_shadowed


def _python_module_instance_types(root, source: bytes):
    """Direct module constructor bindings, guarded by the existing lexical scan.

    A constructor must be declared or imported once before the assignment. The
    corpus resolver still has to prove it names a unique visible class. Imports
    under aliases retain the original class name. Conditional bindings, dynamic
    namespace mutation and any other rebindings deliberately stay unresolved.
    """
    declarations: dict[str, list[tuple[str, Node]]] = {}
    assignments = []
    for statement in root.named_children:
        if statement.type == "class_definition":
            name = _read_text(statement.child_by_field_name("name"), source)
            declarations.setdefault(name, []).append((name, statement))
        elif statement.type == "import_from_statement":
            for item in statement.children_by_field_name("name"):
                if item.type == "aliased_import":
                    name = _read_text(item.child_by_field_name("name"), source)
                    local = _read_text(item.child_by_field_name("alias"), source)
                else:
                    name = local = _read_text(item, source)
                if name.isidentifier() and local.isidentifier():
                    declarations.setdefault(local, []).append((name, statement))
        elif statement.type == "expression_statement":
            assignments.extend(c for c in statement.named_children if c.type == "assignment")

    instances = {}
    for assignment in assignments:
        left = assignment.child_by_field_name("left")
        right = assignment.child_by_field_name("right")
        if left is None or left.type != "identifier" or right is None or right.type != "call":
            continue
        function = right.child_by_field_name("function")
        if function is None or function.type != "identifier":
            continue
        receiver, constructor = _read_text(left, source), _read_text(function, source)
        origins = declarations.get(constructor, [])
        if len(origins) != 1 or origins[0][1].start_byte >= assignment.start_byte:
            continue
        class_name, declaration = origins[0]
        allowed = {constructor: {declaration.id}}
        allowed.setdefault(receiver, set()).add(assignment.id)
        shadowed = _python_receiver_shadow_checker(root, source, module_bindings=allowed)
        if not shadowed(assignment, constructor) and not shadowed(assignment, receiver):
            instances[receiver] = (class_name, shadowed)
    return instances

_PYTHON_PROPERTY_DECORATORS = frozenset({"property", "cached_property", "functools.cached_property"})


def _python_is_property(func_node, source: bytes) -> bool:
    """`@property` / `@cached_property` / `@x.getter`: reading the attribute runs it."""
    parent = func_node.parent
    if parent is None or parent.type != "decorated_definition":
        return False
    for dec in parent.children:
        if dec.type != "decorator":
            continue
        expr = next(iter(dec.named_children), None)
        text = _read_text(expr, source) if expr is not None else ""
        if text in _PYTHON_PROPERTY_DECORATORS or text.endswith(".getter"):
            return True
    return False


def _python_is_overload(func_node, source: bytes) -> bool:
    """`@overload` / `@typing.overload` / `@t.overload`: a stub Python discards."""
    parent = func_node.parent
    if parent is None or parent.type != "decorated_definition":
        return False
    for dec in parent.children:
        if dec.type != "decorator":
            continue
        expr = next(iter(dec.named_children), None)
        text = _read_text(expr, source) if expr is not None else ""
        if text == "overload" or text.endswith(".overload"):
            return True
    return False


def _same_node(a, b) -> bool:
    # tree-sitter hands out a new wrapper per access: compare spans, not identity
    return a is not None and b is not None and (a.start_byte, a.end_byte, a.type) == (b.start_byte, b.end_byte, b.type)


def _python_attribute_is_store(node) -> bool:
    """`x.a = ...`, `for x.a in ...`, `del x.a`: not a read of `a`. `x.a += ...`
    is: it reads `a` (the getter runs) before it writes it."""
    child, parent = node, node.parent
    while parent is not None and parent.type in ("pattern_list", "tuple_pattern", "list_pattern"):
        child, parent = parent, parent.parent
    if parent is None:
        return False
    if parent.type in ("assignment", "for_statement", "for_in_clause"):
        return _same_node(parent.child_by_field_name("left"), child)
    return parent.type == "delete_statement"


def _python_property_reads(
    function_bodies, source: bytes, str_path: str,
    var_types: dict[str, dict[str, str | None]],
    attr_types: dict[str, dict[str, str | None]],
    method_owner: dict[str, str],
) -> list[dict]:
    """Raw calls for attribute reads that may run a `@property` getter.

    `response.text` names no call, but reading it runs `Response.text` when that
    is a property. Only reads whose receiver is typed the way a member call
    would be are recorded: `self.a` (minus the fields the class assigns,
    `self.a = ...`), a typed local or parameter (`receiver_type`), and
    `self.X.a` with `X` bound to one class (`_python_self_attr_type`). The
    resolver binds them like member calls and keeps only targets marked
    `_py_property`, as a `references` edge, so a plain field or a method reference gets no edge.
    """
    out: list[dict] = []
    for caller_nid, body in function_bodies:
        owner = method_owner.get(caller_nid, "")
        fields = attr_types.get(owner, {})
        stack = list(getattr(body, "children", ()))
        while stack:
            node = stack.pop()
            if node.type in ("function_definition", "class_definition", "lambda"):
                continue
            stack.extend(node.children)
            if node.type != "attribute":
                continue
            parent = node.parent
            if parent is not None and parent.type == "call" and _same_node(parent.child_by_field_name("function"), node):
                continue  # a method call: the call walk owns it
            if _python_attribute_is_store(node):
                continue
            obj, attr_n = node.child_by_field_name("object"), node.child_by_field_name("attribute")
            if obj is None or attr_n is None:
                continue
            attr = _read_text(attr_n, source)
            typed: dict = {}
            if obj.type == "identifier":
                name = _read_text(obj, source)
                if name == "self":
                    if owner and attr not in fields:
                        typed = {"receiver": "self"}
                else:
                    cls = var_types.get(caller_nid, {}).get(name)
                    if cls:
                        typed = {"receiver": name, "receiver_type": cls}
            else:
                self_attr = _python_self_attr(obj, source)
                cls = fields.get(self_attr) if self_attr else None
                if cls:
                    typed = {"receiver": f"self.{self_attr}", "_python_self_attr_type": cls}
            if typed:
                out.append({
                    "caller_nid": caller_nid,
                    "callee": attr,
                    "is_member_call": True,
                    "source_file": str_path,
                    "source_location": f"L{node.start_point[0] + 1}",
                    "_python_attr_read": True,
                    **typed,
                })
    return out


def _python_dotted_name(node, source: bytes) -> str | None:
    """``a.b.c`` when ``node`` is an attribute chain of plain names, else None.

    A call, subscript or any other expression anywhere in the chain gives None:
    only a spelled-out module path can name an imported module (#6161).
    """
    parts: list[str] = []
    while node is not None and node.type == "attribute":
        attr = node.child_by_field_name("attribute")
        if attr is None or attr.type != "identifier":
            return None
        parts.append(_read_text(attr, source))
        node = node.child_by_field_name("object")
    if node is None or node.type != "identifier":
        return None
    parts.append(_read_text(node, source))
    return ".".join(reversed(parts))


def _python_self_attr(node, source: bytes) -> str | None:
    """``X`` when ``node`` is the attribute ``self.X`` (#2860), else None."""
    if node is None or node.type != "attribute":
        return None
    obj, attr = node.child_by_field_name("object"), node.child_by_field_name("attribute")
    if obj is None or attr is None or _read_text(obj, source) != "self":
        return None
    return _read_text(attr, source)

def _python_self_attr_bindings(body, source: bytes, local_types: dict[str, str | None] | None = None):
    """Yield ``(attr, type_name)`` for every ``self.attr = ...`` in a method body
    (#2860). ``type_name`` is the annotation (``self.attr: T = ...``) or the bare
    class of ``self.attr = Ctor(...)``, and None for any other value so the
    caller can poison the field; ``self.attr = None`` binds nothing. An unchanged
    typed parameter/local also carries its class through ``self.attr = value``."""
    local_types = local_types or {}
    stack = list(body.named_children)
    while stack:
        node = stack.pop()
        if node.type in ("function_definition", "class_definition", "lambda"):
            continue
        stack.extend(node.named_children)
        left = node.child_by_field_name("left") if node.type == "assignment" else None
        if left is None:
            continue
        value, right = node.child_by_field_name("type"), node.child_by_field_name("right")
        bound_type = None
        if value is None and right is not None:
            if right.type == "none":
                continue
            if right.type == "identifier":
                bound_type = local_types.get(_read_text(right, source))
            value = right.child_by_field_name("function") if right.type == "call" else None
        name = _read_text(value, source) if value is not None else (bound_type or "")
        typed = name.isidentifier() and name[:1].isupper()
        for target in (left.named_children if left.type == "pattern_list" else [left]):
            attr = _python_self_attr(target, source)
            if attr:
                yield attr, (name if typed and target is left else None)

_JS_SCOPE_BOUNDARY = frozenset({
    "function_declaration", "function_expression", "function", "arrow_function",
    "method_definition", "class_declaration", "class", "generator_function",
    "generator_function_declaration",
})

def _js_collect_pattern_idents(node, source: bytes, bound: set) -> None:
    """Collect binding identifier names from a JS/TS pattern (a parameter, or a
    declarator LHS). Recurses through destructuring (object/array patterns, rest)
    but never into the default-value side of `x = default` or a type annotation,
    so only names actually bound by the pattern are collected."""
    t = node.type
    if t in ("identifier", "shorthand_property_identifier_pattern"):
        bound.add(_read_text(node, source))
        return
    if t == "type_annotation":
        return  # `(h: Handler)` — Handler is a type, not a bound name
    if t in ("assignment_pattern", "object_assignment_pattern"):
        left = node.child_by_field_name("left")
        if left is not None:
            _js_collect_pattern_idents(left, source, bound)
        return
    if t == "pair_pattern":  # `{ a: localName }` — localName is bound
        val = node.child_by_field_name("value")
        if val is not None:
            _js_collect_pattern_idents(val, source, bound)
        return
    for c in node.children:
        if c.is_named:
            _js_collect_pattern_idents(c, source, bound)

def _js_local_bound_names(func_node, source: bytes) -> set[str]:
    """Names bound locally inside a JS/TS function, into the FUNCTION-WIDE
    scope: parameters plus `var` declarator targets. Mirrors
    `_python_local_bound_names`: an argument that is a parameter or local
    binding names a local value, not a same-named module function, so it
    must not manufacture an indirect_call edge. Nested function and class
    scopes are not descended into.

    Memoized per (function byte range) for the file being extracted: the walk
    below visits the whole subtree and is asked for the same node from more than
    one pass (tracked closures, then the untracked-closure boundary in
    `walk_calls`, then the dispatch-table passes), so a nested closure could pay
    for its enclosing function's subtree repeatedly. Byte ranges are unique only
    within one file, so `_extract_generic` clears the memo per file.

    `let`/`const` declarator targets and `for`/`for-in`/`for-of` loop
    bindings are NOT collected here (#2822): unlike `var`, which is
    function-scoped (hoisted) regardless of how deeply it is nested inside
    an if/try/bare-`{}` block or a loop, `let`/`const` (and a `for`/`for-in`
    loop's own binding, whatever keyword it uses) are scoped to exactly the
    block or loop they are declared in. Collecting them into this
    function-wide set suppressed a genuine reference to a same-named module
    callable anywhere else in the function, even far outside the block that
    actually owns the binding. `walk_calls` in this module folds each of
    those into `extra_locals` for exactly its own block/loop subtree
    instead, the same mechanism already used for `catch (e)` bindings.
    """
    key = (func_node.start_byte, func_node.end_byte)
    cached = _JS_LOCAL_BOUND_CACHE.get(key)
    if cached is not None:
        return set(cached)
    bound = _js_local_bound_names_uncached(func_node, source)
    _JS_LOCAL_BOUND_CACHE[key] = frozenset(bound)
    return bound


# (function start, function end) -> its function-wide bindings, for the file
# currently being extracted (see _js_local_bound_names).
_JS_LOCAL_BOUND_CACHE: dict[tuple[int, int], frozenset[str]] = {}


def _js_local_bound_cache_clear() -> None:
    _JS_LOCAL_BOUND_CACHE.clear()


def _js_local_bound_names_uncached(func_node, source: bytes) -> set[str]:
    bound: set[str] = set()
    params = func_node.child_by_field_name("parameters")
    if params is not None:
        _js_collect_pattern_idents(params, source, bound)
    # An arrow with ONE unparenthesised parameter exposes it as `parameter`
    # (singular) — there is no `parameters` list node — so `x => f(x)` bound
    # nothing at all and `x` read as a by-name reference to any same-named
    # callable in the corpus. Same singular/plural trap as `catch_clause`.
    solo = func_node.child_by_field_name("parameter")
    if solo is not None:
        _js_collect_pattern_idents(solo, source, bound)

    def walk(n) -> None:
        for c in n.children:
            if c.type in _JS_SCOPE_BOUNDARY:
                continue  # inner scope — its bindings are not this function's locals
            if c.type == "variable_declarator" and n.type == "variable_declaration":
                # n.type distinguishes `var` (variable_declaration) from
                # `let`/`const` (lexical_declaration) — only var belongs in
                # the function-wide set, see the docstring above (#2822).
                name = c.child_by_field_name("name")
                if name is not None:
                    _js_collect_pattern_idents(name, source, bound)
            elif c.type == "for_in_statement" and any(gc.type == "var" for gc in c.children):
                # `for (var entry of xs)`: var is still function-scoped/hoisted
                # here too, unlike the let/const form (#2822) -- the loop
                # binding is the `left` pattern, NOT wrapped in a
                # variable_declarator, so the branch above misses it.
                left = c.child_by_field_name("left")
                if left is not None:
                    _js_collect_pattern_idents(left, source, bound)
            walk(c)

    body = func_node.child_by_field_name("body")
    if body is not None:
        walk(body)
    return bound


def _js_direct_lexical_names(node, source: bytes, *, ignore_require: bool = True) -> frozenset[str]:
    """Names bound by `let`/`const` declarators that are DIRECT children of
    node (not nested inside a further block, loop, function, or class).

    Used to scope a lexical binding to exactly the block or `for` loop it is
    declared in (#2822), rather than the whole enclosing function: `node` is
    a `statement_block` or a C-style `for_statement`, both of which have any
    `lexical_declaration` they directly own as a plain child.
    """
    names: set[str] = set()
    for child in node.children:
        if child.type != "lexical_declaration":
            continue
        for declarator in child.children:
            if declarator.type == "variable_declarator":
                val = declarator.child_by_field_name("value")
                if ignore_require and val is not None and val.type == "call_expression":
                    fn = val.child_by_field_name("function")
                    if fn is not None and fn.type == "identifier" and _read_text(fn, source) == "require":
                        continue
                name = declarator.child_by_field_name("name")
                if name is not None:
                    _js_collect_pattern_idents(name, source, names)
    return frozenset(names)

def _js_enclosing_bound_names(node, source: bytes) -> set[str]:
    """Names bound by every scope that ENCLOSES ``node``, up to (not including)
    the program: each enclosing function's params and `var`s, plus the
    `let`/`const`, loop and `catch` bindings of each enclosing block.

    A closure body that is tracked on its own (so `walk_calls` starts at that
    body, not at the enclosing function's) never sees the bindings the
    #2241/#2822 folds would have carried down to it. Without them a name
    captured from an enclosing function (`function (item) { confirm({ action:
    function () { del(item) } }) }`) reads as a free reference and resolves to
    any same-named callable in the corpus (#5217). Mirrors exactly what
    `walk_calls` folds into `extra_locals` on its way down.
    """
    bound: set[str] = set()
    anc = node.parent
    while anc is not None and anc.type != "program":
        t = anc.type
        if t in _JS_SCOPE_BOUNDARY and t not in ("class_declaration", "class"):
            bound |= _js_local_bound_names(anc, source)
        elif t in ("statement_block", "for_statement"):
            bound |= _js_direct_lexical_names(anc, source)
        elif t == "for_in_statement":
            left = anc.child_by_field_name("left")
            if left is not None:
                _js_collect_pattern_idents(left, source, bound)
        elif t == "catch_clause":
            param = anc.child_by_field_name("parameter")
            if param is not None:
                _js_collect_pattern_idents(param, source, bound)
        anc = anc.parent
    return bound

def _js_receiver_binding_scope(node, name: str, source: bytes, bindings_by_scope: dict,
                               *, for_property_alias: bool = False):
    """Find the nearest scope binding the receiver, including across closures."""
    scope = node.parent
    while scope is not None:
        # Case labels have one shared lexical scope. Do not read through it
        # when resolving a property alias; this index does not model its bindings.
        if for_property_alias and scope.type == "switch_body":
            return scope
        bindings = bindings_by_scope.get(scope)
        if bindings is None:
            bound: set[str] = set()
            if scope.type in _JS_SCOPE_BOUNDARY:
                bound.update(_js_local_bound_names(scope, source))
                if scope.type not in ("method_definition", "arrow_function"):
                    own_name = scope.child_by_field_name("name")
                    if own_name is not None:
                        bound.add(_read_text(own_name, source))
            if scope.type in ("program", "statement_block", "for_statement"):
                bound.update(_js_direct_lexical_names(scope, source, ignore_require=not for_property_alias))
                for child in scope.named_children:
                    if child.type in (
                        "function_declaration", "generator_function_declaration",
                        "class_declaration", "abstract_class_declaration", "enum_declaration",
                    ):
                        declared_name = child.child_by_field_name("name")
                        if declared_name is not None:
                            bound.add(_read_text(declared_name, source))
            if scope.type in ("catch_clause", "for_in_statement"):
                field = "parameter" if scope.type == "catch_clause" else "left"
                pattern = scope.child_by_field_name(field)
                if pattern is not None:
                    _js_collect_pattern_idents(pattern, source, bound)
            bindings = frozenset(bound)
            bindings_by_scope[scope] = bindings
        if name in bindings:
            return scope
        scope = scope.parent
    return None


def _js_module_value_names(root, source: bytes) -> frozenset[str]:
    """Module-scope names bound to a value that cannot be an imported class.

    Functions, enums and variables. A class, and a variable read from a module
    (`require("./m").X`, `await import("./m")`, `ns.X`), can still be the class.
    """
    modules = {"require", "import"}
    values: set[str] = set()

    def reads_module(value) -> bool:
        while value is not None:
            if value.type in ("identifier", "import"):
                return _read_text(value, source) in modules
            if value.type == "member_expression":
                value = value.child_by_field_name("object")
            elif value.type == "call_expression":
                value = value.child_by_field_name("function")
                return value is not None and _read_text(value, source) in ("require", "import")
            elif value.type in ("await_expression", "parenthesized_expression", "as_expression"):
                value = value.named_child(0)
            else:
                return False
        return False

    for statement in root.named_children:
        if statement.type == "import_statement":
            for clause in statement.named_children:
                for item in clause.named_children if clause.type == "import_clause" else ():
                    if item.type == "namespace_import":
                        modules.update(_read_text(c, source) for c in item.named_children)
            continue
        declaration = statement
        if statement.type == "export_statement":
            declaration = statement.child_by_field_name("declaration")
        if declaration is None:
            continue
        if declaration.type in ("function_declaration", "generator_function_declaration", "enum_declaration"):
            own_name = declaration.child_by_field_name("name")
            if own_name is not None:
                values.add(_read_text(own_name, source))
        elif declaration.type in ("lexical_declaration", "variable_declaration"):
            for declarator in declaration.named_children:
                pattern = declarator.child_by_field_name("name") if declarator.type == "variable_declarator" else None
                if pattern is None:
                    continue
                value = declarator.child_by_field_name("value")
                if value is not None and value.type == "class":
                    continue
                _js_collect_pattern_idents(pattern, source, modules if reads_module(value) else values)
    return frozenset(values)


def _js_type_receiver_shadowed(node, name: str, source: bytes, bindings_by_scope: dict) -> bool:
    """Whether a parameter, local or module value hides the class `Name` at `Name.method()`.

    A class read by its own name inside itself, and a class of a TS namespace,
    still mean the declaration. A function expression's own name is the function.
    """
    scope = _js_receiver_binding_scope(node, name, source, bindings_by_scope)
    while scope is not None and scope.type != "program":
        own_name = scope.child_by_field_name("name") if scope.type in _JS_SCOPE_BOUNDARY else None
        if own_name is None or _read_text(own_name, source) != name or name in _js_local_bound_names(scope, source):
            return scope.parent is None or scope.parent.type not in ("internal_module", "module")
        if scope.type in ("function_expression", "function", "generator_function"):
            return True
        scope = _js_receiver_binding_scope(scope, name, source, bindings_by_scope)
    root = node
    while root.parent is not None:
        root = root.parent
    module_values = bindings_by_scope.get("module_values")
    if module_values is None:
        module_values = bindings_by_scope["module_values"] = _js_module_value_names(root, source)
    return name in module_values


def _js_module_bound_names(root, source: bytes) -> set[str]:
    """Module-scope names rebound to NON-function data (`const X = {...}`, `let y = 5`).

    The JS/TS module-scope shadow set. Unlike the per-function set, a declarator
    whose value is itself a function (`const cb = () => {}`) is EXCLUDED: that name
    IS a callable we want dispatch tables to resolve to, not a data shadow.
    """
    bound: set[str] = set()

    def walk(n) -> None:
        for c in n.children:
            if c.type in _JS_SCOPE_BOUNDARY:
                continue
            if c.type == "variable_declarator":
                value = c.child_by_field_name("value")
                if value is None or value.type not in _JS_FUNCTION_VALUE_TYPES:
                    name = c.child_by_field_name("name")
                    if name is not None:
                        _js_collect_pattern_idents(name, source, bound)
            walk(c)

    walk(root)
    return bound

def _js_import_binds_external(raw: str, str_path: str) -> bool:
    """True when a JS/TS import specifier names a module outside the scanned corpus.

    Reuses `_resolve_js_import_target`, so this is graphify's own verdict rather
    than a second opinion: a specifier it cannot resolve is an external package
    (the `ref`-namespaced branch). The extra `node_modules` test covers the case
    where resolution *succeeds* but lands in a dependency tree — a `tsconfig`
    `paths` entry mapping a package to its own installed copy
    (`"lucide-react": ["./node_modules/lucide-react"]`) is common, and
    `node_modules` is pruned from every scan, so the target is never a node.
    """
    resolved = _resolve_js_import_target(raw, str_path)
    if resolved is None:
        return False  # empty specifier — binds nothing
    _target_nid, resolved_path = resolved
    if resolved_path is None:
        return True  # unresolved after relative / alias / workspace lookup
    return "node_modules" in resolved_path.parts


def _js_external_import_names(root, source: bytes, str_path: str) -> set[str]:
    """Names an `import` binds to a module OUTSIDE the corpus.

    An imported name is a module-scoped binding: within this file it denotes the
    imported symbol and nothing else. Neither shadow set collects it —
    `_js_local_bound_names` reads parameters and `variable_declarator`s and
    `_js_module_bound_names` only the latter — so the name reaches
    `_emit_indirect_ref` as an unresolved by-name reference, gets resolved against
    the corpus-wide label index, and fabricates an `indirect_call` (INFERRED, 0.8)
    to any unique same-named callable elsewhere in the corpus. That is the symptom
    already fixed for `catch` bindings, single-parameter arrows and untracked
    closures; an import binding is the same class of shadow, and a UI kit makes it
    land constantly because icon names (`Palette`, `Search`, `Filter`) collide with
    ordinary component names.

    Only imports the corpus cannot contain are collected. A relative specifier
    resolves to a real file and that edge is the graph's whole point, so those
    names stay resolvable.
    """
    bound: set[str] = set()

    def _clause_names(clause) -> None:
        for c in clause.children:
            if c.type == "identifier":            # import Default from "pkg"
                bound.add(_read_text(c, source))
            elif c.type == "namespace_import":    # import * as NS from "pkg"
                for ident in c.children:
                    if ident.type == "identifier":
                        bound.add(_read_text(ident, source))
            elif c.type == "named_imports":       # import { A, B as C } from "pkg"
                for spec in c.children:
                    if spec.type != "import_specifier":
                        continue
                    idents = [g for g in spec.children if g.type == "identifier"]
                    # `B as C` exposes both names; only the LAST one is bound here.
                    if idents:
                        bound.add(_read_text(idents[-1], source))

    def walk(n) -> None:
        for c in n.children:
            if c.type == "import_statement":
                src_node = c.child_by_field_name("source")
                if src_node is not None:
                    raw = _read_text(src_node, source).strip("\"'`")
                    if _js_import_binds_external(raw, str_path):
                        for child in c.children:
                            if child.type == "import_clause":
                                _clause_names(child)
                continue
            walk(c)

    walk(root)
    return bound


def _js_dispatch_value_idents(coll_node):
    """Yield identifier value-nodes of a JS/TS object/array literal that are
    function-reference candidates: object property VALUES and shorthand properties
    (`{ handler }`), and array elements. Keys and inline methods are not references."""
    if coll_node.type == "object":
        for c in coll_node.children:
            if c.type == "pair":
                val = c.child_by_field_name("value")
                if val is not None and val.type == "identifier":
                    yield val
            elif c.type == "shorthand_property_identifier":
                yield c
    else:  # array
        for el in coll_node.children:
            if el.type == "identifier":
                yield el

def _find_body(node, config: LanguageConfig):
    """Find the body node using config.body_field, falling back to child types."""
    b = node.child_by_field_name(config.body_field)
    if b:
        return b
    for child in node.children:
        if child.type in config.body_fallback_child_types:
            return child
    return None


def _ts_object_literal_type(value, source: bytes):
    """Find a direct object literal or one wrapped in unqualified Readonly."""
    if value is None or value.type != "generic_type":
        return value if value is not None and value.type == "object_type" else None
    name = value.child_by_field_name("name")
    arguments = value.child_by_field_name("type_arguments")
    if (name is None or name.type != "type_identifier"
            or _read_text(name, source) != "Readonly" or arguments is None):
        return None
    types = [child for child in arguments.named_children if not child.is_extra]
    return types[0] if len(types) == 1 and types[0].type == "object_type" else None


_TS_LEXICAL_SCOPES = {"program", "statement_block", "switch_body"}
_TS_NAMESPACE_TYPES = {"internal_module", "module"}
_TsNamespaceScope = tuple["Node", tuple[str, ...]]


def _ts_enclosing_scope(node: Node) -> Node | None:
    scope = node.parent
    while scope is not None and scope.type not in _TS_LEXICAL_SCOPES:
        scope = scope.parent
    return scope


def _ts_namespace_exports(node: Node, body: Node, declaration_file: bool) -> bool:
    parent = node.parent
    if parent is not None and parent.type == "ambient_declaration":
        parent = parent.parent
    if parent is not None and parent.type == "export_statement":
        return True
    if node.type.startswith("import_"):
        return False

    # Ambient namespaces export their members implicitly unless the body
    # contains an export declaration such as `export {}` or `export = name`.
    context: Node | None = body
    while not declaration_file and context is not None:
        if context.type == "ambient_declaration":
            break
        context = context.parent
    if context is None:
        return False
    return not any(child.type == "export_statement" and
                   child.child_by_field_name("declaration") is None
                   for child in body.named_children)


def _ts_namespace_scope(
    body: Node, source: bytes, declaration_file: bool,
) -> _TsNamespaceScope | None:
    """Identify namespace bodies that share exported members within this file."""
    namespace = body.parent
    if namespace is None or namespace.type not in _TS_NAMESPACE_TYPES:
        return None
    name = namespace.child_by_field_name("name")
    if name is None:
        name = next((child for child in namespace.named_children
                     if child.type in {"identifier", "nested_identifier", "string"}), None)
    scope = _ts_enclosing_scope(namespace)
    if name is None or scope is None:
        return None
    if name.type == "string":
        parts = (f'"{_read_text(name, source)[1:-1]}"',)
    else:
        parts = tuple(
            _read_text(part, source) for part in _walk_js_tree(name)
            if part is not None and part.type in {"identifier", "property_identifier"}
        )
    if _ts_namespace_exports(namespace, scope, declaration_file):
        enclosing = _ts_namespace_scope(scope, source, declaration_file)
        if enclosing is not None:
            return enclosing[0], (*enclosing[1], *parts)
    return scope, parts


def _ts_type_binding_scopes(
    root: Node, source: bytes, config: LanguageConfig, declaration_file: bool, type_name: str,
) -> tuple[set[Node], set[_TsNamespaceScope]]:
    """Index lexical and exported namespace bindings of a utility type name."""
    scopes: set[Node] = set()
    exports: set[_TsNamespaceScope] = set()
    for node in _walk_js_tree(root):
        if node is None:
            continue
        if node.type in config.class_types or node.type == "type_parameter":
            name = node.child_by_field_name("name")
        elif node.type == "import_specifier":
            name = node.child_by_field_name("alias") or node.child_by_field_name("name")
        elif node.type in ("import_clause", "namespace_import", "import_require_clause", "import_alias"):
            name = next((child for child in node.named_children if child.type == "identifier"), None)
        else:
            continue
        parent = node.parent
        if name is None or _read_text(name, source) != type_name or parent is None:
            continue
        if node.type == "type_parameter":
            scope = parent.parent
        else:
            scope = _ts_enclosing_scope(node)
        if scope is None:
            continue
        scopes.add(scope)
        if node.type != "type_parameter" and _ts_namespace_exports(node, scope, declaration_file):
            namespace = _ts_namespace_scope(scope, source, declaration_file)
            if namespace is not None:
                exports.add(namespace)
    return scopes, exports


def _ts_has_type_binding(
    alias: Node, source: bytes, declaration_file: bool,
    scopes: set[Node], exports: set[_TsNamespaceScope],
) -> bool:
    scope: Node | None = alias
    while scope is not None:
        if scope in scopes:
            return True
        if exports and scope.type == "statement_block":
            namespace = _ts_namespace_scope(scope, source, declaration_file)
            if namespace is not None:
                owner, parts = namespace
                if any((owner, parts[:n]) in exports for n in range(1, len(parts) + 1)):
                    return True
        scope = scope.parent
    return False


def _ts_receiver_type_declarations(
    node: Node, name: str, source: bytes, config: LanguageConfig,
) -> tuple[Node | None, list[Node]]:
    """Find the declarations that bind a type name in its closest lexical scope."""
    scope = node.parent
    while scope is not None:
        params = scope.child_by_field_name("type_parameters")
        if params is not None and any(
            (ident := child.child_by_field_name("name")) is not None
            and _read_text(ident, source) == name
            for child in params.named_children if child.type == "type_parameter"
        ):
            return scope, [params]
        if scope.type in _TS_LEXICAL_SCOPES:
            declarations = []
            for child in scope.named_children:
                if child.type == "export_statement":
                    child = child.child_by_field_name("declaration")
                if child is not None and child.type == "ambient_declaration":
                    child = next(iter(child.named_children), None)
                if child is None:
                    continue
                if (child.type in config.class_types
                        and (ident := child.child_by_field_name("name")) is not None
                        and _read_text(ident, source) == name):
                    declarations.append(child)
                if child.type == "import_statement":
                    declarations.extend(
                        spec for spec in _walk_js_tree(child)
                        if spec is not None and spec.type == "import_specifier"
                        and spec.child_by_field_name("alias") is None
                        and (ident := spec.child_by_field_name("name")) is not None
                        and _read_text(ident, source) == name
                    )
            if declarations:
                return scope, declarations
        scope = scope.parent
    return None, []


def _ts_receiver_type_binding(node, name: str, source: bytes, config: LanguageConfig):
    scope, declarations = _ts_receiver_type_declarations(node, name, source, config)
    return declarations[0] if len(declarations) == 1 else scope


def _ts_merged_interface_bodies(scope: Node | None, declarations: list[Node]) -> list[Node]:
    """Accept same-file, module-scope merges of non-generic interfaces."""
    if scope is None or scope.type != "program" or len(declarations) < 2:
        return []
    bodies = []
    for declaration in declarations:
        body = declaration.child_by_field_name("body")
        if (declaration.type != "interface_declaration" or declaration.has_error
                or declaration.child_by_field_name("type_parameters") is not None
                or body is None or body.type != "interface_body"):
            return []
        bodies.append(body)
    return bodies


def _ts_parameter_annotation(ident, source: bytes, bindings_by_scope: dict):
    """Read the annotation of the nearest explicitly typed, named parameter."""
    name = _read_text(ident, source)
    scope = _js_receiver_binding_scope(ident, name, source, bindings_by_scope, for_property_alias=True)
    if scope is None or scope.type not in _TS_FUNCTION_NODES:
        return None
    params = scope.child_by_field_name("parameters")
    if params is None:
        return None
    for param in params.named_children:
        pattern = param.child_by_field_name("pattern")
        if (param.type == "required_parameter" and pattern is not None
                and pattern.type == "identifier" and _read_text(pattern, source) == name):
            annotation = param.child_by_field_name("type")
            if annotation is not None:
                return next((child for child in annotation.named_children if not child.is_extra), None)
    return None


def _ts_named_receiver_type(
    node, source: bytes, config: LanguageConfig, *, allow_merged_interfaces: bool = False,
) -> list | None:
    if node is None or node.type != "type_identifier":
        return None
    name = _read_text(node, source)
    scope, declarations = _ts_receiver_type_declarations(node, name, source, config)
    if len(declarations) != 1:
        if allow_merged_interfaces and _ts_merged_interface_bodies(scope, declarations):
            return [name, False]
        return None
    binding = declarations[0]
    if binding.type == "import_specifier":
        return [name, True]
    if binding.type in config.class_types and scope is not None and scope.type == "program":
        return [name, False]
    return None


def _ts_property_shape(node, source: bytes, object_literal_type, config: LanguageConfig,
                       depth: int = 0) -> dict | list | None:
    """Represent only explicitly declared properties and their lexical type origins."""
    if depth >= 8 or node is None:
        return None
    if node.type == "type_identifier":
        return _ts_named_receiver_type(node, source, config)
    body = node if node.type == "interface_body" else object_literal_type(node)
    if body is None or body.has_error:
        return None
    properties: dict[str, list] = {}
    seen: set[str] = set()
    for member in body.named_children:
        ident = member.child_by_field_name("name")
        if ident is None or ident.type != "property_identifier":
            continue
        name = _read_text(ident, source)
        if name in seen:
            properties.pop(name, None)
            continue
        seen.add(name)
        annotation = member.child_by_field_name("type") if member.type == "property_signature" else None
        if annotation is None:
            continue
        value = next((child for child in annotation.named_children if not child.is_extra), None)
        shape = _ts_property_shape(value, source, object_literal_type, config, depth + 1)
        if shape is not None:
            properties[name] = [any(child.type == "?" for child in member.children), shape]
    return properties or None


def _ts_receiver_property_path(
    receiver, source: bytes, *, guarded: bool,
) -> tuple[Node, list[list]] | None:
    """Read a dotted path with explicit non-null assertions and optional receiver guards."""
    properties = []
    while receiver is not None and len(properties) < 8:
        asserted = receiver.type == "non_null_expression"
        if asserted:
            receiver = next((child for child in receiver.named_children if not child.is_extra), None)
        if receiver is None:
            break
        if receiver.type == "identifier" and not (asserted or guarded) and properties:
            return receiver, list(reversed(properties))
        if receiver.type != "member_expression":
            break
        name = receiver.child_by_field_name("property")
        if name is None or name.type != "property_identifier":
            break
        properties.append([_read_text(name, source), asserted or guarded])
        # `obj?.prop` guards `obj`, the next receiver in this reverse walk.
        guarded = receiver.child_by_field_name("optional_chain") is not None
        receiver = receiver.child_by_field_name("object")
    return None


def _ts_pick_property(node, member: str, source: bytes):
    """Unwrap a Pick of literal keys only if it explicitly includes the first hop."""
    arguments = node.child_by_field_name("type_arguments")
    types = [child for child in arguments.named_children if not child.is_extra] if arguments else []
    if len(types) != 2:
        return None
    keys = [types[1]]
    selected = False
    while keys:
        key = keys.pop()
        if key.type == "union_type":
            keys.extend(child for child in key.named_children if not child.is_extra)
            continue
        literal = next((child for child in key.named_children if not child.is_extra), None)
        if key.type != "literal_type" or literal is None or literal.type != "string":
            return None
        # Escaped keys need evaluation; keep this syntactic lookup exact.
        if any(child.type == "escape_sequence" for child in literal.named_children):
            return None
        selected |= _read_text(literal, source)[1:-1] == member
    return types[0] if selected else None


def _ts_destructured_name(pattern, source: bytes) -> tuple[str, str] | None:
    """Read a local name and property key from a simple object binding."""
    if pattern.type == "shorthand_property_identifier_pattern":
        name = _read_text(pattern, source)
        return name, name
    if pattern.type == "pair_pattern":
        key = pattern.child_by_field_name("key")
        value = pattern.child_by_field_name("value")
        if (key is not None and key.type == "property_identifier"
                and value is not None and value.type == "identifier"):
            return _read_text(value, source), _read_text(key, source)
    return None


def _ts_write_operand(target: Node) -> Node:
    """Peel parentheses and erased type syntax without reading type names as writes."""
    while target.type in (
        "parenthesized_expression", "as_expression", "type_assertion",
        "non_null_expression", "satisfies_expression",
    ):
        children = [child for child in target.named_children if not child.is_extra]
        if not children:
            break
        target = children[-1] if target.type == "type_assertion" else children[0]
    return target


def _ts_written_identifiers(target):
    """Read identifiers on the left of a write, including destructuring writes."""
    target = _ts_write_operand(target)
    if target.type in ("identifier", "shorthand_property_identifier_pattern"):
        yield target
    elif target.type == "pair_pattern":
        value = target.child_by_field_name("value")
        if value is not None:
            yield from _ts_written_identifiers(value)
    elif target.type in ("assignment_pattern", "object_assignment_pattern"):
        left = target.child_by_field_name("left")
        if left is not None:
            yield from _ts_written_identifiers(left)
    elif target.type in ("object_pattern", "array_pattern", "rest_pattern"):
        for child in target.named_children:
            yield from _ts_written_identifiers(child)
    elif target.type in ("member_expression", "subscript_expression"):
        base = target.child_by_field_name("object")
        if base is not None:
            base = _ts_write_operand(base)
            if base.type == "identifier":
                yield base


def _ts_destructuring_facts(root, source: bytes) -> tuple[set[str], dict[str, list[Node]]]:
    """Index names that need a lexical lookup and potential writes to bindings."""
    names: set[str] = set()
    receivers: set[str] = set()
    potential_writes: list[tuple[Node, Node | None]] = []
    for node in _walk_js_tree(root):
        target = None
        if node.type == "variable_declarator":
            pattern = node.child_by_field_name("name")
            value = node.child_by_field_name("value")
            if (pattern is not None and pattern.type == "object_pattern"
                    and not _js_value_is_require(value, source)):
                _js_collect_pattern_idents(pattern, source, names)
                if value is not None and value.type == "identifier":
                    receivers.add(_read_text(value, source))
            if node.parent is not None and node.parent.type == "variable_declaration" and value is not None:
                target = pattern
        elif node.type in ("assignment_expression", "augmented_assignment_expression"):
            target = node.child_by_field_name("left")
        elif node.type == "update_expression":
            target = node.child_by_field_name("argument")
        elif node.type == "for_in_statement":
            kind = node.child_by_field_name("kind")
            if kind is None or kind.type == "var":
                target = node.child_by_field_name("left")
        if target is not None:
            # Bare loop targets and `var` can assign to an enclosing binding.
            # Starting at the LHS would mistake it for a loop-local declaration.
            potential_writes.append((target, node if node.type == "for_in_statement" else None))

    writes: dict[str, list[Node]] = {}
    if names:
        watched = names | receivers
        for target, loop in potential_writes:
            for ident in _ts_written_identifiers(target):
                name = _read_text(ident, source)
                if name in watched:
                    writes.setdefault(name, []).append(loop if loop is not None else ident)
    return names, writes


def _ts_destructured_call_binding(
    block, name: str, source: bytes, bindings_by_scope: dict,
    writes: dict[str, list[Node]], config: LanguageConfig,
) -> tuple[int, str, str, bool] | None:
    """Read one required, explicitly typed parameter through a local const alias."""
    matches = []
    for declaration in block.named_children:
        kind = declaration.child_by_field_name("kind")
        if declaration.type != "lexical_declaration" or kind is None or kind.type != "const":
            continue
        for declarator in declaration.named_children:
            pattern = declarator.child_by_field_name("name")
            value = declarator.child_by_field_name("value")
            if (pattern is None or pattern.type != "object_pattern" or pattern.has_error
                    or declarator.child_by_field_name("type") is not None
                    or value is None or value.type != "identifier"):
                continue
            for property_pattern in pattern.named_children:
                pair = _ts_destructured_name(property_pattern, source)
                if pair is not None and pair[0] == name:
                    matches.append((declarator.end_byte, value, pair[1]))
    if len(matches) != 1:
        return None

    end_byte, receiver, member = matches[0]
    annotation = _ts_parameter_annotation(receiver, source, bindings_by_scope)
    ref = _ts_named_receiver_type(annotation, source, config, allow_merged_interfaces=True)
    if ref is None:
        return None
    receiver_name = _read_text(receiver, source)
    receiver_scope = _js_receiver_binding_scope(
        receiver, receiver_name, source, bindings_by_scope, for_property_alias=True,
    )
    for ident_name, scope in ((name, block), (receiver_name, receiver_scope)):
        for write in writes.get(ident_name, ()):
            write_scope = _js_receiver_binding_scope(
                write, ident_name, source, bindings_by_scope, for_property_alias=True,
            )
            # The lexical index stops at switch bodies. Treat an enclosed write
            # there as possibly reaching the binding.
            while write_scope is not None and write_scope.type == "switch_body":
                write_scope = _js_receiver_binding_scope(
                    write_scope, ident_name, source, bindings_by_scope, for_property_alias=True,
                )
            if write_scope == scope:
                return None
    return end_byte, member, ref[0], ref[1]


def _ts_required_direct_methods(bodies: list[Node], source: bytes) -> dict[str, Node]:
    """Keep only unambiguous, required callable members with identifier keys."""
    members: dict[str, Node | None] = {}
    for body in bodies:
        if body.has_error:
            return {}
        for member in body.named_children:
            ident = member.child_by_field_name("name")
            if ident is None:
                continue
            if ident.type == "computed_property_name":
                key = next((child for child in ident.named_children if not child.is_extra), None)
                if key is None or key.type not in {"string", "number"}:
                    # A dynamic key could overlap an identifier in another block.
                    if len(bodies) > 1:
                        return {}
                    continue
                ident = key
            if ident.type == "string" and not any(
                child.type == "escape_sequence" for child in ident.named_children
            ):
                # A literal spelling can duplicate an identifier-keyed method.
                members[_read_text(ident, source)[1:-1]] = None
            elif ident.type == "property_identifier":
                name = _read_text(ident, source)
                required = (
                    name not in members
                    and not any(child.type in {"?", "get", "set"} for child in member.children)
                    and (member.type == "method_signature"
                         or (body.type == "object_type" and _ts_function_property(member)))
                )
                members[name] = member if required else None
            elif len(bodies) > 1 and ident.type == "string":
                # An escaped key could also overlap an identifier in another block.
                return {}
    return {name: member for name, member in members.items() if member is not None}


def _ts_property_receiver_type(block, name: str, source: bytes, bindings_by_scope: dict,
                               object_literal_type, config: LanguageConfig) -> tuple[int, str, bool] | None:
    """Read `const alias = parameter.property` from the two lexical bindings."""
    for declaration in block.named_children:
        if (declaration.type != "lexical_declaration"
                or not any(child.type == "const" for child in declaration.children)):
            continue
        alias = next((child for child in declaration.named_children
                      if child.type == "variable_declarator"
                      and (target := child.child_by_field_name("name")) is not None
                      and target.type == "identifier" and _read_text(target, source) == name), None)
        if alias is not None:
            break
    else:
        return None
    value = alias.child_by_field_name("value")
    if (alias.child_by_field_name("type") is not None or value is None
            or value.type != "member_expression"
            or value.child_by_field_name("optional_chain") is not None):
        return None
    base, prop = value.child_by_field_name("object"), value.child_by_field_name("property")
    if base is None or base.type != "identifier" or prop is None or prop.type != "property_identifier":
        return None

    shape = _ts_parameter_annotation(base, source, bindings_by_scope)
    if shape is not None and shape.type == "type_identifier":
        binding = _ts_receiver_type_binding(shape, _read_text(shape, source), source, config)
        if (binding is None or binding.type != "type_alias_declaration"
                or binding.child_by_field_name("type_parameters") is not None):
            return None
        shape = binding.child_by_field_name("value")
    body = object_literal_type(shape)
    if body is None:
        return None

    prop_name = _read_text(prop, source)
    members = [item for item in body.named_children
               if (member_name := item.child_by_field_name("name")) is not None
               and _read_text(member_name, source) == prop_name]
    if len(members) != 1 or members[0].type != "property_signature":
        return None
    member = members[0]
    annotation = member.child_by_field_name("type")
    if annotation is None or any(child.type == "?" for child in member.children):
        return None
    declared = [child for child in annotation.named_children if not child.is_extra]
    if len(declared) != 1:
        return None
    binding = _ts_named_receiver_type(declared[0], source, config)
    return (alias.end_byte, binding[0], binding[1]) if binding else None


def _js_import_is_type_only(node) -> bool:
    """Recognize unambiguous TypeScript type contexts around an import call."""
    while node is not None:
        if node.type in {"type_annotation", "type_alias_declaration", "type_query",
                         "interface_declaration", "constraint", "default_type"}:
            return True
        if node.type in {"statement_block", "program"}:
            break
        node = node.parent
    return False


def _dynamic_import_js(node, source: bytes, caller_nid: str, str_path: str, edges: list,
                       seen_dyn_pairs: set) -> bool:
    """Detect dynamic import() calls in JS/TS and emit imports_from edges.

    Handles patterns like:
      await import('./foo.js')
      import('./foo.js').then(...)
      const m = await import(`./foo`)

    Returns True if the node was a dynamic import (caller should skip normal call handling).
    """
    # Dynamic import is a call_expression whose function child is the keyword "import".
    # tree-sitter-typescript parses `import('...')` as call_expression with first child
    # being an "import" token (type="import").
    func_node = node.child_by_field_name("function")
    if func_node is None:
        # Fallback: check first child directly (some TS versions)
        if node.children and _read_text(node.children[0], source) == "import":
            func_node = node.children[0]
        else:
            return False
    if _read_text(func_node, source) != "import":
        return False
    if _js_import_is_type_only(node):
        return True

    # Extract the module path from the arguments
    args = node.child_by_field_name("arguments")
    if args is None:
        return True  # It's an import() but no args — skip
    for arg in args.children:
        if arg.type == "template_string":
            # Skip dynamic template literals — path can't be statically resolved
            if any(c.type == "template_substitution" for c in arg.children):
                break
            raw = _read_text(arg, source).strip("`")
        elif arg.type == "string":
            raw = _read_text(arg, source).strip("'\" ")
        else:
            continue
        if not raw:
            break
        # Resolve path using the same logic as static imports.
        resolved = _resolve_js_import_target(raw, str_path)
        if resolved is None:
            break
        tgt_nid, resolved_path = resolved
        pair = (caller_nid, tgt_nid)
        if pair not in seen_dyn_pairs:
            seen_dyn_pairs.add(pair)
            edge = {
                "source": caller_nid,
                "target": tgt_nid,
                # A deferred `import(...)` is a real dependency, so keep it as an
                # `imports_from` edge (visible in the graph) but mark it `deferred`
                # so find_import_cycles does not treat it as a static import and
                # report a phantom file cycle (#1241).
                "relation": "imports_from",
                "context": "import",
                "deferred": True,
                "confidence": "EXTRACTED",
                "source_file": str_path,
                "source_location": f"L{node.start_point[0] + 1}",
                "weight": 1.0,
            }
            # Key the target salt by the resolved target file so a same-basename
            # cross-extension sibling isn't mis-salted onto the importer (#1814).
            if resolved_path is not None:
                edge["target_file"] = str(resolved_path)
            edges.append(edge)
        break
    return True

def _get_cpp_func_name(node, source: bytes) -> str | None:
    """Recursively unwrap declarator to find the innermost identifier (C++)."""
    if node.type == "identifier":
        return _read_text(node, source)
    if node.type in ("field_identifier", "destructor_name", "operator_name"):
        return _read_text(node, source)
    if node.type == "qualified_identifier":
        # An out-of-class DEFINITION (`void Foo::bar() {}`) carries a
        # qualified_identifier declarator. Retaining the `Foo::` qualifier makes
        # _make_id(stem, "Foo::bar") normalize to the same id as the in-class
        # member _make_id(class_nid, "bar"), so the decl in Foo.h and the def in
        # Foo.cpp resolve to ONE method node instead of two (#1547). The full
        # qualified text also handles nested scopes (`A::B::bar`). Free functions
        # never have a qualified_identifier here, so their bare-name ids are
        # unchanged; only qualified definitions shift onto their owning class.
        return _read_text(node, source)
    decl = node.child_by_field_name("declarator")
    if decl:
        return _get_cpp_func_name(decl, source)
    for child in node.children:
        if child.type == "identifier":
            return _read_text(child, source)
        if child.type == "function_declarator":
            return _get_cpp_func_name(child, source)
    return None

def _cpp_declarator_name(node, source: bytes) -> str | None:
    """Return the bare variable name from a C++ declaration declarator, unwrapping
    pointer/reference/init wrappers (``*f``, ``&r``, ``f = Foo()``). Returns None
    for anything that isn't a plain named local (arrays, function pointers,
    structured bindings) so the type table never records a guessed receiver."""
    t = node.type
    if t in ("identifier", "field_identifier"):
        return _read_text(node, source)
    if t in ("pointer_declarator", "reference_declarator", "init_declarator"):
        inner = node.child_by_field_name("declarator")
        if inner is None:
            for c in node.children:
                if c.type in ("identifier", "field_identifier",
                              "pointer_declarator", "reference_declarator"):
                    inner = c
                    break
        if inner is not None:
            return _cpp_declarator_name(inner, source)
    return None

def _cpp_parameter_types(body_node, source: bytes, table: dict[str, str]) -> None:
    """Collect ``param -> ClassName`` from the enclosing function's parameter
    list (#3215). Passing state by ``const&``/``*`` and calling through it is
    the dominant C++ idiom, but the type table was built from local variable
    declarations only, so every call through a parameter receiver was silently
    skipped. Same precision rules as :func:`_cpp_local_var_types`: class-like
    type nodes only, qualified names keyed by their simple tail, and no entry
    ever overwritten (locals win over parameters).
    """
    fn = body_node.parent
    while fn is not None and fn.type != "function_definition":
        fn = fn.parent
    if fn is None:
        return
    decl = fn.child_by_field_name("declarator")
    while decl is not None and decl.type != "function_declarator":
        decl = decl.child_by_field_name("declarator")
    if decl is None:
        return
    params = decl.child_by_field_name("parameters")
    if params is None:
        return
    for p in params.children:
        if p.type != "parameter_declaration":
            continue
        type_node = p.child_by_field_name("type")
        if type_node is None or type_node.type not in (
            "type_identifier", "qualified_identifier"
        ):
            continue
        type_name = _read_text(type_node, source).split("::")[-1].strip()
        d = p.child_by_field_name("declarator")
        if d is None:
            continue
        var = _cpp_declarator_name(d, source)
        if var and type_name and type_name[:1].isupper() and var not in table:
            table[var] = type_name


def _cpp_field_types(root, source: bytes, table: dict[str, str]) -> None:
    """Collect ``field -> ClassName`` from class/struct member declarations
    (#3215), so a member-field receiver (``Inner.IsOk()`` inside a method)
    can be typed. A field name declared with two different types maps to ""
    so the caller can drop it as ambiguous.
    """
    stack = [root]
    while stack:
        n = stack.pop()
        if n.type == "field_declaration":
            type_node = n.child_by_field_name("type")
            if type_node is not None and type_node.type in (
                "type_identifier", "qualified_identifier"
            ):
                type_name = _read_text(type_node, source).split("::")[-1].strip()
                d = n.child_by_field_name("declarator")
                var = _cpp_declarator_name(d, source) if d is not None else None
                if var and type_name and type_name[:1].isupper():
                    # Two classes with a same-named field of different types: "".
                    table[var] = type_name if table.get(var, type_name) == type_name else ""
        stack.extend(n.children)


def _cpp_is_header_guard(node, source: bytes) -> bool:
    """Recognize only a whole-file #ifndef NAME / #define NAME wrapper."""
    if (node.type != "preproc_ifdef" or node.parent is None
            or node.parent.type != "translation_unit" or node.children[0].type != "#ifndef"):
        return False
    siblings = [n for n in node.parent.named_children if n.type != "comment"]
    contents = [n for n in node.named_children if n.type != "comment"]
    if (siblings != [node] or len(contents) < 2 or contents[1].type != "preproc_def"
            or any(n.type in {"preproc_else", "preproc_elif", "preproc_elifdef"} for n in contents)):
        return False
    name = node.child_by_field_name("name")
    define = contents[1].child_by_field_name("name")
    if name is None or define is None or _read_text(name, source) != _read_text(define, source):
        return False
    return not any(line.replace(" ", "").replace("\t", "").startswith("#undef")
                   for line in _read_text(node, source).splitlines())


def _cpp_lookup_scope(node, source: bytes) -> str:
    """Lexical scope keeps unnamed-namespace barriers without naming their types."""
    parents = []
    parent = node.parent
    while parent is not None:
        if parent.type in {"namespace_definition", "class_specifier", "struct_specifier"}:
            part = parent.child_by_field_name("name")
            if part is None and parent.type != "namespace_definition":
                return ""
            parents.append(_read_text(part, source) if part is not None else "(anonymous)")
        parent = parent.parent
    return "::".join(reversed(parents))


def _cpp_qualified_name(node, name: str, source: bytes) -> str:
    """Literal enclosing namespace/type identity; anonymous scopes are unknown."""
    parents = []
    parent = node.parent
    while parent is not None:
        if parent.type in {"namespace_definition", "class_specifier", "struct_specifier"}:
            part = parent.child_by_field_name("name")
            if part is None:
                return ""
            parents.append(_read_text(part, source))
        parent = parent.parent
    return "::".join([*reversed(parents), name])


def _cpp_member_record(node, declarator, name: str, source: bytes) -> dict:
    """Literal zero-argument member facts; unsupported syntax stays an ambiguity record."""
    function = declarator
    while function is not None and function.type in {"pointer_declarator", "reference_declarator"}:
        function = function.child_by_field_name("declarator") or next(
            (n for n in function.named_children if n.type in {
                "function_declarator", "pointer_declarator", "reference_declarator",
            }), None)
    parameters = function.child_by_field_name("parameters") if function is not None else None
    zero_args = (parameters is not None
                 and not any(n.type != "comment" for n in parameters.named_children))
    qualified = _cpp_qualified_name(node, name, source)
    record: dict = {
        "qualified": qualified,
        "kind": "definition" if node.type == "function_definition" else "declaration",
        "zero_args": zero_args, "signature": None,
        "source_location": f"L{declarator.start_point[0] + 1}",
    }
    type_node = node.child_by_field_name("type")
    safe = (zero_args and type_node is not None and not node.has_error
            and name.rsplit("::", 1)[-1].isidentifier()
            and node.child_by_field_name("default_value") is None
            and (node.type != "function_definition" or node.child_by_field_name("body") is not None))
    parent = node.parent
    while parent is not None:
        if ((parent.type.startswith("preproc_") and not _cpp_is_header_guard(parent, source))
                or parent.type in {"template_declaration", "function_definition", "lambda_expression"}):
            safe = False
        parent = parent.parent
    if not safe or function is None or parameters is None or function.type != "function_declarator":
        return record
    suffix = [n for n in function.named_children
              if n.start_byte >= parameters.end_byte and n.type != "comment"]
    prefix = [n for n in node.named_children if n.end_byte <= declarator.start_byte and n != type_node]
    if (any(n.type not in {"type_qualifier", "ref_qualifier", "noexcept"} for n in suffix)
            or any(n.type != "type_qualifier" and not (
                n.type == "storage_class_specifier"
                and _read_text(n, source) in {"static", "inline", "constexpr", "consteval"}
            ) for n in prefix)):
        return record
    record["signature"] = {
        "return_type": _read_text(type_node, source),
        "return_qualifiers": [_read_text(n, source) for n in prefix if n.type == "type_qualifier"],
        "return_declarator": source[declarator.start_byte:function.start_byte].decode(
            "utf-8", errors="replace").strip(),
        "member_qualifiers": [_read_text(n, source) for n in suffix],
    }
    return record


def _cpp_plain_template_parameters(node, source: bytes) -> list[str]:
    if node is None or node.type != "template_declaration":
        return []
    if len([c for c in node.named_children if c.type != "comment"]) != 2:
        return []
    parameters = node.child_by_field_name("parameters")
    names = []
    for parameter in parameters.named_children if parameters is not None else ():
        if (parameter.type != "type_parameter_declaration"
                or len(parameter.named_children) != 1
                or parameter.named_children[0].type != "type_identifier"):
            return []
        names.append(_read_text(parameter.named_children[0], source))
    return names if len(set(names)) == len(names) else []


def _cpp_zero_arg_member_signature(node, source: bytes) -> tuple | None:
    """Compare only nondependent, parameterless member declarations and definitions."""
    type_node = node.child_by_field_name("type")
    declarator = node.child_by_field_name("declarator")
    if (type_node is None or type_node.type != "primitive_type"
            or declarator is None or declarator.type != "function_declarator"
            or any(c.type not in {"primitive_type", "function_declarator", "compound_statement", "comment"}
                   for c in node.named_children)):
        return None
    name = declarator.child_by_field_name("declarator")
    parameters = declarator.child_by_field_name("parameters")
    if name is None or parameters is None or parameters.named_children:
        return None
    suffix = [c for c in declarator.named_children if c != name]
    if any(c.type not in {"parameter_list", "type_qualifier", "ref_qualifier", "noexcept"}
           or (c.type == "noexcept" and c.named_children) for c in suffix):
        return None
    return (_read_text(type_node, source), tuple("".join(_read_text(c, source).split()) for c in suffix))


def _cpp_primary_template_function_name(node, source: bytes, classes: dict) -> str | None:
    """Prove a same-file primary owner instead of erasing arbitrary template arguments.

    shortcut: only unique parameterless primitive-returning members are matched,
    use signature-aware template resolution for overloads or dependent signatures.
    """
    parameters = _cpp_plain_template_parameters(node.parent, source)
    signature = _cpp_zero_arg_member_signature(node, source)
    if not parameters or signature is None:
        return None
    declarator = node.child_by_field_name("declarator").child_by_field_name("declarator")
    if declarator.type != "qualified_identifier":
        return None
    owner = declarator.child_by_field_name("scope")
    member = declarator.child_by_field_name("name")
    if owner is None or owner.type != "template_type" or member is None or member.type != "identifier":
        return None
    owner_name = owner.child_by_field_name("name")
    arguments = owner.child_by_field_name("arguments")
    if owner_name is None or owner_name.type != "type_identifier" or arguments is None:
        return None
    if ["".join(_read_text(c, source).split()) for c in arguments.named_children] != parameters:
        return None
    name = _read_text(owner_name, source)
    candidates = classes.get(normalize_id(name), [])
    if len(candidates) != 1:
        return None
    primary = candidates[0]
    template = primary.parent
    scope = node.parent.parent
    if (scope is None or scope.type not in {"translation_unit", "declaration_list"}
            or template is None or template.parent != scope
            or len(_cpp_plain_template_parameters(template, source)) != len(parameters)
            or _read_text(primary.child_by_field_name("name"), source) != name):
        return None
    body = primary.child_by_field_name("body")
    if body is None:
        return None
    method = _read_text(member, source)
    declarations = []
    for child in body.named_children:
        declaration = child
        while declaration.type == "template_declaration":
            declaration = declaration.named_children[-1]
        for item in declaration.children_by_field_name("declarator"):
            if normalize_id(_get_cpp_func_name(item, source) or "") == normalize_id(method):
                declarations.append((child, declaration))
    if (len(declarations) != 1 or declarations[0][0].type != "field_declaration"
            or _get_cpp_func_name(declarations[0][1], source) != method
            or _cpp_zero_arg_member_signature(declarations[0][1], source) != signature):
        return None
    return f"{name}::{method}"


def _cpp_type_is_dependent(node, source: bytes) -> bool:
    """Template arguments may depend on a parameter; qualified concrete names do not."""
    parameters = _cpp_type_parameters_in_scope(node, source)
    pending = [node]
    while parameters and pending:
        current = pending.pop()
        if current.type == "qualified_identifier":
            scope = current.child_by_field_name("scope")
            if scope is not None:
                pending.append(scope)
            name = current.child_by_field_name("name")
            if name is not None and name.type == "template_type":
                arguments = name.child_by_field_name("arguments")
                if arguments is not None:
                    pending.append(arguments)
        elif (current.type in {"type_identifier", "namespace_identifier"}
              and _read_text(current, source) in parameters):
            return True
        else:
            pending.extend(current.named_children)
    return False


def _cpp_declared_receiver_type(node, declarator, source: bytes) -> str:
    """Keep qualification and pointer shape; unsupported declarations stay unknown."""
    type_node = node.child_by_field_name("type")
    if type_node is None or type_node.type not in {
        "type_identifier", "qualified_identifier", "template_type",
    }:
        return ""
    name = _read_text(type_node, source)
    if _cpp_type_is_dependent(type_node, source):
        return ""
    while declarator is not None and declarator.type not in {"identifier", "field_identifier"}:
        if declarator.type == "pointer_declarator":
            name += "*"
        elif declarator.type not in {"reference_declarator", "init_declarator"}:
            return ""
        inner = declarator.child_by_field_name("declarator")
        if inner is None and declarator.type == "reference_declarator":
            inner = next((c for c in declarator.named_children if c.type != "type_qualifier"), None)
        declarator = inner
    return name if declarator is not None else ""


def _cpp_call_name(node, source: bytes) -> str | None:
    """A template argument list changes specialization, not the member's name."""
    # shortcut: overloads share a member family until signature-aware resolution is added.
    while node is not None and node.type in {
        "template_method", "template_function", "dependent_name",
    }:
        node = node.child_by_field_name("name") or next(iter(node.named_children), None)
    return _read_text(node, source) if node is not None else None


def _cpp_receiver_chain(node, source: bytes) -> list[list[str]]:
    """Pairs of receiver/member names and their following access operators."""
    members, operators = [], []
    while node is not None:
        if node.type == "parenthesized_expression" and len(node.named_children) == 1:
            node = node.named_children[0]
        elif node.type == "field_expression":
            field = node.child_by_field_name("field")
            operator = node.child_by_field_name("operator")
            if (field is None or operator is None
                    or (field.type != "field_identifier" and (
                        members or field.type not in {"template_method", "dependent_name"}))):
                return []
            name = _cpp_call_name(field, source)
            if not name:
                return []
            members.append(name)
            operators.append(_read_text(operator, source))
            node = node.child_by_field_name("argument")
        elif node.type in {"identifier", "this"}:
            members.append(_read_text(node, source))
            return [list(pair) for pair in zip(reversed(members[1:]), reversed(operators))]
        else:
            return []
    return []


def _cpp_resolution_facts(root, source: bytes) -> tuple[list[dict], dict[str, int], dict[str, str]]:
    """Persist lexical type declarations; unsupported aliases still shadow outer names."""
    bindings, includes, include_paths = [], {}, {}
    pending = [root]
    while pending:
        node = pending.pop()
        pending.extend(reversed(node.named_children))
        if node.type == "preproc_include":
            parent = node.parent
            while parent is not None and parent.type not in {
                "namespace_definition", "class_specifier", "struct_specifier", "union_specifier",
                "function_definition", "compound_statement",
            }:
                parent = parent.parent
            if parent is not None:
                continue
            line = str(node.start_point[0] + 1)
            includes[line] = node.start_byte
            path = node.child_by_field_name("path")
            if path is not None and path.type == "string_literal":
                include_paths[line] = _read_text(path, source)[1:-1]
        if node.type not in {"alias_declaration", "type_definition", "class_specifier", "struct_specifier", "union_specifier",
                             "using_declaration", "namespace_definition", "namespace_alias_definition"}:
            continue
        scope = _cpp_lookup_scope(node, source)
        parent = node.parent
        block = None
        dependent = False
        conditional = False
        while parent is not None:
            if parent.type == "template_declaration":
                dependent = True
            if parent.type == "namespace_definition" and parent.child_by_field_name("name") is None:
                dependent = True
            if parent.type in {"preproc_if", "preproc_ifdef", "preproc_else", "preproc_elif"}:
                guard = _cpp_is_header_guard(parent, source)
                conditional = conditional or not guard
            if block is None and parent.type in {
                "compound_statement", "for_statement", "for_range_loop", "if_statement",
                "switch_statement", "catch_clause", "lambda_expression",
            }:
                block = parent
            parent = parent.parent
        alias = node.type in {"alias_declaration", "type_definition", "namespace_alias_definition"}
        directive = False
        names = [(node.child_by_field_name("name"), "")]
        if node.type == "namespace_definition" and names[0][0] is not None:
            parts = _read_text(names[0][0], source).split("::")
            names = [("::".join(parts[:index + 1]), "") for index in range(len(parts))]
        if node.type == "using_declaration":
            using = re.fullmatch(r"using\s+(namespace\s+)?((?:::)?[A-Za-z_]\w*(?:::[A-Za-z_]\w*)*)\s*;",
                                 _read_text(node, source))
            if using is None:
                continue
            directive = bool(using[1])
            names = [("*" if directive else using[2].rsplit("::", 1)[-1], using[2])]
            alias = not directive
        if alias and node.type != "namespace_alias_definition":
            type_node = node.child_by_field_name("type")
            target = _read_text(type_node, source) if type_node is not None and not dependent else ""
            if node.type == "alias_declaration":
                names = [(node.child_by_field_name("name"), target)]
            else:
                names = []
                for declarator in node.children_by_field_name("declarator"):
                    current, suffix = declarator, ""
                    while current is not None and current.type != "type_identifier":
                        if current.type == "pointer_declarator":
                            suffix += "*"
                        elif current.type != "reference_declarator":
                            current = None
                            break
                        current = current.child_by_field_name("declarator")
                    name = _cpp_declarator_type_name(declarator, source)
                    if name:
                        original = type_node.child_by_field_name("name") if type_node is not None else None
                        if original is not None and _read_text(original, source) == name:
                            continue
                        names.append((name, target + suffix if current is not None and target else ""))
        for name_node, target in names:
            name = name_node if isinstance(name_node, str) else (
                _read_text(name_node, source) if name_node is not None else "")
            if not name or ("::" in name and node.type != "namespace_definition"):
                continue
            bindings.append({"name": name, "scope": scope, "target": "" if alias and conditional else target,
                             "alias": alias,
                             "complete": node.type in {"class_specifier", "struct_specifier", "union_specifier"}
                             and node.child_by_field_name("body") is not None,
                             "directive": directive, "namespace": node.type == "namespace_definition",
                             "start": node.start_byte, "end": block.end_byte if block is not None else len(source),
                             "local": block is not None, "block": block.start_byte if block is not None else 0})
            # An unnamed namespace implicitly exposes its declarations in its parent.
            projected_scope = scope
            while block is None and not directive and projected_scope.split("::")[-1] == "(anonymous)":
                projected_scope = projected_scope.rsplit("::", 1)[0] if "::" in projected_scope else ""
                bindings.append({**bindings[-1], "scope": projected_scope, "target": "", "alias": True,
                                 "complete": False, "namespace": False, "implicit_anonymous": True})
    return bindings, includes, include_paths


def _cpp_class_lookup_facts(node, source: bytes) -> dict:
    """Literal bases and member-name barriers, without resolving overloads or dispatch."""
    bases, members, signatures = [], set(), {}
    clause = next((c for c in node.named_children if c.type == "base_class_clause"), None)
    if clause is not None:
        virtual = False
        for child in clause.children:
            if child.type == "virtual":
                virtual = True
            elif child.type == ",":
                virtual = False
            elif child.is_named and child.type != "access_specifier":
                bases.append({"type": _read_text(child, source), "position": child.start_byte,
                              "virtual": virtual})
    body = node.child_by_field_name("body")
    pending = [(child, False) for child in body.named_children] if body is not None else []
    while pending:
        member, unsupported = pending.pop()
        if member.type.startswith("preproc_") or member.type == "template_declaration":
            pending.extend((child, True) for child in member.named_children)
            continue
        name = member.child_by_field_name("name")
        if name is not None and member.type in {
            "alias_declaration", "class_specifier", "struct_specifier", "union_specifier", "enum_specifier",
        }:
            members.add(_read_text(name, source))
        nested_type = member.child_by_field_name("type")
        if nested_type is not None and nested_type.type in {"class_specifier", "struct_specifier", "union_specifier", "enum_specifier"}:
            name = nested_type.child_by_field_name("name")
            if name is not None:
                members.add(_read_text(name, source))
        union = member if member.type == "union_specifier" else nested_type
        if (union is not None and union.type == "union_specifier" and
                union.child_by_field_name("name") is None):
            union_body = union.child_by_field_name("body")
            if union_body is not None:
                pending.extend((child, True) for child in union_body.named_children)
        enum = member if member.type == "enum_specifier" else nested_type
        if (enum is not None and enum.type == "enum_specifier" and
                not any(c.type in {"class", "struct"} for c in enum.children)):
            enum_body = enum.child_by_field_name("body")
            for enumerator in enum_body.named_children if enum_body is not None else []:
                name = enumerator.child_by_field_name("name")
                if name is not None:
                    members.add(_read_text(name, source))
        if member.type == "using_declaration":
            match = re.search(r"([A-Za-z_]\w*)\s*;\s*$", _read_text(member, source))
            if match:
                members.add(match[1])
        for declarator in member.children_by_field_name("declarator"):
            current, function = declarator, None
            while current is not None and current.type not in {"identifier", "field_identifier", "type_identifier"}:
                if current.type == "function_declarator":
                    function = current
                inner = current.child_by_field_name("declarator")
                if inner is None and current.type in {"parenthesized_declarator", "reference_declarator"}:
                    inner = next((child for child in current.named_children if child.type != "type_qualifier"), None)
                current = inner
            if current is None:
                continue
            name = _read_text(current, source)
            members.add(name)
            if (function is not None and not unsupported and
                    function.child_by_field_name("declarator") == current):
                signatures.setdefault(name, set()).add(_read_text(function, source))
    return {"bases": bases, "members": sorted(members),
            "methods": {name: len(values) for name, values in signatures.items()}}


def _cpp_class_fields(node, source: bytes, positions: dict[str, int]) -> dict[str, str]:
    fields: dict[str, str] = {}
    body = node.child_by_field_name("body")
    if body is not None:
        for field in body.named_children:
            if field.type != "field_declaration":
                continue
            for declarator in field.children_by_field_name("declarator"):
                name = _cpp_declarator_name(declarator, source)
                if name:
                    value = _cpp_declared_receiver_type(field, declarator, source)
                    fields[name] = value if fields.get(name, value) == value else ""
                    positions[name] = declarator.start_byte
    return fields


def _cpp_local_binding_ranges(body, source: bytes) -> dict[str, list[tuple[int, int, str, str, str, bool]]]:
    """Lexical lifetimes of named C++ locals/parameters, not corpus callees."""
    ranges: dict[str, list[tuple[int, int, str, str, bool]]] = {}
    scopes = {"compound_statement", "for_statement", "for_range_loop", "if_statement",
              "switch_statement", "catch_clause", "function_definition", "lambda_expression"}
    stack = [body]
    function = body.parent
    if function is not None and function.type == "function_definition":
        declarator = function.child_by_field_name("declarator")
        if declarator is not None:
            stack.append(declarator)
        # A constructor's member-initializer list sits beside the body and is
        # walked for calls with this function's table, so the lambda parameters
        # and captures declared in it must be bound here too.
        stack.extend(c for c in function.children if c.type == "field_initializer_list")
    while stack:
        node = stack.pop()
        if node.type in {"class_specifier", "struct_specifier", "function_definition"}:
            continue
        if node.type in {"declaration", "parameter_declaration", "optional_parameter_declaration",
                         "lambda_capture_initializer"}:
            scope = node.parent
            while scope is not None and scope.type not in scopes:
                scope = scope.parent
            if scope is not None:
                declarators = node.children_by_field_name(
                    "left" if node.type == "lambda_capture_initializer" else "declarator")
                for declarator in declarators:
                    name = _cpp_declarator_name(declarator, source)
                    if name:
                        type_node = node.child_by_field_name("type")
                        dependent = type_node is not None and (
                            type_node.type == "dependent_type" or _cpp_type_is_dependent(type_node, source)
                        )
                        ranges.setdefault(name, []).append((
                            declarator.start_byte, scope.end_byte,
                            _cpp_declared_receiver_type(node, declarator, source),
                            _cpp_lookup_scope(node, source),
                            _cpp_qualified_name(node, "", source).rstrip(":"),
                            dependent,
                        ))
        stack.extend(node.named_children)
    return ranges


def _cpp_local_var_types(body_node, source: bytes, table: dict[str, str]) -> None:
    """Collect ``var -> ClassName`` from local variable declarations in a C++
    function body, for receiver-type inference in the cross-file member-call pass
    (#1547). Handles ``Foo f;``, ``Foo* f;``, ``Foo *f = ...;``, ``Foo f = Foo();``.

    Only a class-like (``type_identifier``/``qualified_identifier``) type with a
    single named declarator is recorded — PRECISION over recall: a built-in type
    (``int x``), an ambiguous multi-declarator line, or an un-nameable declarator
    contributes nothing rather than a guess. A qualified type ``ns::Foo`` records
    its simple tail ``Foo`` so it keys to the type's definition node label.
    """
    stack = [body_node]
    while stack:
        n = stack.pop()
        if n.type in ("function_definition", "lambda_expression"):
            # Don't descend into a nested function/lambda: its locals are scoped
            # away and would pollute this body's table.
            if n is not body_node:
                continue
        if n.type == "declaration":
            type_node = n.child_by_field_name("type")
            if type_node is not None and type_node.type in (
                "type_identifier", "qualified_identifier"
            ):
                type_name = _read_text(type_node, source).split("::")[-1].strip()
                declarators = [
                    c for c in n.children
                    if c.type in ("identifier", "pointer_declarator",
                                  "reference_declarator", "init_declarator")
                ]
                # A single declarator only: `Foo a, b;` is ambiguous to attribute
                # to one receiver name cleanly, so skip multi-declarator lines.
                if type_name and type_name[:1].isupper() and len(declarators) == 1:
                    var = _cpp_declarator_name(declarators[0], source)
                    if var and var not in table:
                        table[var] = type_name
        for c in n.children:
            stack.append(c)

def _swift_local_var_types(body_node, source: bytes, table: dict[str, str],
                           factory: dict[str, tuple[str, str]] | None = None) -> None:
    """Collect ``var -> Type`` from local ``let``/``var`` bindings in a Swift
    function body, so a member call on the local (``x.method()``) resolves to Type
    in the cross-file member-call pass (#1604).

    Two initializer shapes are recorded, PRECISION over recall:
      - a constructor call ``let x = Type()`` (``_swift_constructor_type``);
      - a static-member access ``let x = Type.shared`` (a navigation_expression
        with an upper-cased head) — the singleton-cached-into-a-local idiom, one
        of the most common Swift call patterns and previously resolved to nothing.
    A factory call (``let x = Factory.make()``) has no in-file type; when
    ``factory`` is given, the pending ``name -> (Factory, method)`` binding is
    stashed there (label-only) for corpus-side resolution against the factory
    method's plain return type (#2561).
    Nested function declarations are not descended into (their locals are scoped
    away); the first binding for a name wins, so a class property of the same name
    already in the table is not overwritten.
    """
    stack = [body_node]
    while stack:
        n = stack.pop()
        if n.type == "function_declaration" and n is not body_node:
            continue
        if n.type == "property_declaration":
            prop_type: str | None = None
            factory_bind: tuple[str, str] | None = None
            for child in n.children:
                if child.type == "call_expression":
                    prop_type = _swift_constructor_type(child, source)
                    if prop_type is None:
                        factory_bind = _swift_factory_call(child, source)
                    break
                if child.type == "navigation_expression":
                    head = child.children[0] if child.children else None
                    if head is not None and head.type == "simple_identifier":
                        htext = _read_text(head, source)
                        if htext and htext[:1].isupper():
                            prop_type = htext
                    break
            name = _swift_property_name(n, source)
            if name and prop_type and name not in table:
                table[name] = prop_type
            elif (name and factory_bind is not None and factory is not None
                  and name not in table and name not in factory):
                factory[name] = factory_bind
        for c in n.children:
            stack.append(c)

def _csharp_receiver_type_name(type_node, source: bytes) -> str | None:
    """Resolve a C# declared type to a receiver-typable class name, or None.

    Predefined primitives (``int``/``bool``/``string``) and ``dynamic`` own no
    definition *inside this corpus*, so an instance lookup on them never binds.
    They are still returned: an extension method (``this string``) dispatches on
    exactly that type name, and dropping the name made every such call
    untypeable before it reached the extension pass (#4828). ``var``
    (``implicit_type``) still carries no name at all.
    """
    info = _read_csharp_type_name(type_node, source)
    if not info:
        return None
    name = ".".join((info[2], info[0])) if info[1] and info[2] else info[0]
    return name or None


_CSHARP_LOOP_SEQUENCES = frozenset({
    "List", "IList", "IReadOnlyList", "IEnumerable", "ICollection",
    "IReadOnlyCollection", "HashSet", "ISet", "SortedSet", "Queue", "Stack",
    "LinkedList",
})
_CSHARP_LOOP_DICTIONARIES = frozenset({
    "Dictionary", "IDictionary", "IReadOnlyDictionary", "SortedDictionary",
    "SortedList", "ConcurrentDictionary",
})


def _csharp_loop_element_types(type_node, source: bytes) -> dict[str, str]:
    """What a C# ``foreach`` over a field or property of this type yields.

    Maps the iterated suffix to the element class: ``""`` for a ``T[]`` or a
    sequence of T, ``".Values"`` / ``".Keys"`` for a dictionary's values and
    keys. Iterating a dictionary itself yields ``KeyValuePair`` and is left
    out, as are nested collections, type parameters and primitives.
    """
    if type_node is None:
        return {}
    if type_node.type == "array_type":
        args = [type_node.child_by_field_name("type")]
        suffixes = ("",)
    elif type_node.type == "generic_name":
        info = _read_csharp_type_name(type_node, source)
        arg_list = next(
            (c for c in type_node.children if c.type == "type_argument_list"), None
        )
        args = arg_list.named_children if arg_list is not None else []
        if info and info[0] in _CSHARP_LOOP_SEQUENCES and len(args) == 1:
            suffixes = ("",)
        elif info and info[0] in _CSHARP_LOOP_DICTIONARIES and len(args) == 2:
            suffixes = (".Keys", ".Values")
        else:
            return {}
    else:
        return {}
    type_params = _csharp_type_parameters_in_scope(type_node, source)
    out: dict[str, str] = {}
    for suffix, arg in zip(suffixes, args):
        if arg is None or arg.type not in ("identifier", "qualified_name", "generic_name"):
            continue
        name = _csharp_receiver_type_name(arg, source)
        if (
            name
            and name not in type_params
            and name not in _CSHARP_LOOP_SEQUENCES
            and name not in _CSHARP_LOOP_DICTIONARIES
        ):
            out[suffix] = name
    return out


def _csharp_loop_source(expr, source: bytes) -> tuple[str, str] | None:
    """``(field, suffix)`` for a ``foreach`` over ``f``, ``this.f``,
    ``f.Values`` or ``f.Keys``; None for anything else."""
    if expr is None:
        return None
    if expr.type == "identifier":
        return _read_text(expr, source), ""
    if expr.type != "member_access_expression":
        return None
    inner = expr.child_by_field_name("expression")
    name = expr.child_by_field_name("name")
    if inner is None or name is None or name.type != "identifier":
        return None
    member = _read_text(name, source)
    if inner.type in ("this", "this_expression"):
        return member, ""
    if member in ("Values", "Keys"):
        root = _csharp_loop_source(inner, source)
        if root is not None and root[1] == "":
            return root[0], "." + member
    return None


def _csharp_element_type_name(type_node, source: bytes) -> str | None:
    """The element type of a C# array or list type, else None (#4246).

    ``xs[i]`` on a ``T[]`` / ``List<T>`` / ``IList<T>`` / ``IReadOnlyList<T>``
    yields a ``T``. A jagged array, a nested collection or any other indexer
    names no single element class, so it stays untyped.
    """
    if type_node is None:
        return None
    if type_node.type == "array_type":
        elem = type_node.child_by_field_name("type")
    elif type_node.type == "generic_name":
        info = _read_csharp_type_name(type_node, source)
        if not info or info[0] not in ("List", "IList", "IReadOnlyList"):
            return None
        args = next(
            (c for c in type_node.children if c.type == "type_argument_list"), None
        )
        named = args.named_children if args is not None else []
        elem = named[0] if len(named) == 1 else None
    else:
        return None
    if elem is None or elem.type not in ("identifier", "qualified_name", "generic_name"):
        return None
    name = _csharp_receiver_type_name(elem, source)
    # A nested collection (`List<List<T>>`) or a type parameter (`List<T>` in
    # `class Box<T>`) names no concrete element class.
    if name in ("List", "IList", "IReadOnlyList") or name in (
        _csharp_type_parameters_in_scope(type_node, source)
    ):
        return None
    return name


def _csharp_return_info(method_node, source: bytes) -> list:
    """``[return type, type-parameter count]`` of a C# method declaration (#4266).

    The return type is the class name a receiver of that type would carry
    (``List<T>`` -> ``List``), ``"#i"`` when it is the method's own i-th type
    parameter (bound by the call-site type arguments), or None when no class
    can be named (``void``, a primitive, a class-level type parameter).
    """
    tparams: list[str] = []
    tpl = method_node.child_by_field_name("type_parameters")
    for param in tpl.named_children if tpl is not None else []:
        name_node = param.child_by_field_name("name")
        tparams.append(_read_text(name_node, source) if name_node is not None else "")
    rtype = method_node.child_by_field_name("returns")
    ret = _csharp_receiver_type_name(rtype, source)
    if ret is not None and rtype is not None and rtype.type == "identifier" and ret in tparams:
        ret = "#%d" % tparams.index(ret)
    elif ret in tparams or ret in _csharp_type_parameters_in_scope(method_node, source):
        ret = None
    return [ret, len(tparams)]


def _csharp_identifier_path(node, source: bytes) -> list[str] | None:
    """``["A", "B", "C"]`` for a C# expression written ``A.B.C``, else None.

    Only a chain of plain identifiers joined by ``.`` qualifies: a call, an
    index, ``this``, a generic name or ``global::`` anywhere in it is not a
    name the type resolver can read.
    """
    parts: list[str] = []
    while node is not None and node.type == "member_access_expression":
        name = node.child_by_field_name("name")
        if name is None or name.type != "identifier":
            return None
        parts.append(_read_text(name, source))
        node = node.child_by_field_name("expression")
    if node is None or node.type != "identifier":
        return None
    parts.append(_read_text(node, source))
    parts.reverse()
    return parts


def _csharp_deferred_member(access, source: bytes) -> list | None:
    """``["member", receiver, name, []]`` for ``var x = T.P`` (#5376).

    The variable's type is the declared type of the property or field ``P`` on
    ``T``, which may be declared in another file, so the cross-file pass
    resolves it. Only a plain ``identifier.identifier`` access qualifies, or a
    qualified ``N.T.P`` whose receiver is a dotted chain of identifiers: the
    receiver is then kept dotted (``"N.T"``) for the call site to resolve as a
    type path.
    """
    inner = access.child_by_field_name("expression")
    name = access.child_by_field_name("name")
    if name is None or name.type != "identifier":
        return None
    path = _csharp_identifier_path(inner, source)
    if not path:
        return None
    return ["member", ".".join(path), _read_text(name, source), []]


def _csharp_deferred_call(invocation, source: bytes) -> list | None:
    """``[receiver, method, type args]`` for ``var x = R.M<A>(...)`` (#4266).

    The variable's type is the return type of the called method, which may be
    declared in another file, so the cross-file pass resolves it. ``receiver``
    is an identifier, ``"this"`` or ``""`` (unqualified call); each type
    argument is its class name or None. Any other call shape returns None.
    """
    fn = invocation.child_by_field_name("function")
    recv = ""
    if fn is not None and fn.type == "member_access_expression":
        inner = fn.child_by_field_name("expression")
        fn = fn.child_by_field_name("name")
        if inner is not None and inner.type in ("this", "this_expression"):
            recv = "this"
        elif inner is not None and inner.type == "identifier":
            recv = _read_text(inner, source)
        else:
            return None
    if fn is None or fn.type not in ("identifier", "generic_name"):
        return None
    args: list[str | None] = []
    if fn.type == "generic_name":
        tal = next((c for c in fn.children if c.type == "type_argument_list"), None)
        for arg in tal.named_children if tal is not None else []:
            args.append(_csharp_receiver_type_name(arg, source))
        name_node = next((c for c in fn.children if c.type == "identifier"), None)
    else:
        name_node = fn
    if name_node is None:
        return None
    return ["call", recv, _read_text(name_node, source), args]


def _csharp_initializer_values(node) -> list:
    """The `= value` expressions of a C# field, property or event declaration.

    `int a = F(), b = G();` has one per declarator. A property's `=> F()` is
    an accessor body that runs on every read, not an initializer.
    """
    if node.type == "property_declaration":
        value = node.child_by_field_name("value")
        return [] if value is None or value.type == "arrow_expression_clause" else [value]
    values = []
    for declaration in node.children:
        if declaration.type != "variable_declaration":
            continue
        for declarator in declaration.children:
            if declarator.type != "variable_declarator":
                continue
            seen_eq = False
            for child in declarator.children:
                if seen_eq and child.is_named and child.type != "comment":
                    values.append(child)
                    break
                seen_eq = seen_eq or child.type == "="
    return values


def _csharp_method_receiver_types(
    method_node,
    source: bytes,
    field_types: dict[str, str],
) -> tuple[dict[str, list[tuple[int, int, str | list | None]]], Mapping[str, str | None]]:
    """Build the SCOPED receiver bindings visible to one C# method (#2299, #2472).

    The C# twin of ``_java_method_receiver_types``, but positional: instead of
    a flat name -> type map, the first element maps each name to a list of
    ``(scope_start_byte, scope_end_byte, type_name)`` bindings and the second
    is the class field/property base scope; ``_csharp_scoped_receiver_type``
    resolves a call site against them by byte offset. C# scoping is per-method,
    so a name rebound in a DIFFERENT method never affects this one (#2299) —
    and, since #2472, an untypable binding (``out var x``) in one lexical scope
    no longer wipes a same-named typed binding in a sibling or nested scope
    (a ``static`` local-function parameter, a declaration in the other branch
    of an ``if``), the regression the #2346 declaration-expression harvest
    exposed under the old method-wide poison rule.

    A receiver_type is stamped iff exactly one binding is lexically visible at
    the call site (innermost scope wins) and it is typed; an untypable or tied
    binding at the call site yields no edge (never a guess). Scope ranges are
    deliberately conservative — a pattern binding (``is T x``, ``case T x:``)
    spans its whole enclosing block, which is over-wide, but over-wide only
    ever produces ties (drop), never a wrong bind. The class-field conflict
    rule: a local, or a method's parameter, disagreeing with a same-named
    field/property's type drops the name entirely; a lambda's parameter, whose
    scope is exact, hides the field inside the lambda only. Residual limitation:
    ``out var x`` itself stays untyped — resolving it from the callee's
    ``out`` parameter signature is a separate, pre-existing gap.

    ``method_node`` may also be a field, property or event initializer value: a
    scope of its own with no parameters. Only a lambda declares a local there,
    so only an over-wide pattern or ``out`` binding drops a field's name.
    """
    is_initializer = not method_node.type.endswith("_declaration")
    bindings: dict[str, list[tuple[int, int, str | list | None]]] = {}
    field_poisoned: set[str] = set()
    # `foreach (var x in field)` loops, typed once every local is bound so a
    # local or parameter shadowing the field is seen wherever it is declared.
    pending_loops: list[tuple] = []  # (loop variable, field, suffix, foreach node)

    def bind(
        name: str | None, type_name: str | list | None, scope_node,
        elem_type: str | None = None, poison: bool = not is_initializer,
    ) -> None:
        if not name or scope_node is None:
            return
        # `name[]` carries the element type for `name[i].M()` (#4246); every
        # binding shadows it too, so an untyped local still hides a field's.
        for key, value in ((name, type_name), (name + "[]", elem_type)):
            if poison and field_types.get(key) not in (None, value):
                field_poisoned.add(key)
            bindings.setdefault(key, []).append(
                (scope_node.start_byte, scope_node.end_byte, value)
            )

    def bind_parameter(param, scope_node, poison: bool = not is_initializer) -> None:
        name_node = param.child_by_field_name("name")
        if name_node is not None:
            ptype = param.child_by_field_name("type")
            bind(
                _read_text(name_node, source),
                _csharp_receiver_type_name(ptype, source),
                scope_node,
                _csharp_element_type_name(ptype, source),
                poison,
            )

    # An initializer value can itself be a lambda, whose `body` and
    # `parameters` are not a method's: the walk below binds them.
    body = None if is_initializer else method_node.child_by_field_name("body")
    # Parameters scope to the BODY range: a parameter and an (illegal)
    # same-named top-level local share one C# declaration space, and equal
    # ranges tie at the call site — drop, never a guess.
    param_scope = body if body is not None else method_node
    params = None if is_initializer else method_node.child_by_field_name("parameters")
    if params is not None:
        for param in params.children:
            if param.type == "parameter":
                bind_parameter(param, param_scope)

    if is_initializer:
        stack = [(method_node, method_node)]
    elif body is not None:
        stack = [(child, param_scope) for child in body.children]
    else:
        # A property or indexer: its accessor bodies and `=> F()` share the
        # declaration's scope. An `= F()` initializer is a scope of its own.
        value = method_node.child_by_field_name("value")
        stack = [
            (part, param_scope)
            for part in (method_node.child_by_field_name("accessors"), value)
            if part is not None and (part is not value or part.type == "arrow_expression_clause")
        ]
    while stack:
        node, scope = stack.pop()
        if node.type in (
            "class_declaration",
            "struct_declaration",
            "interface_declaration",
            "record_declaration",
            "enum_declaration",
        ):
            continue
        if node.type in ("lambda_expression", "anonymous_method_expression"):
            # A lambda parameter (or a `delegate (T x) { }` one) hides a field
            # inside the lambda only, so the field keeps its type outside it.
            # It is visible exactly inside the lambda: a typed
            # one binds its type there, an untyped one (`x => ...`,
            # `(z) => ...`) binds None so calls on it inside the lambda stay
            # unstamped — without wiping a same-named outer binding (#2472).
            lam_params = node.child_by_field_name("parameters")
            if lam_params is not None:
                if lam_params.type == "implicit_parameter":
                    bind(_read_text(lam_params, source), None, node, poison=False)
                else:
                    for param in lam_params.children:
                        if param.type == "parameter":
                            bind_parameter(param, node, poison=False)
                        elif param.type == "implicit_parameter":
                            bind(_read_text(param, source), None, node, poison=False)
        elif node.type == "local_function_statement":
            lf_params = node.child_by_field_name("parameters")
            if lf_params is not None:
                for param in lf_params.children:
                    if param.type == "parameter":
                        bind_parameter(param, node)
        elif node.type == "local_declaration_statement":
            vd = next(
                (c for c in node.children if c.type == "variable_declaration"), None
            )
            if vd is not None:
                declared = _csharp_receiver_type_name(
                    vd.child_by_field_name("type"), source
                )
                declared_elem = _csharp_element_type_name(
                    vd.child_by_field_name("type"), source
                )
                for declarator in vd.children:
                    if declarator.type != "variable_declarator":
                        continue
                    name_node = declarator.child_by_field_name("name") or next(
                        (g for g in declarator.children if g.type == "identifier"),
                        None,
                    )
                    if name_node is None:
                        continue
                    type_name = declared
                    if type_name is None:
                        # `var v = new T()` — recover T from the object-creation.
                        for g in declarator.children:
                            if g.type == "object_creation_expression":
                                type_name = _csharp_receiver_type_name(
                                    g.child_by_field_name("type"), source
                                )
                                break
                            if g.type == "invocation_expression":
                                # `var v = R.M<A>()` — typed cross-file from
                                # M's declared return type (#4266).
                                type_name = _csharp_deferred_call(g, source)
                                break
                            if g.type == "member_access_expression":
                                # `var a = T.P` — typed cross-file from P's
                                # declared type (#5376).
                                type_name = _csharp_deferred_member(g, source)
                                break
                    bind(_read_text(name_node, source), type_name, scope, declared_elem)
        elif node.type == "foreach_statement":
            # The loop variable is visible inside the loop: bound to its
            # explicit type, or for `var` to the element type of the field or
            # property it iterates (resolved after the walk, below).
            left = node.child_by_field_name("left")
            if left is not None and left.type == "identifier":
                loop_type = _csharp_receiver_type_name(
                    node.child_by_field_name("type"), source
                )
                loop_source = (
                    None if loop_type
                    else _csharp_loop_source(node.child_by_field_name("right"), source)
                )
                if loop_source is not None:
                    pending_loops.append((_read_text(left, source), *loop_source, node))
                else:
                    bind(_read_text(left, source), loop_type, node)
        elif node.type in ("declaration_expression", "declaration_pattern"):
            # #2346: inline-declared receivers. `out Sect s` is a
            # declaration_expression; `is Leaf lf`, `is not Node nd`,
            # `case Twig tw:` and a switch-arm `Stem st =>` are
            # declaration_patterns — all carry `type` + `name` fields and
            # bind the name for the enclosing block. `out var v`
            # (implicit_type) yields None from _csharp_receiver_type_name
            # and stays untypable inside that block only — no guess at its
            # own call sites, no method-wide wipe of other scopes (#2472).
            name_node = node.child_by_field_name("name")
            if name_node is not None and name_node.type == "identifier":
                bind(
                    _read_text(name_node, source),
                    _csharp_receiver_type_name(
                        node.child_by_field_name("type"), source
                    ),
                    scope,
                    poison=True,
                )
        child_scope = (
            node
            if node.type in (
                "block", "lambda_expression", "anonymous_method_expression",
                "local_function_statement",
            )
            else scope
        )
        stack.extend((child, child_scope) for child in node.children)

    for name, field, suffix, loop in pending_loops:
        # `this.field` is never the local or parameter of that name.
        over = _read_text(loop.child_by_field_name("right"), source)
        shadowed = re.match(r"this\b", over) is None and any(
            start <= loop.start_byte < end for start, end, _ in bindings.get(field, [])
        )
        bind(name, None if shadowed else field_types.get(field + suffix + "{}"), loop)

    # A poisoned field stays in the base scope as None: it types nothing, but
    # the name is still declared, so it is never read as a type name.
    # Overlaid on the class's table rather than copied from it: a type can have
    # thousands of initialized fields, each a scope of its own.
    base: Mapping[str, str | None] = ChainMap(dict.fromkeys(field_poisoned), field_types)
    for name in field_poisoned:
        bindings.pop(name, None)
    return bindings, base


def _csharp_scoped_receiver_type(
    table: tuple[dict[str, list[tuple[int, int, str | list | None]]], Mapping[str, str | None]] | None,
    name: str | None,
    call_byte: int,
) -> str | list | None:
    """Resolve a C# receiver name to its type at a specific call offset (#2472).

    ``table`` is the (scoped bindings, field base) pair built by
    ``_csharp_method_receiver_types``. Bindings whose scope contains the call
    offset are candidates and the innermost (smallest-range) one wins; no
    candidate at all falls back to the class field/property base scope. A tie
    at the innermost range (an illegal same-declaration-space clash, e.g. a
    parameter redeclared as a top-level local, or two sibling pattern bindings
    of the same name) or an untypable winner yields None — no edge, never a
    guess.
    """
    if not table or not name:
        return None
    bindings, base = table
    if call_byte < 0:
        # `this.x`: the field itself, whatever local or parameter shares its
        # name, so a name dropped for a bare `x` is still typed here.
        return (base.parents if isinstance(base, ChainMap) else base).get(name)
    candidates = [
        b for b in bindings.get(name, ())
        if b[0] <= call_byte < b[1]
    ]
    if not candidates:
        return base.get(name)
    innermost = min(end - start for start, end, _ in candidates)
    inner = [b for b in candidates if b[1] - b[0] == innermost]
    if len(inner) == 1:
        return inner[0][2]
    return None


def _csharp_receiver_is_declared(
    table: tuple[dict[str, list[tuple[int, int, str | list | None]]], Mapping[str, str | None]] | None,
    name: str,
    call_byte: int,
) -> bool:
    """Whether ``name`` is a local, parameter, field or property at ``call_byte``.

    Typed or not: an untyped binding (``var x = F()``, ``x => ...``) is still a
    value, so ``x.M()`` on it must never be read as a static call on a type
    that happens to be named ``x``.
    """
    if not table:
        return False
    bindings, base = table
    if name in base:
        return True
    return any(start <= call_byte < end for start, end, _ in bindings.get(name, ()))


def _ts_receiver_type_table(
    root, source: bytes, table: dict[str, str],
    field_table: "dict[str, dict[str, str]] | None" = None,
    factory_pending: "dict[str, tuple[str, str]] | None" = None,
) -> None:
    """Add TS/JS receiver bindings to ``table`` (name -> TypeName), for member-call
    resolution beyond the constructor-injected `this.field` case (#1630):

      * local ``const/let/var x = new Foo()`` -> ``x: Foo`` (Pattern A);
      * a type-annotated parameter ``(svc: Svc)`` -> ``svc: Svc`` (Pattern B), so a
        call on the param — including inside a returned closure — resolves.

    File-scoped, first-binding-wins (merged into the constructor-injection table,
    which is populated first and therefore wins on a name clash). Only a bare
    ``type_identifier`` (a single class/interface name) is recorded — an array,
    union, generic, qualified, or predefined type is skipped (precision over
    recall, matching the receiver-typed resolvers for Swift/C#/C++).

    ``const x = Factory.make()`` names no local type, so it binds nothing here —
    recorded instead into ``factory_pending`` (name -> (factory_type, method_name))
    for the corpus-side pass to resolve against ``make``'s return type (#2023),
    mirroring the Swift factory-receiver pass (#2561). Only the exact depth-1
    shape ``Ident.method(...)`` with an uppercase ``Ident`` is accepted — a lower
    case receiver (an instance, not a type reference) or a deeper chain
    (``A.B.make()``) is left untyped, matching the Swift factory-call reader."""
    def _bare_type_ident(type_annotation):
        # type_annotation -> ": T"; accept only a single type_identifier child.
        idents = [c for c in type_annotation.children if c.type == "type_identifier"]
        others = [c for c in type_annotation.children
                  if c.is_named and c.type not in ("type_identifier",)]
        if len(idents) == 1 and not others:
            return _read_text(idents[0], source)
        return None

    def _optional_type_ident(type_annotation):
        # `: T | undefined` / `: T | null`: an optional field still holds a T.
        unions = [c for c in type_annotation.children if c.is_named]
        if len(unions) != 1 or unions[0].type != "union_type":
            return None
        members = [c for c in unions[0].children if c.is_named]
        idents = [c for c in members if c.type == "type_identifier"]
        empties = [c for c in members if _read_text(c, source) in ("undefined", "null")]
        if len(idents) == 1 and len(idents) + len(empties) == len(members):
            return _read_text(idents[0], source)
        return None

    def _class_name(class_body) -> str | None:
        # `class Foo { .. }` -> "Foo"; an unnamed class expression -> None
        owner = class_body.parent if class_body is not None and class_body.type == "class_body" else None
        name = owner.child_by_field_name("name") if owner is not None else None
        return _read_text(name, source) if name is not None else None

    def _new_type(new_expr) -> str | None:
        ctor = new_expr.child_by_field_name("constructor")
        return _read_text(ctor, source) if ctor is not None and ctor.type in ("identifier", "type_identifier") else None

    constructor_assigned: dict[str, dict[str, set[str]]] = {}
    method_assigned: dict[str, dict[str, set[str]]] = {}
    stack = [root]
    while stack:
        n = stack.pop()
        t = n.type
        if t == "variable_declarator":
            name_n = n.child_by_field_name("name")
            value = n.child_by_field_name("value")
            if (name_n is not None and name_n.type == "identifier"
                    and value is not None and value.type == "new_expression"):
                ctor = value.child_by_field_name("constructor")
                if ctor is not None and ctor.type in ("identifier", "type_identifier"):
                    name = _read_text(name_n, source)
                    tname = _read_text(ctor, source)
                    if name and tname and name not in table:
                        table[name] = tname
            elif (factory_pending is not None and name_n is not None
                    and name_n.type == "identifier" and value is not None
                    and value.type == "call_expression"):
                fn = value.child_by_field_name("function")
                if fn is not None and fn.type == "member_expression":
                    obj = fn.child_by_field_name("object")
                    prop = fn.child_by_field_name("property")
                    if (obj is not None and obj.type == "identifier"
                            and prop is not None and prop.type == "property_identifier"):
                        otext = _read_text(obj, source)
                        name = _read_text(name_n, source)
                        if (otext and otext[:1].isupper() and name
                                and name not in table and name not in factory_pending):
                            mname = _read_text(prop, source)
                            if mname:
                                factory_pending[name] = (otext, mname)
        elif t == "required_parameter" or t == "optional_parameter":
            pat = n.child_by_field_name("pattern")
            ann = n.child_by_field_name("type")
            if pat is not None and pat.type == "identifier" and ann is not None:
                tname = _bare_type_ident(ann)
                name = _read_text(pat, source)
                if name and tname and name not in table:
                    table[name] = tname
        elif t in ("public_field_definition", "field_definition") and field_table is not None:
            # A class field (`protected repo: Repo`, `#root: Node = new Node()`,
            # `private logger = new Logger()`) is what `this.repo.m()` reads, the
            # same as a constructor parameter property. It is recorded under its
            # own class only, so two classes in one file with a same-named field
            # of different types never borrow each other's type. Static fields are
            # kept apart: only a static method reads them as `this.field`.
            name_n = n.child_by_field_name("name") or n.child_by_field_name("property")
            owner_name = _class_name(n.parent)
            if owner_name is not None and any(c.type == "static" for c in n.children):
                owner_name += _TS_STATIC_SUFFIX
            if (name_n is not None
                    and name_n.type in ("property_identifier", "private_property_identifier")):
                ann = n.child_by_field_name("type")
                value = n.child_by_field_name("value")
                tname = None
                if ann is not None:
                    tname = _bare_type_ident(ann) or _optional_type_ident(ann)
                elif value is not None and value.type == "new_expression":
                    tname = _new_type(value)
                name = _read_text(name_n, source)
                if name and tname:
                    if owner_name is not None:
                        field_table.setdefault(owner_name, {}).setdefault(name, tname)
                    elif name not in table:
                        # An unnamed class (`export default class { .. }`) has no
                        # node to key its fields by, and its methods have no class
                        # either: keep the file table they read.
                        table[name] = tname
        elif t == "method_definition" and field_table is not None:
            mname = n.child_by_field_name("name")
            owner_name = _class_name(n.parent)
            if mname is not None and owner_name is not None:
                method_name = _read_text(mname, source)
                is_constructor = method_name == "constructor"
                is_static = any(c.type == "static" for c in n.children)
                field_owner = owner_name + _TS_STATIC_SUFFIX if is_static else owner_name

                accessor = next((c.type for c in n.children if c.type in ("get", "set")), None)
                if accessor is not None:
                    # `get repo(): Repo` / `set repo(r: Repo)` read and write a
                    # `this.repo` of that type, like a field.
                    tname = None
                    if accessor == "get":
                        ret = n.child_by_field_name("return_type")
                        tname = (_bare_type_ident(ret) or _optional_type_ident(ret)) if ret is not None else None
                    else:
                        params = n.child_by_field_name("parameters")
                        first = next((p for p in params.named_children if p.type in ("required_parameter", "optional_parameter")), None) if params is not None else None
                        ann = first.child_by_field_name("type") if first is not None else None
                        tname = (_bare_type_ident(ann) or _optional_type_ident(ann)) if ann is not None else None
                    if tname:
                        field_table.setdefault(field_owner, {}).setdefault(_read_text(mname, source), tname)

                # Parameter properties are declarations and therefore outrank
                # assignments. Typed parameters also let any method infer
                # `this.field = parameter`, not just a constructor.
                params = n.child_by_field_name("parameters")
                typed: dict[str, str] = {}
                for p in params.named_children if params is not None else ():
                    if p.type not in ("required_parameter", "optional_parameter"):
                        continue
                    pat, ann = p.child_by_field_name("pattern"), p.child_by_field_name("type")
                    if pat is None or pat.type != "identifier" or ann is None:
                        continue
                    tname = _bare_type_ident(ann) or _optional_type_ident(ann)
                    if not tname:
                        continue
                    pname = _read_text(pat, source)
                    typed[pname] = tname
                    if is_constructor and any(c.type in ("accessibility_modifier", "readonly") for c in p.children):
                        field_table.setdefault(owner_name, {}).setdefault(pname, tname)

                # Collect field assignments throughout the method, including nested
                # blocks and arrows (which preserve `this`). A plain nested function
                # has its own `this`, so stop at that boundary.
                body = n.child_by_field_name("body")
                pending = [body] if body is not None else []
                while pending:
                    item = pending.pop()
                    if item is not body and item.type in (
                        "method_definition", "function_declaration", "function_expression",
                        "generator_function_declaration", "generator_function",
                    ):
                        continue
                    if item.type == "assignment_expression":
                        left = item.child_by_field_name("left")
                        right = item.child_by_field_name("right")
                        if left is not None and right is not None and left.type == "member_expression":
                            obj = left.child_by_field_name("object")
                            prop = left.child_by_field_name("property")
                            if obj is not None and obj.type == "this" and prop is not None:
                                field_name = _read_text(prop, source)
                                tname = (
                                    typed.get(_read_text(right, source))
                                    if right.type == "identifier"
                                    else _new_type(right) if right.type == "new_expression"
                                    else None
                                )
                                if field_name and tname:
                                    assignments = constructor_assigned if is_constructor else method_assigned
                                    assignments.setdefault(field_owner, {}).setdefault(field_name, set()).add(tname)
                    pending.extend(item.children)
        for c in n.children:
            stack.append(c)
    if field_table is not None:
        # Declared field/accessor/parameter-property types were inserted directly
        # into field_table during the walk. Constructor assignments are next, and
        # method assignments are fallback evidence only. Any conflicting assignment
        # at a higher tier blocks inference from a lower tier.
        constructor_conflicts: set[tuple[str, str]] = set()
        for cls, fields in constructor_assigned.items():
            for name, types in fields.items():
                if len(types) == 1:
                    field_table.setdefault(cls, {}).setdefault(name, next(iter(types)))
                elif len(types) > 1:
                    constructor_conflicts.add((cls, name))
        for cls, fields in method_assigned.items():
            for name, types in fields.items():
                if (cls, name) in constructor_conflicts:
                    continue
                if len(types) == 1:
                    field_table.setdefault(cls, {}).setdefault(name, next(iter(types)))

def _ts_static_factory_returns(root, source: bytes) -> dict[tuple[str, str], str]:
    """Map a TS/JS static method to the single class its return value names (#2023).

    Keyed by (owning class name, method name) -> return type name, read either
    from an explicit, bare return-type annotation (``static make(): Svc``), or,
    when there is none, inferred from the method body: every ``new X()`` that
    appears directly under a ``return`` is a candidate, and the method only
    answers when every candidate names the same ``X`` (a singleton getter like
    ``return this._x || (this._x = new Svc())`` still has one candidate; a
    factory that can return different concrete types does not). The constructor,
    accessors and instance methods are out of scope — this feeds only the
    factory-receiver pass, the same depth-1-only, single-definition discipline as
    the Swift factory-return reader (#2561)."""
    def _bare_type_ident(type_annotation):
        idents = [c for c in type_annotation.children if c.type == "type_identifier"]
        others = [c for c in type_annotation.children
                  if c.is_named and c.type not in ("type_identifier",)]
        if len(idents) == 1 and not others:
            return _read_text(idents[0], source)
        return None

    def _unwrap_candidates(value) -> set[str]:
        # Follows a return value through the shapes a singleton-getter idiom
        # chains together (`a || (a = new X())`, `a ?? (a = new X())`,
        # `cond ? new X() : new X()`) down to the `new` expression(s) it can
        # actually hand back. Only `||`/`??`/`?:` are followed — any other
        # operator (`+`, a plain call, ...) cannot itself produce an instance,
        # so recursion stops there with no candidate.
        if value is None:
            return set()
        if value.type == "parenthesized_expression":
            return _unwrap_candidates(next((c for c in value.children if c.is_named), None))
        if value.type == "assignment_expression":
            return _unwrap_candidates(value.child_by_field_name("right"))
        if value.type == "binary_expression":
            op = value.child_by_field_name("operator")
            optext = _read_text(op, source) if op is not None else None
            if optext not in ("||", "??"):
                return set()
            return (_unwrap_candidates(value.child_by_field_name("left"))
                    | _unwrap_candidates(value.child_by_field_name("right")))
        if value.type == "ternary_expression":
            return (_unwrap_candidates(value.child_by_field_name("consequence"))
                    | _unwrap_candidates(value.child_by_field_name("alternative")))
        if value.type == "new_expression":
            ctor = value.child_by_field_name("constructor")
            if ctor is not None and ctor.type in ("identifier", "type_identifier"):
                return {_read_text(ctor, source)}
        return set()

    def _return_targets(body) -> set[str]:
        found: set[str] = set()
        pending = [body]
        while pending:
            item = pending.pop()
            if item.type in (
                "method_definition", "function_declaration", "function_expression",
                "arrow_function", "generator_function_declaration", "generator_function",
            ):
                continue
            if item.type == "return_statement":
                value = next((c for c in item.children if c.is_named), None)
                found |= _unwrap_candidates(value)
            pending.extend(c for c in item.children)
        return found

    returns: dict[tuple[str, str], str] = {}
    stack = [root]
    while stack:
        n = stack.pop()
        if n.type == "method_definition":
            owner = n.parent.parent if n.parent is not None and n.parent.type == "class_body" else None
            owner_name_n = owner.child_by_field_name("name") if owner is not None else None
            owner_name = _read_text(owner_name_n, source) if owner_name_n is not None else None
            name_n = n.child_by_field_name("name")
            method_name = _read_text(name_n, source) if name_n is not None else None
            is_static = any(c.type == "static" for c in n.children)
            is_accessor = any(c.type in ("get", "set") for c in n.children)
            if (owner_name and method_name and is_static and not is_accessor
                    and method_name != "constructor"):
                ann = n.child_by_field_name("return_type")
                tname = _bare_type_ident(ann) if ann is not None else None
                if tname is None:
                    body = n.child_by_field_name("body")
                    if body is not None:
                        candidates = _return_targets(body)
                        if len(candidates) == 1:
                            tname = next(iter(candidates))
                if tname:
                    returns[(owner_name, method_name)] = tname
        stack.extend(n.children)
    return returns


_TS_STATIC_SUFFIX = "\x00static"


def _ts_attach_class_fields(result: dict, field_table: dict[str, dict[str, str]], str_path: str) -> None:
    """Put each class's field types on its node as `_ts_fields`.

    Node ids are casefolded, so `class UsecaseVisitor` and `const usecaseVisitor`
    in one file are one node, labeled after either name; classes are matched the
    same way, and two classes folding together keep only the fields they type
    alike."""
    def _fold(label: str) -> str:
        return "".join(c for c in str(label) if c.isascii() and c.isalnum()).lower()

    by_key: dict[tuple[str, bool], dict[str, str]] = {}
    for cls, fields in field_table.items():
        static = cls.endswith(_TS_STATIC_SUFFIX)
        merged = by_key.setdefault((_fold(cls.removesuffix(_TS_STATIC_SUFFIX)), static), {})
        for name, tname in fields.items():
            merged[name] = tname if merged.get(name, tname) == tname else ""
    if not by_key:
        return
    for node in result.get("nodes", []):
        if node.get("source_file") != str_path:
            continue
        for static, attr in ((False, "_ts_fields"), (True, "_ts_static_fields")):
            fields = by_key.get((_fold(node.get("label", "")), static))
            kept = {k: v for k, v in sorted((fields or {}).items()) if v}
            if kept:
                node[attr] = kept


def _ts_attach_static_returns(result: dict, static_returns: dict[tuple[str, str], str],
                              str_path: str) -> None:
    """Put each class's static factory returns on its node as `_ts_static_returns`.

    `ts_type_table.static_returns` lives only in this file's per-file result, so
    a changed-files rebuild that re-extracts a caller of `Svc.create()` but not
    the file declaring `Svc` never saw what `create` returns. The class node is
    carried into that rebuild's resolution context like `_ts_fields`, so the
    same facts go on it: {class name: {method: return type}}, the class name kept
    as written because node labels can fold a class with a same-named const."""
    def _fold(label: str) -> str:
        return "".join(c for c in str(label) if c.isascii() and c.isalnum()).lower()

    by_class: dict[str, dict[str, dict[str, str]]] = {}
    for (cls, method), ret in sorted(static_returns.items()):
        by_class.setdefault(_fold(cls), {}).setdefault(cls, {})[method] = ret
    if not by_class:
        return
    for node in result.get("nodes", []):
        if node.get("source_file") != str_path or not _is_type_like_definition(node):
            continue
        returns = by_class.get(_fold(node.get("label", "")))
        if returns:
            node["_ts_static_returns"] = returns


def _ts_in_static_method(node) -> bool:
    """Whether ``node`` runs in a `static` method, where `this` is the class.
    Arrow functions keep the enclosing `this`; other functions end the search."""
    while node is not None:
        if node.type == "method_definition":
            return any(c.type == "static" for c in node.children)
        if node.type in _TS_FUNCTION_NODES and node.type != "arrow_function":
            return False
        node = node.parent
    return False


def _ts_this_owner_is_class_method(node) -> bool:
    """Whether ``node``'s lexical `this` belongs to a class method (not an object-literal arrow)."""
    while node is not None:
        if node.type == "method_definition":
            return node.parent is not None and node.parent.type == "class_body"
        if node.type in _TS_FUNCTION_NODES and node.type != "arrow_function":
            return False
        node = node.parent
    return False


_TS_FUNCTION_NODES = frozenset({
    "arrow_function", "method_definition", "function_declaration", "function_expression",
    "generator_function_declaration", "generator_function",
})


def _ts_field_destructured_from_this(ident, name: str, source: bytes) -> str | None:
    """The `this` field that ``name`` was destructured from, or None.

    `const { creator } = this` and `const { creator: c } = this` in the function
    around the call (or around an arrow function holding it, since an arrow keeps
    the outer `this`) make `creator` / `c` the `creator` field. The search stops at
    the first function that binds its own `this`, and only reads declarations of
    that function itself, not of functions nested in it.

    A function body is scanned at most once per (body, name) per file: the walk
    below is a full subtree visit, and a file that calls `x.m()` a hundred times
    inside one long method used to re-walk that method a hundred times.
    """
    node = ident.parent
    while node is not None:
        if node.type in _TS_FUNCTION_NODES:
            body = node.child_by_field_name("body")
            if body is not None:
                key = (body.start_byte, body.end_byte, name)
                if key in _TS_THIS_FIELD_CACHE:
                    found = _TS_THIS_FIELD_CACHE[key]
                else:
                    found = _ts_field_destructured_scan(body, name, source)
                    _TS_THIS_FIELD_CACHE[key] = found
                if found is not None:
                    return found
            if node.type != "arrow_function":
                return None
        node = node.parent
    return None


# (body start, body end, name) -> this-field name or None, for the file currently
# being extracted. Byte ranges are only unique within one source file, so
# _extract_generic clears this before parsing the next one.
_TS_THIS_FIELD_CACHE: dict[tuple[int, int, str], "str | None"] = {}


def _ts_this_field_cache_clear() -> None:
    _TS_THIS_FIELD_CACHE.clear()


def _ts_field_destructured_scan(body, name: str, source: bytes) -> str | None:
    """One function body's `const {x} = this` bindings (see the caller)."""
    # Cheap necessary condition in C before the node walk: no `this` token in the
    # body means no `= this` declaration to find.
    if b"this" not in source[body.start_byte:body.end_byte]:
        return None
    stack = [body]
    while stack:
        n = stack.pop()
        if n.type == "variable_declarator":
            pattern, value = n.child_by_field_name("name"), n.child_by_field_name("value")
            if (pattern is not None and pattern.type == "object_pattern"
                    and value is not None and value.type == "this"):
                for p in pattern.named_children:
                    if p.type == "shorthand_property_identifier_pattern" and _read_text(p, source) == name:
                        return name
                    if p.type == "pair_pattern":
                        key, val = p.child_by_field_name("key"), p.child_by_field_name("value")
                        if (key is not None and val is not None and val.type == "identifier"
                                and _read_text(val, source) == name):
                            return _read_text(key, source)
        stack.extend(c for c in n.children if c.type not in _TS_FUNCTION_NODES)
    return None


def _find_require_call(value_node):
    """Return the call_expression node if `value_node` is a `require(...)` call
    or `require(...).x` member access. Otherwise None."""
    if value_node is None:
        return None
    if value_node.type == "call_expression":
        fn = value_node.child_by_field_name("function")
        if fn is not None and fn.type == "identifier":
            return value_node
    if value_node.type == "member_expression":
        obj = value_node.child_by_field_name("object")
        return _find_require_call(obj)
    return None

def _js_value_is_require(value_node, source: bytes) -> bool:
    """True only when `value_node` is a literal `require(...)` call (or
    `require(...).x`). `_find_require_call` matches any `identifier(...)` callee,
    so the module-scope binding guard must name-check the callee; otherwise it
    also suppresses real `const x = factory()` nodes and breaks #2604/#2552
    (#4634)."""
    call = _find_require_call(value_node)
    if call is None:
        return False
    fn = call.child_by_field_name("function")
    return fn is not None and _read_text(fn, source) == "require"

def _js_require_specifier(value_node, source: bytes) -> str | None:
    """The string literal argument of a `require(...)` call, or None."""
    call = _find_require_call(value_node)
    if call is None:
        return None
    args = call.child_by_field_name("arguments")
    if args is None:
        return None
    for arg in args.children:
        if arg.type == "string":
            raw = _read_text(arg, source).strip("'\"` ")
            if raw:
                return raw
    return None

def _js_require_resolves_locally(value_node, source: bytes, str_path: str) -> bool:
    """True when a `require(...)` binding's specifier resolves to a file in the
    corpus. A require of an external package (`require('some-plugin')`) has no
    file to redirect `new X()`/`extends X` to, so suppressing its local node the
    same way as a resolvable require leaves the use with no edge at all (#4688)
    -- the caller should only suppress the node for the resolvable case."""
    raw = _js_require_specifier(value_node, source)
    if raw is None:
        return False
    resolved = _resolve_js_import_target(raw, str_path)
    # An unresolved specifier (external package) still returns a `ref:`-namespaced
    # id with no resolved path -- only a real local-file resolution has one.
    return resolved is not None and resolved[1] is not None


def _js_require_import_edge(call, source: bytes, importer_nid: str, str_path: str, line: int):
    """The `imports_from` edge for a `require('<string>')` call, with the
    resolved target path (None when unresolved), or None when the call has no
    string-literal specifier or the specifier cannot be resolved at all."""
    args = call.child_by_field_name("arguments")
    if args is None:
        return None
    raw = None
    for arg in args.children:
        if arg.type == "string":
            raw = _read_text(arg, source).strip("'\"` ")
            break
    if not raw:
        return None
    resolved = _resolve_js_import_target(raw, str_path)
    if resolved is None:
        return None
    tgt_nid, resolved_path = resolved
    # A relative specifier with no file behind it resolves to the attempted
    # absolute path. Minting an id from that bakes the checkout location
    # (and the OS username) into the graph, so treat it as unresolved, the
    # same as static imports do (#2457).
    if resolved_path is not None and not resolved_path.is_file():
        tgt_nid = _make_id("ref", raw)
        resolved_path = None
    edge = {
        "source": importer_nid,
        "target": tgt_nid,
        "relation": "imports_from",
        "context": "import",
        "confidence": "EXTRACTED",
        "source_file": str_path,
        "source_location": f"L{line}",
        "weight": 1.0,
    }
    # Key the target salt by the resolved target file so a same-basename
    # cross-extension sibling isn't mis-salted onto the importer (#1814).
    if resolved_path is not None:
        edge["target_file"] = str(resolved_path)
    return edge, resolved_path


def _js_free_require_call(node, source: bytes) -> bool:
    """True for a `require(...)` call that `_require_imports_js` does not see:
    one that is not the value of a `const`/`let`/`var` declarator (optionally
    under `.x` accessors), e.g. an array element, a call argument, an object
    value, an assignment's right side or a bare statement (#5731)."""
    if node.type != "call_expression":
        return False
    fn = node.child_by_field_name("function")
    if fn is None or fn.type != "identifier" or _read_text(fn, source) != "require":
        return False
    top = node
    while (top.parent is not None and top.parent.type == "member_expression"
           and top.parent.child_by_field_name("object") == top):
        top = top.parent
    decl = top.parent
    return not (
        decl is not None and decl.type == "variable_declarator"
        and decl.child_by_field_name("value") == top
        and decl.parent is not None
        and decl.parent.type in ("lexical_declaration", "variable_declaration")
    )


def _require_imports_js(node, source: bytes, importer_nid: str, stem: str, edges: list, str_path: str) -> bool:
    """Detect CommonJS require imports inside lexical_declaration / variable_declaration.

    Handles three patterns:
      const { foo, bar } = require('./mod')   → file → mod (imports_from), file → foo, file → bar
      const mod         = require('./mod')   → file → mod (imports_from)
      const x           = require('./mod').y → file → mod (imports_from), file → y

    Returns True if any require import was found.
    """
    if node.type not in ("lexical_declaration", "variable_declaration"):
        return False
    found = False
    for child in node.children:
        if child.type != "variable_declarator":
            continue
        value = child.child_by_field_name("value")
        call = _find_require_call(value)
        if call is None:
            continue
        fn = call.child_by_field_name("function")
        if fn is None or _read_text(fn, source) != "require":
            continue
        line = node.start_point[0] + 1
        made = _js_require_import_edge(call, source, importer_nid, str_path, line)
        if made is None:
            continue
        edge, resolved_path = made
        edges.append(edge)
        found = True

        # Symbol-level edges for destructured / accessor binders.
        target_stem = _file_stem(resolved_path) if resolved_path is not None else None
        name_node = child.child_by_field_name("name")
        sym_names: list[str] = []
        if name_node is not None and name_node.type == "object_pattern":
            # `const { a, b: alias } = require('./m')` — emit edges for each property key
            for prop in name_node.children:
                if prop.type == "shorthand_property_identifier_pattern":
                    sym_names.append(_read_text(prop, source))
                elif prop.type == "pair_pattern":
                    key = prop.child_by_field_name("key")
                    if key is not None:
                        sym_names.append(_read_text(key, source))
        elif value is not None and value.type == "member_expression":
            # `const x = require('./m').y` — symbol is the property accessed
            prop = value.child_by_field_name("property")
            if prop is not None:
                sym_names.append(_read_text(prop, source))
        if target_stem is not None:
            for sym in sym_names:
                edges.append({
                    "source": importer_nid,
                    "target": _make_id(target_stem, sym),
                    "relation": "imports",
                    "context": "import",
                    "confidence": "EXTRACTED",
                    "source_file": str_path,
                    "source_location": f"L{line}",
                    "weight": 1.0,
                    "_require_target_file": str(resolved_path),
                    "_require_imported_name": sym,
                })
    return found

_JS_FUNCTION_VALUE_TYPES = frozenset({"arrow_function", "function_expression", "function", "generator_function"})


@dataclass
class _TsCallableScopes:
    bindings: dict[Node, dict[str, str]] = field(default_factory=dict)
    body_owners: dict[str, Node] = field(default_factory=dict)
    local_names: set[str] = field(default_factory=set)
    local_call_offsets: set[int] = field(default_factory=set)
    returned_arrows: set[str] = field(default_factory=set)
    import_alias_calls: list[tuple[str, str, int]] = field(default_factory=list)
    local_alias_calls: list[tuple[str, str, int]] = field(default_factory=list)


def _ts_module_function_name(root, name: str, source: bytes) -> bool:
    """True when exactly one module-level function declaration bears this name."""
    declarations = [
        child for child in root.named_children
        if child.type in ("function_declaration", "generator_function_declaration")
        and (declared := child.child_by_field_name("name")) is not None
        and _read_text(declared, source) == name
    ]
    return len(declarations) == 1


def _ts_import_alias_initializer(block, name: str, source: bytes):
    """Read only a unique direct `const name = identifier` declaration."""
    if block.type != "statement_block":
        return None
    declarations = []
    for statement in block.named_children:
        if statement.type != "lexical_declaration":
            continue
        for declaration in statement.named_children:
            target = declaration.child_by_field_name("name")
            if target is None:
                continue
            names: set[str] = set()
            _js_collect_pattern_idents(target, source, names)
            if name in names:
                declarations.append((statement, declaration, target))
    if len(declarations) != 1:
        return None
    statement, declaration, target = declarations[0]
    value = declaration.child_by_field_name("value")
    kind = statement.child_by_field_name("kind")
    if (kind is None or kind.type != "const"
            or target.type != "identifier" or value is None or value.type != "identifier"):
        return None
    return value


def _ts_rebound_aliases(root, source: bytes, bindings_by_scope: dict) -> set[tuple[int | None, str]]:
    """Ignore writes to a const even when the parser accepts the invalid code.

    Keys use tree-sitter node ids: Node wrappers are recreated per access, so
    identity comparisons between passes are unreliable.
    """
    rebound = set()
    for node in _walk_js_tree(root):
        if node.type in ("assignment_expression", "augmented_assignment_expression"):
            target = node.child_by_field_name("left")
        elif node.type == "update_expression":
            target = node.child_by_field_name("argument")
        elif node.type == "for_in_statement" and node.child_by_field_name("kind") is None:
            target = node.child_by_field_name("left")
        else:
            continue
        if target is None or target.type not in ("identifier", "object_pattern", "array_pattern"):
            continue
        names: set[str] = set()
        _js_collect_pattern_idents(target, source, names)
        for name in names:
            binding = _js_receiver_binding_scope(node, name, source, bindings_by_scope,
                                                 for_property_alias=True)
            rebound.add((binding.id if binding is not None else None, name))
    return rebound


def _ts_direct_callables(body, source: bytes):
    """Find function-valued consts and inline members of a returned object."""
    returned = []
    if body.type == "statement_block":
        for statement in body.named_children:
            if statement.type == "lexical_declaration" and statement.children[0].type == "const":
                for declaration in statement.named_children:
                    name = declaration.child_by_field_name("name")
                    function = declaration.child_by_field_name("value")
                    if (name is not None and name.type == "identifier" and function is not None
                            and function.type in _JS_FUNCTION_VALUE_TYPES):
                        yield name, function, "contains"
            if statement.type == "return_statement":
                returned.extend(child for child in statement.named_children if not child.is_extra)
    else:
        returned.append(body)
    if len(returned) != 1:
        return
    obj = returned[0]
    while obj.type == "parenthesized_expression":
        children = [child for child in obj.named_children if not child.is_extra]
        if len(children) != 1:
            return
        obj = children[0]
    if obj.type != "object":
        return
    member_names: dict[str, list[tuple[Node, Node]]] = {}
    for member in obj.named_children:
        if member.type == "method_definition":
            if any(child.type in ("get", "set") for child in member.children):
                continue
            name = member.child_by_field_name("name")
            function = member
        elif member.type == "pair":
            name = member.child_by_field_name("key")
            function = member.child_by_field_name("value")
            if function is None or function.type not in _JS_FUNCTION_VALUE_TYPES:
                continue
        else:
            continue
        if name is not None and name.type == "property_identifier":
            member_names.setdefault(_read_text(name, source), []).append((name, function))
    for candidates in member_names.values():
        if len(candidates) == 1:
            name, function = candidates[0]
            yield name, function, "method"


def _scan_js_nested_function_declarations(
    container_node, parent_nid: str, *, source: bytes, config,
    add_node, add_edge, callable_def_nids: set | None,
    local_bound_names: dict | None, function_bodies: list,
    scope_parents: dict[str, str] | None = None,
    lexical_nids_by_scope: dict[str, dict[str, str]] | None = None,
    ts_scopes: _TsCallableScopes | None = None,
) -> None:
    """Index named nested declarations and TypeScript's directly owned callables.

    Anonymous callbacks keep their enclosing caller. Their named declarations
    are visited, but their local consts and returned objects stay anonymous.
    """
    planned: dict[Node, str] = {}

    def emit(function, owner: str, name: str, line: int, relation: str, *, scoped: bool) -> str:
        nid = _make_id(owner, name)
        if scoped:
            # Separate local/return definitions from class methods, ordinary
            # nested declarations, and case/underscore-equivalent spellings.
            kind = "local" if relation == "contains" else "returned"
            nid = _make_id(nid, decl_salt(f"typescript_{kind}:{name}"))
            add_node(nid, f"{'.' if relation == 'method' else ''}{name}()", line,
                     metadata={"kind": "ts_scoped_callable"})
        else:
            add_node(nid, f"{name}()", line)
        add_edge(owner, nid, relation, line)
        if callable_def_nids is not None:
            callable_def_nids.add(nid)
        if local_bound_names is not None:
            # #5929: a nested declaration is walked from its own body, so the
            # enclosing functions' params, vars and block consts must come
            # with it. Without them `const requestId` in `run`, read inside
            # `function inner()`, was a free name and linked to a same-named
            # function in another file (#2653 gave inner its own scope).
            local_bound_names[nid] = (_js_local_bound_names(function, source)
                                      | _js_enclosing_bound_names(function, source))
        if scope_parents is not None:
            scope_parents[nid] = owner
        return nid

    def scan(container, owner: str, *, named: bool = False, scoped: bool = False) -> None:
        if container is None:
            return
        if named and ts_scopes is not None:
            for name_node, function, relation in _ts_direct_callables(container, source):
                name = _read_text(name_node, source)
                if not normalize_id(name):
                    continue
                nid = emit(function, owner, name, name_node.start_point[0] + 1, relation, scoped=True)
                planned[function] = nid
                if relation == "method" and function.type == "arrow_function":
                    ts_scopes.returned_arrows.add(nid)
                if relation == "contains":
                    ts_scopes.bindings.setdefault(container, {})[name] = nid
                    ts_scopes.local_names.add(name)
                    own_name = function.child_by_field_name("name")
                    if own_name is not None:
                        own_spelling = _read_text(own_name, source)
                        if own_spelling not in _js_local_bound_names(function, source):
                            ts_scopes.bindings.setdefault(function, {})[own_spelling] = nid
                            ts_scopes.local_names.add(own_spelling)
            # A concise arrow can have the object itself as its body. The normal
            # child traversal below reaches its member definitions as well.
        for child in container.children:
            if child in planned:
                nid = planned[child]
                body = _find_body(child, config)
                if body is not None and ts_scopes is not None:
                    function_bodies.append((nid, body))
                    ts_scopes.body_owners[nid] = body
                    scan(body, nid, named=True, scoped=True)
            elif child.type in ("function_declaration", "generator_function_declaration"):
                name_node = child.child_by_field_name(config.name_field)
                if name_node is None:
                    name_node = next((c for c in child.children
                                      if c.type in config.name_fallback_child_types), None)
                name = _read_text(name_node, source) if name_node is not None else ""
                if not normalize_id(name):
                    continue
                nid = emit(child, owner, name, child.start_point[0] + 1, "contains", scoped=False)
                if lexical_nids_by_scope is not None:
                    lexical_nids_by_scope.setdefault(owner, {})[name] = nid
                    lexical_nids_by_scope.setdefault(nid, {})[name] = nid
                if ts_scopes is not None:
                    ts_scopes.bindings.setdefault(container, {})[name] = nid
                    if name not in _js_local_bound_names(child, source):
                        ts_scopes.bindings.setdefault(child, {})[name] = nid
                body = _find_body(child, config)
                if body is not None:
                    function_bodies.append((nid, body))
                    if scoped and ts_scopes is not None:
                        ts_scopes.body_owners[nid] = body
                    scan(body, nid, named=True, scoped=scoped)
            elif child.type in _JS_FUNCTION_VALUE_TYPES:
                scan(_find_body(child, config), owner, scoped=scoped)
            else:
                scan(child, owner, scoped=scoped)

    scan(container_node, parent_nid, named=True)


def _scan_python_nested_function_declarations(
    container_node, parent_nid: str, *, source: bytes, config,
    add_node, add_edge, callable_def_nids: set | None,
    local_bound_names: dict | None, function_bodies: list,
    scope_parents: dict[str, str] | None = None,
    lexical_nids_by_scope: dict[str, dict[str, str]] | None = None,
) -> None:
    """Emit a node + `contains` edge for every function lexically nested inside
    *container_node*, scoped under *parent_nid*, track its body, and record lexical
    scope hierarchy so calls resolve to local definitions instead of falling through
    to corpus-wide resolution (#3405).

    Recurses through Python statements (including blocks, if/while/for/try/with),
    unwrapping `decorated_definition` when it wraps a `function_definition`.
    """
    if container_node is None:
        return
    for child in container_node.children:
        target = child
        if target.type == "decorated_definition":
            inner = target.child_by_field_name("definition")
            if inner is not None:
                target = inner
        if target.type == "function_definition":
            name_node = target.child_by_field_name(config.name_field)
            if name_node is None:
                for c in target.children:
                    if c.type in config.name_fallback_child_types:
                        name_node = c
                        break
            func_name = _read_text(name_node, source) if name_node else None
            if func_name and normalize_id(func_name):
                line = target.start_point[0] + 1
                nested_nid = _make_id(parent_nid, func_name)
                add_node(nested_nid, f"{func_name}()", line,
                         overload_stub=_python_is_overload(target, source))
                add_edge(parent_nid, nested_nid, "contains", line)
                if callable_def_nids is not None:
                    callable_def_nids.add(nested_nid)
                if local_bound_names is not None:
                    local_bound_names[nested_nid] = _python_local_bound_names(target, source)
                if scope_parents is not None:
                    scope_parents[nested_nid] = parent_nid
                if lexical_nids_by_scope is not None:
                    lexical_nids_by_scope.setdefault(parent_nid, {})[func_name] = nested_nid
                    lexical_nids_by_scope.setdefault(nested_nid, {})[func_name] = nested_nid
                nested_body = _find_body(target, config)
                if nested_body:
                    function_bodies.append((nested_nid, nested_body))
                    _scan_python_nested_function_declarations(
                        nested_body, nested_nid, source=source, config=config,
                        add_node=add_node, add_edge=add_edge,
                        callable_def_nids=callable_def_nids,
                        local_bound_names=local_bound_names,
                        function_bodies=function_bodies,
                        scope_parents=scope_parents,
                        lexical_nids_by_scope=lexical_nids_by_scope,
                    )
        else:
            _scan_python_nested_function_declarations(
                child, parent_nid, source=source, config=config,
                add_node=add_node, add_edge=add_edge,
                callable_def_nids=callable_def_nids,
                local_bound_names=local_bound_names,
                function_bodies=function_bodies,
                scope_parents=scope_parents,
                lexical_nids_by_scope=lexical_nids_by_scope,
            )


def _js_topmost_closures(node, out: list) -> None:
    """Collect the TOPMOST closure nodes (arrow / function expressions) under
    ``node``, without descending into a found closure — its nested closures
    belong to it and are reached by the walk_calls closure descend (#1630)."""
    for c in node.children:
        if c.type in _JS_FUNCTION_VALUE_TYPES:
            out.append(c)
        else:
            _js_topmost_closures(c, out)

def _js_member_assignment_target(left, source: bytes):
    """Classify the symbol an `assignment_expression` LHS defines when its RHS
    is a function. Returns (kind, owner_name, member_name) or None.

      this.foo = fn            → ("this",      None,  "foo")
      exports.foo = fn         → ("exports",   None,  "foo")
      module.exports.foo = fn  → ("exports",   None,  "foo")
      Foo.prototype.bar = fn   → ("prototype", "Foo", "bar")

    An arbitrary identifier receiver is returned as ``("object", name, member)``.
    It is only materialized after the caller proves that the identifier is a
    direct object-literal binding in the enclosing function. Keeping that scope
    check at the caller avoids the bare-named / phantom-god-node failure mode
    that the module-level guard (#1077) prevents.
    """
    if left is None or left.type != "member_expression":
        return None
    prop = left.child_by_field_name("property")
    if prop is None:
        return None
    member_name = _read_text(prop, source)
    if not member_name:
        return None
    obj = left.child_by_field_name("object")
    if obj is None:
        return None
    if obj.type == "this":
        return ("this", None, member_name)
    if obj.type == "identifier":
        if _read_text(obj, source) == "exports":
            return ("exports", None, member_name)
        return ("object", _read_text(obj, source), member_name)
    if obj.type == "member_expression":
        # module.exports.X  or  Foo.prototype.X
        inner_obj = obj.child_by_field_name("object")
        inner_prop = obj.child_by_field_name("property")
        if inner_obj is None or inner_prop is None:
            return None
        inner_prop_name = _read_text(inner_prop, source)
        if inner_obj.type == "identifier":
            inner_obj_name = _read_text(inner_obj, source)
            if inner_obj_name == "module" and inner_prop_name == "exports":
                return ("exports", None, member_name)
            if inner_prop_name == "prototype":
                return ("prototype", inner_obj_name, member_name)
    return None

def _js_scan_member_assignments(
    body, this_owner_nid: str, source: bytes, *,
    this_as_method: bool, add_node_fn, add_edge_fn, function_bodies: list,
    closure_locals_by_body: dict | None = None,
) -> None:
    """Materialize callable members assigned in ``body`` (#1322/#3408).

    ``this.X = fn`` members attach to ``this_owner_nid`` — as ``method`` edges
    with a ``.X()`` label when the owner is a named function or class
    (``this_as_method``), and as ``contains`` edges with an ``X()`` label when
    the owner is the file node (the enclosing function is anonymous: an IIFE
    or a callback argument, e.g. an AngularJS ``.service(...)`` body).
    ``api.X = fn`` members attach to the object-literal binding declared in
    the same body, exactly as before — the scope proof that keeps the #1077
    phantom-god-node guard intact.
    """
    object_bindings: dict[str, object] = {}
    for stmt in body.children:
        if stmt.type not in ("lexical_declaration", "variable_declaration"):
            continue
        for declarator in stmt.children:
            if declarator.type != "variable_declarator":
                continue
            name = declarator.child_by_field_name("name")
            value = declarator.child_by_field_name("value")
            if name is not None and name.type == "identifier" \
                    and value is not None and value.type == "object":
                object_bindings[_read_text(name, source)] = declarator
    # A factory object gets one owner node and one `contains` edge no
    # matter how many methods hang off it. add_node dedups on id, but
    # add_edge does not, so without this guard N assigned methods would
    # emit N identical `contains` edges (the flood #1077 warns against).
    contained_owners: set[str] = set()
    for stmt in body.children:
        if stmt.type != "expression_statement":
            continue
        assign = next((c for c in stmt.children
                       if c.type == "assignment_expression"), None)
        if assign is None:
            continue
        val = assign.child_by_field_name("right")
        if val is None or val.type not in _JS_FUNCTION_VALUE_TYPES:
            continue
        tgt = _js_member_assignment_target(
            assign.child_by_field_name("left"), source)
        if tgt is None:
            continue
        as_method = True
        if tgt[0] == "this":
            owner_nid = this_owner_nid
            as_method = this_as_method
        elif tgt[0] == "object" and tgt[1] in object_bindings:
            object_name = tgt[1]
            owner_nid = _make_id(this_owner_nid, object_name)
            owner_line = object_bindings[object_name].start_point[0] + 1
            add_node_fn(owner_nid, object_name, owner_line)
            if owner_nid not in contained_owners:
                contained_owners.add(owner_nid)
                add_edge_fn(this_owner_nid, owner_nid, "contains", owner_line)
        else:
            continue
        m_name = tgt[2]
        m_line = stmt.start_point[0] + 1
        m_nid = _make_id(owner_nid, m_name)
        if as_method:
            add_node_fn(m_nid, f".{m_name}()", m_line)
            add_edge_fn(owner_nid, m_nid, "method", m_line)
        else:
            add_node_fn(m_nid, f"{m_name}()", m_line)
            add_edge_fn(owner_nid, m_nid, "contains", m_line)
        m_body = val.child_by_field_name("body")
        if m_body:
            # #5241: the member body is walked on its own, so record its params
            # and the names it captures from enclosing scopes as its locals.
            if closure_locals_by_body is not None:
                closure_locals_by_body[id(m_body)] = (
                    _js_local_bound_names(val, source)
                    | _js_enclosing_bound_names(val, source))
            function_bodies.append((m_nid, m_body))


def _js_find_exported_objects(program_node, source: bytes) -> set[str]:
    """Find names of identifiers exported from a JS module (CJS or ESM)."""
    if program_node is None or program_node.type != "program":
        return set()
    exported = set()
    for child in program_node.children:
        if child.type == "export_statement":
            for c in child.children:
                if c.type == "identifier":
                    exported.add(_read_text(c, source))
                elif c.type == "export_clause":
                    for sc in c.children:
                        if sc.type == "export_specifier":
                            name_node = sc.child_by_field_name("name")
                            if name_node:
                                exported.add(_read_text(name_node, source))
                elif c.type in ("variable_declaration", "lexical_declaration"):
                    for decl in c.children:
                        if decl.type == "variable_declarator":
                            name_node = decl.child_by_field_name("name")
                            if name_node and name_node.type == "identifier":
                                exported.add(_read_text(name_node, source))
        elif child.type in ("variable_declaration", "lexical_declaration"):
            for decl in child.children:
                if decl.type != "variable_declarator":
                    continue
                name_node = decl.child_by_field_name("name")
                val_node = decl.child_by_field_name("value")
                if name_node and name_node.type == "identifier" and val_node:
                    name_str = _read_text(name_node, source)
                    curr = val_node
                    while curr and curr.type == "assignment_expression":
                        left = curr.child_by_field_name("left")
                        if left:
                            left_str = _read_text(left, source)
                            if left_str in ("module.exports", "exports") or left_str.startswith(("module.exports.", "exports.")):
                                exported.add(name_str)
                                break
                        curr = curr.child_by_field_name("right")
                    if curr:
                        val_str = _read_text(curr, source)
                        if val_str in ("module.exports", "exports"):
                            exported.add(name_str)
        elif child.type == "expression_statement":
            assign = next((c for c in child.children if c.type == "assignment_expression"), None)
            if assign:
                left = assign.child_by_field_name("left")
                right = assign.child_by_field_name("right")
                if left:
                    left_str = _read_text(left, source)
                    if left_str in ("module.exports", "exports") or left_str.startswith(("module.exports.", "exports.")):
                        curr = right
                        while curr and curr.type == "assignment_expression":
                            l = curr.child_by_field_name("left")
                            if l and l.type == "identifier":
                                exported.add(_read_text(l, source))
                            curr = curr.child_by_field_name("right")
                        if curr and curr.type == "identifier":
                            exported.add(_read_text(curr, source))
                        elif curr and curr.type == "object":
                            for prop in curr.children:
                                if prop.type == "shorthand_property_identifier":
                                    exported.add(_read_text(prop, source))
                                elif prop.type == "pair":
                                    v = prop.child_by_field_name("value")
                                    if v and v.type == "identifier":
                                        exported.add(_read_text(v, source))
    return exported

def _js_extra_walk(node, source: bytes, file_nid: str, stem: str, str_path: str,
                   nodes: list, edges: list, seen_ids: set, function_bodies: list,
                   parent_class_nid: str | None, add_node_fn, add_edge_fn,
                   callable_def_nids: set | None = None,
                   local_bound_names: dict | None = None,
                   closure_locals_by_body: dict | None = None,
                   config=None, js_member_groups: dict | None = None,
                   scope_parents: dict | None = None,
                   lexical_nids_by_scope: dict | None = None,
                   ts_scopes: _TsCallableScopes | None = None,
                   decl_node_fn=None, decl_lookup_fn=None) -> bool:
    """Handle lexical_declaration (arrow functions, CJS requires, module-level const literals) for JS/TS. Returns True if handled."""
    def _decl(nid, name, kind, label, line):
        if decl_node_fn is not None:
            return decl_node_fn(nid, name, kind, label, line)
        add_node_fn(nid, label, line)
        return nid

    def _lookup(name):
        return decl_lookup_fn(name) if decl_lookup_fn is not None else None

    # CommonJS / prototype member assignments whose value is a function:
    #   exports.X = () => {}     → file-contained function  X()
    #   module.exports.X = fn    → file-contained function  X()
    #   Foo.prototype.bar = fn   → method bar() owned by Foo
    # (`this.X = fn` lives inside a function body, which is not recursed here;
    #  it is captured at the enclosing function — see the function branch.)
    if node.type == "expression_statement":
        # #3408: a module-level call statement whose argument (or IIFE callee)
        # is a closure — `callIt(function(){ this.X = fn })`, the AngularJS
        # `.service('name', function(){ this.X = fn })` registration shape,
        # `(function(){ this.X = fn })()` — never reaches the function branch,
        # so its `this.X` members vanished. Scan each TOPMOST closure body;
        # the members attach to the file node (the enclosing function is
        # anonymous, so there is no named owner), keeping ids file-qualified
        # (the #1077 guard's requirement).
        call_stmt = next((c for c in node.children
                          if c.type in ("call_expression", "new_expression")), None)
        if call_stmt is not None:
            _stmt_closures: list = []
            _js_topmost_closures(call_stmt, _stmt_closures)
            for closure in _stmt_closures:
                closure_body = closure.child_by_field_name("body")
                if closure_body is not None:
                    _js_scan_member_assignments(
                        closure_body, file_nid, source, this_as_method=False,
                        add_node_fn=add_node_fn, add_edge_fn=add_edge_fn,
                        function_bodies=function_bodies,
                        closure_locals_by_body=closure_locals_by_body,
                    )
                    # #3124: calls made directly inside this closure (not just
                    # `this.X = fn` member assignments) were dropped entirely,
                    # since walk_calls only ever runs on function_bodies
                    # entries and this closure has no named owner to seed one.
                    # `it("...", async () => { register(...) })` is exactly
                    # this shape: the nearest enclosing scope is anonymous, so
                    # #1740's "attribute to the enclosing function" fix never
                    # applies and nothing is emitted, not even to the file
                    # node #1740 itself named as the fallback. Attribute calls
                    # here to the file node instead, mirroring the member
                    # assignment attribution just above -- a nested member
                    # function's own body is appended with its own real id by
                    # `_js_scan_member_assignments`, so it lands in
                    # `_tracked_body_ids` and walk_calls' own boundary check
                    # skips re-descending into it from here.
                    # #4448: the walk runs under the file node, so the
                    # closure's own params/locals must ride along as this
                    # body's extra_locals (as in the #2568 branch); otherwise
                    # `forEach(function (value) { s.on(value) })` resolves the
                    # parameter `value` to any same-named function in the corpus.
                    # #5217: this branch also fires on a call statement nested
                    # inside another function, and the closure body is then
                    # walked from here rather than from the enclosing body, so
                    # the enclosing scopes' bindings must ride along too.
                    if closure_locals_by_body is not None:
                        closure_locals_by_body[id(closure_body)] = (
                            _js_local_bound_names(closure, source)
                            | _js_enclosing_bound_names(closure, source))
                    function_bodies.append((file_nid, closure_body))
        assign = next((c for c in node.children
                       if c.type == "assignment_expression"), None)
        if assign is not None:
            value = assign.child_by_field_name("right")
            if value is not None:
                target = _js_member_assignment_target(
                    assign.child_by_field_name("left"), source)
                if target is not None:
                    kind, owner_name, member_name = target
                    line = node.start_point[0] + 1
                    if value.type in _JS_FUNCTION_VALUE_TYPES:
                        handled = False
                        if kind == "exports":
                            nid = _decl(_make_id(stem, member_name), member_name,
                                        "fn", f"{member_name}()", line)
                            add_edge_fn(file_nid, nid, "contains", line)
                            handled = True
                        elif kind == "prototype":
                            owner_nid = _lookup(owner_name) or _make_id(stem, owner_name)
                            nid = _make_id(owner_nid, member_name)
                            add_node_fn(nid, f".{member_name}()", line)
                            add_edge_fn(owner_nid, nid, "method", line)
                            handled = True
                        elif kind == "object":
                            is_exported = False
                            if node.parent is not None and node.parent.type == "program":
                                exported_names = _js_find_exported_objects(node.parent, source)
                                is_exported = owner_name in exported_names
                            if is_exported:
                                owner_nid = (_lookup(owner_name)
                                             or _make_id(stem, owner_name))
                                _owner_new = owner_nid not in seen_ids
                                nid = _make_id(owner_nid, member_name)
                                if _owner_new:
                                    add_node_fn(owner_nid, owner_name, line)
                                    add_edge_fn(file_nid, owner_nid, "contains", line)
                                add_node_fn(nid, f".{member_name}()", line)
                                add_edge_fn(owner_nid, nid, "method", line)
                                handled = True
                        if handled:
                            if callable_def_nids is not None:
                                callable_def_nids.add(nid)  # CJS/prototype fn is callable
                            if local_bound_names is not None:
                                local_bound_names[nid] = _js_local_bound_names(value, source)
                            body = value.child_by_field_name("body")
                            if body:
                                function_bodies.append((nid, body))
                            return True
                    elif kind == "exports":
                        # #3035: `exports.handler = wrapper(async (req) => …)` or `module.exports.handler = wrapper(…)`
                        inner = value
                        while inner is not None and inner.type in (
                                "as_expression", "satisfies_expression"):
                            inner = (inner.named_children[0]
                                     if inner.named_children else None)
                        if inner is not None and inner.type in (
                                "call_expression", "new_expression"):
                            closures: list = []
                            _js_topmost_closures(inner, closures)
                            if closures:
                                nid = _decl(_make_id(stem, member_name), member_name,
                                            "fn", f"{member_name}()", line)
                                add_edge_fn(file_nid, nid, "contains", line)
                                if callable_def_nids is not None:
                                    callable_def_nids.add(nid)  # exported HOF is callable
                                for closure in closures:
                                    body = closure.child_by_field_name("body")
                                    if body:
                                        if closure_locals_by_body is not None:
                                            closure_locals_by_body[id(body)] = (
                                                _js_local_bound_names(closure, source))
                                        function_bodies.append((nid, body))
                                return True

    # Class fields whose value is a function:
    #   class C { handler = () => {} }   → method handler() owned by C
    # Reaches here with parent_class_nid set because class bodies are recursed
    # with the class nid as parent.
    if parent_class_nid and node.type in ("field_definition", "public_field_definition"):
        prop = node.child_by_field_name("property") or node.child_by_field_name("name")
        value = node.child_by_field_name("value")
        if (prop is not None and value is not None
                and value.type in _JS_FUNCTION_VALUE_TYPES):
            field_name = _read_text(prop, source)
            if field_name:
                line = node.start_point[0] + 1
                nid = _js_member_nid(parent_class_nid, node, field_name, source,
                                     js_member_groups if js_member_groups is not None else {})
                add_node_fn(nid, f".{field_name}()", line)
                add_edge_fn(parent_class_nid, nid, "method", line)
                if callable_def_nids is not None:
                    callable_def_nids.add(nid)  # arrow class-field is callable
                if local_bound_names is not None:
                    local_bound_names[nid] = _js_local_bound_names(value, source)
                body = value.child_by_field_name("body")
                if body:
                    function_bodies.append((nid, body))
                return True

    if node.type in ("lexical_declaration", "variable_declaration"):
        # CJS require imports — emit edges, do not block other lexical_declaration handling
        require_found = _require_imports_js(node, source, file_nid, stem, edges, str_path)

        # Scope guard (#1077): only emit nodes for module-level declarations.
        # Without this, `const x = ...` inside an arrow callback (e.g. inside
        # `describe(() => { const set = new Set(...) })`) emits a bare-named
        # node, and the same name collides across unrelated files producing
        # phantom god-nodes. Bodies of arrow functions are walked separately
        # via function_bodies, so we never need to emit nodes for locals here.
        parent = node.parent
        is_exported = parent is not None and parent.type == "export_statement"
        is_module_level = parent is not None and (
            parent.type == "program"
            or (is_exported
                and parent.parent is not None
                and parent.parent.type == "program")
        )

        # Arrow function declarations and module-level const literals (lexical_declaration only)
        arrow_found = False
        const_found = False
        if node.type == "lexical_declaration" and is_module_level:
            for child in node.children:
                if child.type == "variable_declarator":
                    value = child.child_by_field_name("value")
                    name_node = child.child_by_field_name("name")
                    is_exported_scalar_binding = (
                        is_exported
                        and name_node is not None
                        and name_node.type == "identifier"
                        and bool(normalize_id(_read_text(name_node, source)))
                    )
                    if value and value.type in _JS_FUNCTION_VALUE_TYPES:
                        # `const f = () => {}` and `const f = function(){}`
                        if name_node:
                            func_name = _read_text(name_node, source)
                            line = child.start_point[0] + 1
                            # A name that normalizes to nothing (e.g. minified `$`)
                            # would collapse the id to the absolute file-stem and
                            # leak the scan path (#1899); skip it (no graph signal).
                            if not normalize_id(func_name):
                                continue
                            func_nid = _decl(_make_id(stem, func_name), func_name,
                                             "fn", f"{func_name}()", line)
                            add_edge_fn(file_nid, func_nid, "contains", line)
                            if callable_def_nids is not None:
                                callable_def_nids.add(func_nid)  # `const f = () =>` is callable
                            if local_bound_names is not None:
                                local_bound_names[func_nid] = _js_local_bound_names(value, source)
                            body = value.child_by_field_name("body")
                            if body:
                                function_bodies.append((func_nid, body))
                                # #2653: a `function` declared inside an arrow-defined
                                # component (`const Panel = () => { function h(){} }`)
                                # is otherwise never seen — the main walk does not
                                # recurse into arrow bodies. Scan it here so the
                                # nested declaration is noded and its calls resolve.
                                _scan_js_nested_function_declarations(
                                    body, func_nid, source=source, config=config,
                                    add_node=add_node_fn, add_edge=add_edge_fn,
                                    callable_def_nids=callable_def_nids,
                                    local_bound_names=local_bound_names,
                                    function_bodies=function_bodies,
                                    scope_parents=scope_parents,
                                    lexical_nids_by_scope=lexical_nids_by_scope,
                                    ts_scopes=ts_scopes,
                                )
                                # #3408: `this.X = fn` members were captured only
                                # when the enclosing function was a DECLARATION;
                                # `const F = function(){ this.X = fn }` (and the
                                # arrow form) silently dropped them.
                                _js_scan_member_assignments(
                                    body, func_nid, source, this_as_method=True,
                                    add_node_fn=add_node_fn, add_edge_fn=add_edge_fn,
                                    function_bodies=function_bodies,
                                    closure_locals_by_body=closure_locals_by_body,
                                )
                            arrow_found = True
                    elif (
                        value
                        # A `const X = require('./m')` binding is an import, not
                        # a module-scope data binding. A node for it in this file
                        # shadowed the class the required file exports, so
                        # `new X()` bound to the local node instead of the
                        # required one (#4621). `var` never produced one either.
                        # Only suppress it when the specifier actually resolves
                        # to a file in the corpus -- a require of an external
                        # package has no required class to redirect to, so
                        # suppressing it there just drops the use entirely (#4688).
                        and not (
                            _js_value_is_require(value, source)
                            and _js_require_resolves_locally(value, source, str_path)
                        )
                        and (
                            is_exported_scalar_binding
                            or value.type in (
                                "object", "array", "as_expression",
                                "satisfies_expression", "call_expression",
                                "new_expression",
                            )
                        )
                    ):
                        # Simple exported identifiers are part of the module API
                        # regardless of initializer shape. Keep other scalar noise suppressed.
                        if name_node is not None and name_node.type == "object_pattern" and is_exported:
                            # #2604 Class 2: `export const { auth, handlers } =
                            # NextAuth(config)` (NextAuth v5's own documented
                            # boilerplate; next-intl's createNavigation() is the
                            # same shape) used to fall through to the generic
                            # branch below, which reads the WHOLE pattern as one
                            # combined node -- id `..._auth_handlers`, label
                            # "{ auth, handlers }". A single-name import
                            # (`import { auth } from './auth'`) looks for a node
                            # named `auth` alone, which never exists, so the
                            # import edge dangles. Emit one node per exported
                            # name instead, all sharing this statement's line, so
                            # each import resolves to its own node the way it
                            # would if the export had been written as N separate
                            # `export const auth = ...` statements.
                            #
                            # Gated on `is_exported`: an UN-exported destructure
                            # of the same shape (`const { doWork } = require(...)`)
                            # is a LOCAL import binding, not a module export. The
                            # old combined-node label ("{ doWork }") never matched
                            # the bare-name index cross-file resolution builds, so
                            # it was silently inert; giving it a bare-name node
                            # here (id `caller_dowork`, label "doWork") would make
                            # it collide with the real `doWork` definition it is
                            # ONLY importing, turning a clean single-candidate
                            # resolution into a false "ambiguous name" and losing
                            # the real calls edge (caught by
                            # test_cross_file_call_promoted_to_extracted_with_import_evidence).
                            line = child.start_point[0] + 1
                            for prop in name_node.named_children:
                                if prop.type == "shorthand_property_identifier_pattern":
                                    export_name = _read_text(prop, source)
                                elif prop.type == "pair_pattern":
                                    # `handlers: h` exports as `handlers` (the
                                    # key) -- `import { handlers }` binds by the
                                    # property name, never by the local alias.
                                    key_node = prop.child_by_field_name("key")
                                    export_name = _read_text(key_node, source) if key_node else None
                                else:
                                    # `...rest` and default-valued patterns
                                    # (`{ auth = fallback }`) don't correspond to
                                    # one discrete exported name; skip rather
                                    # than guess.
                                    export_name = None
                                if not export_name or not normalize_id(export_name):
                                    continue
                                prop_nid = _decl(_make_id(stem, export_name),
                                                 export_name, "var", export_name, line)
                                add_edge_fn(file_nid, prop_nid, "contains", line)
                            const_found = True
                        elif name_node:
                            const_name = _read_text(name_node, source)
                            line = child.start_point[0] + 1
                            const_nid = _decl(_make_id(stem, const_name), const_name,
                                              "var", const_name, line)
                            add_edge_fn(file_nid, const_nid, "contains", line)
                            const_found = True
                            # #2552: `const handler = wrapper(async (req) => …)`
                            # created the const node above but, unlike the arrow
                            # branch, never tracked the callback's body — so
                            # walk_calls never descended into it and its calls
                            # were dropped. Track each TOPMOST closure in the
                            # initializer under the const's nid; nested closures
                            # are reached by the #1630 closure descend with the
                            # same caller, so appending them too would
                            # double-walk. `_tracked_body_ids` picks these up,
                            # so the descend skips them (no double-count).
                            inner = value
                            while inner is not None and inner.type in (
                                    "as_expression", "satisfies_expression"):
                                inner = (inner.named_children[0]
                                         if inner.named_children else None)
                            if inner is not None and inner.type in (
                                    "call_expression", "new_expression"):
                                closures: list = []
                                _js_topmost_closures(inner, closures)
                                for closure in closures:
                                    # #2568: keep each sibling closure's
                                    # params/locals scoped to its OWN body
                                    # (keyed by id(body), fed to walk_calls as
                                    # extra_locals) instead of unioning them
                                    # under const_nid — the union let closure
                                    # A's param suppress a real indirect_call
                                    # to the same name in sibling closure B.
                                    body = closure.child_by_field_name("body")
                                    if body:
                                        if closure_locals_by_body is not None:
                                            closure_locals_by_body[id(body)] = (
                                                _js_local_bound_names(closure, source))
                                        function_bodies.append((const_nid, body))
        if arrow_found:
            return True
        if const_found:
            return True
        if require_found:
            return True
    return False

def _ts_extra_walk(node, source: bytes, file_nid: str, stem: str, str_path: str,
                   nodes: list, edges: list, seen_ids: set, function_bodies: list,
                   parent_class_nid: str | None, add_node_fn, add_edge_fn,
                   walk_fn, decl_node_fn=None, namespace_stack: list[str] | None = None) -> bool:
    """Emit enum member nodes, and a container node for a TS `namespace`/`module`.

    `namespace Foo {}` parses as `internal_module` (with `name`/`body` fields);
    `module Bar {}` and ambient `declare module "pkg" {}` parse as a named
    `module` node that exposes no fields, so its name and body are found
    positionally. Without this the container was never a node — its members were
    still reached by the default recurse but lost their namespace context. The
    members stay file-contained (parity with C#'s `_csharp_extra_walk`); the
    namespace becomes a sibling marker node so it is queryable. Returns True if
    handled.

    The guard requires `is_named` because the anonymous `module` keyword token
    shares the `module` type string and would otherwise match here.
    """
    def _decl(nid, name, kind, label, line):
        if decl_node_fn is not None:
            return decl_node_fn(nid, name, kind, label, line)
        add_node_fn(nid, label, line)
        return nid

    if (parent_class_nid
            and node.parent is not None
            and node.parent.type == "enum_body"
            and node.type in ("property_identifier", "enum_assignment")):
        # `enum_declaration` is in TS's class_types "parity with Java/C#", so the
        # enum type is a node while its members were not, leaving the type a leaf.
        # Java emits a node per `enum_constant` with a `case_of` edge (#1719),
        # Kotlin per `enum_entry` (#1738), Swift the same; this is that shape.
        #
        # Two member spellings: a bare `Red` is a `property_identifier`, while
        # `Green = 5` is an `enum_assignment` whose `name` is either a
        # `property_identifier` or, for a quoted member, a `string`. The parent
        # check is what keeps this off the `property_identifier` nodes that
        # appear all over a TS file.
        name_node = node if node.type == "property_identifier" else node.child_by_field_name("name")
        member_name = ""
        if name_node is not None:
            member_name = _read_text(name_node, source)
            if name_node.type == "string":
                # `"Odd Name" = 7`: the label is the member name, not the quoted
                # literal. Unquote the whole text the way the namespace handler
                # below does rather than reading a `string_fragment`, because an
                # escape splits the string into several fragments and the first
                # one alone truncates the name (`"A\tB"` would become `A`).
                member_name = member_name.strip("'\"`")
        if member_name:
            line = node.start_point[0] + 1
            member_nid = _make_id(parent_class_nid, member_name)
            # TS is case-sensitive while the id recipe casefolds, so `enum E {
            # Value, value }` puts two legal members on one id. The first
            # declaration keeps the node rather than a second edge on it.
            if member_nid not in seen_ids:
                add_node_fn(member_nid, member_name, line)
                add_edge_fn(parent_class_nid, member_nid, "case_of", line)
        if node.type == "enum_assignment":
            # Claiming the member must not swallow its initializer. An enum value
            # can hold a whole expression, and `A = class Inner { m() {} }.name`
            # loses Inner's method node if the walk stops here. Descend into the
            # `value` only: the `name` is already read above, and walking it
            # again would put the member through the default recurse as well.
            value_node = node.child_by_field_name("value")
            if value_node is not None:
                walk_fn(value_node, parent_class_nid)
        return True
    if node.is_named and node.type in ("internal_module", "module"):
        name_node = node.child_by_field_name("name")
        if name_node is None:
            for child in node.children:
                if child.is_named and child.type in (
                        "identifier", "nested_identifier", "string"):
                    name_node = child
                    break
        body = node.child_by_field_name("body")
        if body is None:
            for child in node.children:
                if child.type == "statement_block":
                    body = child
                    break
        if name_node is not None:
            ns_name = _read_text(name_node, source)
            if name_node.type == "string":
                ns_name = ns_name.strip("'\"`")
            if ns_name:
                line = node.start_point[0] + 1
                ns_nid = _decl(_make_id(stem, ".".join(namespace_stack or []), ns_name),
                               ns_name, "ns", ns_name, line)
                add_edge_fn(file_nid, ns_nid, "contains", line)
        if namespace_stack is not None and name_node is not None and ns_name:
            namespace_stack.append(ns_name)
            try:
                if body is not None:
                    for child in body.children:
                        walk_fn(child, parent_class_nid)
            finally:
                namespace_stack.pop()
        elif body is not None:
            for child in body.children:
                walk_fn(child, parent_class_nid)
        return True
    return False

def _csharp_scope_id(node) -> str:
    """Id of a namespace scope, stored in ``scope_chain`` / ``scope_id`` metadata.

    Row and column, not ``start_byte``: a CRLF checkout has one more byte per
    line than an LF checkout of the same file, so a byte offset gave a
    Windows and a Linux build of the same commit different graph.json
    metadata. Row and column are the same for both and just as unique.
    """
    row, column = node.start_point
    return f"s{row}:{column}"


def _csharp_namespace_name(node, source: bytes) -> str:
    name_node = node.child_by_field_name("name")
    if name_node is not None:
        return _read_text(name_node, source).strip()
    for child in node.children:
        if child.type in ("identifier", "qualified_name"):
            return _read_text(child, source).strip()
    return ""

def _csharp_extra_walk(node, source: bytes, file_nid: str, stem: str, str_path: str,
                       nodes: list, edges: list, seen_ids: set, function_bodies: list,
                       parent_class_nid: str | None, add_node_fn, add_edge_fn,
                       walk_fn, namespace_stack: list[str], scope_stack: list[str],
                       member_groups: dict[str, set[str]] | None = None) -> bool:
    """Handle C# namespaces, enum members, and transparent class-member wrappers."""
    if node.type == "enum_member_declaration" and parent_class_nid:
        # `enum_declaration` is in C#'s class_types, so the enum type is a node
        # but its members were not, leaving the type a leaf: "which value does
        # this consumer branch on" had no answer. Java has emitted a node per
        # `enum_constant` with a `case_of` edge since #1719, Kotlin since #1738,
        # and Swift does the same for `enum_entry`; C# reaches the members
        # through the same walk, so this is the Java shape applied here.
        name_node = node.child_by_field_name("name")
        if name_node is None:
            return True
        member_name = _read_text(name_node, source)
        if not member_name:
            return True
        line = node.start_point[0] + 1
        # C# is case-sensitive, so `enum E { Value, value }` is legal, but the id
        # recipe casefolds — both members normalize to one id. The pre-scan
        # salts such a pair apart (#4415); the guard stays for anything else
        # that lands on one id.
        member_nid = _underscore_salted_nid(
            _make_id(parent_class_nid, member_name), member_name, member_groups or {}
        )
        if member_nid not in seen_ids:
            add_node_fn(member_nid, member_name, line)
            add_edge_fn(parent_class_nid, member_nid, "case_of", line)
        return True
    if node.type == "namespace_declaration":
        ns_name = _csharp_namespace_name(node, source)
        pushed = False
        if ns_name:
            namespace_stack.append(ns_name)
            scope_stack.append(_csharp_scope_id(node))
            pushed = True
            ns_label = ".".join(namespace_stack)
            ns_nid = _csharp_namespace_id(ns_label)
            line = node.start_point[0] + 1
            add_node_fn(ns_nid, ns_label, line, node_type="namespace", metadata={"kind": "csharp_namespace"})
            add_edge_fn(file_nid, ns_nid, "contains", line)
        body = node.child_by_field_name("body")
        if body:
            try:
                for child in body.children:
                    walk_fn(child, parent_class_nid)
            finally:
                if pushed:
                    namespace_stack.pop()
                    scope_stack.pop()
        elif pushed:
            namespace_stack.pop()
            scope_stack.pop()
        return True
    if node.type == "file_scoped_namespace_declaration":
        ns_name = _csharp_namespace_name(node, source)
        if ns_name:
            namespace_stack.append(ns_name)
            scope_stack.append(_csharp_scope_id(node))
            ns_label = ".".join(namespace_stack)
            ns_nid = _csharp_namespace_id(ns_label)
            line = node.start_point[0] + 1
            add_node_fn(ns_nid, ns_label, line, node_type="namespace", metadata={"kind": "csharp_namespace"})
            add_edge_fn(file_nid, ns_nid, "contains", line)
        return True
    if parent_class_nid and node.type.startswith("preproc_"):
        # tree-sitter wraps members in #if/#else/#elif directives in preproc_*
        # nodes. They are conditional containers, not ownership scopes: dropping
        # parent_class_nid here makes guarded methods look file-level (#2631).
        for child in node.children:
            walk_fn(child, parent_class_nid)
        return True
    return False

def _swift_extra_walk(node, source: bytes, file_nid: str, stem: str, str_path: str,
                      nodes: list, edges: list, seen_ids: set, function_bodies: list,
                      parent_class_nid: str | None, add_node_fn, add_edge_fn,
                      ensure_named_node_fn) -> bool:
    """Handle enum_entry for Swift. Returns True if handled."""
    if node.type == "enum_entry" and parent_class_nid:
        line = node.start_point[0] + 1
        for child in node.children:
            if child.type == "simple_identifier":
                case_name = _read_text(child, source)
                case_nid = _make_id(parent_class_nid, case_name)
                add_node_fn(case_nid, case_name, line)
                add_edge_fn(parent_class_nid, case_nid, "case_of", line)
        # Associated-value types nest as `enum_type_parameters -> user_type ->
        # type_identifier` (a sibling of the case-name simple_identifier). The
        # case-name loop above never descends into them, so `case started(Session)`
        # used to drop the Event -> Session reference entirely. Mirror the Swift
        # property/parameter emit style: collect the type refs and emit a
        # `references` edge from the ENUM node to each collected type.
        for child in node.children:
            if child.type != "enum_type_parameters":
                continue
            for grand in child.children:
                if not grand.is_named:
                    continue
                refs: list[tuple[str, str]] = []
                _swift_collect_type_refs(grand, source, False, refs)
                for ref_name, role in refs:
                    ctx = "generic_arg" if role == "generic_arg" else "type"
                    target_nid = ensure_named_node_fn(ref_name, line)
                    if target_nid != parent_class_nid:
                        add_edge_fn(parent_class_nid, target_nid, "references",
                                    line, context=ctx)
        return True
    return False

def _scala_extension_receiver_name(node, source: bytes) -> str | None:
    """The type an `extension_definition` extends, or None if it names no type.

    The receiver is the single parameter of the first non-`using` parameter
    clause: `extension (using c: Ctx)(x: Int)` extends `Int`, not `Ctx`. A
    generic (`List[A]`) or qualified (`pkg.Thing`) receiver binds to its type
    name. A receiver typed by the extension's own type parameter
    (`extension [T](t: T)`) extends every type, so there is no type to own it.
    """
    clause = next(
        (c for c in node.children
         if c.type == "parameters" and not any(cc.type == "using" for cc in c.children)),
        None,
    )
    if clause is None:
        return None
    param = next((c for c in clause.children if c.type == "parameter"), None)
    if param is None:
        return None
    type_node = next(
        (c for c in param.children
         if c.type in ("type_identifier", "generic_type", "stable_type_identifier")),
        None,
    )
    if type_node is not None and type_node.type == "generic_type":
        type_node = next(
            (c for c in type_node.children
             if c.type in ("type_identifier", "stable_type_identifier")),
            None,
        )
    if type_node is not None and type_node.type == "stable_type_identifier":
        type_node = next(
            (c for c in reversed(type_node.children) if c.type == "type_identifier"),
            None,
        )
    if type_node is None:
        return None
    name = _read_text(type_node, source).strip()
    if not name or name in _scala_type_parameters_in_scope(node, source):
        return None
    return name

_SCALA_BLOCKS = ("block", "indented_block", "case_clause", "lambda_expression")
_SCALA_BODIES = ("template_body", "with_template_body", "enum_body")
_SCALA_VALUE_DEFINITIONS = ("val_definition", "var_definition", "val_declaration", "var_declaration")


class _ScalaScopes:
    """Types of the names in scope at a Scala call, by lexical scoping.

    A type is the name of a class of this file, or "" when the source does not
    say or the class has no node here. Lookups return None when a scope does not
    declare the name at all, so the nearest declaration decides: an untyped one
    hides a typed one further out. Each scope's declarations are read once.
    """

    def __init__(self, source: bytes) -> None:
        self.source = source
        self._scopes: dict[int, tuple[dict[str, Node | None], dict[str, Node]]] = {}

    def _text(self, node) -> str:
        return _read_text(node, self.source) if node is not None else ""

    def _declared(self, scope) -> tuple[dict[str, Node | None], dict[str, Node]]:
        """Names declared directly in `scope`: types (the definition of each, None
        when it is no class with a node) and values (the statement declaring each)."""
        if scope.id in self._scopes:
            return self._scopes[scope.id]
        types: dict[str, Node | None] = {}
        values: dict[str, Node] = {}
        for stmt in scope.named_children:
            name = self._text(stmt.child_by_field_name("name"))
            if stmt.type == "type_parameters":
                for param in stmt.named_children:
                    while param.named_children:
                        param = param.named_children[0]
                    types[self._text(param)] = None
            elif stmt.type in ("class_definition", "trait_definition", "enum_definition"):
                types.setdefault(name, None if scope.type in _SCALA_BLOCKS else stmt)
            elif stmt.type == "type_definition":
                types.setdefault(name, None)
            elif stmt.type in _SCALA_VALUE_DEFINITIONS:
                pattern = stmt.child_by_field_name("pattern") or stmt.child_by_field_name("name")
                for bound in self._pattern(pattern) if pattern is not None else ():
                    values.setdefault(bound, stmt)
            elif stmt.type == "self_type" and stmt.named_children:
                values.setdefault(self._text(stmt.named_children[0]), stmt)
            elif stmt.type in ("object_definition", "function_definition",
                               "function_declaration", "given_definition"):
                values.setdefault(name, stmt)
        self._scopes[scope.id] = types, values
        return types, values

    def _pattern(self, pattern) -> dict[str, Node | None]:
        """Names a pattern binds, each with its type node when it has one."""
        if pattern.type == "identifier":
            return {self._text(pattern): None}
        names: dict[str, Node | None] = {}
        for child in pattern.named_children:
            names.update(self._pattern(child))
        if pattern.type == "typed_pattern":
            names[self._text(pattern.child_by_field_name("pattern"))] = pattern.child_by_field_name("type")
        return names

    def type_name(self, node) -> str:
        """The class a type names. A `Service` nested in some other object is not
        the `Service` a file imports, and a qualified `java.util.Random` often sits
        inside a class called `Random` that is not the type meant."""
        while node is not None and node.type in ("generic_type", "lazy_parameter_type"):
            node = node.child_by_field_name("type") or next(iter(node.named_children), None)
        if node is None or self._class(node) is None:
            return ""
        return self._text(node)

    def _class(self, node):
        """Definition of the class a type identifier names."""
        name = self._text(node) if node.type == "type_identifier" else ""
        scope = node.parent if name else None
        while scope is not None:
            types, _ = self._declared(scope)
            if name in types:
                return types[name]
            scope = scope.parent
        return None

    def _inherited(self, instance, name: str, seen: frozenset[int] = frozenset()) -> str | None:
        """Type of the field `name` a class, or `new Repo { ... }`, gets from a base here."""
        pending = [instance] if instance.type == "instance_expression" else [
            c for c in instance.children if c.type == "extends_clause"]
        while pending:
            node = pending.pop()
            if node.type != "type_identifier":
                pending.extend(c for c in node.named_children if c.type in (
                    "type_identifier", "generic_type", "compound_type"))
                continue
            base = self._class(node)
            if base is None or base.id in seen:
                continue
            for body in (c for c in base.children if c.type in _SCALA_BODIES):
                stmt = self._declared(body)[1].get(name)
                if stmt is not None and stmt.type != "self_type" and not self._private(stmt):
                    return self._value(body, name)
            for param in (p for c in base.children if c.type == "class_parameters" for p in c.named_children):
                if (any(c.type in ("val", "var") for c in param.children) and not self._private(param)
                        and self._text(param.child_by_field_name("name")) == name):
                    return self.type_name(param.child_by_field_name("type"))
            found = self._inherited(base, name, seen | {base.id})
            if found is not None:
                return found
        return None

    def _private(self, stmt) -> bool:
        return any(c.type == "modifiers" and self._text(c).split()[:1] == ["private"] for c in stmt.children)

    def new_type(self, node) -> str:
        """`Repo` for the expression `new Repo(...)`, else ""."""
        while node is not None and node.type == "parenthesized_expression" and node.named_child_count == 1:
            node = node.named_children[0]
        if node is None or node.type != "instance_expression" or not node.named_children:
            return ""
        return self.type_name(node.named_children[0])

    def _value(self, scope, name: str) -> str | None:
        """Type of the `name` declared directly in a block or body."""
        stmt = self._declared(scope)[1].get(name)
        if stmt is None:
            return None
        if stmt.type == "self_type":
            # `self: Other =>` may take a method from Other, and `new Repo { self => }`
            # from its own body.
            instance = self._instance(scope)
            if stmt.named_child_count > 1 or instance is None or instance.type == "instance_expression":
                return ""
            return self._text(instance.child_by_field_name("name"))
        if stmt.type == "object_definition":
            return "" if scope.type in _SCALA_BLOCKS else name
        if stmt.type in _SCALA_VALUE_DEFINITIONS:
            pattern = stmt.child_by_field_name("pattern") or stmt.child_by_field_name("name")
            if pattern is None or pattern.type not in ("identifier", "identifiers"):
                return ""
            declared = stmt.child_by_field_name("type")
            return self.type_name(declared) if declared is not None else self.new_type(
                stmt.child_by_field_name("value"))
        if any(c.type == "parameters" for c in stmt.children):
            return ""
        return self.type_name(stmt.child_by_field_name("return_type"))

    def _parameter(self, scope, name: str) -> str | None:
        """Type of the parameter `name` in any parameter list of a class or method."""
        for clause in scope.children:
            if clause.type in ("parameters", "class_parameters", "bindings"):
                for param in clause.named_children:
                    if self._text(param.child_by_field_name("name")) == name:
                        return self.type_name(param.child_by_field_name("type"))
        return None

    def _bound(self, scope, name: str) -> str | None:
        """Type `scope` itself gives `name`."""
        if scope.type == "case_clause":
            pattern = scope.child_by_field_name("pattern")
            names = self._pattern(pattern) if pattern is not None else {}
            if name in names:
                return self.type_name(names[name])
        elif scope.type == "for_expression":
            for enumerator in (e for c in scope.children if c.type == "enumerators" for e in c.named_children):
                names = self._pattern(enumerator.named_children[0]) if enumerator.named_children else {}
                if name in names:
                    return self.type_name(names[name])
        elif scope.type == "lambda_expression":
            bare = [c for c in scope.children_by_field_name("parameters") if c.is_named]
            if bare and bare[0].type == "identifier" and self._text(bare[0]) == name:
                return self.type_name(bare[1]) if len(bare) > 1 else ""
        if scope.type not in _SCALA_BODIES:
            bound = self._parameter(scope, name)
            if bound is not None:
                return bound
        return self._value(scope, name)

    def _value_in_scope(self, call, name: str) -> str:
        scope = call.parent
        while scope is not None:
            bound = self._bound(scope, name)
            if bound is None and scope.type in (*_SCALA_OWNER_TYPES, "instance_expression"):
                bound = self._inherited(scope, name)
            if bound is not None:
                return bound
            scope = scope.parent
        return ""

    def _instance(self, node):
        """The class definition, or `new Repo { ... }`, whose `this` holds at `node`."""
        scope = node.parent
        while scope is not None and scope.type not in (*_SCALA_OWNER_TYPES, "given_definition"):
            if scope.type == "instance_expression" and any(c.type == "template_body" for c in scope.children):
                break
            scope = scope.parent
        return scope

    def receiver(self, call, receiver) -> tuple[str, str]:
        """What `receiver.m()` is called on: ("this" | "super", "") for the caller's
        own instance, else ("", type)."""
        while receiver.type == "parenthesized_expression" and receiver.named_child_count == 1:
            receiver = receiver.named_children[0]
        if receiver.type == "generic_function":  # super[Base].m()
            named = receiver.child_by_field_name("type_arguments")
            is_super = self._text(receiver.child_by_field_name("function")) == "super"
            return "", self.type_name(named.named_children[0]) if is_super and named is not None else ""
        if receiver.type == "identifier":
            name = self._text(receiver)
            if name not in ("this", "super"):
                return "", self._value_in_scope(call, name)
            instance = self._instance(call)
            if instance is not None and instance.type == "instance_expression":
                # Inside `new Repo { ... }`, `this` is that Repo, not the class around it,
                # unless the body declares the method itself: that one has no node.
                callee = self._text(call.named_children[0].child_by_field_name("field"))
                own = name == "this" and any(callee in self._declared(c)[1] for c in instance.children
                                             if c.type in _SCALA_BODIES)
                return "", "" if own else self.new_type(instance)
            return name, ""
        if receiver.type == "field_expression":
            outer = self._text(receiver.child_by_field_name("value"))
            field = self._text(receiver.child_by_field_name("field"))
            if field == "this":  # Outer.this.m()
                return "", outer
            instance = self._instance(call) if outer == "this" else None
            if instance is not None:  # this.repo.m()
                for scope in (instance, *(c for c in instance.children if c.type in _SCALA_BODIES)):
                    bound = self._bound(scope, field)
                    if bound is not None:
                        return "", bound
                return "", self._inherited(instance, field) or ""
            return "", ""
        return "", self.new_type(receiver)


def _scala_extra_walk(node, source: bytes, file_nid: str, stem: str, str_path: str,
                      nodes: list, edges: list, seen_ids: set, function_bodies: list,
                      parent_class_nid: str | None, add_node_fn, add_edge_fn,
                      walk_fn, ensure_named_node_fn) -> bool:
    """Emit a node per Scala 3 enum case with a case_of edge, and scope extension
    methods to their receiver type. Returns True if handled.

    tree-sitter-scala wraps the members of an `enum` in `enum_case_definitions`,
    whose children are `simple_enum_case` (`case Red`) or `full_enum_case`
    (`case Add(x: Int, y: Int)`); both carry the case name as an `identifier`
    child. Without this the enum type is a class-like container whose members
    were never emitted, leaving the type a leaf. This is the Scala parity of
    Java #1719 (enum_constant), Kotlin #1738 (enum_entry), and Swift.

    Case constructor parameter types (`Add(x: Int)`) and per-case `extends`
    arguments are not linked; the case node and its case_of edge are the fix
    for the dropped members.
    """
    if node.type == "enum_case_definitions" and parent_class_nid:
        for case in node.children:
            if case.type not in ("simple_enum_case", "full_enum_case"):
                continue
            name_node = next(
                (c for c in case.children if c.type == "identifier"), None
            )
            if name_node is None:
                continue
            case_name = _read_text(name_node, source)
            if not case_name:
                continue
            line = case.start_point[0] + 1
            case_nid = _make_id(parent_class_nid, case_name)
            # Scala is case-sensitive while the id recipe casefolds, so two
            # members that differ only in case would collide on one id; the
            # first declaration keeps the node rather than a second edge on it.
            if case_nid not in seen_ids:
                add_node_fn(case_nid, case_name, line)
                add_edge_fn(parent_class_nid, case_nid, "case_of", line)
        return True
    if node.type == "extension_definition":
        # `extension (p: Point) def flip` adds `flip` to `Point`. The node has no
        # name of its own, so without this its methods fell through to file
        # scope with no edge to the type they extend (#2044). The receiver is
        # resolved like a type reference: a `Point` declared in this file keeps
        # its one node, and any other type gets the sourceless stub the corpus
        # rewire collapses onto its real definition, never a sourced copy that
        # would duplicate it (#1402).
        receiver = _scala_extension_receiver_name(node, source)
        if receiver is None:
            return False
        receiver_nid = ensure_named_node_fn(receiver, node.start_point[0] + 1)
        # `body` is a repeated field (each `def`, plus the braces of a braced
        # body), so child_by_field_name would return only the first member.
        for member in node.children_by_field_name("body"):
            walk_fn(member, parent_class_nid=receiver_nid)
        return True
    return False

def _cpp_declarator_type_name(declarator, source: bytes) -> str | None:
    """The name a typedef declarator introduces: `Handle`, `*HandlePtr`,
    `(*Fn)(int)`, `Arr[4]` each wrap one `type_identifier`."""
    node = declarator
    while node is not None and node.type != "type_identifier":
        inner = node.child_by_field_name("declarator")
        if inner is None and node.type == "parenthesized_declarator":
            inner = next(iter(node.named_children), None)
        node = inner
    return _read_text(node, source) if node is not None else None


def _cpp_type_last_name(type_node, source: bytes) -> str | None:
    """`Bar` for `ns::Bar` or `ns::Bar<T>`: the name a qualified type ends in."""
    if type_node is not None and type_node.type == "type_descriptor":
        type_node = type_node.child_by_field_name("type")
    if type_node is None or type_node.type != "qualified_identifier":
        return None
    while type_node is not None and type_node.type == "qualified_identifier":
        type_node = type_node.child_by_field_name("name")
    if type_node is not None and type_node.type == "template_type":
        type_node = type_node.child_by_field_name("name")
    return _read_text(type_node, source) if type_node is not None else None


def _cpp_alias_names(node, source: bytes) -> list[str]:
    """The type names a namespace- or file-scope `using X = ...;` or `typedef`
    declares. A member alias (`using value_type = T;` in a class) is not one: it
    sits in every container and C++ member ids are not class-qualified, so they
    would fold into one hub. Neither is the struct a C-style
    `typedef struct Foo {...} Foo;` names (the struct's own node is it), nor a
    same-name re-export (`using Bar = ns::Bar;`), which denotes the original
    type and declares no new name. An include guard or `#if`/`#ifdef` block is
    a conditional wrapper, not a scope, so an alias inside one keeps the scope
    around it."""
    scope = node.parent
    while scope is not None and (
            scope.type == "template_declaration" or scope.type.startswith("preproc_")):
        scope = scope.parent
    if scope is None or scope.type not in ("translation_unit", "declaration_list"):
        return []
    target = node.child_by_field_name("type")
    if node.type == "alias_declaration":
        name_node = node.child_by_field_name("name")
        candidates = [_read_text(name_node, source)] if name_node is not None else []
    else:
        candidates = [_cpp_declarator_type_name(d, source)
                      for d in node.children_by_field_name("declarator")]
    own_names = {_cpp_type_last_name(target, source)}
    if target is not None and target.type in (
            "struct_specifier", "class_specifier", "union_specifier", "enum_specifier"):
        spec_name = target.child_by_field_name("name")
        if spec_name is not None:
            own_names.add(_read_text(spec_name, source))
    # A set, not `in names`: one typedef can declare thousands of names.
    names: list[str] = []
    seen = set(own_names)
    for name in candidates:
        if name and name not in seen:
            seen.add(name)
            names.append(name)
    return names


def _cpp_extra_walk(node, source: bytes, file_nid: str, stem: str, str_path: str,
                    nodes: list, edges: list, seen_ids: set, function_bodies: list,
                    parent_class_nid: str | None, add_node_fn, add_edge_fn,
                    decl_node_fn=None, qualify_fn=None) -> bool:
    """Emit a node per C++ enumerator with a case_of edge. Returns True if handled.

    An `enum` / `enum class` is now a class-like container, so its body
    (`enumerator_list`) is walked with the enum as parent. Each member is an
    `enumerator` node (`Red`, `Green = 2`) whose name is its `name` field
    (an `identifier`). Without this the enum type is a memberless leaf. This is
    the C++ parity of Java #1719 (enum_constant), Swift, and Scala.

    A namespace- or file-scope alias (`using X = ...;`, `typedef ... X;`) also
    gets a type node contained by the file, so a type reference to it lands on
    a sourced declaration instead of a sourceless stub. Returns False for it:
    the walk goes on, so a typedef'd struct body still gets its own node.
    C++ never populates namespace_stack, so the id is the one
    ensure_named_node looks up for a name declared in this file.
    qualify_fn, when given, records the alias's written qualified name
    (`Clock::duration` for `namespace Clock { using duration = ...; }`), so a
    qualified reference in another file can bind to it (#5219).
    """
    if node.type in ("alias_declaration", "type_definition"):
        line = node.start_point[0] + 1
        for alias_name in _cpp_alias_names(node, source):
            alias_nid = _make_id(stem, alias_name)
            # decl_node_fn may salt the id (#4854), so whether a node was minted
            # is read off seen_ids after the call, not tested on the unsalted id.
            known = len(seen_ids)
            if decl_node_fn is not None:
                alias_nid = decl_node_fn(alias_nid, alias_name, "alias",
                                         alias_name, line)
            else:
                add_node_fn(alias_nid, alias_name, line)
            if len(seen_ids) > known:
                add_edge_fn(file_nid, alias_nid, "contains", line)
            if qualify_fn is not None:
                qualify_fn(alias_nid, _cpp_qualified_name(node, alias_name, source))
        return False
    if node.type == "enumerator" and parent_class_nid:
        name_node = node.child_by_field_name("name")
        if name_node is None:
            name_node = next(
                (c for c in node.children if c.type == "identifier"), None
            )
        if name_node is None:
            return True
        member_name = _read_text(name_node, source)
        if member_name:
            line = node.start_point[0] + 1
            member_nid = _make_id(parent_class_nid, member_name)
            if member_nid not in seen_ids:
                add_node_fn(member_nid, member_name, line)
                add_edge_fn(parent_class_nid, member_nid, "case_of", line)
        return True
    return False

def _php_extra_walk(node, source: bytes, file_nid: str, stem: str, str_path: str,
                    nodes: list, edges: list, seen_ids: set, function_bodies: list,
                    parent_class_nid: str | None, add_node_fn, add_edge_fn) -> bool:
    """Emit a node per PHP 8.1 enum case with a case_of edge. Returns True if handled.

    A PHP `enum` is in class_types, so its type and methods are captured, but the
    cases (`case Hearts = 'H';`) nest in the `enum_declaration_list` body as
    `enum_case` nodes that nothing handled — they were dropped, leaving the enum a
    caseless leaf. Each case carries its name in a `name` field. Emit a node plus a
    `case_of` edge per case, the PHP parity of Java #1719 (enum_constant), Swift,
    Scala, and C++.
    """
    if node.type == "enum_case" and parent_class_nid:
        name_node = node.child_by_field_name("name")
        if name_node is None:
            name_node = next(
                (c for c in node.children if c.type == "name"), None
            )
        if name_node is None:
            return True
        case_name = _read_text(name_node, source)
        if case_name:
            line = node.start_point[0] + 1
            case_nid = _make_id(parent_class_nid, case_name)
            if case_nid not in seen_ids:
                add_node_fn(case_nid, case_name, line)
                add_edge_fn(parent_class_nid, case_nid, "case_of", line)
        return True
    return False


def _java_extra_walk(node, source: bytes, file_nid: str, stem: str, str_path: str,
                     nodes: list, edges: list, seen_ids: set, function_bodies: list,
                     parent_class_nid: str | None, add_node_fn, add_edge_fn,
                     walk_fn) -> bool:
    """Handle enum_constant for Java. Returns True if handled."""
    if node.type == "enum_constant" and parent_class_nid:
        name_node = node.child_by_field_name("name")
        if name_node is None:
            return True
        const_name = _read_text(name_node, source)
        line = node.start_point[0] + 1
        const_nid = _make_id(parent_class_nid, const_name)
        add_node_fn(const_nid, const_name, line)
        add_edge_fn(parent_class_nid, const_nid, "case_of", line)
        # Anonymous-body constants (`MONDAY { void greet(){} }`): descend so the
        # body's methods aren't dropped; const_nid attaches them to the constant.
        for child in node.children:
            if child.type == "class_body":
                for member in child.children:
                    walk_fn(member, parent_class_nid=const_nid)
        return True
    return False


def _kotlin_extra_walk(node, source: bytes, file_nid: str, stem: str, str_path: str,
                       nodes: list, edges: list, seen_ids: set, function_bodies: list,
                       parent_class_nid: str | None, add_node_fn, add_edge_fn,
                       walk_fn) -> bool:
    """Handle enum_entry for Kotlin. Returns True if handled (#1700 Kotlin half)."""
    if node.type == "enum_entry" and parent_class_nid:
        name_node = None
        for child in node.children:
            if child.type in ("simple_identifier", "identifier"):
                name_node = child
                break
        if name_node is None:
            return True
        const_name = _read_text(name_node, source)
        line = node.start_point[0] + 1
        const_nid = _make_id(parent_class_nid, const_name)
        add_node_fn(const_nid, const_name, line)
        add_edge_fn(parent_class_nid, const_nid, "case_of", line)
        for child in node.children:
            if child.type == "class_body":
                for member in child.children:
                    walk_fn(member, parent_class_nid=const_nid)
        return True
    return False


def _kotlin_package_name(root, source: bytes) -> str | None:
    """Dotted package FQN from the file's ``package_header``, or None.

    Grammar 1.1.0 puts the path in a ``qualified_identifier`` child; older
    forks use an ``identifier`` that spans the whole dotted text. Either way
    the node's text IS the FQN.
    """
    for child in root.children:
        if child.type != "package_header":
            continue
        for c in child.children:
            if c.type in ("qualified_identifier", "identifier"):
                pkg = _read_text(c, source).strip()
                return pkg or None
        return None
    return None


def _kotlin_nav_identifier_segments(nav, source: bytes) -> list[str] | None:
    """Flatten a Kotlin ``navigation_expression`` chain into its dotted
    identifier segments (``com.example.Foo.bar`` -> [com, example, Foo, bar]).

    Returns None when any segment is not a plain identifier — a receiver that
    is an expression, a call, ``this``, a string literal, etc. must never read
    as a qualified name (#2550). Older grammars with a different navigation
    shape also bail here, preserving their current behavior.
    """
    segments: list[str] = []
    node = nav
    while node is not None and node.type == "navigation_expression":
        named = [c for c in node.children if c.is_named]
        # Grammar 1.1.0 shape: <receiver> "." <identifier> (the dot is unnamed).
        if len(named) != 2:
            return None
        head, tail = named
        if tail.type not in ("simple_identifier", "identifier"):
            return None
        segments.append(_read_text(tail, source))
        node = head
    # The Kotlin grammar attaches the prefix in !Rule.ready() to Rule.
    # Leave postfix !! and an explicitly grouped (!value) receiver alone.
    if node is not None and node.type == "unary_expression":
        operator = node.child_by_field_name("operator")
        if operator is not None and operator.type == "!":
            node = node.child_by_field_name("argument")
    if node is None or node.type not in ("simple_identifier", "identifier"):
        return None
    segments.append(_read_text(node, source))
    segments.reverse()
    return segments


_KOTLIN_IDENTIFIERS = ("identifier", "simple_identifier", "type_identifier")


def _kotlin_receiver_call_parts(call, source: bytes) -> tuple[Node, list[str]] | None:
    """Return the receiver call and its name segments, or None for a non-call receiver."""
    while call is not None and call.type in ("parenthesized_expression", "unary_expression"):
        if call.type == "parenthesized_expression":
            call = next((c for c in call.named_children if not c.is_extra), None)
        else:
            operator = call.child_by_field_name("operator")
            if operator is None or operator.type != "!!":
                return None
            call = call.child_by_field_name("argument")
    if call is None or call.type != "call_expression":
        return None
    factory = next(iter(call.named_children), None)
    if factory is not None and factory.type == "navigation_expression":
        parts = factory.named_children
        if len(parts) == 2 and parts[0].type == "this_expression":
            factory = parts[1]
        else:
            return call, _kotlin_nav_identifier_segments(factory, source) or []
    if factory is not None and factory.type in _KOTLIN_IDENTIFIERS:
        return call, [_read_text(factory, source)]
    return call, []


def _kotlin_returns_this(body, owner_name: str, source: bytes) -> bool:
    """Recognize an inferred expression body returning the declaring instance."""
    if body.type != "function_body" or body.parent is None:
        return False
    parts = [c for c in body.children if not c.is_extra]
    if len(parts) != 2 or parts[0].type != "=" or parts[1].has_error:
        return False
    expr = parts[1]
    while expr.type == "parenthesized_expression":
        inner = [c for c in expr.named_children if not c.is_extra]
        if len(inner) != 1:
            return False
        expr = inner[0]
    # A label can name an outer instance, and an extension's plain this is its receiver.
    decl = body.parent
    return (expr.type == "this_expression" and _read_text(expr, source) in ("this", f"this@{owner_name}")
            and not any(c.type == "." for c in decl.children)
            and _kotlin_function_return_type_node(decl) is None)


def _kotlin_type_name(type_node, source: bytes) -> str | None:
    """Keep the written qualifier so `other.Title` cannot bind to a local alias `Title`."""
    if type_node is not None and type_node.type == "nullable_type":
        type_node = next((c for c in type_node.children if c.type == "user_type"), None)
    if type_node is None or type_node.type != "user_type":
        return None
    # Older grammars nest each dotted segment in a simple_user_type.
    parts = [c for c in type_node.children if c.type == "simple_user_type"] or [type_node]
    names = [_read_text(c, source) for part in parts for c in part.children if c.type in _KOTLIN_IDENTIFIERS]
    return ".".join(names) or None


def _kotlin_declared_type(decl, initializer, source: bytes) -> str:
    """The type a Kotlin binding declares, or `Name` for `= Name(...)`; "" when neither says."""
    for child in decl.children:
        name = _kotlin_type_name(child, source)
        if name:
            return name
    if initializer is not None and initializer.type == "call_expression" and initializer.children:
        callee = initializer.children[0]
        if callee.type in _KOTLIN_IDENTIFIERS:
            text = _read_text(callee, source)
            if text[:1].isupper():
                return text
    return ""


def _kotlin_binding_name(decl, source: bytes) -> str | None:
    return next((_read_text(c, source) for c in decl.children if c.type in _KOTLIN_IDENTIFIERS), None)


def _kotlin_variable_binding(decl, name: str, initializer, source: bytes) -> str | None:
    """Type of `name` if this (multi-)variable declaration binds it ("" if untyped), else None."""
    if decl.type == "variable_declaration" and _kotlin_binding_name(decl, source) == name:
        return _kotlin_declared_type(decl, initializer, source)
    if decl.type == "multi_variable_declaration" and any(
        _kotlin_binding_name(v, source) == name for v in decl.children if v.type == "variable_declaration"
    ):
        return ""
    return None


def _kotlin_property_binding(prop, name: str, source: bytes) -> str | None:
    named = [c for c in prop.children if c.is_named]
    for i, child in enumerate(named):
        initializer = named[i + 1] if i + 1 < len(named) else None
        bound = _kotlin_variable_binding(child, name, initializer, source)
        if bound is not None:
            return bound
    return None


def _kotlin_receiver_type(call, name: str, source: bytes, *, this_field: bool = False) -> str | None:
    """Member lookup uses the short type name, even for a qualified declaration."""
    binding = _kotlin_binding_type(call, name, source, this_field=this_field)
    return binding.rsplit(".", 1)[-1] if binding else binding


def _kotlin_binding_type(call, name: str, source: bytes, *, this_field: bool = False) -> str | None:
    """Declared type of receiver `name` at `call`, by Kotlin's lexical scoping.

    "" means a binding in scope hides the name but gives no type, None that
    nothing in this file binds it (an inherited or top-level property elsewhere).
    """
    node = call.parent
    while node is not None:
        t = node.type
        if not this_field:
            bound = None
            if t in ("function_declaration", "anonymous_function", "secondary_constructor"):
                for params in node.children:
                    for param in params.children if params.type == "function_value_parameters" else ():
                        if param.type == "parameter" and _kotlin_binding_name(param, source) == name:
                            bound = _kotlin_declared_type(param, None, source)
            elif t == "lambda_literal":
                params = next((c for c in node.children if c.type == "lambda_parameters"), None)
                if params is None:
                    bound = "" if name == "it" else None
                else:
                    for decl in params.children:
                        bound = _kotlin_variable_binding(decl, name, None, source) if bound is None else bound
            elif t == "for_statement":
                decl = next((c for c in node.children if c.is_named), None)
                if decl is not None:
                    bound = _kotlin_variable_binding(decl, name, None, source)
            elif t == "catch_block":
                if _kotlin_binding_name(node, source) == name:
                    bound = ""
            if bound is not None:
                return bound
            if t in ("block", "statements", "source_file", "lambda_literal"):
                # The nearest earlier declaration in this block wins.
                for stmt in node.children:
                    if stmt.start_byte >= call.start_byte:
                        break
                    if stmt.type == "property_declaration":
                        found = _kotlin_property_binding(stmt, name, source)
                        bound = found if found is not None else bound
                if bound is not None:
                    return bound
        if t == "class_body":
            # Members are visible from every method, whatever their order.
            for stmt in node.children:
                if stmt.type == "property_declaration":
                    bound = _kotlin_property_binding(stmt, name, source)
                    if bound is not None:
                        return bound
        elif t == "class_declaration":
            for ctor in node.children:
                for params in ctor.children if ctor.type == "primary_constructor" else ():
                    for param in params.children if params.type == "class_parameters" else ():
                        # Only a `val`/`var` parameter is a property a method can read.
                        if (param.type == "class_parameter"
                                and any(c.type in ("val", "var") for c in param.children)
                                and _kotlin_binding_name(param, source) == name):
                            return _kotlin_declared_type(param, None, source)
            if this_field:
                return None
        node = node.parent
    return None


def _kotlin_callback_type(call, name: str, source: bytes):
    """Find the nearest parameter named like the bare callee, including captured parameters."""
    scope = call.parent
    while scope is not None:
        if scope.type in ("function_declaration", "anonymous_function", "secondary_constructor"):
            params = next((c for c in scope.children if c.type == "function_value_parameters"), None)
            for param in params.children if params is not None else ():
                if param.type == "parameter" and _kotlin_binding_name(param, source) == name:
                    return next((c for c in param.children if c.type == "function_type"), None)
        scope = scope.parent
    return None


def _kotlin_alias_target(name: str, aliases: dict[str, str]) -> str | None:
    """Follow same-file type aliases, leaving cycles unresolved."""
    seen: set[str] = set()
    while name in aliases:
        if name in seen:
            return None
        seen.add(name)
        name = aliases[name]
    return name


def _kotlin_callback_inputs(
    call, name: str, source: bytes, local_types: dict[str, bool], aliases: dict[str, str],
) -> list[str] | None:
    """None rules out the callback. Otherwise return inputs to check against classes in other files.

    An empty list means the callback hides the method without needing a cross-file check.
    """
    fn = _kotlin_callback_type(call, name, source)
    if fn is None or any(c.type == "." for c in fn.children):
        return None
    slots = next((c for c in fn.children if c.type == "function_type_parameters"), None)
    parsed = _kotlin_call_args(call, source)
    if slots is None or parsed is None:
        return None
    args, trailing = parsed
    inputs = [c for c in slots.named_children if not c.is_extra]
    if len(args) + trailing != len(inputs):
        return None

    def input_type(name: str | None, scope) -> str | None:
        if not name or name in _kotlin_type_parameters_in_scope(scope, source):
            return None
        if name in aliases:
            return _kotlin_alias_target(name, aliases)
        short = name.removeprefix("kotlin.")
        return short if short in _KOTLIN_LITERAL_TYPES else name

    def is_lambda(expr) -> bool:
        # Unwrap labels and parentheses, but not a call that invokes the lambda.
        while expr is not None and expr.type in (
            "parenthesized_expression", "labeled_expression", "annotated_expression",
        ):
            expr = next((c for c in reversed(expr.named_children) if not c.is_extra), None)
        return expr is not None and expr.type == "lambda_literal"

    pending: list[str] = []
    for index, slot in enumerate(inputs):
        # A trailing lambda occupies a slot after the parenthesized arguments.
        keyword, expr = args[index] if index < len(args) else (None, None)
        # Function values take positional arguments. A different signature can
        # still select a real method, even when the names match.
        if keyword or expr == "*":
            return None
        expected = (_kotlin_declared_type(slot, None, source) if slot.type == "parameter"
                    else _kotlin_type_name(slot, source))
        expected = input_type(expected, fn)
        if not expected:
            continue
        if index >= len(args) or is_lambda(expr):
            # A Kotlin fun interface can accept a lambda through SAM conversion.
            if local_types.get(expected, False):
                continue
        else:
            literal = _kotlin_literal_type(expr, source)
            if literal:
                if expected in _KOTLIN_LITERAL_FITS[literal]:
                    continue
            elif getattr(expr, "type", None) in _KOTLIN_IDENTIFIERS:
                actual = input_type(_kotlin_binding_type(call, _read_text(expr, source), source), call)
                if actual not in _KOTLIN_LITERAL_TYPES or actual == expected:
                    continue
            else:
                continue
        if expected in _KOTLIN_LITERAL_TYPES or expected in local_types:
            return None
        # Only a known class rules out this argument. A type alias or a
        # supertype such as CharSequence might accept it.
        pending.append(expected)
    return pending


def _first_parse_error_line(root) -> int:
    """1-based line of the first ERROR/MISSING node under ``root`` (#2551).

    Descends the first erroring child at each level (document order), so it
    lands on the earliest error region. Some recoveries set ``has_error``
    without materializing an ERROR/MISSING child (zero-width recovery); the
    deepest still-erroring node's line is reported for those.
    """
    node = root
    while True:
        if node.type == "ERROR" or node.is_missing:
            return node.start_point[0] + 1
        child = next((c for c in node.children if c.has_error), None)
        if child is None:
            return node.start_point[0] + 1
        node = child


def _first_multiline_error_line(root) -> int:
    """1-based line of the first ERROR that spans more than one line.

    The #2551 warning gate selects on a multiline region (or a total loss), so
    that region is the actionable location. Earlier single-line recoveries can
    sit far above it: in a decorator-heavy TS file, `@(Link().toMany())` errors
    on line 14 but keeps every symbol, while the multiline chain on line 33 is
    the one the reader needs (#4711).
    """
    best = None
    stack = [root]
    while stack:
        n = stack.pop()
        if n.type == "ERROR" and n.end_point[0] > n.start_point[0]:
            if best is None or n.start_byte < best.start_byte:
                best = n
        stack.extend(c for c in n.children if c.has_error)
    if best is None:
        return _first_parse_error_line(root)
    return best.start_point[0] + 1


def _has_multiline_error(root) -> bool:
    """True if any materialized ERROR node spans more than one line (a
    recovery region large enough to plausibly drop symbols, vs a tiny
    single-line recovery that extracts completely)."""
    stack = [root]
    while stack:
        n = stack.pop()
        if n.type == "ERROR" and n.end_point[0] > n.start_point[0]:
            return True
        stack.extend(c for c in n.children if c.has_error)
    return False


def _csharp_bare_call_name(name_node, source: bytes) -> str:
    """The callee identifier of a C# call-site name node.

    A plain `identifier` reads as-is; a `generic_name` (`Get<int>`) reads its
    identifier child so the type-argument list never leaks into the callee
    name (#3406). Falls back to raw text for anything else.
    """
    if name_node.type == "generic_name":
        for child in name_node.children:
            if child.type == "identifier":
                return _read_text(child, source)
    return _read_text(name_node, source)


def _csharp_member_call_parts(fn_node):
    """``(name, receiver)`` nodes of a C# member call's ``function``, else None.

    `recv.M()` is a member_access_expression (`expression` + `name` fields).
    `recv?.M()` is the same call behind a null check: a
    conditional_access_expression whose `condition` is the receiver and whose
    member_binding_expression child carries the name. Reading both shapes here
    keeps `?.` on the receiver-typed path; the raw-text fallback split
    `_window?.Refresh` on the dot and recorded the receiver as `_window?`,
    which no receiver table types, so the call was dropped (#3797).
    """
    if fn_node is None:
        return None
    if fn_node.type == "member_access_expression":
        return fn_node.child_by_field_name("name"), fn_node.child_by_field_name("expression")
    if fn_node.type == "conditional_access_expression":
        for child in fn_node.named_children:
            if child.type == "member_binding_expression":
                return child.child_by_field_name("name"), fn_node.child_by_field_name("condition")
    return None


def _read_csharp_type_name(node, source: bytes) -> tuple[str, bool, str] | None:
    """Resolve a C# type name, whether it was qualified, and its qualifier prefix."""
    if node is None:
        return None
    if node.type in ("identifier", "predefined_type"):
        return (_read_text(node, source), False, "")
    if node.type == "qualified_name":
        prefix, _, tail = _read_text(node, source).rpartition(".")
        tail = tail.split("<", 1)[0]
        return (tail, True, prefix)
    if node.type == "generic_name":
        name_node = node.child_by_field_name("name")
        if name_node is not None:
            qualified = name_node.type == "qualified_name"
            prefix, _, tail = _read_text(name_node, source).rpartition(".")
            return (tail, qualified, prefix if qualified else "")
    for child in node.children:
        if not child.is_named:
            continue
        result = _read_csharp_type_name(child, source)
        if result:
            return result
    return None

def _ruby_new_class_name(node, source: bytes) -> str | None:
    """Return the constant ``K`` if ``node`` is a ``K.new(...)`` call, else None.

    ``A::B.new`` keeps its whole path, which the resolver matches as a path and
    never by its last segment. A dynamic receiver (``klass.new``) names no class.
    """
    if node is None or node.type != "call":
        return None
    recv = node.child_by_field_name("receiver")
    meth = node.child_by_field_name("method")
    if recv is None or meth is None:
        return None
    if _read_text(meth, source) != "new":
        return None
    return _ruby_const_full_name(recv, source) or None

def _ruby_is_own_class(recv, source: bytes) -> bool:
    """Whether ``recv`` is ``self.class`` written directly inside a class.

    In a module's method ``self.class`` is whatever class includes the module,
    never the module itself, so it names nothing in this file.
    """
    if recv.type != "call":
        return False
    obj, meth = recv.child_by_field_name("receiver"), recv.child_by_field_name("method")
    if obj is None or obj.type != "self" or meth is None or _read_text(meth, source) != "class":
        return False
    scope = recv.parent
    while scope is not None and scope.type not in ("class", "module"):
        scope = scope.parent
    return scope is not None and scope.type == "class"

def _python_class_ref(node, source: bytes) -> str | None:
    """The single class a Python annotation or constructor callee names, else None.

    ``Request``, ``httpx.Request``, ``"Request"``, ``Optional[Request]`` and
    ``Request | None`` all name ``Request``. A container (``list[Request]``), a
    union of two classes, or a lowercase callee (``make_client``,
    ``Client.from_url``) names no single class, so it stays untyped.
    """
    if node is None:
        return None
    kind = node.type
    if kind == "type":
        named = [c for c in node.children if c.is_named]
        return _python_class_ref(named[0], source) if len(named) == 1 else None
    if kind == "identifier":
        name = _read_text(node, source)
        return name if name[:1].isupper() else None
    if kind == "attribute":
        return _python_class_ref(node.child_by_field_name("attribute"), source)
    if kind == "string":
        name = _read_text(node, source).strip("\"'").split(".")[-1].strip()
        return name if name.isidentifier() and name[:1].isupper() else None
    if kind == "subscript":  # typing.Optional[X]
        value = node.child_by_field_name("value")
        subs = node.children_by_field_name("subscript")
        if value is not None and _read_text(value, source).split(".")[-1] == "Optional" and len(subs) == 1:
            return _python_class_ref(subs[0], source)
        return None
    if kind == "generic_type":  # Optional[X]
        named = [c for c in node.children if c.is_named]
        if (
            len(named) == 2
            and named[0].type == "identifier"
            and _read_text(named[0], source) == "Optional"
            and named[1].type == "type_parameter"
        ):
            inner = [c for c in named[1].children if c.is_named]
            return _python_class_ref(inner[0], source) if len(inner) == 1 else None
        return None
    if kind == "binary_operator":
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        if right is not None and right.type == "none":
            return _python_class_ref(left, source)
        if left is not None and left.type == "none":
            return _python_class_ref(right, source)
    return None

def _python_local_class_bindings(
    body_node, source: bytes, *, factory_bindings: dict[str, list[int]] | None = None,
) -> dict[str, str | None]:
    """Map ``name -> ClassName`` for the parameters and locals of one Python function.

    Typed from a class annotation on a parameter or local (``request: Request``,
    ``x: Client = ...``), a constructor call (``client = Client(...)``) or a
    context manager (``with Client(...) as client``). Same 100%-confidence
    contract as the Ruby table: the table is flow-insensitive, so a name bound
    to anything that is not one class -- an untyped parameter, a factory call, a
    loop target, a second class, tuple unpacking, a lambda parameter, a ``match``
    capture, an import -- maps to ``None`` for the whole function and is never
    resolved. Nested functions are their own caller and are not entered. Calls
    inside a lambda or a nested class body are attributed to this function, so
    every name those bind is poisoned rather than typed.
    """
    # A member-call result is not a known class in this file. Keep only its exact
    # AST call span for the corpus resolver; the same poison rules apply to it.
    bindings: dict[str, str | tuple[int, int] | None] = {}
    poison_only = False

    def bind(name: str, cls: str | tuple[int, int] | None) -> None:
        if poison_only or cls is None or bindings.get(name, cls) != cls:
            bindings[name] = None
        elif name not in bindings:
            bindings[name] = cls

    def poison(target) -> None:
        names: set[str] = set()
        _python_collect_assignment_targets(target, source, names)
        for name in names:
            bindings[name] = None

    def poison_identifiers(node) -> None:
        stack = [node]
        while stack:
            cur = stack.pop()
            if cur.type == "identifier":
                bindings[_read_text(cur, source)] = None
            stack.extend(cur.children)

    func = body_node.parent
    params = func.child_by_field_name("parameters") if func is not None and func.type == "function_definition" else None
    for name in _python_param_names(params, source):
        bindings[name] = None  # an untyped parameter: unknown, and a later assignment must not type it
    if params is not None:
        for child in params.children:
            if child.type in ("typed_parameter", "typed_default_parameter"):
                name_n = child.child_by_field_name("name") or next(
                    (c for c in child.children if c.type == "identifier"), None
                )
                if name_n is not None:
                    name = _read_text(name_n, source)
                    bindings.pop(name, None)
                    bind(name, _python_class_ref(child.child_by_field_name("type"), source))

    def visit(n) -> None:
        nonlocal poison_only
        for child in n.children:
            if child.type == "function_definition":
                # Its own caller, but `nonlocal c` inside it can rebind this function's `c`.
                stack = [child]
                while stack:
                    cur = stack.pop()
                    if cur.type == "nonlocal_statement":
                        poison_identifiers(cur)
                    stack.extend(cur.children)
                continue
            if child.type in ("lambda", "class_definition"):
                # Their own scope, but their calls are still this function's: a name
                # they bind (`lambda c: c.send()`, `class K: c = Cache()`) must not
                # keep the outer type, and must not gain one either.
                params = child.child_by_field_name("parameters")
                if child.type == "lambda" and params is not None:
                    poison_identifiers(params)
                outer, poison_only = poison_only, True
                visit(child)
                poison_only = outer
                continue
            if child.type in ("case_pattern", "import_statement", "import_from_statement"):
                poison_identifiers(child)  # `case c:` / `import c` rebind the name
                continue
            if child.type == "assignment":
                left = child.child_by_field_name("left")
                if left is not None and left.type == "identifier":
                    name = _read_text(left, source)
                    annotation = child.child_by_field_name("type")
                    right = child.child_by_field_name("right")
                    if annotation is not None:
                        bind(name, _python_class_ref(annotation, source))
                    elif right is not None and right.type == "call":
                        fn = right.child_by_field_name("function")
                        cls = _python_class_ref(fn, source)
                        if cls is None and factory_bindings is not None and fn is not None and fn.type == "attribute":
                            bind(name, (right.start_byte, right.end_byte))
                        else:
                            bind(name, cls)
                    else:
                        bindings[name] = None
                else:
                    poison(left)
            elif child.type == "augmented_assignment":
                poison(child.child_by_field_name("left"))
            elif child.type == "as_pattern":
                alias = child.child_by_field_name("alias")
                target = next((c for c in alias.children if c.type == "identifier"), None) if alias is not None else None
                value = next((c for c in child.children if c.is_named), None)
                if target is not None:
                    name = _read_text(target, source)
                    if child.parent is not None and child.parent.type == "with_item" and value is not None and value.type == "call":
                        bind(name, _python_class_ref(value.child_by_field_name("function"), source))
                    else:
                        bindings[name] = None  # `except E as e`, other patterns: not a constructor result
                elif alias is not None:
                    poison_identifiers(alias)  # `with A() as (x, y)`
            elif child.type in ("for_statement", "for_in_clause"):
                poison(child.child_by_field_name("left"))
            elif child.type == "named_expression":
                poison(child.child_by_field_name("name"))
            elif child.type in ("global_statement", "nonlocal_statement"):
                for c in child.children:
                    if c.type == "identifier":
                        bindings[_read_text(c, source)] = None
            visit(child)

    visit(body_node)
    if factory_bindings is not None:
        factory_bindings.update({name: list(value) for name, value in bindings.items()
                                 if isinstance(value, tuple)})
    return {name: value if isinstance(value, str) else None for name, value in bindings.items()}

def _ruby_local_class_bindings(body_node, source: bytes) -> dict[str, str | None]:
    """Map ``local_var -> ClassName`` for ``var = ClassName.new`` within one Ruby
    method body, not descending into nested method definitions.

    100%-confidence contract: a variable assigned more than once, or to anything
    other than a single ``Constant.new``, maps to ``None`` (ambiguous) so callers
    never resolve it. Only the certain single-binding case carries a type.
    """
    bindings: dict[str, str | None] = {}
    boundary = {"method", "singleton_method"}

    def visit(n) -> None:
        for child in n.children:
            if child.type in boundary:
                continue  # nested method has its own scope
            if child.type == "assignment":
                left = child.child_by_field_name("left")
                right = child.child_by_field_name("right")
                if left is not None and left.type == "identifier":
                    var = _read_text(left, source)
                    cls = _ruby_new_class_name(right, source) if right is not None else None
                    if cls is None:
                        # assigned to something we can't type: poison if it was typed
                        if var in bindings:
                            bindings[var] = None
                    elif var in bindings:
                        if bindings[var] != cls:
                            bindings[var] = None  # reassigned to a different class
                    else:
                        bindings[var] = cls
            visit(child)

    visit(body_node)
    return bindings


def _ruby_local_names(body_node, source: bytes) -> frozenset[str]:
    """Collect every name bound as a local variable or parameter in one Ruby
    method body (the method's own parameters plus in-body assignments, block
    parameters, ``for`` variables and ``rescue`` captures).

    A paren-less ``identifier`` in Ruby is a method call on ``self`` (``build``)
    *unless* a local of that name is in scope — the exact rule Ruby's own parser
    uses to tell ``build`` (a send) from ``x`` (a variable read). The call-walk
    uses this set to make that distinction; see the bare-self-send branch there.

    Deliberately over-inclusive and does not descend into nested ``def`` bodies
    (which open their own scope): a missed binding only suppresses a candidate
    call (fail-closed), it never invents a wrong edge.
    """
    names: set[str] = set()
    boundary = {"method", "singleton_method"}
    param_lists = {
        "method_parameters",
        "block_parameters",
        "lambda_parameters",
        "bare_parameters",
    }
    param_wrappers = {
        "optional_parameter",
        "splat_parameter",
        "hash_splat_parameter",
        "keyword_parameter",
        "block_parameter",
        "destructured_parameter",
        "forward_parameter",
    }

    def _first_identifier(n):
        if n.type == "identifier":
            return n
        for c in n.children:
            found = _first_identifier(c)
            if found is not None:
                return found
        return None

    def _add_params(param_list) -> None:
        for child in param_list.children:
            if child.type == "identifier":
                names.add(_read_text(child, source))
            elif child.type in param_wrappers:
                ident = _first_identifier(child)
                if ident is not None:
                    names.add(_read_text(ident, source))

    def _add_targets(n) -> None:
        # Identifiers reachable as assignment targets (`a, b = …`, destructuring)
        # without descending into a value expression on the right.
        if n.type == "identifier":
            names.add(_read_text(n, source))
            return
        for c in n.children:
            _add_targets(c)

    # Parameters live on the enclosing method/block node, not inside the body.
    parent = body_node.parent
    if parent is not None:
        for child in parent.children:
            if child.type in param_lists:
                _add_params(child)

    def visit(n) -> None:
        for child in n.children:
            if child.type in boundary:
                continue  # nested method opens its own local scope
            if child.type in ("assignment", "operator_assignment"):
                left = child.child_by_field_name("left")
                if left is not None:
                    if left.type == "identifier":
                        names.add(_read_text(left, source))
                    else:
                        # `a, b = …` / `(a, b) = …`; `obj.attr = …` contributes no
                        # local and _add_targets simply finds no bare target there.
                        if left.type not in ("call", "element_reference"):
                            _add_targets(left)
            elif child.type in param_lists:
                _add_params(child)
            elif child.type == "exception_variable":
                ident = _first_identifier(child)
                if ident is not None:
                    names.add(_read_text(ident, source))
            elif child.type == "for":
                for sub in child.children:
                    if sub.type == "identifier":
                        names.add(_read_text(sub, source))
                    elif sub.type == "left_assignment_list":
                        _add_targets(sub)
            visit(child)

    visit(body_node)
    return frozenset(names)


def _ruby_const_last_name(node, source: bytes) -> str:
    """Last constant of a ``constant`` or ``scope_resolution`` (``A::B::C`` -> ``C``)."""
    if node is None:
        return ""
    if node.type == "constant":
        return _read_text(node, source)
    if node.type == "scope_resolution":
        consts = [c for c in node.children if c.type == "constant"]
        if consts:
            return _read_text(consts[-1], source)
    return ""

def _ruby_const_full_name(node, source: bytes) -> str:
    """Full constant path of a ``constant`` or ``scope_resolution`` (``A::B::C`` kept whole)."""
    if node is None or node.type not in ("constant", "scope_resolution"):
        return ""
    return _read_text(node, source).strip()


_RUBY_LOOKUP_MUTATORS = frozenset(
    {
        "alias_method",
        "attr",
        "attr_accessor",
        "attr_reader",
        "attr_writer",
        "define_method",
        "define_singleton_method",
        "include",
        "extend",
        "module_function",
        "prepend",
        "refine",
        "remove_method",
        "undef_method",
        "using",
    }
)

_RUBY_EXTERNAL_OWNER_MUTATORS = _RUBY_LOOKUP_MUTATORS | frozenset(
    {"class_eval", "class_exec", "module_eval", "module_exec"}
)


def _ruby_body_has_lookup_barrier(body_node, source: bytes) -> bool:
    """Whether a lexical body can alter Ruby method lookup dynamically."""
    method_scopes = {"method", "singleton_method"}

    def visit(node, *, direct: bool = False) -> bool:
        for child in node.children:
            if child.type in {"class", "module"}:
                continue
            if child.type == "singleton_class":
                if not direct:
                    return True
                continue
            if child.type in method_scopes:
                # A normal direct method declaration is modelled explicitly.
                # A conditional/nested declaration is not guaranteed to exist.
                if not direct:
                    return True
                continue
            if child.type in {"alias", "undef"}:
                return True
            if child.type == "call":
                receiver = child.child_by_field_name("receiver")
                method = child.child_by_field_name("method")
                if (
                    (receiver is None or _read_text(receiver, source) == "self")
                    and method is not None
                    and _read_text(method, source) in _RUBY_LOOKUP_MUTATORS
                ):
                    return True
            if visit(child):
                return True
        return False

    return visit(body_node, direct=True)


def _ruby_file_has_refinement_barrier(root_node, source: bytes) -> bool:
    """Whether any lexical scope in a file activates or defines a refinement.

    ``using`` affects method lookup for definitions in its lexical scope, while
    ``refine`` can hide method bodies behind a dynamic lookup layer.  The
    extractor does not model that lexical activation precisely, so inherited
    implicit-self promotion fails closed for the whole file.
    """

    def visit(node) -> bool:
        if node.type == "call":
            method = node.child_by_field_name("method")
            if method is not None and _read_text(method, source) in {"refine", "using"}:
                return True
        return any(visit(child) for child in node.children)

    return visit(root_node)


def _ruby_external_method_owners(root_node, source: bytes) -> list[str]:
    """Return explicit constant owners modified outside their class body."""
    owners: set[str] = set()

    def constant_refs(node) -> set[str]:
        if node.type in {"constant", "scope_resolution"}:
            raw = _ruby_const_full_name(node, source)
            return {raw} if raw else set()
        if node.type not in {
            "left_assignment_list",
            "parenthesized_statements",
            "splat_argument",
        }:
            # Attribute/index writes such as `Namespace.config = value`
            # contain a constant receiver but do not rebind that constant.
            return set()
        refs: set[str] = set()
        for child in node.children:
            if child.is_named:
                refs.update(constant_refs(child))
        return refs

    def alias_rhs_refs(node, *, allow_array: bool = False) -> set[str]:
        if node.type in {"constant", "scope_resolution"}:
            raw = _ruby_const_full_name(node, source)
            return {raw} if raw else set()
        if node.type in {
            "parenthesized_statements",
            "right_assignment_list",
        } or (allow_array and node.type == "array"):
            refs: set[str] = set()
            for child in node.children:
                if child.is_named:
                    refs.update(alias_rhs_refs(child, allow_array=allow_array))
            return refs
        return set()

    def prefix_marker(raw: str) -> str:
        return f"{raw}::*"

    def visit(node) -> None:
        if node.type in {"assignment", "operator_assignment"}:
            left = node.child_by_field_name("left")
            lhs_refs = constant_refs(left) if left is not None else set()
            if lhs_refs:
                # Any write can change which superclass a constant reference
                # denotes, including dynamic RHS and multiple assignment.
                owners.update(prefix_marker(raw) for raw in lhs_refs)
            right = node.child_by_field_name("right")
            if node.type == "assignment" and lhs_refs and right is not None:
                # Treat both ends of a potential constant alias as unsafe.  A
                # later mutation through the alias affects descendant owners
                # too.  Only direct/parenthesized constant RHS forms qualify;
                # ordinary values containing constant references do not.
                owners.update(
                    prefix_marker(raw)
                    for raw in alias_rhs_refs(
                        right,
                        allow_array=left is not None
                        and left.type == "left_assignment_list",
                    )
                )
        if node.type in {"class", "module"}:
            name = node.child_by_field_name("name")
            if name is not None and name.type == "scope_resolution":
                raw = _ruby_const_full_name(name, source)
                if raw:
                    # Compact declarations resolve a constant path rather than
                    # introducing every segment lexically.  Until that lookup
                    # is modelled, guard every matching real owner.
                    owners.add(raw)
        if node.type == "singleton_method":
            owner = node.child_by_field_name("object")
            if owner is not None and _read_text(owner, source) != "self":
                raw = _ruby_const_full_name(owner, source)
                if raw:
                    owners.add(raw)
            return
        if node.type == "singleton_class":
            owner = node.child_by_field_name("value")
            if owner is not None and _read_text(owner, source) != "self":
                raw = _ruby_const_full_name(owner, source)
                if raw:
                    owners.add(raw)
        if node.type == "call":
            receiver = node.child_by_field_name("receiver")
            method = node.child_by_field_name("method")
            if (
                receiver is not None
                and receiver.type in {"constant", "scope_resolution"}
                and method is not None
                and _read_text(method, source) in _RUBY_EXTERNAL_OWNER_MUTATORS
            ):
                raw = _ruby_const_full_name(receiver, source)
                if raw:
                    owners.add(raw)
        if node.type == "method":
            return
        for child in node.children:
            visit(child)

    visit(root_node)
    return sorted(owners)

_RUBY_CLASS_FACTORIES = frozenset({("Struct", "new"), ("Class", "new"), ("Data", "define")})

def _ruby_extra_walk(node, source: bytes, file_nid: str, stem: str, str_path: str,
                     nodes: list, edges: list, seen_ids: set, function_bodies: list,
                     parent_class_nid: str | None, add_node, add_edge, walk,
                     callable_def_nids: set, callable_class_nids: set,
                     ruby_namespace: list, ruby_lexical_scopes: list) -> bool:
    """Ruby: a constant assignment whose RHS is ``Struct.new(...)``,
    ``Class.new(Super)`` or ``Data.define(...)`` defines a class named after the
    constant (#1640). Synthesize the class node, attach block-defined methods via
    ``method`` (by recursing the block with the new node as parent), and emit an
    ``inherits`` edge for ``Class.new(Super)``. Returns True if handled.
    """
    if node.type != "assignment":
        return False
    left = node.child_by_field_name("left")
    right = node.child_by_field_name("right")
    if left is None or right is None or left.type != "constant" or right.type != "call":
        return False
    recv = right.child_by_field_name("receiver")
    meth = right.child_by_field_name("method")
    if recv is None or meth is None or recv.type != "constant":
        return False
    if (_read_text(recv, source), _read_text(meth, source)) not in _RUBY_CLASS_FACTORIES:
        return False

    const_name = _read_text(left, source)
    if not const_name:
        return False
    # Qualify the factory-defined const against the enclosing scope, mirroring
    # the generic class branch (#2302): `module Billing; Invoice = Struct.new`
    # labels `Billing::Invoice`.
    const_segments = const_name.split("::")
    const_name = "::".join(ruby_namespace + const_segments)
    line = node.start_point[0] + 1
    class_nid = _make_id(stem, const_name)
    # Class factories can install methods through block/runtime behavior that
    # the narrow inherited-call proof does not model.
    add_node(
        class_nid,
        const_name,
        line,
        metadata={"ruby_lookup_unsafe": True},
    )
    callable_def_nids.add(class_nid)  # a class is callable (its constructor)
    callable_class_nids.add(class_nid)  # ...but only via its constructor (#2137)
    # Mirror the generic class branch: containment always hangs off the file node.
    add_edge(file_nid, class_nid, "contains", line)

    # `Class.new(Super)` — the first positional constant argument is the superclass.
    if _read_text(recv, source) == "Class":
        args = next((c for c in right.children if c.type == "argument_list"), None)
        if args is not None:
            for arg in args.children:
                if arg.type in ("constant", "scope_resolution"):
                    base = _ruby_const_last_name(arg, source)
                    raw_base = _ruby_const_full_name(arg, source)
                    if base:
                        base_nid = _make_id(stem, base)
                        if base_nid not in seen_ids:
                            base_nid = _make_id(base)
                            if base_nid not in seen_ids:
                                # origin_file lets _disambiguate_colliding_node_ids
                                # tell this file's unresolved reference apart from
                                # another file's same-named one, instead of every
                                # file's stub collapsing onto one shared bare id
                                # (see ensure_named_node(), which sets the same
                                # field for this exact reason).
                                nodes.append({
                                    "id": base_nid, "label": base,
                                    "file_type": "code", "source_file": "",
                                    "source_location": "", "origin_file": str_path,
                                })
                                seen_ids.add(base_nid)
                        add_edge(
                            class_nid,
                            base_nid,
                            "inherits",
                            line,
                            metadata={
                                "ruby_superclass_ref": raw_base,
                                "ruby_lexical_scopes": list(
                                    reversed(ruby_lexical_scopes)
                                ),
                            },
                        )
                    break

    # Recurse the do/brace block so block-defined methods attach to the class.
    # The block wraps its statements in a `body_statement` (like a class body);
    # descend into it so the method handler sees parent_class_nid — otherwise the
    # default recurse resets the parent to None and the method hangs off the file
    # with a dot-less label.
    block = next((c for c in right.children if c.type in ("do_block", "block")), None)
    if block is not None:
        body = next((c for c in block.children if c.type == "body_statement"), block)
        ruby_namespace.extend(const_segments)
        ruby_lexical_scopes.append(const_name)
        try:
            for child in body.children:
                walk(child, parent_class_nid=class_nid)
        finally:
            ruby_lexical_scopes.pop()
            del ruby_namespace[-len(const_segments):]
    return True


def _lua_is_require_call(node, source: bytes) -> bool:
    """True if a Lua `function_call` node invokes `require`, parenthesized or not."""
    name_node = node.child_by_field_name("name")
    if name_node is None or name_node.type != "identifier":
        return False
    return _read_text(name_node, source) == "require"

_PHP_ROUTING_VERBS = frozenset({"get", "post", "put", "patch", "delete", "options", "any", "match", "map"})

# PHP language constructs that are written like functions. `empty($x)`,
# `isset($a)`, `eval($s)` and `die($m)` parse as an ordinary
# function_call_expression, so the bare-name lookup bound them to any method
# that shares the name: since PHP 7 a reserved word is a legal method name
# (`public function empty()`), while no function can ever be declared under
# one. Every `empty($x)` in a corpus became an edge into that method, EXTRACTED
# in the same file and INFERRED across files through the case-insensitive fold
# (#3830).
#
# Same policy as _LANGUAGE_BUILTIN_GLOBALS: language-local, bare calls only
# (`$bag->empty()` is a member call and still resolves), and the manual's whole
# list of call-shaped keywords rather than the subset the pinned grammar emits
# as calls today (`unset`, `exit`, `list` and `array` get their own node types).
_PHP_LANGUAGE_CONSTRUCTS = frozenset({
    "array", "die", "empty", "eval", "exit", "isset", "list", "unset",
})

# Calls that are handed a closure but only look at it, never run it (#6080).
_PHP_CLOSURE_INSPECTORS = _PHP_LANGUAGE_CONSTRUCTS | frozenset({
    "get_class", "gettype", "get_debug_type", "is_callable", "is_null", "is_object",
    "print_r", "spl_object_hash", "spl_object_id", "var_dump", "var_export",
})


_PHP_CLASS_LIKE_TYPES = ("class_declaration", "anonymous_class", "trait_declaration",
                         "interface_declaration", "enum_declaration")


def _php_unwrap(node):
    """``(node, parent)`` with the parentheses around ``node`` climbed out of."""
    child, parent = node, node.parent
    while parent is not None and parent.type == "parenthesized_expression":
        child, parent = parent, parent.parent
    return child, parent


def _php_closure_class_names(node, src: bytes) -> frozenset[str]:
    """Lowercased names, as written, that mean PHP's ``\\Closure`` where
    ``node`` sits (#6080): ``\\closure`` always; bare ``closure`` in the global
    namespace (inside a named one it names ``<namespace>\\Closure``) or once
    ``use Closure;`` imports it there; and every alias from ``use Closure as C;``.
    Only the namespace ``node`` is in counts: a braced block, or the statements
    after a ``namespace X;`` up to the next one."""
    block = node.parent
    while block is not None and not (
            block.type == "namespace_definition" and block.child_by_field_name("body") is not None):
        block = block.parent
    if block is not None:
        namespaced = block.child_by_field_name("name") is not None
        body = block.child_by_field_name("body")
        statements = list(body.named_children) if body is not None else []
    else:
        root = node
        while root.parent is not None:
            root = root.parent
        current, statements, found = None, [], False
        for statement in root.named_children:
            if statement.type == "namespace_definition" and statement.child_by_field_name("body") is None:
                if found:
                    break
                current, statements = statement, []
                continue
            statements.append(statement)
            found = found or statement.start_byte <= node.start_byte < statement.end_byte
        namespaced = current is not None and current.child_by_field_name("name") is not None
    names = {"\\closure"} if namespaced else {"\\closure", "closure"}
    for statement in statements:
        if statement.type != "namespace_use_declaration":
            continue
        # `use function`/`use const` import no class, and a group's clauses
        # (`use Foo\{Closure}`) are relative to its prefix.
        for clause in statement.named_children:
            if clause.type != "namespace_use_clause" or any(
                    c.type in ("function", "const") for c in clause.children):
                continue
            parts = [c for c in clause.named_children if c.type in ("name", "qualified_name")]
            if parts and _read_text(parts[0], src).lstrip("\\").lower() == "closure":
                names.add(_read_text(parts[-1], src).lower() if len(parts) == 2 else "closure")
    return frozenset(names)


def _php_closure_use(value_node, src: bytes) -> str:
    """What one use of a closure value (the closure itself, or a variable that
    holds it) does with it (#6080). See ``_php_closure_rebinding``.

    ``"this"``/``"scope"``: rebinds it (a kept ``bindTo``/``Closure::bind`` copy,
    ``->call()``, ``macro()``); ``"copy"``: a rebound copy nobody keeps;
    ``"runs"``: runs or hands on the closure itself (called, ``->__invoke()``,
    passed to another call, returned, stored in a property); ``"inspect"``: only
    looks at it; ``"assign"``: is the right side of a plain ``$v = ...``;
    ``"reassign"``: is the variable a plain ``$v = ...`` replaces; ``"unknown"``:
    anything else, which may hand it on unseen.
    """
    child, parent = _php_unwrap(value_node)
    if parent is None:
        return "unknown"

    def arguments_of(call) -> list:
        args = call.child_by_field_name("arguments")
        return [c for c in args.named_children if c.type in ("argument", "variadic_placeholder")] \
            if args is not None else []

    def plain(args: list) -> bool:
        # Only positional arguments can be matched up: not named, not spread.
        return all(a.type == "argument" and a.child_by_field_name("name") is None
                   and not any(c.type == "variadic_unpacking" for c in a.named_children) for a in args)

    def keeps_class(call, args: list, position: int) -> bool:
        # The scope argument at POSITION keeps the closure's class: left out,
        # 'static', `self::class`, `__CLASS__` or the enclosing class's own
        # `Name::class`. Anything else (another class, an object, or null,
        # which clears it) may change it.
        if len(args) <= position:
            return True
        value = args[position].named_children
        if len(value) != 1:
            return False
        node = value[0]
        text = _read_text(node, src)
        if node.type in ("string", "encapsed_string"):
            return text[1:-1] == "static"
        if node.type == "name":
            return text.lower() == "__class__"
        if node.type != "class_constant_access_expression" or not text.lower().endswith("::class"):
            return False
        named = text[: -len("::class")].strip().lower()
        if named == "self":
            return True
        owner = call.parent
        while owner is not None and owner.type not in _PHP_CLASS_LIKE_TYPES:
            owner = owner.parent
        owner_name = owner.child_by_field_name("name") if owner is not None else None
        return owner_name is not None and named == _read_text(owner_name, src).lower()

    def discarded(call) -> bool:
        # `bindTo()` and `bind()` return a rebound copy and leave the closure
        # itself as it was: a copy nobody keeps never runs.
        statement = _php_unwrap(call)[1]
        return statement is not None and statement.type == "expression_statement"

    kind = parent.type
    if kind in ("member_call_expression", "nullsafe_member_call_expression"):
        receiver, name_node = parent.child_by_field_name("object"), parent.child_by_field_name("name")
        if receiver is not None and receiver.id == child.id and name_node is not None:
            name = _read_text(name_node, src).lower()
            args = arguments_of(parent)
            if name == "call":
                return "scope"
            if name == "__invoke":
                return "runs"
            if name == "bindto":
                if not plain(args):
                    return "scope"
                if discarded(parent):
                    return "copy"
                return "this" if keeps_class(parent, args, 1) else "scope"
        return "unknown"
    if kind == "function_call_expression":
        function = parent.child_by_field_name("function")
        if function is not None and function.id == child.id:
            # `$fn(...)` makes a new closure from it rather than running it.
            return "unknown" if any(a.type == "variadic_placeholder" for a in arguments_of(parent)) else "runs"
        return "unknown"
    if kind == "argument" and parent.parent is not None and parent.parent.type == "arguments":
        call = parent.parent.parent
        if call is None or call.type not in ("function_call_expression", "member_call_expression",
                                             "nullsafe_member_call_expression", "scoped_call_expression"):
            return "unknown"
        name_node = call.child_by_field_name("function" if call.type == "function_call_expression" else "name")
        name = _read_text(name_node, src).lstrip("\\").lower() if name_node is not None else ""
        if name == "macro":
            # Laravel's `Macroable::macro` binds the closure to the macro's
            # class; the receiver is usually outside the corpus, so every call
            # named `macro` counts.
            return "scope"
        scope = call.child_by_field_name("scope") if call.type == "scoped_call_expression" else None
        if scope is not None and _read_text(scope, src).lower() in _php_closure_class_names(call, src):
            args = arguments_of(call)
            if name != "bind" or not plain(args) or args[0].id != parent.id:
                return "unknown"  # `Closure::fromCallable(fn)`, named or spread arguments
            if discarded(call):
                return "copy"
            return "this" if keeps_class(call, args, 2) else "scope"
        return "inspect" if name in _PHP_CLOSURE_INSPECTORS else "runs"
    if kind in ("return_statement", "yield_expression"):
        return "runs"
    if kind == "arrow_function" and parent.child_by_field_name("body") is not None \
            and parent.child_by_field_name("body").id == child.id:
        return "runs"
    if kind in ("expression_statement", "anonymous_function_use_clause", "simple_parameter"):
        return "inspect"
    if kind == "unary_op_expression":
        return "inspect"
    if kind == "binary_expression":
        operator = parent.child_by_field_name("operator")
        op = _read_text(operator, src).lower() if operator is not None else ""
        return "inspect" if op in ("===", "!==", "==", "!=", "<>", "instanceof") else "unknown"
    if kind == "assignment_expression":
        left, right = parent.child_by_field_name("left"), parent.child_by_field_name("right")
        if left is not None and left.id == child.id:
            return "reassign" if child.type == "variable_name" else "unknown"
        if right is not None and right.id == child.id and left is not None:
            if left.type == "variable_name":
                statement = _php_unwrap(parent)[1]
                return "assign" if statement is not None and statement.type == "expression_statement" else "unknown"
            if left.type in ("member_access_expression", "nullsafe_member_access_expression",
                             "scoped_property_access_expression"):
                return "runs"  # stored in a property: followed no further
        return "unknown"
    return "unknown"


def _php_variable_index(body, src: bytes, cache: dict) -> dict:
    """Every ``$name`` in ``body`` (a callable or the file), by name, with the
    nested closures it sits in. Nested functions and classes have their own
    variables and are left out. Built once per body (#6080)."""
    index = cache.get(("vars", body.id))
    if index is None:
        index = {}
        pending: list[tuple] = [(body, ())]
        while pending:
            node, chain = pending.pop()
            if node.id != body.id:
                if node.type in ("anonymous_function", "arrow_function"):
                    chain = (*chain, node)
                elif node.type in ("method_declaration", "function_definition") or node.type in _PHP_CLASS_LIKE_TYPES:
                    continue
            if node.type == "variable_name":
                index.setdefault(_read_text(node, src), []).append((node, chain))
            pending.extend((c, chain) for c in node.children)
        cache[("vars", body.id)] = index
    return index


def _php_shares_variable(callable_node, variable: str, src: bytes, cache: dict) -> bool:
    """Does a nested closure see the outer ``variable``? Not through a parameter
    of that name; an anonymous function only through ``use ($fn)``; an arrow
    function captures it."""
    key = ("shares", callable_node.id, variable)
    if key not in cache:
        params = callable_node.child_by_field_name("parameters")
        shadowed = any(
            p.child_by_field_name("name") is not None
            and _read_text(p.child_by_field_name("name"), src) == variable
            for p in (params.named_children if params is not None else ()))
        if shadowed:
            cache[key] = False
        elif callable_node.type == "arrow_function":
            cache[key] = True
        else:
            clause = next((c for c in callable_node.children if c.type == "anonymous_function_use_clause"), None)
            cache[key] = clause is not None and any(
                c.type in ("variable_name", "by_ref") and _read_text(c, src).lstrip("&").strip() == variable
                for c in clause.named_children)
    return cache[key]


def _php_closure_rebinding(closure_node, src: bytes, cache: dict | None = None) -> str | None:
    """How a closure is rebound before it runs (#6080), or None.

    ``"this"``: only its object changes, so ``$this`` and ``static::`` are no
    longer the enclosing class's while ``self::`` and ``parent::`` still are:
    ``(fn)->bindTo($obj)`` and ``Closure::bind(fn, $obj)``, whose scope argument
    defaults to 'static', keeping the current class.

    ``"scope"``: its class scope may change too, so none of them is known:
    ``bindTo``/``Closure::bind`` given another scope, ``(fn)->call($obj)``
    (which runs it in ``$obj``'s class), any ``macro(...)`` call, and any use
    this cannot follow (the closure in an array, a ternary, a destructuring,
    or a variable copied, captured by reference or handed on in an unknown
    way). That fails closed: no edge rather than a possibly wrong one.

    A closure stored in a plain local variable (``$fn = function () {...};``)
    is followed through every use of that variable in the same callable,
    nested closures that share it included, and the strongest rebinding wins.
    ``bindTo()`` and ``bind()`` make a copy, so if the variable is never
    assigned again and the original visibly still runs as well (``$fn()``,
    ``$fn->__invoke()``, handed to another call, or returned), its own calls
    are real and it counts as not rebound.
    """
    cache = {} if cache is None else cache
    use = _php_closure_use(closure_node, src)
    if use in ("this", "scope"):
        return use
    if use == "unknown":
        return "scope"
    if use != "assign":
        return None
    assignment = _php_unwrap(closure_node)[1]
    left = assignment.child_by_field_name("left") if assignment is not None else None
    if assignment is None or left is None:
        return "scope"
    variable = _read_text(left, src)
    body = assignment.parent
    while body is not None and body.type not in _PHP_CALLABLE_TYPES and body.type != "program":
        body = body.parent
    if body is None:
        return "scope"
    if body.type == "anonymous_function":
        # Captured by reference from outside (`use (&$fn)`): set here, used there.
        clause = next((c for c in body.children if c.type == "anonymous_function_use_clause"), None)
        if clause is not None and any(c.type == "by_ref" and _read_text(c, src).lstrip("&").strip() == variable
                                      for c in clause.named_children):
            return "scope"
    kind: str | None = None
    runs = reassigned = False
    for occurrence, chain in _php_variable_index(body, src, cache).get(variable, ()):
        if occurrence.id == left.id:
            continue
        if not all(_php_shares_variable(nested, variable, src, cache) for nested in chain):
            continue
        found = _php_closure_use(occurrence, src)
        if found in ("unknown", "assign"):
            return "scope"  # handed on, or copied to another variable, unseen
        if found == "scope" or (found == "this" and kind is None):
            kind = found
        elif found == "runs":
            runs = True
        elif found == "reassign":
            reassigned = True
    if kind is not None and runs and not reassigned:
        return None
    return kind


def _php_get_route_name(closure_node, src: bytes) -> str | None:
    """Walk up the AST to extract grouped routing prefixes (#3409)."""
    prefixes = []
    verb = None
    
    curr = closure_node.parent
    while curr is not None:
        if curr.type in ("function_definition", "method_declaration", "class_declaration"):
            break
            
        if curr.type == "argument":
            arg_list = curr.parent
            if arg_list is not None and arg_list.type == "arguments":
                call = arg_list.parent
                if call is not None and call.type in ("member_call_expression", "function_call_expression", "scoped_call_expression"):
                    name_node = call.child_by_field_name("name")
                    if name_node is None:
                        name_node = call.child_by_field_name("function")
                        
                    raw_method = (_read_text(name_node, src) if name_node else "").lower()
                    path_text = None
                    
                    for sibling in arg_list.children:
                        # `==`, not `is`: py-tree-sitter hands back a new Node object on
                        # every access, so `is` never matched, and a string argument after
                        # the closure was read as the route's path or group prefix (#5135).
                        if sibling == curr:
                            break
                            
                        target = sibling
                        if sibling.type == "argument":
                            for c in sibling.children:
                                if c.type in ("string", "encapsed_string"):
                                    target = c
                                    break
                                    
                        if target.type in ("string", "encapsed_string"):
                            path_text = _read_text(target, src).strip("'\"")
                            break
                            
                    if verb is None:
                        # The innermost call must be a routing verb with a path starting with '/'
                        if path_text is not None and path_text.startswith("/") and raw_method in _PHP_ROUTING_VERBS:
                            verb = raw_method.upper()
                            prefixes.append(path_text)
                        else:
                            return None # Not a valid route closure
                    else:
                        # Outer calls (e.g. group(), prefix()) contribute their prefix, normalized to start with '/'
                        if path_text is not None and path_text:
                            prefixes.append(path_text if path_text.startswith("/") else "/" + path_text)
                            
                    # Process any fluent method chain prefixes on the same statement
                    fluent = call.child_by_field_name("object")
                    while fluent is not None and fluent.type == "member_call_expression":
                        f_args = fluent.child_by_field_name("arguments")
                        if f_args:
                            for c in f_args.children:
                                if c.type == "argument":
                                    for cc in c.children:
                                        if cc.type in ("string", "encapsed_string"):
                                            f_path = _read_text(cc, src).strip("'\"")
                                            if f_path:
                                                prefixes.append(f_path if f_path.startswith("/") else "/" + f_path)
                                            break
                        fluent = fluent.child_by_field_name("object")
                            
                    curr = call.parent
                    continue
                    
        elif curr.type in ("anonymous_function", "arrow_function"):
            if verb is None:
                # We are a non-route closure nested inside another closure.
                # Don't adopt the outer closure's route.
                return None
            # Jump across the closure boundary to its containing argument
            curr = curr.parent
            continue
            
        curr = curr.parent
        
    if verb and prefixes:
        # prefixes are inside-out (innermost path is first)
        # e.g. ['/users/{id}', '/api/v1'] -> '/api/v1/users/{id}'
        full_path = "/" + "/".join(p.strip("/") for p in reversed(prefixes) if p.strip("/"))
        return f"{verb} {full_path}"
        
    return None

# Thread-local cache of a built tree-sitter Parser per language module. Building
# Language(lang_fn()) and Parser(language) is non-trivial and was repeated for
# every file; a Parser is reusable across parse() calls, so one per language per
# worker suffices. Thread-local, NOT a plain global/lru_cache: Parser.parse is not
# thread-safe, and extraction can run multithreaded in one process (tests
# monkeypatch ProcessPoolExecutor to ThreadPoolExecutor; production uses separate
# worker processes, each single-threaded). Giving every thread its own Parser
# keeps reuse safe in both. Keyed by (ts_module, ts_language_fn); the value is
# (parser, None) on success or (None, error_message) so a failing grammar is not
# retried per file.
_parser_tls = threading.local()


def _get_parser(ts_module: str, ts_language_fn: str):
    cache = getattr(_parser_tls, "parsers", None)
    if cache is None:
        cache = {}
        _parser_tls.parsers = cache
    key = (ts_module, ts_language_fn)
    entry = cache.get(key)
    if entry is None:
        entry = _build_parser(ts_module, ts_language_fn)
        cache[key] = entry
    return entry


def _build_parser(ts_module: str, ts_language_fn: str):
    try:
        mod = importlib.import_module(ts_module)
        from tree_sitter import Language, Parser
        lang_fn = getattr(mod, ts_language_fn, None)
        if lang_fn is None:
            # Fallback for PHP: try "language_php" then "language"
            lang_fn = getattr(mod, "language", None)
        if lang_fn is None:
            return None, f"No language function in {ts_module}"
        language = Language(lang_fn())
        return Parser(language), None
    except ImportError:
        return None, f"{ts_module} not installed"
    except TypeError as e:
        # tree-sitter version mismatch: old Language() expects (lib_path),
        # new Language() expects (language_capsule, name). Surface a hint
        # so users see the upgrade path instead of a bare TypeError.
        return None, (
            f"tree-sitter version mismatch for {ts_module}: {e}. "
            "Try: pip install --upgrade tree-sitter tree-sitter-languages"
        )
    except Exception as e:
        return None, str(e)


#: The bytes and tree :func:`_extract_generic` just parsed, for the one Python
#: file named in the first slot. A handoff, not a cache: ``extract_python``'s
#: ``_extract_python_rationale`` post-pass walks the SAME file, and re-reading
#: and re-parsing it there was a second full parse of every ``.py`` in the
#: corpus. ``take_python_parse`` empties the slot, so nothing survives the call
#: that filled it and a rebuilding watch/MCP process can never see a stale tree.
#: Only filled when the parsed bytes are exactly what the file holds -- see the
#: trailing-newline append above, which the post-pass's own read would not do.
_PYTHON_PARSE_HANDOFF: "list[tuple[str, bytes, object]]" = []


def _stash_python_parse(path_str: str, source: bytes, tree) -> None:
    _PYTHON_PARSE_HANDOFF[:] = ((path_str, source, tree),)


def take_python_parse(path_str: str) -> "tuple[bytes, object] | None":
    """The bytes and tree last parsed for *path_str*, clearing the slot."""
    stashed = _PYTHON_PARSE_HANDOFF[:]
    _PYTHON_PARSE_HANDOFF.clear()
    if not stashed or stashed[0][0] != path_str:
        return None
    return stashed[0][1], stashed[0][2]


def _extract_generic(
    path: Path, config: LanguageConfig, *, source_override: bytes | None = None,
    scan_root: Path | None = None,
    preserve_call_sites: bool = False,
    tree=None,
) -> dict:
    """Generic AST extractor driven by LanguageConfig.

    ``source_override`` parses the given bytes instead of reading ``path``, while
    still keying nodes/edges off ``path``. Lets container formats (e.g. Vue SFCs)
    mask the wrapper and parse just the embedded ``<script>``.
    ``tree`` reuses a tree already parsed from the exact source this function
    would otherwise parse (after the trailing-newline pad below). Callers that
    pass ``tree`` must pass that same padded source as ``source_override``.
    """
    parser, parser_error = _get_parser(config.ts_module, config.ts_language_fn)
    if parser_error is not None:
        return {"nodes": [], "edges": [], "error": parser_error}

    try:
        source = _read_source_bytes(path) if source_override is None else source_override
        # Per-file memo for the `const {x} = this` scan (engine._ts_field_destructured_from_this):
        # its keys are byte ranges, which are unique inside one file.
        _ts_this_field_cache_clear()
        # Same contract for the function-wide binding sets
        # (engine._js_local_bound_names): asked for repeatedly within one file.
        _js_local_bound_cache_clear()
        # And for a Python scope's own local imports
        # (engine._python_local_import_names): asked once per bare call site.
        _python_local_import_cache_clear()
        if config.ts_module == "tree_sitter_cpp":
            # Persisted lookup offsets and call sites must share line-ending-independent bytes.
            source = source.replace(b"\r\n", b"\n")
        # In C and C++, if the .h file does not end with a newline '\n' an error
        # is throwed even if the file is valid. In order to avoid this, a new line
        # char is added only if the original file does not end with it.
        source_as_read = source
        if source and not source.endswith(b"\n"):
            source = source + b"\n"
            tree = None
        if tree is None:
            tree = parser.parse(source)
        root = tree.root_node
        if (config.ts_module == "tree_sitter_python" and source_override is None
                and source is source_as_read):
            _stash_python_parse(str(path), source, tree)
    except Exception as e:
        return {"nodes": [], "edges": [], "error": str(e)}

    stem = _file_stem(path)
    str_path = str(path)
    # GPU C++ dialects (Metal .metal, CUDA .cu/.cuh) route through the C++
    # extractor, but their address-space/execution-space/function qualifiers are
    # not C++ keywords, so tree-sitter-cpp misparses a leading `kernel` /
    # `__global__` as the declaration type. Suppress them for those extensions
    # only; they are valid identifiers in plain C++.
    dialect_type_quals: frozenset[str] = _CPP_DIALECT_TYPE_QUALIFIERS.get(
        path.suffix.lower(), frozenset()
    )
    # Names bound by an import of a module outside the corpus. Module-scoped, so it
    # is computed once per file and consulted from every scope — see
    # `_js_external_import_names`.
    js_external_imports: set[str] = (
        _js_external_import_names(root, source, str_path)
        if config.ts_module in ("tree_sitter_javascript", "tree_sitter_typescript")
        else set()
    )
    python_receiver_shadowed = (
        _python_receiver_shadow_checker(root, source)
        if config.ts_module == "tree_sitter_python" else None
    )
    python_param_shadowed = (
        _python_param_shadow_checker(source)
        if config.ts_module == "tree_sitter_python" else None
    )
    # Function node id -> its locals without comprehension targets (#6163).
    python_receiver_locals: dict[int, tuple[set[str], set[str]]] = {}
    python_module_instances = (
        _python_module_instance_types(root, source)
        if config.ts_module == "tree_sitter_python" else {}
    )
    nodes: list[dict] = []
    edges: list[dict] = []
    seen_ids: set[str] = set()
    namespace_stack: list[str] = []
    # Ruby only: enclosing module/class segments, so `module Foo::Bar` (compact)
    # and `module Foo; module Bar` (nested) label the same node `Foo::Bar` and
    # `include Foo::Bar` resolves for both spellings (#2302). Kept separate from
    # namespace_stack so Ruby method ids/labels are unchanged.
    ruby_namespace: list[str] = []
    # Exact Ruby Module.nesting frames. Compact `module A::B` contributes one
    # frame, unlike nested `module A; module B`, which contributes two.
    ruby_lexical_scopes: list[str] = []
    scope_stack: list[str] = []
    function_bodies: list[tuple[str, object]] = []
    # nids of function / method / class definitions in this file. The indirect-
    # dispatch guard (Python) resolves a call-argument identifier to an edge only
    # when it names one of these callable defs — never an arbitrary same-named
    # node — so `process(config)` can't manufacture an edge to a non-callable.
    callable_def_nids: set[str] = set()
    # Subset of callable_def_nids that are CLASS defs (callable only via their
    # constructor). Classes are frequently passed as descriptive values, not for
    # invocation (`select(Model)`, exception tuples), so the cross-file indirect_call
    # guard excludes them to avoid false edges (#2137).
    callable_class_nids: set[str] = set()
    java_anonymous_nids: set[str] = set()
    cpp_qualified_names: dict[str, str] = {}
    cpp_classes: dict[str, list] = {}
    if config.ts_module == "tree_sitter_cpp":
        pending = [root]
        while pending:
            current = pending.pop()
            if current.type in config.class_types:
                name = current.child_by_field_name("name")
                if name is not None:
                    cpp_classes.setdefault(normalize_id(_read_text(name, source)), []).append(current)
            pending.extend(current.named_children)
    # Python only: per-function set of locally-bound names (params + local
    # assignment / for / with-as / comprehension targets). The indirect-dispatch
    # guard skips any call-argument identifier in the enclosing function's set,
    # so a param/local that shadows a module function name yields no edge.
    local_bound_names: dict[str, set[str]] = {}
    # Python nested-function lexical scope tracking (#3405): maps child_nid -> parent_scope_nid
    scope_parents: dict[str, str] = {}
    # maps scope_nid -> {bare_func_name -> nested_func_nid}
    lexical_nids_by_scope: dict[str, dict[str, str]] = {}
    # JS/TS only (#2568): per-BODY locals for sibling closures tracked under a
    # single const nid by the #2552 branch (`const h = wrapper(cb1, cb2)`).
    # Keyed by id(body) — like receiver_types_by_body — and fed to the per-body
    # walk_calls as extra_locals, so each closure sees only its own
    # params/locals instead of a shared union that over-suppresses siblings.
    closure_locals_by_body: dict[int, set[str]] = {}
    js_receiver_bindings: dict = {}
    ts_callable_scopes = _TsCallableScopes() if config.ts_module == "tree_sitter_typescript" else None
    ts_property_receiver_bindings: dict = {}
    ts_rebound_aliases = None

    def ts_import_alias_at(binding, name: str, call) -> str | None:
        nonlocal ts_rebound_aliases
        initializer = _ts_import_alias_initializer(binding, name, source)
        if initializer is None or initializer.end_byte > call.start_byte:
            return None
        imported_name = _read_text(initializer, source)
        if _js_receiver_binding_scope(initializer, imported_name, source,
                                      ts_property_receiver_bindings, for_property_alias=True) is not None:
            return None
        if ts_rebound_aliases is None:
            ts_rebound_aliases = _ts_rebound_aliases(root, source, ts_property_receiver_bindings)
        if ((binding.id if binding is not None else None, name) in ts_rebound_aliases
                or (None, imported_name) in ts_rebound_aliases):
            return None
        return imported_name

    def ts_local_alias_at(binding, name: str, call) -> str | None:
        """Resolve `const alias = localFn` where localFn is a module-level function."""
        nonlocal ts_rebound_aliases
        initializer = _ts_import_alias_initializer(binding, name, source)
        if initializer is None or initializer.end_byte > call.start_byte:
            return None
        target_name = _read_text(initializer, source)
        # The initializer must name the module scope itself: a nearest binding
        # in any nested block or function is a shadow the index cannot model,
        # and an unbound name is an import that the #5614 channel owns.
        binding_scope = _js_receiver_binding_scope(initializer, target_name, source,
                                                   ts_property_receiver_bindings,
                                                   for_property_alias=True)
        if binding_scope is None:
            return None
        if (binding_scope.start_byte, binding_scope.end_byte) != (root.start_byte, root.end_byte):
            return None
        if not _ts_module_function_name(root, target_name, source):
            return None
        if ts_rebound_aliases is None:
            ts_rebound_aliases = _ts_rebound_aliases(root, source, ts_property_receiver_bindings)
        if ((binding.id if binding is not None else None, name) in ts_rebound_aliases
                or (binding_scope.id, target_name) in ts_rebound_aliases
                or (None, target_name) in ts_rebound_aliases):
            return None
        return target_name
    ts_property_receiver_types: dict[tuple[Node, str], tuple[int, str, bool] | None] = {}
    # PHP only: ordinal counter for anonymous closures, keyed by scope id
    # (parent_class_nid or stem). Stable across line-only edits (#3409).
    php_closure_counts: dict[str, int] = {}
    # PHP only: the callable each closure is declared in (#6080), and the stack
    # of callables whose bodies are being walked for nested closures.
    php_closure_scopes: dict[str, list[dict]] = {}
    php_rebinding_cache: dict = {}  # per-file variable indexes for _php_closure_rebinding
    php_callable_stack: list[tuple[str, bool, bool]] = []  # (id, has no `$this`, in a trait)
    pending_listen_edges: list[tuple[str, str, int]] = []

    # tree-sitter-swift parses both `class Foo` and `extension Foo` as
    # `class_declaration`. Same-file pairs collapse via seen_ids, but cross-file
    # extensions don't (file stem is part of the id), so they're collected here
    # for a corpus-level merge after every file has been parsed.
    swift_extensions: list[dict] = []
    # #1356: call expressions in property/field initializers (e.g.
    # `let vm = VM()`) live outside function bodies, so the call-walk never
    # reaches them. Collect (owner_nid, call_node) here and walk them too.
    initializer_nodes: list[tuple[str, object]] = []
    # Ruby include/extend/prepend mixins collected during the node walk (#1668),
    # merged into raw_calls after the call-walk populates it (raw_calls does not
    # exist yet while walk() runs). Resolved cross-file by the Ruby resolver.
    _ruby_mixin_calls: list[dict] = []
    # Ruby method declarations share one graph shape, even though instance and
    # singleton dispatch are distinct. Persist the parser-known kind so the
    # corpus resolver can fail closed instead of guessing across that boundary.
    ruby_singleton_context_depth = 0
    ruby_method_kinds: dict[str, set[str]] = {}
    ruby_method_counts: dict[str, int] = {}
    # #1356: per-file map of local name -> declared type (properties + params),
    # threaded out as `swift_type_table` so member calls (`vm.update()`) can be
    # resolved to the receiver's real definition in _resolve_swift_member_calls.
    type_table: dict[str, str] = {}
    # #2561: pending factory bindings (`let x = Factory.make()`), name ->
    # (FactoryType, method). Label-only (no nids, so the per-file AST cache
    # stays valid); resolved corpus-side in _resolve_swift_member_calls against
    # the factory method's marked plain return type.
    swift_factory_bindings: dict[str, tuple[str, str]] = {}
    # Java receiver typing is method-scoped: current-class fields are shared,
    # while parameters and locals belong only to their declaring method.
    java_field_types: dict[str, dict[str, str]] = {}
    java_static_field_types: dict[str, dict[str, str]] = {}
    java_field_names: dict[str, set[str]] = {}
    java_return_types: dict[str, str] = {}
    java_method_scopes: dict[int, tuple[object, str]] = {}
    type_paths: dict[str, str] = {}
    java_package = ""
    java_imports: list[str] = []
    if config.ts_module == "tree_sitter_java":
        for child in root.children:
            if child.type == "package_declaration":
                java_package = _read_text(child, source).removeprefix("package").strip().rstrip(";").strip()
            elif child.type == "import_declaration":
                imported = _read_text(child, source).removeprefix("import").strip().rstrip(";").strip()
                java_imports.append(imported.removeprefix("static ").strip())
    # C# receiver typing is method-scoped too (#2299): class fields/properties
    # are shared, parameters and locals belong only to their declaring method —
    # the old file-wide table let one method's untypable rebinding poison a
    # same-named, explicitly typed receiver in a different method.
    csharp_field_types: dict[str, dict[str, str]] = {}
    csharp_method_scopes: dict[int, tuple[object, str]] = {}
    # class nid -> method name -> one [return type, type-param count] per
    # overload, for typing `var v = R.M<A>()` cross-file (#4266).
    csharp_method_returns: dict[str, dict[str, list]] = {}
    # plain method nid -> {signature: node} for the overloads of one name on
    # one type, in declaration order (#4584).
    csharp_overloads: dict[str, dict[str, dict]] = {}

    csharp_interface_names: set[str] = set()
    csharp_type_groups: dict[str, set[str]] = {}
    csharp_member_groups: dict[str, set[str]] = {}
    csharp_member_ids: set[str] = set()
    # plain constructor nid -> {signature: node}, like csharp_overloads.
    csharp_ctor_overloads: dict[str, dict[str, dict]] = {}
    # plain indexer nid -> {signature: node}, like csharp_overloads.
    csharp_indexer_overloads: dict[str, dict[str, dict]] = {}
    if config.ts_module == "tree_sitter_c_sharp":
        csharp_interface_names = _csharp_pre_scan_interfaces(root, source)
        csharp_type_groups, csharp_member_groups, csharp_member_ids = (
            _csharp_pre_scan_name_collisions(root, source, stem)
        )

    swift_protocol_names: set[str] = set()
    swift_class_names: set[str] = set()
    if config.ts_module == "tree_sitter_swift":
        swift_protocol_names, swift_class_names = _swift_pre_scan(root, source)

    # JS/TS class body -> member collision groups, filled lazily (#4475).
    js_member_groups: dict = {}
    # PHP class/trait/interface/enum body -> method collision groups (#2810).
    php_member_groups: dict = {}
    # Java class body -> method/constructor collision groups, filled lazily.
    java_member_groups: dict = {}
    # plain method nid -> {signature: node}, the Java twin of csharp_overloads (#5251).
    java_overloads: dict[str, dict[str, dict]] = {}
    # Kotlin class body (with its companion object) -> method collision groups.
    kotlin_member_groups: dict = {}
    kotlin_anonymous_owners: set[str] = set()
    kotlin_aliases: dict[str, str] = {}
    kotlin_file_objects: set[str] = set()
    kotlin_bases: dict[str, set[str]] = {}
    kotlin_extensions: dict[str, set[str]] = {}
    # plain method nid -> {signature: node}, the Kotlin twin of java_overloads.
    kotlin_overloads: dict[str, dict[str, dict]] = {}
    # Kotlin method nid -> parameter names, types and which ones lack a default.
    kotlin_params: dict[str, tuple[list[str], list[str], list[bool]]] = {}
    # Top-level type name -> whether it is a Kotlin fun interface.
    kotlin_local_types: dict[str, bool] = {}
    # Swift type (class body and same-file extensions) -> method collision groups.
    swift_member_groups: dict = {}
    # C++ class body -> member-function collision groups, filled lazily.
    cpp_member_groups: dict = {}
    # Ruby class/module body -> method collision groups, filled lazily.
    ruby_member_groups: dict = {}
    # Scala type (with its companions) -> method collision groups, filled lazily.
    scala_member_groups: dict = {}

    python_underscore_groups: dict[str, set[str]] = {}
    if config.ts_module == "tree_sitter_python":
        python_underscore_groups = _python_pre_scan_underscore_collisions(root, source, stem)
    # Callable ids an `@overload` stub claimed first; the implementation moves them.
    python_overload_stub_nids: set[str] = set()
    lua_field_groups: dict[str, set[str]] = {}
    lua_function_names: dict[Any, str] = {}
    if config.ts_module == "tree_sitter_lua":
        lua_function_names = _lua_pre_scan_function_names(root, source)
        lua_field_groups = _lua_pre_scan_field_collisions(
            root, source, stem, lua_function_names.values())

    def add_node(nid: str, label: str, line: int, *, node_type: str | None = None,
                 metadata: dict | None = None, overload_stub: bool = False) -> None:
        if nid in seen_ids:
            # `@overload` stubs mint the implementation's id, so the first stub
            # claimed the node and it pointed at a body that never runs. Python
            # keeps the undecorated `def` that follows: move the node there.
            # Overloads with no implementation (a Protocol, TYPE_CHECKING) stay.
            if not overload_stub and nid in python_overload_stub_nids:
                python_overload_stub_nids.discard(nid)
                next(n for n in nodes if n["id"] == nid)["source_location"] = f"L{line}"
            return
        seen_ids.add(nid)
        if overload_stub:
            python_overload_stub_nids.add(nid)
        merged = dict(metadata or {})
        if namespace_stack:
            merged.setdefault("namespace", ".".join(namespace_stack))
        if scope_stack and node_type != "namespace":
            merged.setdefault("scope_chain", list(scope_stack))
        node = {
            "id": nid,
            "label": label,
            "file_type": "code",
            "source_file": str_path,
            "source_location": f"L{line}",
        }
        if node_type:
            node["type"] = node_type
        if merged:
            node["metadata"] = sanitize_metadata(merged)
        nodes.append(node)

    def add_edge(src: str, tgt: str, relation: str, line: int,
                 confidence: str = "EXTRACTED", weight: float = 1.0,
                 context: str | None = None,
                 metadata: dict | None = None) -> None:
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
        if metadata:
            edge["metadata"] = sanitize_metadata(metadata)
        edges.append(edge)

    cpp_namespace_aliases: dict[str, str] | None = None

    annotation_bindings: tuple[dict[str, str], dict[str, str]] | None = None

    def python_annotation_target(name: str, line: int) -> str:
        nonlocal annotation_bindings
        if annotation_bindings is None:
            annotation_bindings = _python_annotation_bindings(root, source)
        modules, replacements = annotation_bindings
        if not isinstance(name, _PythonQualifiedName):
            name = replacements.get(name, name)
        if isinstance(name, _PythonQualifiedName):
            head, dot, rest = name.qualifier.partition(".")
            if head in modules:
                module = modules[head] + dot + rest
                # Different modules can supply the same type in one signature.
                exact = f"{module}.{name}"
                nid = _make_id("python_qualified", module, str(name), hashlib.sha1(exact.encode()).hexdigest()[:8])
                if nid not in seen_ids:
                    seen_ids.add(nid)
                    nodes.append({
                        "id": nid, "label": str(name), "file_type": "code",
                        "source_file": "", "source_location": "", "origin_file": str_path,
                        "_python_annotation_module": module,
                    })
                return nid
        return ensure_named_node(str(name), line)

    def ensure_named_node(name: str, line: int) -> str:
        nonlocal cpp_namespace_aliases
        if isinstance(name, _CppQualifiedName):
            # `namespace N = outer::net; N::Conn` names `outer::net::Conn`: the
            # qualifier the reference keeps is the one the alias stands for, so
            # it can bind to that definition (#5219).
            if cpp_namespace_aliases is None:
                cpp_namespace_aliases = _cpp_namespace_aliases(root, source)
            expanded = _cpp_expand_namespace_alias(name.qualifier, cpp_namespace_aliases)
            if expanded == "std" or expanded.startswith("std::"):
                name = _CppStdName(str(name))
            elif expanded != name.qualifier:
                name = _CppQualifiedName(str(name), expanded)
        if isinstance(name, _CppStdName):
            # A `std::`-qualified C++ type is the standard library's, not a name
            # this file or the corpus declares: its own stub, which the rewire
            # skips, so a project `seconds` never captures `std::chrono::seconds`
            # (#5219). The label stays the tail.
            std_nid = _make_id("std", str(name))
            if std_nid not in seen_ids:
                seen_ids.add(std_nid)
                nodes.append({
                    "id": std_nid,
                    "label": str(name),
                    "file_type": "code",
                    "source_file": "",
                    "source_location": "",
                    "origin_file": str_path,
                    "_cpp_std": True,
                })
            return std_nid
        declared = decl_registry.lookup(name)
        if declared is not None and isinstance(name, _CppQualifiedName):
            # A local declaration of the same tail under another qualifier
            # (`a::duration` for `Clock::duration`) is not this type (#5219).
            known = cpp_qualified_names.get(declared)
            if known and not _cpp_qualified_matches(known, name.qualifier, str(name)):
                declared = None
        if declared is not None:
            return declared
        if isinstance(name, _CppQualifiedName):
            # Not declared in this file: a stub of its own that remembers the
            # qualifier, so the rewire only binds it to `...::Clock::duration`,
            # never to an unrelated bare `duration` (#5219).
            # The slug alone folds `::`, `_` and case (`a::b::X`, `a_b::X` and
            # `A::B::x` all slug alike), so a digest of the exact written path
            # keeps each qualified name on a stub of its own.
            exact = f"{name.qualifier}::{name}"
            q_nid = _make_id(
                "cpp_qualified", name.qualifier.replace("::", "_"), str(name),
                hashlib.sha1(exact.encode("utf-8")).hexdigest()[:8],
            )
            if q_nid not in seen_ids:
                seen_ids.add(q_nid)
                nodes.append({
                    "id": q_nid,
                    "label": str(name),
                    "file_type": "code",
                    "source_file": "",
                    "source_location": "",
                    "origin_file": str_path,
                    "_cpp_qualifier": name.qualifier,
                })
            return q_nid
        nid = _make_id(stem, ".".join(namespace_stack), name)
        if config.ts_module == "tree_sitter_c_sharp":
            nid = _underscore_salted_nid(nid, name, csharp_type_groups)
        elif config.ts_module == "tree_sitter_python":
            nid = _underscore_salted_nid(nid, name, python_underscore_groups)
        if nid in seen_ids and nid != file_nid:
            return nid
        nid = _make_id(name)
        if nid == _make_id(path.stem):
            # #4334: `Widget` in widget.py slugs to the file-stem id, so the stub
            # can swallow the file node. Decide after the walk (see below).
            stem_forward_refs[nid] = _make_id(stem, name)
        if nid not in seen_ids:
            # The name isn't defined in this file, so this is a cross-file reference
            # (e.g. a `Thing` type annotation imported from another module). Emit a
            # SOURCELESS stub — like the inheritance-base path below — so the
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

    def php_type_reference(owner_nid: str, class_nid: str | None, ref_name: str,
                           raw_name: str, relation_ctx: str, line: int) -> str | None:
        """Emit a PHP type-hint `references` edge; return its target id.

        `self`/`static` are the enclosing class, not a name to look up. Any other
        name keeps the legacy bare-name stub, plus the name as written (`_php_raw`)
        so `_resolve_php_type_references` can apply PHP name resolution to it.
        """
        if ref_name.lower() in ("self", "static"):
            if not class_nid:
                return None
            target_nid = class_nid
            edge_raw = None
        else:
            target_nid = ensure_named_node(ref_name, line)
            edge_raw = raw_name
        if target_nid != owner_nid:
            add_edge(owner_nid, target_nid, "references", line, context=relation_ctx)
            if edge_raw:
                edges[-1]["_php_raw"] = edge_raw
        return target_nid

    stem_forward_refs: dict[str, str] = {}
    file_nid = _make_id(str(path))
    add_node(file_nid, path.name, 1)

    decl_registry = DeclIdRegistry(reserved_ids=(file_nid,))

    def _php_const_ref_target(cca) -> "str | None":
        # #4648: resolve a Scope::MEMBER class scope to a real local node; skip
        # self::/static::/parent:: and never mint a stub for an unknown scope.
        first = next((c for c in cca.children if c.is_named), None)
        if first is None or first.type not in ("name", "qualified_name"):
            return None
        name = _read_text(first, source)
        if first.type == "qualified_name":
            name = name.rsplit("\\", 1)[-1]
        declared = decl_registry.lookup(name)
        if declared is not None:
            return declared
        nid = _make_id(stem, ".".join(namespace_stack), name)
        return nid if (nid in seen_ids and nid != file_nid) else None

    def decl_node(nid: str, name: str, kind: str, label: str, line: int,
                  *, register_lookup: bool = True, **kwargs) -> str:
        resolved = decl_registry.resolve(
            nid, name, kind, seen_ids, register_lookup=register_lookup
        )
        add_node(resolved, label, line, **kwargs)
        return resolved

    def cpp_record_qualified(nid: str, qualified: str) -> None:
        # Two declarations folding onto one id under different qualifiers
        # leave it unknown (""), which matches no qualified reference.
        cpp_qualified_names[nid] = (
            qualified if cpp_qualified_names.get(nid, qualified) == qualified else ""
        )
    if not source:
        # #4041: a zero-byte file has no line 1. Keep the node (an empty
        # __init__.py is still a module others import) but leave it unanchored.
        next(n for n in nodes if n["id"] == file_nid)["source_location"] = None
    if config.ts_module == "tree_sitter_ruby":
        file_node = next(n for n in nodes if n["id"] == file_nid)
        file_metadata = {"ruby_resolution_schema": 1}
        if _ruby_body_has_lookup_barrier(
            root, source
        ) or _ruby_file_has_refinement_barrier(root, source):
            file_metadata["ruby_lookup_unsafe"] = True
        external_owners = _ruby_external_method_owners(root, source)
        if external_owners:
            file_metadata["ruby_external_method_owners"] = external_owners
        file_node["metadata"] = sanitize_metadata(file_metadata)

    # C# `new X(...)` sites and `: base(...)` / `: this(...)` initializers.
    # They join raw_calls after the call walk, with no `callee`, so every
    # name-keyed consumer skips them and only the constructor pass reads them.
    csharp_ctor_records: list[dict] = []

    def csharp_add_constructor(type_nid: str, type_name: str, decl, params,
                               line: int, static: bool) -> str:
        """Mint the node for one C# constructor and own it from its type.

        The id is the one a method named after the type would get, so the
        first declared constructor keeps it and each other signature is salted
        like a method overload (#4584). A member spelled like the type in
        another case (`Foo` / `foo()`) already owns that id: the constructor,
        never the existing member, takes a salted one. A static constructor
        has no parameters and is never what `new` runs, so it is its own
        signature.
        """
        signature, meta = _csharp_method_signature(decl, source, params)
        if static:
            signature, meta = "static", {"arity": 0}
        ctor_nid = _make_id(type_nid, type_name)
        if ctor_nid in csharp_member_ids:
            ctor_nid = _make_id(ctor_nid, hashlib.sha1(
                b".ctor", usedforsecurity=False).hexdigest()[:6])
        group = csharp_ctor_overloads.setdefault(ctor_nid, {})
        if group and signature not in group:
            ctor_nid = _make_id(ctor_nid, hashlib.sha1(
                signature.encode("utf-8"), usedforsecurity=False).hexdigest()[:6])
        add_node(ctor_nid, f".{type_name}()", line,
                 metadata={**meta, "signature": signature, "kind": "constructor"})
        if signature not in group and nodes and nodes[-1]["id"] == ctor_nid:
            group[signature] = nodes[-1]
        add_edge(type_nid, ctor_nid, "method", line)
        return ctor_nid

    def csharp_queue_member_bodies(member_nid: str, decl, class_nid: str) -> None:
        """Walk a C# property's or indexer's accessor bodies as its calls.

        `get { ... }` / `set => ...` and an expression body (`int P => F();`)
        run code just like a method, so their calls belong to the member. An
        auto-accessor (`get;`) has no body, and an initializer (`= F();`) runs
        when the type is set up, so its calls are the type's. The declaration
        is the scope, so an indexer's parameters type receivers in every
        accessor.
        """
        bodies = []
        accessors = decl.child_by_field_name("accessors")
        if accessors is not None:
            for accessor in accessors.children:
                if accessor.type == "accessor_declaration":
                    body = accessor.child_by_field_name("body")
                    if body is not None:
                        bodies.append(body)
        value = decl.child_by_field_name("value")
        if value is not None and value.type == "arrow_expression_clause":
            bodies.append(value)
        for body in bodies:
            csharp_method_scopes[id(body)] = (decl, class_nid)
            function_bodies.append((member_nid, body))

    ts_utility_bindings: dict[str, tuple[set[Node], set[_TsNamespaceScope]]] = {}
    ts_merged_methods: dict[Node, tuple[dict, str]] = {}
    ts_declaration_file = str_path.endswith((".d.ts", ".d.mts", ".d.cts"))

    def ts_utility_is_shadowed(node, name: str) -> bool:
        if name not in ts_utility_bindings:
            ts_utility_bindings[name] = _ts_type_binding_scopes(root, source, config, ts_declaration_file, name)
        return _ts_has_type_binding(node, source, ts_declaration_file, *ts_utility_bindings[name])

    def ts_object_literal_type(value):
        body = _ts_object_literal_type(value, source)
        if (body is not None and body.parent is not None and body.parent.type == "type_arguments"
                and ts_utility_is_shadowed(body, "Readonly")):
            return None
        return body

    def ts_direct_property_receiver(receiver, *, guarded: bool) -> list | None:
        resolved = _ts_receiver_property_path(receiver, source, guarded=guarded)
        if resolved is None:
            return None
        ident, path = resolved
        annotation = _ts_parameter_annotation(ident, source, ts_property_receiver_bindings)
        if annotation is not None and annotation.type == "generic_type":
            name = annotation.child_by_field_name("name")
            if name is not None and name.type == "type_identifier" and _read_text(name, source) == "Pick":
                if ts_utility_is_shadowed(annotation, "Pick"):
                    return None
                annotation = _ts_pick_property(annotation, path[0][0], source)
        shape = _ts_property_shape(annotation, source, ts_object_literal_type, config)
        return [shape, path] if shape else None

    def ts_property_receiver_at(ident, name: str) -> tuple[str, bool] | None:
        block = _js_receiver_binding_scope(ident, name, source, js_receiver_bindings)
        if block is None or block.type != "statement_block":
            return None
        block = _js_receiver_binding_scope(
            ident, name, source, ts_property_receiver_bindings, for_property_alias=True,
        )
        if block is None or block.type != "statement_block":
            return None
        key = (block, name)
        if key not in ts_property_receiver_types:
            ts_property_receiver_types[key] = _ts_property_receiver_type(
                block, name, source, ts_property_receiver_bindings, ts_object_literal_type, config,
            )
        hit = ts_property_receiver_types[key]
        if hit is None:
            return None
        end_byte, type_name, imported = hit
        if ident.start_byte < end_byte or type_name in js_external_imports:
            return None
        return type_name, imported

    def ts_indexed_callable_property(member: Node) -> bool:
        return _ts_indexed_callable_property(member, source, ts_object_literal_type, config)

    def walk(node, parent_class_nid: str | None = None) -> None:
        nonlocal ruby_singleton_context_depth
        t = node.type

        # Lua: `require("mod")` used as a bare statement (no assignment) is
        # the dominant idiom in Neovim configs, but it doesn't fit any
        # *_declaration node type — it is just a function_call. Adding
        # function_call wholesale to import_types would swallow every plain
        # call (e.g. `vim.keymap.set(.., function() ... end)`), skipping the
        # walker's recursion into its callback and losing whatever is
        # declared inside. So this only fires for a call that IS require,
        # checked ahead of (and independently from) the import_types dispatch
        # below (#3320).
        if (config.ts_module == "tree_sitter_lua" and t == "function_call"
                and config.import_handler and _lua_is_require_call(node, source)):
            config.import_handler(node, source, file_nid, stem, edges, str_path, scope_stack)
            return

        # Import types
        if t in config.import_types:
            if config.import_handler:
                if config.ts_module == "tree_sitter_python":
                    imported_modules = config.import_handler(
                        node, source, file_nid, stem, edges, str_path, scope_stack, scan_root
                    )
                else:
                    imported_modules = config.import_handler(
                        node, source, file_nid, stem, edges, str_path, scope_stack
                    )
                # Module-level import handlers (Swift) name a module, not a file
                # path, so there is no pre-existing node to anchor the edge to.
                # They return (id, label) pairs for which we materialize a
                # `type=module` node; otherwise build_from_json prunes every such
                # import edge as a dangling/external reference. The same module
                # imported from N files shares one id (file_type=code keeps
                # build.py validation happy; `type=module` exempts it from
                # id-disambiguation) so it collapses to one shared node (#1327).
                if imported_modules:
                    line = node.start_point[0] + 1
                    for mod_nid, mod_label in imported_modules:
                        if mod_nid not in seen_ids:
                            seen_ids.add(mod_nid)
                            nodes.append({
                                "id": mod_nid,
                                "label": mod_label,
                                "file_type": "code",
                                "type": "module",
                                "source_file": str_path,
                                "source_location": f"L{line}",
                            })
            # For export_statement: only return (skip children) if it's a re-export
            # (has a `from` source). Otherwise fall through to walk children which may
            # contain function_declaration, class_declaration, etc.
            if t == "export_statement":
                has_source = any(c.type == "string" for c in node.children)
                if not has_source:
                    for child in node.children:
                        walk(child, parent_class_nid)
            return

        # Class types
        if t in config.class_types:
            # Resolve class name
            name_node = node.child_by_field_name(config.name_field)
            if name_node is None:
                for child in node.children:
                    if child.type in config.name_fallback_child_types:
                        name_node = child
                        break
            synthetic_name = None
            if not name_node:
                # A Scala 3 anonymous given (`given Show[Int] with`) has no
                # identifier child. Synthesize a stable name from the implemented
                # type so its members stay scoped to the given instead of being
                # dropped (or leaking to file scope) (#4130).
                if config.ts_module == "tree_sitter_scala" and t == "given_definition":
                    synthetic_name = _scala_given_synthetic_name(node, source)
                if not synthetic_name:
                    return
            class_name = synthetic_name if synthetic_name else _read_text(name_node, source)
            ruby_absolute_declaration = (
                config.ts_module == "tree_sitter_ruby" and class_name.startswith("::")
            )
            # Ruby: fully qualify the module/class label with its enclosing
            # scope, splitting compact `Foo::Bar` names into segments so both
            # declaration styles converge on one `Foo::Bar` label (#2302).
            ruby_segments: list[str] = []
            if config.ts_module == "tree_sitter_ruby":
                ruby_segments = class_name.split("::")
                class_name = "::".join(ruby_namespace + ruby_segments)
            class_name_for_id = class_name
            if config.ts_module == "tree_sitter_c_sharp":
                # `name` is just the bare identifier; a type_parameter_list is
                # a separate sibling, so a generic and a non-generic type of
                # the same name (`Effect` / `Effect<T>`, `Comparer` /
                # `Comparer<T>`, a common base-pair shape) minted the SAME id
                # — their declarations merged, and `Effect<T> : Effect`
                # became a self-loop (#4249). Fold the arity into the id,
                # matching how C# metadata itself names a generic type
                # (`` Effect`1 ``), so each arity gets its own node; the
                # label is untouched; arity 0 keeps today's id exactly.
                class_name_for_id = _csharp_type_name_for_id(node, class_name)
            class_nid = _make_id(stem, ".".join(namespace_stack), class_name_for_id)
            if parent_class_nid and config.ts_module != "tree_sitter_ruby":
                class_nid = _make_id(parent_class_nid, class_name_for_id)
            if config.ts_module == "tree_sitter_c_sharp":
                # `Pair` / `_Pair` in one file share an id otherwise (#4415).
                class_nid = _underscore_salted_nid(class_nid, class_name, csharp_type_groups)
            if config.ts_module == "tree_sitter_python" and not parent_class_nid:
                # `Session` / `session()`, `Foo` / `FOO` in one module (#2810).
                class_nid = _underscore_salted_nid(class_nid, class_name, python_underscore_groups)
            line = node.start_point[0] + 1
            metadata = None
            ruby_reopened = (
                config.ts_module == "tree_sitter_ruby" and class_nid in seen_ids
            )
            if config.ts_module == "tree_sitter_c_sharp":
                if parent_class_nid:
                    metadata = {"is_nested_type": True}
                # #2332: `partial class Foo` split across files mints one node
                # per file (the id carries the file stem). Stamp the halves so
                # the corpus-level _merge_csharp_partial_class_nodes pass can
                # collapse them onto one canonical node. Grammar: `partial` is
                # a `modifier` direct child of the type declaration.
                if t in (
                    "class_declaration",
                    "struct_declaration",
                    "interface_declaration",
                    "record_declaration",
                ) and any(
                    c.type == "modifier" and _read_text(c, source) == "partial"
                    for c in node.children
                ):
                    partial_metadata: dict[str, object] = dict(metadata or {})
                    partial_metadata["is_partial"] = True
                    metadata = partial_metadata
            if config.ts_module == "tree_sitter_ruby":
                ruby_body = _find_body(node, config)
                if ruby_absolute_declaration or ruby_reopened or (
                    ruby_body is not None
                    and _ruby_body_has_lookup_barrier(ruby_body, source)
                ):
                    metadata = dict(metadata or {})
                    if ruby_absolute_declaration:
                        metadata["ruby_lookup_unsafe"] = True
                    if ruby_reopened:
                        metadata["ruby_reopened"] = True
                    if ruby_body is not None and _ruby_body_has_lookup_barrier(
                        ruby_body, source
                    ):
                        metadata["ruby_lookup_unsafe"] = True
            if config.ts_module == "tree_sitter_python":
                # Only a bare or parameterized name base (`Base`, `Base[T]`) becomes
                # an `inherits` edge (below). A base the edge list cannot show
                # (`mod.Base`, a call) still sits in the MRO, so the cross-file
                # inherited-method walk must not read this class's edges as its
                # complete base list.
                _py_bases = node.child_by_field_name("superclasses")
                if _py_bases is not None and any(
                    c.is_named and c.type not in ("keyword_argument", "comment")
                    and _python_base_name_node(c) is None
                    for c in _py_bases.children
                ):
                    metadata = dict(metadata or {})
                    metadata["python_opaque_bases"] = True
            class_nid = decl_node(class_nid, class_name, "type", class_name, line,
                                  metadata=metadata)
            parent_path = type_paths.get(parent_class_nid or "")
            type_path = (
                f"{parent_path}.{class_name_for_id}"
                if parent_path and not ruby_segments else class_name_for_id
            )
            type_paths[class_nid] = type_path
            if config.ts_module == "tree_sitter_kotlin" and t == "object_declaration" and node.parent == root:
                kotlin_file_objects.add(class_name)
            class_node = next(n for n in nodes if n["id"] == class_nid)
            class_node["metadata"] = sanitize_metadata({
                **class_node.get("metadata", {}), "type_path": type_path,
            })
            if (config.ts_module == "tree_sitter_typescript"
                    and t in ("type_alias_declaration", "interface_declaration")
                    and node.child_by_field_name("type_parameters") is None):
                if name_node is not None:
                    scope, declarations = _ts_receiver_type_declarations(name_node, class_name, source, config)
                    if (scope is not None and scope.type == "program" and declarations
                            and declarations[0] == node and class_node.get("label") == class_name):
                        if len(declarations) == 1:
                            value = node.child_by_field_name("value" if t == "type_alias_declaration" else "body")
                            if value is not None and value.type != "type_identifier":
                                shape = _ts_property_shape(value, source, ts_object_literal_type, config)
                                if shape:
                                    class_node["_ts_property_shape"] = shape
                                body = value if t == "interface_declaration" else ts_object_literal_type(value)
                                if body is not None:
                                    required_methods = _ts_required_direct_methods([body], source)
                                    if required_methods:
                                        class_node["_ts_required_direct_methods"] = list(required_methods)
                        else:
                            bodies = _ts_merged_interface_bodies(scope, declarations)
                            for member_name, member in _ts_required_direct_methods(bodies, source).items():
                                ts_merged_methods[member] = (class_node, member_name)
            if config.ts_module == "tree_sitter_java":
                class_node["_java_type"] = {
                    "path": type_path, "package": java_package, "imports": java_imports,
                }
            if config.ts_module == "tree_sitter_ruby" and metadata:
                # Reopened declarations collapse onto the same file-local id;
                # merge fail-closed markers that add_node intentionally skips.
                class_node = next(n for n in nodes if n["id"] == class_nid)
                class_metadata = dict(class_node.get("metadata") or {})
                class_metadata.update(metadata)
                class_node["metadata"] = sanitize_metadata(class_metadata)
            callable_def_nids.add(class_nid)  # a class is callable (constructor)
            callable_class_nids.add(class_nid)  # ...but only via its constructor (#2137)
            if config.ts_module == "tree_sitter_cpp":
                qualified = _cpp_qualified_name(node, class_name, source)
                cpp_qualified_names[class_nid] = (
                    qualified if cpp_qualified_names.get(class_nid, qualified) == qualified else ""
                )
                class_node = next(n for n in nodes if n["id"] == class_nid)
                safe = (t in {"class_specifier", "struct_specifier"}
                        and name_node.type == "type_identifier" and bool(qualified)
                        and not node.has_error and "_cpp_class_kind" not in class_node)
                parent = node.parent
                while parent is not None:
                    if ((parent.type.startswith("preproc_") and not _cpp_is_header_guard(parent, source))
                            or parent.type in {
                        "template_declaration", "function_definition", "lambda_expression",
                        "class_specifier", "struct_specifier", "union_specifier",
                    }):
                        safe = False
                    parent = parent.parent
                class_node["_cpp_class_kind"] = (
                    "definition" if node.child_by_field_name("body") is not None else "forward"
                ) if safe else "unsafe"
                if node.child_by_field_name("body") is not None:
                    class_node = next(n for n in nodes if n["id"] == class_nid)
                    class_node["_cpp_field_positions"] = {}
                    class_node["_cpp_fields"] = _cpp_class_fields(node, source, class_node["_cpp_field_positions"])
                    class_node["_cpp_lookup"] = _cpp_class_lookup_facts(node, source)
            # A nested class/object/trait is contained by its ENCLOSING type, not
            # the file (#2040). parent_class_nid is threaded down the walk for
            # every language and is always a real class-like node (never a
            # namespace — namespace handlers pass it through unchanged), so it is
            # a valid edge source. The `!= class_nid` guard avoids a self-loop
            # when same-name nesting (`class Foo: class Foo`) collides ids in
            # languages whose class ids omit the enclosing type. Top-level types (parent
            # None) still source from the file, keeping the containment tree
            # connected: file -> Outer -> Inner.
            if parent_class_nid and parent_class_nid != class_nid:
                add_edge(parent_class_nid, class_nid, "contains", line)
            else:
                add_edge(file_nid, class_nid, "contains", line)
            if config.ts_module == "tree_sitter_c_sharp" and t != "interface_declaration":
                # `class Foo(int x)` / `record R(int A)`: the primary
                # constructor is one of Foo's constructors, so `new Foo(1)`
                # must weigh it against the explicit ones (it has no body).
                primary_params = next(
                    (c for c in node.children if c.type == "parameter_list"), None
                )
                if primary_params is not None:
                    csharp_add_constructor(
                        class_nid, class_name, node, primary_params, line, False
                    )

            # TS/JS decorators on the class and its members (@Component, @Injectable,
            # @Input, @Inject, @Entity, …). Decorators live only in class subtrees.
            if config.ts_module in ("tree_sitter_javascript", "tree_sitter_typescript"):
                _ts_emit_decorator_edges(node, class_nid, stem, source,
                                         ensure_named_node, add_edge)

            if config.ts_module == "tree_sitter_swift" and any(
                c.type == "extension" for c in node.children
            ):
                swift_extensions.append({"nid": class_nid, "label": class_name})

            # Python-specific: inheritance
            if config.ts_module == "tree_sitter_python":
                args = node.child_by_field_name("superclasses")
                if args:
                    for arg in args.children:
                        base_node = _python_base_name_node(arg)
                        if base_node is not None:
                            base = _read_text(base_node, source)
                            base_nid = ensure_named_node(base, line)
                            add_edge(class_nid, base_nid, "inherits", line)

            # Swift-specific: conformance / inheritance
            if config.ts_module == "tree_sitter_swift":
                swift_kind = _swift_declaration_keyword(node) if t == "class_declaration" else "protocol"
                seen_swift_base = False
                for child in node.children:
                    if child.type != "inheritance_specifier":
                        continue
                    base_name: str | None = None
                    user_type_node = None
                    for sub in child.children:
                        if sub.type == "user_type":
                            user_type_node = sub
                            base_name = _swift_user_type_name(sub, source)
                            break
                        if sub.type == "type_identifier":
                            base_name = _read_text(sub, source) or None
                            break
                    if not base_name:
                        continue
                    base_nid = _make_id(stem, base_name)
                    if base_nid not in seen_ids:
                        base_nid = _make_id(base_name)
                        if base_nid not in seen_ids:
                            nodes.append({
                                "id": base_nid,
                                "label": base_name,
                                "file_type": "code",
                                "source_file": "",
                                "source_location": "",
                            })
                            seen_ids.add(base_nid)
                    if t == "protocol_declaration":
                        relation = "inherits"
                    else:
                        relation = _swift_classify_base(
                            base_name, swift_kind, not seen_swift_base,
                            swift_protocol_names, swift_class_names,
                        )
                    seen_swift_base = True
                    add_edge(class_nid, base_nid, relation, line)
                    if user_type_node is not None:
                        for arg_child in user_type_node.children:
                            if arg_child.type != "type_arguments":
                                continue
                            for arg in arg_child.children:
                                if not arg.is_named:
                                    continue
                                refs: list[tuple[str, str]] = []
                                _swift_collect_type_refs(arg, source, True, refs)
                                for ref_name, _role in refs:
                                    target = ensure_named_node(ref_name, line)
                                    add_edge(class_nid, target, "references", line,
                                             context="generic_arg")

            # PHP-specific: extends → inherits, implements → implements, use → mixes_in
            if config.ts_module == "tree_sitter_php":
                def _php_emit_base(base_name: str, rel: str, at_line: int) -> None:
                    if not base_name:
                        return
                    base_nid = _make_id(stem, base_name)
                    if base_nid not in seen_ids:
                        base_nid = _make_id(base_name)
                        if base_nid not in seen_ids:
                            nodes.append({
                                "id": base_nid,
                                "label": base_name,
                                "file_type": "code",
                                "source_file": "",
                                "source_location": "",
                            })
                            seen_ids.add(base_nid)
                    add_edge(class_nid, base_nid, rel, at_line)

                for child in node.children:
                    if child.type == "base_clause":
                        for sub in child.children:
                            if sub.type in ("name", "qualified_name"):
                                _php_emit_base(_php_name_text(sub, source) or "",
                                                "inherits", child.start_point[0] + 1)
                    elif child.type == "class_interface_clause":
                        for sub in child.children:
                            if sub.type in ("name", "qualified_name"):
                                _php_emit_base(_php_name_text(sub, source) or "",
                                                "implements", child.start_point[0] + 1)
                body = node.child_by_field_name("body")
                if body is None:
                    for c in node.children:
                        if c.type == "declaration_list":
                            body = c
                            break
                if body is not None:
                    for member in body.children:
                        if member.type != "use_declaration":
                            continue
                        for sub in member.children:
                            if sub.type in ("name", "qualified_name"):
                                _php_emit_base(_php_name_text(sub, source) or "",
                                                "mixes_in", member.start_point[0] + 1)

            # Kotlin-specific: delegation_specifiers → inherits (constructor_invocation) / implements (user_type)
            if config.ts_module == "tree_sitter_kotlin":
                if node.parent == root and t in ("class_declaration", "object_declaration"):
                    kotlin_local_types[class_name] = any(c.type == "fun" for c in node.children)
                if any(c.type == "class" for c in node.children):
                    class_node["_kotlin_class"] = True
                if t == "type_alias" and node.parent == root:
                    target = next((c for c in node.named_children if c.type in ("user_type", "nullable_type")), None)
                    if target is not None and target.type == "nullable_type":
                        target = next((c for c in target.named_children if c.type == "user_type"), None)
                    # A qualified other.Router must not bind to a local Router by its last segment.
                    if target is not None and not any(c.type == "." for c in target.children):
                        alias_type = _kotlin_type_name(target, source)
                        if alias_type and alias_type not in _kotlin_type_parameters_in_scope(node, source):
                            kotlin_aliases[class_name] = alias_type
                        refs: list[tuple[str, str]] = []
                        _kotlin_collect_type_refs(target, source, False, refs)
                        for ref_name, role in refs:
                            target_nid = ensure_named_node(ref_name, line)
                            if target_nid != class_nid:
                                add_edge(
                                    class_nid,
                                    target_nid,
                                    "references",
                                    line,
                                    context="generic_arg" if role == "generic_arg" else None,
                                )
                for child in node.children:
                    if child.type != "delegation_specifiers":
                        continue
                    for spec in child.children:
                        if spec.type != "delegation_specifier":
                            continue
                        relation = "implements"
                        user_type_node = None
                        for sub in spec.children:
                            if sub.type == "constructor_invocation":
                                relation = "inherits"
                                for inner in sub.children:
                                    if inner.type == "user_type":
                                        user_type_node = inner
                                        break
                                break
                            if sub.type == "user_type":
                                user_type_node = sub
                                break
                            # `class Foo : Bar by baz` wraps the delegated
                            # interface `Bar` in an `explicit_delegation`
                            # node; grab its first `user_type` descendant so
                            # the implements edge (and generic-arg recovery)
                            # still fire.
                            if sub.type == "explicit_delegation":
                                for inner in sub.children:
                                    if inner.type == "user_type":
                                        user_type_node = inner
                                        break
                                break
                        if user_type_node is None:
                            continue
                        base = _kotlin_user_type_name(user_type_node, source)
                        if not base:
                            continue
                        kotlin_bases.setdefault(type_path, set()).add(base)
                        base_nid = ensure_named_node(base, line)
                        add_edge(class_nid, base_nid, relation, line)
                        # A secondary constructor calls super() in the body. Keep
                        # the written name until the JVM index can tell whether
                        # this bare supertype is a class or an interface.
                        if user_type_node.parent == spec and class_node.get("_kotlin_class"):
                            edges[-1]["_kotlin_supertype"] = ".".join(
                                _read_text(c, source) for c in user_type_node.children if c.type in _KOTLIN_IDENTIFIERS
                            )
                        for arg_child in user_type_node.children:
                            if arg_child.type != "type_arguments":
                                continue
                            for arg in arg_child.children:
                                if arg.type == "type_projection":
                                    for inner in arg.children:
                                        if not inner.is_named:
                                            continue
                                        refs: list[tuple[str, str]] = []
                                        _kotlin_collect_type_refs(inner, source, True, refs)
                                        for ref_name, _role in refs:
                                            target = ensure_named_node(ref_name, line)
                                            add_edge(class_nid, target, "references", line,
                                                     context="generic_arg")

                annotation_targets: set[str] = set()
                for anno_name, anno_raw in _kotlin_annotation_names(node, source):
                    target_nid = ensure_named_node(anno_name, line)
                    if target_nid != class_nid and target_nid not in annotation_targets:
                        add_edge(class_nid, target_nid, "references", line, context="attribute")
                        annotation_targets.add(target_nid)
                for ref_name in _kotlin_annotation_class_literal_refs(node, source):
                    target_nid = ensure_named_node(ref_name, line)
                    if target_nid != class_nid and target_nid not in annotation_targets:
                        add_edge(class_nid, target_nid, "references", line, context="attribute")
                        annotation_targets.add(target_nid)

                for c in node.children:
                    if c.type == "primary_constructor":
                        for cp_list in c.children:
                            if cp_list.type == "class_parameters":
                                for cp in cp_list.children:
                                    if cp.type != "class_parameter":
                                        continue
                                    has_val_var = False
                                    for sub in cp.children:
                                        if sub.type in ("val", "var"):
                                            has_val_var = True
                                            break
                                    if not has_val_var:
                                        continue
                                    ptype = None
                                    for sub in cp.children:
                                        if sub.type in ("user_type", "nullable_type", "type_reference"):
                                            ptype = sub
                                            break
                                    if ptype is not None:
                                        cp_line = cp.start_point[0] + 1
                                        refs: list[tuple[str, str]] = []
                                        _kotlin_collect_type_refs(ptype, source, False, refs)
                                        for ref_name, role in refs:
                                            ctx = "generic_arg" if role == "generic_arg" else "field"
                                            target_nid = ensure_named_node(ref_name, cp_line)
                                            if target_nid != class_nid:
                                                add_edge(class_nid, target_nid, "references",
                                                         cp_line, context=ctx)
                                        param_annotation_targets: set[str] = set()
                                        for anno_name, anno_raw in _kotlin_annotation_names(cp, source):
                                            target_nid = ensure_named_node(anno_name, cp_line)
                                            if target_nid != class_nid and target_nid not in param_annotation_targets:
                                                add_edge(class_nid, target_nid, "references",
                                                         cp_line, context="attribute")
                                                param_annotation_targets.add(target_nid)
                                        for ref_name in _kotlin_annotation_class_literal_refs(cp, source):
                                            target_nid = ensure_named_node(ref_name, cp_line)
                                            if target_nid != class_nid and target_nid not in param_annotation_targets:
                                                add_edge(class_nid, target_nid, "references",
                                                         cp_line, context="attribute")
                                                param_annotation_targets.add(target_nid)

            # Ruby: `class Dog < Animal` puts the base class in the `superclass`
            # field (a `<` token followed by a constant or scope_resolution).
            # There was no Ruby branch, so every Ruby inherits edge was dropped.
            if config.ts_module == "tree_sitter_ruby":
                sup = node.child_by_field_name("superclass")
                if sup is not None:
                    base = ""
                    raw_base = ""
                    for sub in sup.children:
                        if sub.type == "constant":
                            base = _read_text(sub, source)
                            raw_base = base
                            break
                        if sub.type == "scope_resolution":
                            raw_base = _read_text(sub, source).strip()
                            consts = [c for c in sub.children if c.type == "constant"]
                            if consts:
                                base = _read_text(consts[-1], source)
                            break
                    if base:
                        base_nid = ensure_named_node(base, line)
                        add_edge(
                            class_nid,
                            base_nid,
                            "inherits",
                            line,
                            metadata={
                                "ruby_superclass_ref": raw_base,
                                "ruby_lexical_scopes": list(
                                    reversed(ruby_lexical_scopes)
                                ),
                            },
                        )

                # `include`/`extend`/`prepend <Const>` in the class/module body ->
                # a `mixes_in` edge to the module (#1668). The module usually lives
                # in another file, so defer resolution to the cross-file Ruby
                # resolver (reusing the #1634 candidate logic and the #1640 module
                # nodes as targets). Only bare/namespaced constant arguments count;
                # `extend self`, `include some_var`, etc. are skipped. A `class <<
                # self` block is scanned too: an `include`/`prepend` there injects
                # the module's methods as the class's own singleton (class) methods
                # — the same relationship `extend <Mod>` expresses in the body — so
                # it must mix in likewise. `class << other` opens a different
                # object's singleton, not the enclosing class's, so only `self`
                # counts.
                _rb_body = _find_body(node, config)
                if _rb_body is not None:
                    _rb_mixin_stmts = list(_rb_body.children)
                    for _sc in _rb_body.children:
                        if _sc.type != "singleton_class":
                            continue
                        _sc_value = _sc.child_by_field_name("value")
                        if _sc_value is None or _sc_value.type != "self":
                            continue
                        _sc_body = _sc.child_by_field_name("body")
                        if _sc_body is not None:
                            _rb_mixin_stmts.extend(_sc_body.children)
                    for _stmt in _rb_mixin_stmts:
                        if _stmt.type != "call" or _stmt.child_by_field_name("receiver") is not None:
                            continue
                        _m = _stmt.child_by_field_name("method")
                        if _m is None or _read_text(_m, source) not in ("include", "extend", "prepend"):
                            continue
                        _args = _stmt.child_by_field_name("arguments")
                        if _args is None:
                            continue
                        for _arg in _args.children:
                            if _arg.type not in ("constant", "scope_resolution"):
                                continue
                            # Full path, not last segment: `include Foo::Bar`
                            # must reference `Foo::Bar`, and truncating
                            # `ActiveSupport::Concern` to `Concern` fabricated
                            # edges to any local `Concern` module (#2302).
                            _mod = _ruby_const_full_name(_arg, source)
                            if _mod:
                                _ruby_mixin_calls.append({
                                    "caller_nid": class_nid,
                                    "callee": _mod,
                                    "is_mixin": True,
                                    "source_file": str_path,
                                    "source_location": f"L{_stmt.start_point[0] + 1}",
                                })

            # C#-specific: inheritance / interface implementation via base_list
            if config.ts_module == "tree_sitter_c_sharp":
                csharp_type_params = _csharp_type_parameters_in_scope(node, source)
                for child in node.children:
                    if child.type != "base_list":
                        continue
                    for sub in child.children:
                        if sub.type not in ("identifier", "generic_name", "qualified_name"):
                            continue
                        base_info = _read_csharp_type_name(sub, source)
                        if base_info is None:
                            continue
                        base, qualified, qualifier = base_info
                        if not base or base in csharp_type_params:
                            continue
                        # A base reference's own arity picks between a
                        # same-named generic/non-generic pair in this file
                        # (`Tween<T> : Effect<T>` must reach `Effect<T>`, not
                        # the unrelated non-generic `Effect`, #4249) — same
                        # arity-in-id convention as the declaration side.
                        # Falls back to the bare name when no arity-suffixed
                        # node exists in this file (an external/cross-file
                        # base, where only the bare-name stub below applies).
                        base_arity = 0
                        if sub.type == "generic_name":
                            for _tal in sub.children:
                                if _tal.type != "type_argument_list":
                                    continue
                                base_arity = sum(
                                    1 for _a in _tal.children if _a.is_named
                                )
                        base_nid = None
                        if base_arity:
                            _arity_nid = _underscore_salted_nid(
                                _make_id(
                                    stem, ".".join(namespace_stack), f"{base}`{base_arity}"
                                ),
                                base, csharp_type_groups,
                            )
                            if _arity_nid in seen_ids:
                                base_nid = _arity_nid
                        if base_nid is None:
                            base_nid = _underscore_salted_nid(
                                _make_id(stem, ".".join(namespace_stack), base),
                                base, csharp_type_groups,
                            )
                        if base_nid not in seen_ids:
                            base_nid = _make_id(base)
                            if base_nid not in seen_ids:
                                nodes.append({
                                    "id": base_nid,
                                    "label": base,
                                    "file_type": "code",
                                    "source_file": "",
                                    "source_location": "",
                                })
                                seen_ids.add(base_nid)
                        # An `interface`'s base_list holds base interfaces, so every
                        # entry is interface inheritance (`inherits`) -- the same way the
                        # Java extractor treats `extends_interfaces`. Only class/struct/
                        # record declarations use the name-based class-vs-interface split.
                        if t == "interface_declaration":
                            relation = "inherits"
                        else:
                            relation = _csharp_classify_base(base, csharp_interface_names)
                        metadata = {"ref_token": base}
                        if qualified:
                            metadata["qualified"] = True
                        if qualifier:
                            metadata["ref_qualifier"] = qualifier
                        add_edge(class_nid, base_nid, relation, line, metadata=metadata)
                        if sub.type == "generic_name":
                            for tal in sub.children:
                                if tal.type != "type_argument_list":
                                    continue
                                for arg in tal.children:
                                    if not arg.is_named:
                                        continue
                                    refs: list[tuple[str, str, bool, str]] = []
                                    _csharp_collect_type_refs(
                                        arg, source, True, refs, csharp_type_params
                                    )
                                    for ref_name, _role, ref_qualified, ref_qualifier in refs:
                                        target = ensure_named_node(ref_name, line)
                                        metadata = {"ref_token": ref_name}
                                        if ref_qualified:
                                            metadata["qualified"] = True
                                        if ref_qualifier:
                                            metadata["ref_qualifier"] = ref_qualifier
                                        add_edge(class_nid, target, "references", line,
                                                 context="generic_arg", metadata=metadata)

            # Java-specific: extends (superclass) / implements (interfaces) / interface-extends
            if config.ts_module in ("tree_sitter_java", "tree_sitter_groovy"):
                def _emit_java_parent(base_name: str, rel: str, at_line: int) -> None:
                    if not base_name:
                        return
                    base_nid = _make_id(stem, base_name)
                    if base_nid not in seen_ids:
                        base_nid = _make_id(base_name)
                        if base_nid not in seen_ids:
                            nodes.append({
                                "id": base_nid,
                                "label": base_name,
                                "file_type": "code",
                                "source_file": "",
                                "source_location": "",
                            })
                            seen_ids.add(base_nid)
                    add_edge(class_nid, base_nid, rel, at_line)

                def _emit_java_parent_type(type_node, rel: str, at_line: int) -> None:
                    refs: list[tuple[str, str]] = []
                    _java_collect_type_refs(type_node, source, False, refs)
                    parent_emitted = False
                    for ref_name, role in refs:
                        if role == "type" and not parent_emitted:
                            _emit_java_parent(ref_name, rel, at_line)
                            parent_emitted = True
                        elif role == "generic_arg":
                            target_nid = ensure_named_node(ref_name, at_line)
                            if target_nid != class_nid:
                                add_edge(class_nid, target_nid, "references", at_line,
                                         context="generic_arg")

                sup = node.child_by_field_name("superclass")
                if sup is not None:
                    for sub in sup.children:
                        if sub.is_named:
                            _emit_java_parent_type(sub, "inherits", line)
                            break

                ifs = node.child_by_field_name("interfaces")
                if ifs is not None:
                    for sub in ifs.children:
                        if sub.type == "type_list":
                            for tid in sub.children:
                                if tid.is_named:
                                    _emit_java_parent_type(tid, "implements", line)

                if t == "interface_declaration":
                    for child in node.children:
                        if child.type == "extends_interfaces":
                            for sub in child.children:
                                if sub.type == "type_list":
                                    for tid in sub.children:
                                        if tid.is_named:
                                            _emit_java_parent_type(tid, "inherits", line)

                annotation_targets: set[str] = set()
                for anno_name, anno_raw in _java_annotation_names(node, source):
                    # An inline-qualified annotation (`@org.pkg.Foo`) keeps its
                    # full dotted name so a bare same-named local class can't
                    # absorb it; _resolve_java_type_references maps internal
                    # FQNs back to their real nodes (#2504). Groovy has no such
                    # resolver pass, so it keeps the legacy bare-name stub.
                    if "." in anno_raw and config.ts_module == "tree_sitter_java":
                        anno_name = anno_raw
                    target_nid = ensure_named_node(anno_name, line)
                    if target_nid != class_nid and target_nid not in annotation_targets:
                        add_edge(class_nid, target_nid, "references", line,
                                 context="attribute")
                        annotation_targets.add(target_nid)
                for ref_name in _java_annotation_class_literal_refs(node, source):
                    target_nid = ensure_named_node(ref_name, line)
                    if target_nid != class_nid and target_nid not in annotation_targets:
                        add_edge(class_nid, target_nid, "references", line,
                                 context="attribute")
                        annotation_targets.add(target_nid)

                if t == "record_declaration":
                    components = node.child_by_field_name("parameters")
                    if components is not None:
                        for component in components.children:
                            if component.type == "formal_parameter":
                                type_node = component.child_by_field_name("type")
                            elif component.type == "spread_parameter":
                                type_node = next(
                                    (
                                        child
                                        for child in component.children
                                        if child.is_named
                                        and child.type not in ("modifiers", "variable_declarator")
                                    ),
                                    None,
                                )
                            else:
                                continue
                            refs: list[tuple[str, str]] = []
                            _java_collect_type_refs(type_node, source, False, refs)
                            component_line = component.start_point[0] + 1
                            for ref_name, role in refs:
                                ctx = "generic_arg" if role == "generic_arg" else "field"
                                target_nid = ensure_named_node(ref_name, component_line)
                                if target_nid != class_nid:
                                    add_edge(class_nid, target_nid, "references",
                                             component_line, context=ctx)

            # Scala: extends_clause carries `extends Base with Trait1 with Trait2`.
            # The first base after `extends` is `inherits`; each subsequent
            # type after `with` is `mixes_in`. Also walk class_parameters for
            # constructor-as-field type references.
            if config.ts_module == "tree_sitter_scala":
                extend = node.child_by_field_name("extend")
                if extend is None:
                    for c in node.children:
                        if c.type == "extends_clause":
                            extend = c
                            break
                if extend is not None:
                    bases: list[tuple[str, int]] = []

                    def scala_base_name(type_node) -> str | None:
                        if type_node.type == "type_identifier":
                            return _read_text(type_node, source)
                        if type_node.type == "stable_type_identifier":
                            tail = next(
                                (
                                    child
                                    for child in reversed(type_node.children)
                                    if child.type in ("type_identifier", "identifier")
                                ),
                                None,
                            )
                            return _read_text(tail, source) if tail is not None else None
                        if type_node.type == "generic_type":
                            base = type_node.child_by_field_name("type")
                            if base is None:
                                base = next(
                                    (
                                        child
                                        for child in type_node.children
                                        if child.type
                                        in ("type_identifier", "stable_type_identifier")
                                    ),
                                    None,
                                )
                            return scala_base_name(base) if base is not None else None
                        return None

                    for c in extend.children:
                        base_name = scala_base_name(c)
                        if base_name is not None:
                            bases.append((base_name, c.start_point[0] + 1))
                    for idx, (base_name, base_line) in enumerate(bases):
                        rel = "inherits" if idx == 0 else "mixes_in"
                        base_nid = ensure_named_node(base_name, base_line)
                        if base_nid != class_nid:
                            add_edge(class_nid, base_nid, rel, base_line)
                for c in node.children:
                    if c.type != "class_parameters":
                        continue
                    for cp in c.children:
                        if cp.type != "class_parameter":
                            continue
                        ptype = cp.child_by_field_name("type")
                        if ptype is None:
                            continue
                        cp_line = cp.start_point[0] + 1
                        refs: list[tuple[str, str]] = []
                        _scala_collect_type_refs(ptype, source, False, refs)
                        for ref_name, role in refs:
                            ctx = "generic_arg" if role == "generic_arg" else "field"
                            target_nid = ensure_named_node(ref_name, cp_line)
                            if target_nid != class_nid:
                                add_edge(class_nid, target_nid, "references",
                                         cp_line, context=ctx)
                # Class-level context bounds (`class Foo[A: Ordering]`, also on
                # traits and enums) are the same typeclass dependency as the
                # method-level case (#2046), so they get the same `type_bound`
                # context, attributed to the class (#4080).
                for c in node.children:
                    if c.type != "type_parameters":
                        continue
                    bound_refs: list[tuple[str, str]] = []
                    _scala_collect_context_bounds(c, source, bound_refs)
                    for ref_name, role in bound_refs:
                        ctx = ("generic_arg" if role == "generic_arg"
                               else "type_bound")
                        target_nid = ensure_named_node(ref_name, line)
                        if target_nid != class_nid:
                            add_edge(class_nid, target_nid, "references",
                                     line, context=ctx)
                # `derives Show, cats.Eq` (on classes and enums) names typeclasses
                # the type depends on, like a context bound (#2048). A qualified
                # name links by its last segment.
                derive = node.child_by_field_name("derive")
                for d in derive.children_by_field_name("type") if derive is not None else ():
                    tail = d if d.type == "type_identifier" else next(
                        (x for x in reversed(d.children) if x.type == "type_identifier"), None)
                    if tail is None:
                        continue
                    d_line = d.start_point[0] + 1
                    target_nid = ensure_named_node(_read_text(tail, source), d_line)
                    if target_nid != class_nid:
                        add_edge(class_nid, target_nid, "references",
                                 d_line, context="derives")

            # C#: a primary constructor (`class Foo(IBar bar)`, C# 12+) declares
            # its dependencies on the type declaration itself rather than in a
            # field or property, so neither the field_declaration nor the
            # property_declaration handler ever sees them — the parameter type
            # got no references edge, and because the name was never registered
            # in csharp_field_types, _csharp_method_receiver_types could not type
            # the receiver either, so calls through it (`bar.Baz()`) lost their
            # calls edge as well. The Scala class_parameters branch directly
            # above is the analogue; Kotlin's is #2063. Grammar note: the list is
            # an UNNAMED child of the declaration, so child_by_field_name(
            # "parameters") returns None and the children must be scanned.
            if config.ts_module == "tree_sitter_c_sharp" and t in (
                "class_declaration",
                "record_declaration",
                "struct_declaration",
            ):
                csharp_type_params = _csharp_type_parameters_in_scope(node, source)
                for c in node.children:
                    if c.type != "parameter_list":
                        continue
                    for param in c.children:
                        if param.type != "parameter":
                            continue
                        ptype = param.child_by_field_name("type")
                        if ptype is None:
                            continue
                        pname = param.child_by_field_name("name")
                        p_line = param.start_point[0] + 1
                        # Receiver binding mirrors the field_declaration rule:
                        # any declared type name (`_Pair`, `pair` are valid
                        # classes; a primitive simply finds no definition), but
                        # never a bare type parameter (`T item`).
                        recv = _csharp_receiver_type_name(ptype, source)
                        if (pname is not None and recv
                                and recv not in csharp_type_params):
                            csharp_field_types.setdefault(class_nid, {})[
                                _read_text(pname, source)
                            ] = recv
                        refs = []
                        _csharp_collect_type_refs(
                            ptype, source, False, refs, csharp_type_params
                        )
                        for ref_name, role, qualified, qualifier in refs:
                            ctx = "generic_arg" if role == "generic_arg" else "field"
                            target_nid = ensure_named_node(ref_name, p_line)
                            if target_nid != class_nid:
                                metadata = {"ref_token": ref_name}
                                if qualified:
                                    metadata["qualified"] = True
                                if qualifier:
                                    metadata["ref_qualifier"] = qualifier
                                add_edge(class_nid, target_nid, "references",
                                         p_line, context=ctx, metadata=metadata)

            # C++-specific: inheritance via base_class_clause (class and struct).
            # tree-sitter-cpp shape:
            #   class_specifier / struct_specifier
            #     base_class_clause
            #       access_specifier? ("public"/"protected"/"private")  -- skip
            #       "virtual"?                                          -- skip
            #       type_identifier                                     -- "Base"
            #       qualified_identifier                                -- "ns::Base"
            #       template_type                                       -- "Vec<int>"
            # Multiple bases are siblings separated by ',' tokens.
            if config.ts_module == "tree_sitter_cpp":
                for child in node.children:
                    if child.type != "base_class_clause":
                        continue
                    for sub in child.children:
                        base = ""
                        template_args_node = None
                        if sub.type == "type_identifier":
                            base = _read_text(sub, source)
                        elif sub.type == "qualified_identifier":
                            # Use the unqualified tail so "std::vector" matches
                            # a "vector" node id if one exists in the graph;
                            # fall back to the full qualified text otherwise.
                            tail = sub.child_by_field_name("name")
                            base = _read_text(tail, source) if tail else _read_text(sub, source)
                        elif sub.type == "template_type":
                            tname = sub.child_by_field_name("name")
                            base = _read_text(tname, source) if tname else _read_text(sub, source)
                            # The base's template_argument_list carries generic
                            # type arguments (class Car : public Base<Dep>). The
                            # Java handler (_emit_java_parent_type) emits these as
                            # generic_arg references; C++ dropped them because we
                            # only emitted the `inherits` edge on the base name.
                            template_args_node = sub.child_by_field_name("arguments")
                        else:
                            continue
                        if not base:
                            continue
                        base_nid = ensure_named_node(base, line)
                        add_edge(class_nid, base_nid, "inherits", line)
                        # Emit a generic_arg reference for each type argument on the
                        # base (Base<Dep> -> Car references Dep). _cpp_collect_type_refs
                        # handles nested/qualified args (Base<std::vector<Dep>>) too.
                        if template_args_node is not None:
                            arg_refs: list[tuple[str, str]] = []
                            for arg in template_args_node.children:
                                if arg.is_named:
                                    _cpp_collect_type_refs(arg, source, True, arg_refs,
                                                           dialect_quals=dialect_type_quals)
                            for ref_name, _role in arg_refs:
                                target_nid = ensure_named_node(ref_name, line)
                                if target_nid != class_nid:
                                    add_edge(class_nid, target_nid, "references",
                                             line, context="generic_arg")

            if config.ts_module == "tree_sitter_typescript" and t == "type_alias_declaration":
                body = ts_object_literal_type(node.child_by_field_name("value"))
                if body is None:
                    return
                # Only direct callable members belong to the alias (direct method
                # signatures and function-typed properties); nested object
                # properties and other type expressions are left alone. The
                # Readonly-shadow check is handled inside ts_object_literal_type.
                for member in body.named_children:
                    if (member.type != "method_signature"
                            and not _ts_function_property(member)
                            and not ts_indexed_callable_property(member)):
                        continue
                    member_name = member.child_by_field_name("name")
                    name = _read_text(member_name, source) if member_name is not None else ""
                    if not normalize_id(name):
                        continue
                    member_nid = _js_member_nid(
                        class_nid, member, name, source, js_member_groups,
                        include_function_properties=True,
                        extra_member_predicate=ts_indexed_callable_property,
                    )
                    member_line = member.start_point[0] + 1
                    add_node(member_nid, f".{name}()", member_line,
                             metadata={"kind": "type_alias_method"})
                    add_edge(class_nid, member_nid, "method", member_line)
                return

            # Find body and recurse. Ruby pushes its scope segments so nested
            # declarations qualify against the enclosing module/class (#2302);
            # ruby_segments is empty for every other language.
            body = _find_body(node, config)
            if body:
                ruby_namespace.extend(ruby_segments)
                if config.ts_module == "tree_sitter_ruby":
                    ruby_lexical_scopes.append(class_name)
                previous_singleton_depth = ruby_singleton_context_depth
                if config.ts_module == "tree_sitter_ruby":
                    ruby_singleton_context_depth = 0
                try:
                    for child in body.children:
                        walk(child, parent_class_nid=class_nid)
                finally:
                    ruby_singleton_context_depth = previous_singleton_depth
                    if config.ts_module == "tree_sitter_ruby":
                        ruby_lexical_scopes.pop()
                    if ruby_segments:
                        del ruby_namespace[-len(ruby_segments):]
            return

        # Event listener property arrays: $listen = [Event::class => [Listener::class]]
        if (t == "property_declaration"
                and parent_class_nid
                and config.event_listener_properties):
            handled_event_listener = False
            for element in node.children:
                if element.type != "property_element":
                    continue
                prop_name: str | None = None
                array_node = None
                for c in element.children:
                    if c.type == "variable_name":
                        for sc in c.children:
                            if sc.type == "name":
                                prop_name = _read_text(sc, source)
                                break
                    elif c.type == "array_creation_expression":
                        array_node = c
                if (prop_name is None
                        or prop_name not in config.event_listener_properties
                        or array_node is None):
                    continue
                handled_event_listener = True
                for entry in array_node.children:
                    if entry.type != "array_element_initializer":
                        continue
                    event_cls: str | None = None
                    listener_arr = None
                    for sub in entry.children:
                        if sub.type == "class_constant_access_expression" and event_cls is None:
                            for sc in sub.children:
                                if sc.is_named and sc.type in ("name", "qualified_name"):
                                    event_cls = _read_text(sc, source)
                                    break
                        elif sub.type == "array_creation_expression":
                            listener_arr = sub
                    if not event_cls or listener_arr is None:
                        continue
                    for listener_entry in listener_arr.children:
                        if listener_entry.type != "array_element_initializer":
                            continue
                        for item in listener_entry.children:
                            if item.type != "class_constant_access_expression":
                                continue
                            for sc in item.children:
                                if sc.is_named and sc.type in ("name", "qualified_name"):
                                    listener_cls = _read_text(sc, source)
                                    line_no = item.start_point[0] + 1
                                    pending_listen_edges.append((event_cls, listener_cls, line_no))
                                    break
                            break
            if handled_event_listener:
                return

        if (config.ts_module == "tree_sitter_c_sharp"
                and t == "constructor_declaration"
                and parent_class_nid):
            # A constructor is a node of its own, like a method, so the calls
            # in its body and initializer are its calls, not the type's
            # (#4246 credited them to the type).
            ctor_name_node = node.child_by_field_name("name")
            ctor_name = _read_text(ctor_name_node, source) if ctor_name_node is not None else ""
            if ctor_name:
                ctor_line = node.start_point[0] + 1
                ctor_nid = csharp_add_constructor(
                    parent_class_nid, ctor_name, node, None, ctor_line,
                    any(c.type == "modifier" and _read_text(c, source) == "static"
                        for c in node.children),
                )
                for part in node.children:
                    if part.type == "constructor_initializer":
                        csharp_method_scopes[id(part)] = (node, parent_class_nid)
                        function_bodies.append((ctor_nid, part))
                        keyword = next((c.type for c in part.children
                                        if c.type in ("base", "this")), None)
                        if keyword is not None:
                            csharp_ctor_records.append({
                                "caller_nid": ctor_nid,
                                "lang": "csharp",
                                "csharp_ctor_init": keyword,
                                "arity": _csharp_creation_argc(part),
                                "source_file": str_path,
                                "source_location": f"L{part.start_point[0] + 1}",
                            })
                ctor_body = node.child_by_field_name("body")
                if ctor_body is not None:
                    csharp_method_scopes[id(ctor_body)] = (node, parent_class_nid)
                    function_bodies.append((ctor_nid, ctor_body))

        if (config.ts_module == "tree_sitter_c_sharp"
                and t == "indexer_declaration"
                and parent_class_nid):
            # `this[int i]` is a property with parameters: a `this[]` node
            # beside the properties, so its accessors' calls have a caller.
            # Overloads (`this[int]`, `this[string]`) are salted by signature
            # like methods (#4584); a member spelled `This` keeps its id.
            signature, meta = _csharp_method_signature(node, source)
            explicit = next((c for c in node.children
                             if c.type == "explicit_interface_specifier"), None)
            if explicit is not None:
                # `IList<T>.this[int]` and `IList.this[int]` are two indexers.
                signature = "".join(_read_text(explicit, source).split()) + signature
            indexer_line = node.start_point[0] + 1
            indexer_nid = _make_id(parent_class_nid, "this")
            if indexer_nid in csharp_member_ids:
                indexer_nid = _make_id(indexer_nid, hashlib.sha1(
                    b"this[]", usedforsecurity=False).hexdigest()[:6])
            group = csharp_indexer_overloads.setdefault(indexer_nid, {})
            if group and signature not in group:
                indexer_nid = _make_id(indexer_nid, hashlib.sha1(
                    signature.encode("utf-8"), usedforsecurity=False).hexdigest()[:6])
            add_node(indexer_nid, "this[]", indexer_line,
                     metadata={**meta, "signature": signature, "kind": "indexer"})
            if signature not in group and nodes and nodes[-1]["id"] == indexer_nid:
                group[signature] = nodes[-1]
            add_edge(parent_class_nid, indexer_nid, "defines", indexer_line, context="field")
            csharp_queue_member_bodies(indexer_nid, node, parent_class_nid)
            return

        if (config.ts_module == "tree_sitter_c_sharp"
                and t in ("operator_declaration", "conversion_operator_declaration")
                and parent_class_nid):
            # A user-defined operator or conversion is a static method with a
            # body, so it is a member node and its calls are its own. Its name
            # is spelled the way C# writes it (`operator +`, `operator int`)
            # and is never a call name, so the id always carries the
            # signature: several conversions share one parameter list.
            if t == "operator_declaration":
                op = node.child_by_field_name("operator")
                op_name = "operator " + (_read_text(op, source) if op is not None else "")
                op_key = op_name
            else:
                to_type = node.child_by_field_name("type")
                op_name = "operator " + (
                    "".join(_read_text(to_type, source).split()) if to_type is not None else ""
                )
                direction = next((c.type for c in node.children
                                  if c.type in ("implicit", "explicit")), "")
                op_key = f"{direction} {op_name}"
            signature, meta = _csharp_method_signature(node, source)
            signature = f"{op_key}:{signature}"
            op_line = node.start_point[0] + 1
            op_nid = _make_id(parent_class_nid, "operator", hashlib.sha1(
                signature.encode("utf-8"), usedforsecurity=False).hexdigest()[:6])
            add_node(op_nid, f".{op_name}()", op_line,
                     metadata={**meta, "signature": signature, "kind": "operator"})
            add_edge(parent_class_nid, op_nid, "method", op_line)
            op_body = node.child_by_field_name("body")
            if op_body is not None:
                csharp_method_scopes[id(op_body)] = (node, parent_class_nid)
                function_bodies.append((op_nid, op_body))
            return

        if (config.ts_module == "tree_sitter_c_sharp"
                and t in ("field_declaration", "property_declaration",
                          "event_field_declaration")
                and parent_class_nid):
            # `private readonly Client _c = Factory.Build();`: the value runs
            # when the type or an instance is set up, before any constructor
            # body, so its calls belong to the type, as a Java field
            # initializer's do (#6132).
            for value in _csharp_initializer_values(node):
                initializer_nodes.append((parent_class_nid, value))
                csharp_method_scopes[id(value)] = (value, parent_class_nid)

        if (config.ts_module == "tree_sitter_c_sharp"
                and t == "field_declaration"
                and parent_class_nid):
            type_node = node.child_by_field_name("type")
            if type_node is None:
                for child in node.children:
                    if child.type == "variable_declaration":
                        type_node = child.child_by_field_name("type")
                        if type_node is not None:
                            break
            type_info = _read_csharp_type_name(type_node, source)
            if type_info:
                type_name, qualified, qualifier = type_info
                csharp_type_params = _csharp_type_parameters_in_scope(
                    type_node if type_node is not None else node, source
                )
                if not type_name or type_name in csharp_type_params:
                    return
                # Record the field's declared type for the method-scoped
                # receiver tables (#2299) — the C# twin of java_field_types.
                # Any declared type name, as for properties: `_Pair` and `pair`
                # are valid classes, and a primitive simply finds no definition.
                if type_name:
                    fields = csharp_field_types.setdefault(parent_class_nid, {})
                    elem_type = _csharp_element_type_name(type_node, source)
                    loop_elems = _csharp_loop_element_types(type_node, source)
                    for child in node.children:
                        if child.type != "variable_declaration":
                            continue
                        for declarator in child.children:
                            if declarator.type != "variable_declarator":
                                continue
                            name_node = declarator.child_by_field_name("name") or next(
                                (g for g in declarator.children
                                 if g.type == "identifier"),
                                None,
                            )
                            if name_node is not None:
                                fields[_read_text(name_node, source)] = type_name
                                if elem_type:
                                    # `_items[i].M()` reads an element (#4246)
                                    fields[_read_text(name_node, source) + "[]"] = elem_type
                                for suffix, loop_elem in loop_elems.items():
                                    # `foreach (var x in _items)` yields one
                                    fields[_read_text(name_node, source) + suffix + "{}"] = loop_elem
                line = node.start_point[0] + 1
                # Walk the whole type expression rather than only its outer name, so
                # `Box<Widget>` yields the Box field ref AND the Widget generic_arg ref.
                # Reading just the outer name left every generic argument in field
                # position unlinked -- `IDbContextFactory<SomeContext>` lost SomeContext,
                # and `Mock<IThing>` lost IThing across entire test suites. The C#
                # property_declaration handler below and the tree_sitter_java
                # field_declaration handler beside it already do exactly this; C# fields
                # were the odd one out.
                refs: list[tuple[str, str, bool, str]] = []
                _csharp_collect_type_refs(
                    type_node, source, False, refs, csharp_type_params
                )
                for ref_name, role, ref_qualified, ref_qualifier in refs:
                    ctx = "generic_arg" if role == "generic_arg" else "field"
                    target_nid = ensure_named_node(ref_name, line)
                    if target_nid != parent_class_nid:
                        metadata = {"ref_token": ref_name}
                        if ref_qualified:
                            metadata["qualified"] = True
                        if ref_qualifier:
                            metadata["ref_qualifier"] = ref_qualifier
                        add_edge(parent_class_nid, target_nid, "references",
                                 line, context=ctx, metadata=metadata)
            return

        if (config.ts_module == "tree_sitter_c_sharp"
                and t == "property_declaration"
                and parent_class_nid):
            # C# auto-properties (`public Widget Main { get; set; }`) are the
            # idiomatic way to declare state, yet only field_declaration was
            # handled — so property types produced no references edge. Unlike a
            # field, a property exposes its type on the node directly (no
            # variable_declaration wrapper), so read it straight off the `type`
            # field. Use _csharp_collect_type_refs (like the Java/PHP/Kotlin
            # siblings) so `List<Widget>` yields both the List field ref and the
            # Widget generic_arg ref.
            # A property becomes a node, the way a C++ data member does. Fields
            # stay out: the id recipe casefolds and strips leading underscores, so
            # `_count` and `Count` normalize to the same id, and emitting both
            # would hand the node to whichever the parser reached first — in
            # practice the private backing field, hiding the public member behind
            # it. See #3006 for the follow-up.
            prop_node_name = node.child_by_field_name("name")
            if prop_node_name is not None:
                property_name = _read_text(prop_node_name, source)
                if property_name:
                    property_line = node.start_point[0] + 1
                    property_nid = _underscore_salted_nid(
                        _make_id(parent_class_nid, property_name),
                        property_name, csharp_member_groups,
                    )
                    if property_nid not in seen_ids:
                        add_node(property_nid, property_name, property_line)
                        add_edge(parent_class_nid, property_nid, "defines",
                                 property_line, context="field")
                        # Only the declaration that owns the node: an id
                        # another member already took (a method spelled
                        # like an explicit `IFoo.Name` property) must not
                        # be credited with this property's calls.
                        csharp_queue_member_bodies(property_nid, node, parent_class_nid)
            type_node = node.child_by_field_name("type")
            if type_node is not None:
                # Record the property's declared type for the method-scoped
                # receiver tables (#2299), like a field: `Main.Render()` on a
                # `public Widget Main { get; set; }` types Main as Widget.
                prop_name_node = node.child_by_field_name("name")
                prop_type = _csharp_receiver_type_name(type_node, source)
                if prop_name_node is not None and prop_type:
                    csharp_field_types.setdefault(parent_class_nid, {})[
                        _read_text(prop_name_node, source)
                    ] = prop_type
                    prop_elem = _csharp_element_type_name(type_node, source)
                    if prop_elem:
                        csharp_field_types[parent_class_nid][
                            _read_text(prop_name_node, source) + "[]"
                        ] = prop_elem
                    for suffix, loop_elem in _csharp_loop_element_types(type_node, source).items():
                        csharp_field_types[parent_class_nid][
                            _read_text(prop_name_node, source) + suffix + "{}"
                        ] = loop_elem
                line = node.start_point[0] + 1
                refs: list[tuple[str, str, bool, str]] = []
                _csharp_collect_type_refs(type_node, source, False, refs)
                for ref_name, role, qualified, qualifier in refs:
                    ctx = "generic_arg" if role == "generic_arg" else "field"
                    target_nid = ensure_named_node(ref_name, line)
                    if target_nid != parent_class_nid:
                        metadata = {"ref_token": ref_name}
                        if qualified:
                            metadata["qualified"] = True
                        if qualifier:
                            metadata["ref_qualifier"] = qualifier
                        add_edge(parent_class_nid, target_nid, "references",
                                 line, context=ctx, metadata=metadata)
            return

        if (config.ts_module == "tree_sitter_java"
                and t == "field_declaration"
                and parent_class_nid):
            field_names = _java_declarator_names(node, source)
            java_field_names.setdefault(parent_class_nid, set()).update(field_names)
            type_node = node.child_by_field_name("type")
            if type_node is not None:
                receiver_type = _java_receiver_type_name(type_node, source)
                if receiver_type:
                    fields = java_field_types.setdefault(parent_class_nid, {})
                    for field_name in field_names:
                        fields[field_name] = receiver_type
                    # `Type.FIELD.m()` (#5149) reads a static field. An instance
                    # field of the same name is not visible through the class.
                    if _java_has_modifier(node, "static"):
                        static_fields = java_static_field_types.setdefault(parent_class_nid, {})
                        for field_name in field_names:
                            static_fields[field_name] = receiver_type
                # Lombok @Getter (#5148): the getter is real at compile time,
                # so it gets the node a hand-written one would, and its return
                # type types a chain such as `Model.getInstance().work()`.
                for getter in _java_lombok_getters(node, source):
                    getter_nid = _make_id(parent_class_nid, getter)
                    if any(n["id"] == getter_nid for n in nodes):
                        continue
                    getter_line = node.start_point[0] + 1
                    add_node(getter_nid, f".{getter}()", getter_line,
                             metadata={"arity": 0, "signature": "", "lombok": "Getter"})
                    add_edge(parent_class_nid, getter_nid, "method", getter_line)
                    java_return_types[getter_nid] = receiver_type
                line = node.start_point[0] + 1
                refs: list[tuple[str, str]] = []
                _java_collect_type_refs(type_node, source, False, refs)
                for ref_name, role in refs:
                    ctx = "generic_arg" if role == "generic_arg" else "field"
                    target_nid = ensure_named_node(ref_name, line)
                    if target_nid != parent_class_nid:
                        add_edge(parent_class_nid, target_nid, "references",
                                 line, context=ctx)
            # `private final Log log = LogFactory.getLog(A.class);`: the value is
            # code that runs when the class or instance is set up, so its calls
            # belong to the class, as a Kotlin property initializer's do (#2565).
            for declarator in ([] if _java_in_anonymous_class(node)
                               else node.children_by_field_name("declarator")):
                value = declarator.child_by_field_name("value")
                if value is not None:
                    initializer_nodes.append((parent_class_nid, value))
                    java_method_scopes[id(value)] = (value, parent_class_nid)
            return

        if (config.ts_module == "tree_sitter_java"
                and parent_class_nid
                and (t == "static_initializer"
                     or (t == "block" and node.parent is not None
                         and node.parent.type in ("class_body", "enum_body_declarations")))
                and not _java_in_anonymous_class(node)):
            # `static { register(); }` and an instance initializer `{ init(); }`
            # have no node of their own: credit their calls to the class, as a
            # Kotlin `init` block's are (#4935). Its locals are scoped like a
            # method's, so it gets a receiver table of its own. The walk goes on
            # into the block: an anonymous or local class declared in it has
            # methods of its own, which walk_calls leaves to their own bodies.
            initializer_nodes.append((parent_class_nid, node))
            java_method_scopes[id(node)] = (node, parent_class_nid)

        if (config.ts_module == "tree_sitter_java"
                and t == "annotation_type_element_declaration"
                and parent_class_nid):
            type_node = node.child_by_field_name("type")
            line = node.start_point[0] + 1
            refs: list[tuple[str, str]] = []
            _java_collect_type_refs(
                type_node, source, False, refs, preserve_qualified=True
            )
            for ref_name, role in refs:
                ctx = "generic_arg" if role == "generic_arg" else "return_type"
                target_nid = ensure_named_node(ref_name, line)
                if target_nid != parent_class_nid:
                    add_edge(parent_class_nid, target_nid, "references",
                             line, context=ctx)
            return

        if (config.ts_module == "tree_sitter_php" and parent_class_nid
                and t in ("const_declaration", "property_declaration")):
            # #4648: Scope::MEMBER accesses in class-level initializers sit
            # outside any function body, so emit their references_constant here.
            seen_here: set[str] = set()
            stack = list(node.children)
            while stack:
                sub = stack.pop()
                if sub.type == "class_constant_access_expression":
                    tgt = _php_const_ref_target(sub)
                    if tgt is not None and tgt != parent_class_nid and tgt not in seen_here:
                        seen_here.add(tgt)
                        add_edge(parent_class_nid, tgt, "references_constant",
                                 sub.start_point[0] + 1)
                stack.extend(sub.children)

        if (config.ts_module == "tree_sitter_php"
                and t == "property_declaration"
                and parent_class_nid):
            for c in node.children:
                if c.type not in ("named_type", "primitive_type", "nullable_type",
                                   "union_type", "intersection_type", "optional_type"):
                    continue
                line = node.start_point[0] + 1
                refs: list[tuple[str, str]] = []
                raws: list[str] = []
                _php_collect_type_refs(c, source, False, refs, raws)
                for (ref_name, role), raw_name in zip(refs, raws):
                    ctx = "generic_arg" if role == "generic_arg" else "field"
                    php_type_reference(parent_class_nid, parent_class_nid, ref_name,
                                       raw_name, ctx, line)
                break
            # A default (`protected $casts = ['status' => Status::class]`) is walked
            # as the class's own expression, like the Kotlin/Swift initializers.
            for element in node.children:
                if element.type != "property_element":
                    continue
                seen_eq = False
                for default in element.children:
                    if not default.is_named:
                        seen_eq = seen_eq or default.type == "="
                    elif seen_eq:
                        initializer_nodes.append((parent_class_nid, default))
            return

        if (config.ts_module == "tree_sitter_kotlin"
                and t == "anonymous_initializer"):
            # `init { ... }` has no node of its own, so its calls had no source
            # to attach to (#4935). Hand the block to walk_calls the way #2565
            # does a property initializer, with the same owner: the enclosing
            # class, or the file node for a nested one.
            initializer_nodes.append((parent_class_nid or file_nid, node))
            return

        if (config.ts_module == "tree_sitter_kotlin"
                and t == "property_declaration"):
            # Field-type references stay class-gated: top-level properties keep
            # their pre-#2565 (no-references) behavior unchanged.
            if parent_class_nid:
                # #3884: the annotation loop below also reads `line`. An annotated
                # property with an inferred type has no type node, so assigning
                # `line` only inside that branch raised UnboundLocalError and
                # _safe_extract dropped the whole file.
                line = node.start_point[0] + 1
                type_node = _kotlin_property_type_node(node)
                if type_node is not None:
                    refs: list[tuple[str, str]] = []
                    _kotlin_collect_type_refs(type_node, source, False, refs)
                    for ref_name, role in refs:
                        ctx = "generic_arg" if role == "generic_arg" else "field"
                        target_nid = ensure_named_node(ref_name, line)
                        if target_nid != parent_class_nid:
                            add_edge(parent_class_nid, target_nid, "references", line, context=ctx)
                annotation_targets: set[str] = set()
                for anno_name, anno_raw in _kotlin_annotation_names(node, source):
                    target_nid = ensure_named_node(anno_name, line)
                    if target_nid != parent_class_nid and target_nid not in annotation_targets:
                        add_edge(parent_class_nid, target_nid, "references", line, context="attribute")
                        annotation_targets.add(target_nid)
                for ref_name in _kotlin_annotation_class_literal_refs(node, source):
                    target_nid = ensure_named_node(ref_name, line)
                    if target_nid != parent_class_nid and target_nid not in annotation_targets:
                        add_edge(parent_class_nid, target_nid, "references", line, context="attribute")
                        annotation_targets.add(target_nid)
            # #2565: seed the initializer into initializer_nodes so walk_calls
            # collects its calls (`val repo = createRepo()`), which previously
            # died at the `return` below. Seeding the WHOLE expression (not just
            # call_types) lets walk_calls recurse into nested argument calls
            # (`HttpClient(base())`) and lambda bodies; a literal initializer
            # (`val plain = 5`) contains no call and yields nothing. The
            # explicit type, if any, lives inside variable_declaration BEFORE
            # the `=`, so post-`=` named children are only the initializer.
            # Top-level properties attribute to the file node.
            owner_nid = parent_class_nid or file_nid
            seen_eq = False
            for child in node.children:
                if not child.is_named:
                    seen_eq = seen_eq or child.type == "="
                    continue
                if seen_eq:                              # `= expr` initializer
                    initializer_nodes.append((owner_nid, child))
                elif child.type == "property_delegate":  # `by lazy { ... }` / any delegate
                    for sub in child.children:
                        if sub.is_named:
                            initializer_nodes.append((owner_nid, sub))
            return

        if (config.ts_module == "tree_sitter_swift"
                and t == "property_declaration"
                and parent_class_nid):
            line = node.start_point[0] + 1
            prop_type: str | None = None
            type_anno = _swift_property_type_node(node)
            if type_anno is not None:
                prop_type = _swift_receiver_type_name(type_anno, source)
                refs: list[tuple[str, str]] = []
                _swift_collect_type_refs(type_anno, source, False, refs)
                for ref_name, role in refs:
                    ctx = "generic_arg" if role == "generic_arg" else "field"
                    target_nid = ensure_named_node(ref_name, line)
                    if target_nid != parent_class_nid:
                        add_edge(parent_class_nid, target_nid, "references", line, context=ctx)
                    if prop_type is None and role == "type":
                        prop_type = ref_name
            # #1356 Stage 1: walk the initializer so a constructor call
            # (`let vm = VM()`) produces a calls edge. #1356 Stage 2a: when the
            # property has no type annotation, infer its type from the
            # constructor so `vm.update()` later resolves to VM.
            pending_factory: tuple[str, str] | None = None
            for child in node.children:
                if child.type in config.call_types:
                    initializer_nodes.append((parent_class_nid, child))
                    if prop_type is None:
                        ctor = _swift_constructor_type(child, source)
                        if ctor is not None:
                            prop_type = ctor
                        else:
                            # #2561: `let x = Factory.make()` — no in-file type;
                            # stash the label-only binding for corpus-side
                            # resolution against make's plain return type.
                            pending_factory = _swift_factory_call(child, source)
                # #1604 Stage 2b: `let x = Type.shared` (or any `Type.staticProp`)
                # binds x to Type via a static-member access, which is a
                # navigation_expression, not a constructor call. Infer x's type from
                # the uppercase head so later `x.method()` calls resolve to Type. This
                # is the singleton idiom (`Type.shared`) cached into a local var and
                # called on a subsequent line — extremely common in Swift.
                elif child.type == "navigation_expression" and prop_type is None:
                    head = child.children[0] if child.children else None
                    if head is not None and head.type == "simple_identifier":
                        htext = _read_text(head, source)
                        if htext and htext[:1].isupper():
                            prop_type = htext
            # #2561: `@Environment(Store.self) var store` names the property's
            # type only inside the attribute argument (modifiers > attribute),
            # which the direct-children scan above never reaches. Last resort:
            # annotation and constructor inference keep priority.
            if prop_type is None:
                prop_type = _swift_attribute_type_name(node, source)
            prop_name = _swift_property_name(node, source)
            if prop_name and prop_type:
                type_table[prop_name] = prop_type
            elif (prop_name and pending_factory is not None
                  and prop_name not in swift_factory_bindings):
                swift_factory_bindings[prop_name] = pending_factory
            # #2181: a computed property (`var body: some View { … }`) or an
            # observed one (`willSet`/`didSet`) carries a body that the branches
            # above never emitted — so the property node AND every call inside it
            # were dropped. For SwiftUI this erases the whole view layer, since
            # `body` is a computed property. Emit a function-like member node and
            # defer its body to the call-walk via function_bodies (mirroring how
            # methods register their bodies). Stored properties have no such body
            # child, so their behaviour is unchanged (no regression).
            comp_bodies = [c for c in node.children
                           if c.type in ("computed_property", "willset_didset_block")]
            if comp_bodies and prop_name:
                prop_nid = _make_id(parent_class_nid, prop_name)
                add_node(prop_nid, f".{prop_name}", line)
                add_edge(parent_class_nid, prop_nid, "method", line)
                for body_block in comp_bodies:
                    function_bodies.append((prop_nid, body_block))
            return

        if (config.ts_module == "tree_sitter_scala"
                and t in ("val_definition", "var_definition", "type_definition")):
            # Scala 3 drops the boilerplate wrapper: `val`/`var` can be written
            # directly at file scope with no enclosing object/class/trait. Gating
            # on `parent_class_nid` therefore dropped every type reference a
            # file-scope binding makes -- the parsed shape is identical to the
            # in-class case (both carry a `type` field), so the missing container
            # was the only difference, and the binding vanished from the graph
            # entirely rather than degrading (#2054). This is the Scala instance
            # of the same generic defect already fixed for Python (#1050): a
            # position that legitimately has no container must fall back to the
            # file node rather than be skipped. Reuses the owner idiom from the
            # property branch above.
            #
            # `type_definition` joins the tuple for the same reason (#2049): a
            # type alias, an `opaque type` and a `match type` all declare a
            # dependency on the types they name, and all three carry the RHS
            # under the same `type` field, so the existing walk applies verbatim.
            # Only the *edges* are in scope here -- the alias still gets no node
            # of its own, which is a separate accepted tradeoff shared with
            # `val`/`given` bindings.
            owner_nid = parent_class_nid or file_nid
            type_node = node.child_by_field_name("type")
            if type_node is not None:
                line = node.start_point[0] + 1
                refs: list[tuple[str, str]] = []
                _scala_collect_type_refs(type_node, source, False, refs)
                for ref_name, role in refs:
                    ctx = "generic_arg" if role == "generic_arg" else "field"
                    target_nid = ensure_named_node(ref_name, line)
                    if target_nid != owner_nid:
                        add_edge(owner_nid, target_nid, "references",
                                 line, context=ctx)
            # fall through so any call expressions in the initializer get walked

        # Scala: `self: Logging with Database =>` (or `this: T =>`) declares a
        # structural precondition on the enclosing type, not a mixin/reference.
        # self_type carries no field names, so the type node is found
        # positionally: the binder identifier is named[0], the type (when
        # present) is named[1]. `self =>` binds a name with no type at all, so
        # len(named) < 2 correctly yields no type node rather than misreading
        # the binder as a type. _scala_collect_type_refs already handles every
        # shape a self-type's type position can take (type_identifier,
        # compound_type for `with`, refinement bodies via compound_type) --
        # reused unchanged.
        if (config.ts_module == "tree_sitter_scala"
                and t == "self_type"
                and parent_class_nid):
            named = [c for c in node.children if c.is_named]
            type_node = named[1] if len(named) >= 2 else None
            if type_node is not None:
                line = node.start_point[0] + 1
                refs: list[tuple[str, str]] = []
                _scala_collect_type_refs(type_node, source, False, refs)
                for ref_name, role in refs:
                    target_nid = ensure_named_node(ref_name, line)
                    if target_nid != parent_class_nid:
                        add_edge(parent_class_nid, target_nid, "requires", line)
            return

        if (config.ts_module == "tree_sitter_cpp"
                and (t == "field_declaration" or (
                    t == "declaration" and node.parent is not None
                    and node.parent.type == "template_declaration"))
                and parent_class_nid):
            # Skip method prototypes (field_declaration with a function_declarator
            # is a member-function declaration, not a data member).
            decls = list(node.children_by_field_name("declarator"))
            is_method = any(
                d.type == "function_declarator"
                or (d.type in ("pointer_declarator", "reference_declarator")
                    and any(c.type == "function_declarator" for c in d.children))
                for d in decls
            )
            type_node = node.child_by_field_name("type")
            # A nested type (`class Inner { … };` inside a class body) is a
            # field_declaration whose `type` field IS the class_specifier, so
            # returning from this branch used to drop Inner and everything it
            # declares — silently, with no parse error (#2876). Walk it as a
            # class instead: the engine's existing nested-type handling gives
            # it a `contains` edge from the enclosing type. The declarator loop
            # below still runs, since `class Inner { } inst;` declares a member
            # alongside the type.
            # `enum_specifier` is now in C++'s `class_types` (#3939), so a nested
            # `enum` / `enum class` inside a class or namespace body is recovered
            # the same way: it gets a `contains` edge from the enclosing type and
            # its enumerators get `case_of` edges via `_cpp_extra_walk`. Nested
            # class/struct types (#2876) are recovered through the same branch.
            is_nested_type = (
                type_node is not None
                and type_node.type in config.class_types
                and type_node.child_by_field_name("body") is not None
            )
            if is_nested_type:
                walk(type_node, parent_class_nid)
            if not is_method and not is_nested_type:
                if type_node is not None:
                    line = node.start_point[0] + 1
                    refs: list[tuple[str, str]] = []
                    _cpp_collect_type_refs(type_node, source, False, refs,
                                           dialect_quals=dialect_type_quals)
                    for ref_name, role in refs:
                        ctx = "generic_arg" if role == "generic_arg" else "field"
                        target_nid = ensure_named_node(ref_name, line)
                        if target_nid != parent_class_nid:
                            add_edge(parent_class_nid, target_nid, "references",
                                     line, context=ctx)
            # Emit a node for each declarator. Use children_by_field_name so we
            # only visit declarator children, not the type node (which would give
            # us the type name, not the field name). Handles int x, y; via
            # multiple declarator fields and static const int MAX = 100; via the
            # init_declarator → field_identifier recursion in _get_cpp_func_name.
            #
            # A declarator that is a function_declarator is a member-FUNCTION
            # declaration — a prototype, a `virtual f();`, or a pure virtual
            # `virtual f() = 0;` — not a data member. It was being emitted as a
            # `defines` field (bare label, no `()`), so a pure-virtual interface
            # class had no method nodes and an override/call had nothing to bind
            # to. Emit it with the same shape the function_definition branch uses
            # (a `.name()` label, a `method` edge, callable) so the declaration
            # and its out-of-line/overriding definition share one node — parity
            # with the Java/TS/Scala abstract-method contract.
            for decl in decls:
                name = _get_cpp_func_name(decl, source)
                if not name:
                    continue
                line = decl.start_point[0] + 1
                member_nid = _make_id(parent_class_nid, name)
                decl_is_method = _cpp_is_method_declarator(decl)
                if decl_is_method:
                    member_nid = _cpp_member_nid(
                        parent_class_nid, node, name, source, cpp_member_groups
                    )
                    add_node(member_nid, f".{name}()", line)
                    add_edge(parent_class_nid, member_nid, "method", line)
                    callable_def_nids.add(member_nid)
                    cpp_qualified_names[member_nid] = _cpp_qualified_name(node, name, source)
                    member_node = next(n for n in nodes if n["id"] == member_nid)
                    member_node.setdefault("_cpp_member_records", []).append(
                        _cpp_member_record(node, decl, name, source))
                else:
                    add_node(member_nid, name, line)
                    add_edge(parent_class_nid, member_nid, "defines", line, context="field")
            return

        # Ruby's `class << self` contains ordinary `method` nodes. Keep them
        # attached to the lexical class and record singleton dispatch kind.
        if (
            config.ts_module == "tree_sitter_ruby"
            and t == "singleton_class"
            and parent_class_nid
        ):
            value = node.child_by_field_name("value")
            body = node.child_by_field_name("body")
            if value is not None and _read_text(value, source) == "self" and body:
                if _ruby_body_has_lookup_barrier(body, source):
                    class_node = next(
                        n for n in nodes if n["id"] == parent_class_nid
                    )
                    class_metadata = dict(class_node.get("metadata") or {})
                    class_metadata["ruby_lookup_unsafe"] = True
                    class_node["metadata"] = sanitize_metadata(class_metadata)
                ruby_singleton_context_depth += 1
                try:
                    for child in body.children:
                        walk(child, parent_class_nid=parent_class_nid)
                finally:
                    ruby_singleton_context_depth -= 1
                return

        if (config.ts_module == "tree_sitter_typescript"
                and t == "property_signature"
                and parent_class_nid
                and node.parent is not None
                and node.parent.type == "interface_body"
                and ts_indexed_callable_property(node)):
            member_name = node.child_by_field_name("name")
            prop_name = _read_text(member_name, source) if member_name is not None else ""
            if prop_name:
                sanitized_prop = (
                    config.sanitize_symbol_name_fn(prop_name)
                    if config.sanitize_symbol_name_fn is not None
                    else prop_name
                )
                if normalize_id(sanitized_prop):
                    prop_nid = _js_member_nid(
                        parent_class_nid, node, sanitized_prop, source, js_member_groups,
                        extra_member_predicate=ts_indexed_callable_property,
                    )
                    prop_line = node.start_point[0] + 1
                    add_node(prop_nid, f".{prop_name}()", prop_line)
                    add_edge(parent_class_nid, prop_nid, "method", prop_line)
            return

        # Function types
        lua_function_name = lua_function_names.get(node) if lua_function_names else None
        if t in config.function_types or lua_function_name:
            # Swift deinit/subscript have no name field — resolve before generic fallback
            if lua_function_name:
                func_name: str | None = lua_function_name
            elif t == "deinit_declaration":
                func_name = "deinit"
            elif t == "subscript_declaration":
                func_name = "subscript"
            elif config.resolve_function_name_fn is not None:
                # C/C++ style: use declarator
                declarator = node.child_by_field_name("declarator")
                func_name = None
                if declarator:
                    func_name = config.resolve_function_name_fn(declarator, source)
            else:
                name_node = node.child_by_field_name(config.name_field)
                if name_node is None:
                    for child in node.children:
                        if child.type in config.name_fallback_child_types:
                            name_node = child
                            break
                func_name = _read_text(name_node, source) if name_node else None

            if not func_name:
                if config.ts_module == "tree_sitter_php" and t in ("anonymous_function", "arrow_function"):
                    route_name = _php_get_route_name(node, source)
                    if route_name:
                        func_name = route_name
                    else:
                        # Stable ordinal scoped to the enclosing class/file (#3409)
                        _scope_key = parent_class_nid or stem
                        php_closure_counts[_scope_key] = php_closure_counts.get(_scope_key, 0) + 1
                        func_name = "{closure#" + str(php_closure_counts[_scope_key]) + "}"
                else:
                    return
            if config.ts_module == "tree_sitter_cpp" and "<" in func_name:
                primary_name = _cpp_primary_template_function_name(node, source, cpp_classes)
                primary_qualified = _cpp_qualified_name(node, primary_name, source) if primary_name else ""
                if (primary_name is not None
                        and primary_qualified
                        and cpp_qualified_names.get(_make_id(stem, primary_name))
                        == primary_qualified):
                    func_name = primary_name
            sanitized_name = (
                config.sanitize_symbol_name_fn(func_name)
                if config.sanitize_symbol_name_fn is not None
                else func_name
            )
            # A name that normalizes to nothing collapses `_make_id(prefix, name)`
            # onto the (absolute-path-derived) prefix, leaking the scan path and
            # colliding with the file/class node (#1899). No graph signal; skip.
            if not normalize_id(sanitized_name):
                return

            line = node.start_point[0] + 1
            overload_stub = (config.ts_module == "tree_sitter_python"
                             and _python_is_overload(node, source))
            ruby_method_kind = None
            if config.ts_module == "tree_sitter_ruby" and parent_class_nid:
                if t == "singleton_method":
                    singleton_object = node.child_by_field_name("object")
                    if (
                        ruby_singleton_context_depth == 0
                        and singleton_object is not None
                        and _read_text(singleton_object, source) == "self"
                    ):
                        ruby_method_kind = "singleton"
                    else:
                        ruby_method_kind = "ambiguous"
                elif ruby_singleton_context_depth == 1:
                    ruby_method_kind = "singleton"
                elif ruby_singleton_context_depth == 0:
                    ruby_method_kind = "instance"
                else:
                    ruby_method_kind = "ambiguous"
            if parent_class_nid:
                func_nid = _make_id(parent_class_nid, sanitized_name)
                if config.ts_module == "tree_sitter_python":
                    func_nid = _underscore_salted_nid(
                        func_nid, sanitized_name, python_underscore_groups
                    )
                elif config.ts_module == "tree_sitter_c_sharp":
                    func_nid = _underscore_salted_nid(
                        func_nid, sanitized_name, csharp_member_groups
                    )
                    if t == "method_declaration":
                        # Overloads share a name, so they minted one id and
                        # every later overload vanished into the first (#4584).
                        # The first declaration keeps the plain id; each other
                        # signature gets its own, salted like #3302/#4415.
                        csharp_sig, csharp_sig_meta = _csharp_method_signature(node, source)
                        csharp_group_key = csharp_sig
                        explicit = next((c for c in node.children
                                         if c.type == "explicit_interface_specifier"), None)
                        if explicit is not None:
                            # `int IA.Get()` is reachable only through IA: never
                            # the same member as a public `Get()` or `IB.Get()`
                            # of the same signature, so it never shares their id
                            # and always takes a salted one (the plain id stays
                            # with the ordinary method). Like `IList<T>.this[]`.
                            # The metadata `signature` stays the bare parameter
                            # list: interface dispatch pairs overloads by it.
                            explicit_text = "".join(_read_text(explicit, source).split())
                            csharp_group_key = explicit_text + csharp_sig
                            csharp_sig_meta = {
                                **csharp_sig_meta,
                                "explicit_interface": _csharp_explicit_interface_name(explicit_text),
                            }
                        group = csharp_overloads.setdefault(func_nid, {})
                        if explicit is not None or (group and csharp_group_key not in group):
                            salt = hashlib.sha1(
                                csharp_group_key.encode("utf-8"), usedforsecurity=False
                            ).hexdigest()[:6]
                            func_nid = _make_id(func_nid, salt)
                elif (config.ts_module in ("tree_sitter_javascript", "tree_sitter_typescript")
                      and t in _JS_MEMBER_METHOD_TYPES):
                    func_nid = _js_member_nid(
                        parent_class_nid, node, sanitized_name, source, js_member_groups,
                        extra_member_predicate=(
                            ts_indexed_callable_property
                            if config.ts_module == "tree_sitter_typescript"
                            else None
                        ),
                    )
                elif config.ts_module == "tree_sitter_php" and t == "method_declaration":
                    func_nid = _php_member_nid(
                        parent_class_nid, node, sanitized_name, source, php_member_groups
                    )
                elif (config.ts_module == "tree_sitter_java"
                      and t in _JAVA_MEMBER_CALLABLE_TYPES):
                    func_nid = _java_member_nid(
                        parent_class_nid, node, sanitized_name, source, java_member_groups
                    )
                    if t == "method_declaration":
                        # Overloads share a name, so they minted one id and
                        # every later overload vanished into the first (#5251).
                        # The first declaration keeps the plain id; each other
                        # signature gets its own, salted like the C# rule.
                        java_sig, java_sig_meta = _java_method_signature(node, source)
                        java_group = java_overloads.setdefault(func_nid, {})
                        if java_group and java_sig not in java_group:
                            salt = hashlib.sha1(
                                java_sig.encode("utf-8"), usedforsecurity=False
                            ).hexdigest()[:6]
                            func_nid = _make_id(func_nid, salt)
                elif config.ts_module == "tree_sitter_kotlin" and t == "function_declaration":
                    func_nid = _kotlin_member_nid(
                        parent_class_nid, node, sanitized_name, source, kotlin_member_groups
                    )
                    # Overloads share a name, so they minted one id and the
                    # later ones vanished into the first, taking their calls
                    # with them (#6117). The first declaration keeps the plain
                    # id; each other signature gets its own, as for Java.
                    kotlin_sig, kotlin_sig_meta = _kotlin_function_signature(node, source)
                    kotlin_group = kotlin_overloads.setdefault(func_nid, {})
                    if kotlin_group and kotlin_sig not in kotlin_group:
                        salt = hashlib.sha1(
                            kotlin_sig.encode("utf-8"), usedforsecurity=False
                        ).hexdigest()[:6]
                        func_nid = _make_id(func_nid, salt)
                elif (config.ts_module == "tree_sitter_swift"
                      and t in _SWIFT_MEMBER_CALLABLE_TYPES):
                    func_nid = _swift_member_nid(
                        parent_class_nid, node, sanitized_name, source, swift_member_groups
                    )
                elif config.ts_module == "tree_sitter_cpp" and t == "function_definition":
                    func_nid = _cpp_member_nid(
                        parent_class_nid, node, sanitized_name, source, cpp_member_groups
                    )
                elif (config.ts_module == "tree_sitter_ruby"
                      and t in _RUBY_MEMBER_CALLABLE_TYPES):
                    func_nid = _ruby_member_nid(
                        parent_class_nid, node, sanitized_name, source, ruby_member_groups,
                        config.sanitize_symbol_name_fn or (lambda n: n),
                    )
                elif (config.ts_module == "tree_sitter_scala"
                      and t in _SCALA_MEMBER_CALLABLE_TYPES):
                    func_nid = _scala_member_nid(
                        parent_class_nid, node, sanitized_name, source, scala_member_groups
                    )
                ruby_method_metadata = None
                if ruby_method_kind is not None:
                    kinds = ruby_method_kinds.setdefault(func_nid, set())
                    kinds.add(ruby_method_kind)
                    ruby_method_counts[func_nid] = ruby_method_counts.get(func_nid, 0) + 1
                    stored_kind = (
                        next(iter(kinds))
                        if len(kinds) == 1
                        and ruby_method_counts[func_nid] == 1
                        and next(iter(kinds)) in {"instance", "singleton"}
                        else "ambiguous"
                    )
                    ruby_method_metadata = {"ruby_method_kind": stored_kind}
                    existing_method = next(
                        (n for n in nodes if n["id"] == func_nid), None
                    )
                    if existing_method is not None:
                        existing_metadata = dict(existing_method.get("metadata") or {})
                        existing_metadata.update(ruby_method_metadata)
                        existing_method["metadata"] = sanitize_metadata(existing_metadata)
                method_metadata = ruby_method_metadata
                if config.ts_module == "tree_sitter_c_sharp" and t == "method_declaration":
                    method_metadata = {**csharp_sig_meta, "signature": csharp_sig}
                elif config.ts_module == "tree_sitter_java" and t == "method_declaration":
                    method_metadata = {**java_sig_meta, "signature": java_sig}
                elif config.ts_module == "tree_sitter_java" and t == "constructor_declaration":
                    method_metadata = {"kind": "constructor"}
                elif config.ts_module == "tree_sitter_kotlin" and t == "function_declaration":
                    method_metadata = {**kotlin_sig_meta, "signature": kotlin_sig}
                if ts_merged_methods and func_nid not in seen_ids and node in ts_merged_methods:
                    # A member must own the emitted node. A same-named method
                    # from a nested type can already have claimed its graph ID.
                    owner_node, member_name = ts_merged_methods[node]
                    owner_node.setdefault("_ts_required_direct_methods", []).append(member_name)
                func_nid = decl_node(
                    func_nid,
                    sanitized_name,
                    "fn",
                    f".{func_name}()",
                    line,
                    metadata=method_metadata,
                    overload_stub=overload_stub,
                    register_lookup=False,
                )
                if (config.ts_module in ("tree_sitter_javascript", "tree_sitter_typescript")
                        and t in _JS_MEMBER_METHOD_TYPES
                        and any(c.type == "static" for c in node.children)
                        and nodes and nodes[-1]["id"] == func_nid):
                    nodes[-1]["_ts_static_method"] = True
                # An explicit implementation is never a peer of the ordinary
                # overloads, and kept out of the group it cannot push a later
                # ordinary method of the same signature onto a salted id.
                if (config.ts_module == "tree_sitter_c_sharp" and t == "method_declaration"
                        and explicit is None
                        and csharp_group_key not in group and nodes and nodes[-1]["id"] == func_nid):
                    group[csharp_group_key] = nodes[-1]
                if (config.ts_module == "tree_sitter_java" and t == "method_declaration"
                        and java_sig not in java_group and nodes and nodes[-1]["id"] == func_nid):
                    java_group[java_sig] = nodes[-1]
                if (config.ts_module == "tree_sitter_kotlin" and t == "function_declaration"
                        and kotlin_sig not in kotlin_group and nodes and nodes[-1]["id"] == func_nid):
                    kotlin_group[kotlin_sig] = nodes[-1]
                    kotlin_params[func_nid] = (_kotlin_param_names(node, source),
                                               _kotlin_param_types(node, source),
                                               _kotlin_param_required(node, source))
                add_edge(parent_class_nid, func_nid, "method", line)
                if config.ts_module == "tree_sitter_c_sharp" and t == "method_declaration":
                    csharp_method_returns.setdefault(parent_class_nid, {}).setdefault(
                        func_name, []
                    ).append(_csharp_return_info(node, source))
            else:
                func_nid = _make_id(stem, sanitized_name)
                if config.ts_module == "tree_sitter_python":
                    func_nid = _underscore_salted_nid(
                        func_nid, sanitized_name, python_underscore_groups
                    )
                elif lua_field_groups and func_nid in lua_field_groups:
                    # `M._load` / `M.load`: the one public field keeps the plain
                    # id, every other spelling is salted (#3302's rule).
                    func_nid = _underscore_salted_nid(
                        func_nid, _lua_field_name(sanitized_name), lua_field_groups,
                        leaf=_lua_field_leaf,
                    )
                if (config.ts_module == "tree_sitter_cpp" and "::" in func_name
                        and cpp_qualified_names.get(func_nid)
                        != _cpp_qualified_name(node, func_name, source)):
                    # `void Foo::_bar() {}` beside a class body whose `_bar` was
                    # salted away from `bar` lands on that salted member.
                    leaf = func_name.rsplit("::", 1)[1]
                    salted_nid = _make_id(func_nid, hashlib.sha1(
                        leaf.encode("utf-8"), usedforsecurity=False).hexdigest()[:6])
                    if (cpp_qualified_names.get(salted_nid)
                            == _cpp_qualified_name(node, func_name, source)):
                        func_nid = salted_nid
                if not (config.ts_module == "tree_sitter_cpp" and "::" in func_name
                        and cpp_qualified_names.get(func_nid) == _cpp_qualified_name(node, func_name, source)):
                    func_nid = decl_node(func_nid, sanitized_name, "fn",
                                         f"{func_name}()", line, overload_stub=overload_stub)
                add_edge(file_nid, func_nid, "contains", line)
                if config.ts_module == "tree_sitter_kotlin" and node.parent == root:
                    name = node.child_by_field_name("name")
                    dot = name.prev_sibling if name is not None else None
                    if dot is not None and dot.type == "." and dot.prev_named_sibling is not None:
                        receiver = _read_text(dot.prev_named_sibling, source)
                        kotlin_extensions.setdefault(func_nid, set()).add(receiver)
            callable_def_nids.add(func_nid)  # function / method def is callable
            php_own_scope: dict | None = None  # this closure's record, if it has one
            if (config.ts_module == "tree_sitter_php" and php_callable_stack
                    and t in ("anonymous_function", "arrow_function")):
                # A closure's node hangs off the file, but its `self::`/`$this`
                # are the enclosing method's class (#6080): record which callable
                # it sits in, whether it has a `$this` at all (not when it or the
                # callable around it is `static`), and how it is rebound.
                parent_nid, parent_no_this, parent_in_trait = php_callable_stack[-1]
                # Route closures with the same label share one node, so a node
                # may hold several closures: each keeps its own record and
                # lines, and the resolver picks one by the line of each call.
                php_own_scope = {
                    "parent": parent_nid,
                    "no_this": parent_no_this or any(
                        c.type == "static_modifier" for c in node.children),
                    "in_trait": parent_in_trait,
                    "rebound": _php_closure_rebinding(node, source, php_rebinding_cache),
                    "lines": [node.start_point[0] + 1, node.end_point[0] + 1],
                }
                php_closure_scopes.setdefault(func_nid, []).append(php_own_scope)
            if config.ts_module == "tree_sitter_cpp":
                if parent_class_nid or "::" in func_name:
                    qualified = _cpp_qualified_name(node, func_name, source)
                    cpp_qualified_names[func_nid] = (
                        qualified if cpp_qualified_names.get(func_nid, qualified) == qualified else ""
                    )
                    member_node = next(n for n in nodes if n["id"] == func_nid)
                    member_node.setdefault("_cpp_member_records", []).append(
                        _cpp_member_record(node, declarator, func_name, source))
                else:
                    qualified = _cpp_qualified_name(node, func_name, source)
                    if "::" in qualified:
                        cpp_qualified_names[func_nid] = (
                            qualified if cpp_qualified_names.get(func_nid, qualified) == qualified else ""
                        )
            if config.ts_module == "tree_sitter_python":
                local_bound_names[func_nid] = _python_local_bound_names(node, source)
            elif config.ts_module in ("tree_sitter_javascript", "tree_sitter_typescript"):
                local_bound_names[func_nid] = _js_local_bound_names(node, source)

            if config.ts_module == "tree_sitter_python":
                params_node = node.child_by_field_name("parameters")
                for ref_name, role in _python_collect_param_refs(params_node, source):
                    ctx = "generic_arg" if role == "generic_arg" else "parameter_type"
                    target_nid = python_annotation_target(ref_name, line)
                    if target_nid != func_nid:
                        edges.append(
                            _semantic_reference_edge(func_nid, target_nid, ctx, str_path, line)
                        )
                return_type_node = node.child_by_field_name("return_type")
                if return_type_node is not None:
                    return_refs: list[tuple[str, str]] = []
                    _python_collect_type_refs(return_type_node, source, False, return_refs)
                    for ref_name, role in return_refs:
                        ctx = "generic_arg" if role == "generic_arg" else "return_type"
                        target_nid = python_annotation_target(ref_name, line)
                        if target_nid != func_nid:
                            edges.append(
                                _semantic_reference_edge(func_nid, target_nid, ctx, str_path, line)
                            )

            if config.ts_module == "tree_sitter_c_sharp":
                csharp_type_params = _csharp_type_parameters_in_scope(node, source)
                params_node = node.child_by_field_name("parameters")
                if params_node is not None:
                    # `params Opt[] os` is no `parameter` node: its `type` and
                    # `name` fields sit on the parameter list itself.
                    type_nodes = [p.child_by_field_name("type")
                                  for p in params_node.children if p.type == "parameter"]
                    type_nodes.append(params_node.child_by_field_name("type"))
                    for type_node in type_nodes:
                        refs: list[tuple[str, str, bool, str]] = []
                        _csharp_collect_type_refs(
                            type_node, source, False, refs, csharp_type_params
                        )
                        for ref_name, role, qualified, qualifier in refs:
                            ctx = "generic_arg" if role == "generic_arg" else "parameter_type"
                            target_nid = ensure_named_node(ref_name, line)
                            if target_nid != func_nid:
                                metadata = {"ref_token": ref_name}
                                if qualified:
                                    metadata["qualified"] = True
                                if qualifier:
                                    metadata["ref_qualifier"] = qualifier
                                add_edge(func_nid, target_nid, "references", line,
                                         context=ctx, metadata=metadata)
                return_node = node.child_by_field_name("returns")
                if return_node is not None:
                    refs: list[tuple[str, str, bool, str]] = []
                    _csharp_collect_type_refs(
                        return_node, source, False, refs, csharp_type_params
                    )
                    for ref_name, role, qualified, qualifier in refs:
                        ctx = "generic_arg" if role == "generic_arg" else "return_type"
                        target_nid = ensure_named_node(ref_name, line)
                        if target_nid != func_nid:
                            metadata = {"ref_token": ref_name}
                            if qualified:
                                metadata["qualified"] = True
                            if qualifier:
                                metadata["ref_qualifier"] = qualifier
                            add_edge(func_nid, target_nid, "references", line,
                                     context=ctx, metadata=metadata)
                for attr_name, qualified, qualifier in _csharp_attribute_names(node, source):
                    target_nid = ensure_named_node(attr_name, line)
                    if target_nid != func_nid:
                        metadata = {"ref_token": attr_name}
                        if qualified:
                            metadata["qualified"] = True
                        if qualifier:
                            metadata["ref_qualifier"] = qualifier
                        add_edge(func_nid, target_nid, "references", line,
                                 context="attribute", metadata=metadata)

            if config.ts_module == "tree_sitter_java":
                params_node = node.child_by_field_name("parameters")
                if params_node is not None:
                    for p in params_node.children:
                        if p.type == "formal_parameter":
                            type_node = p.child_by_field_name("type")
                        elif p.type == "spread_parameter":
                            # `Opt... os` has no `type` field; its type is the
                            # named child before `...`, as for a record component.
                            type_node = next((c for c in p.children if c.is_named
                                              and c.type not in ("modifiers", "variable_declarator")), None)
                        else:
                            continue
                        refs = []
                        _java_collect_type_refs(type_node, source, False, refs)
                        for ref_name, role in refs:
                            ctx = "generic_arg" if role == "generic_arg" else "parameter_type"
                            target_nid = ensure_named_node(ref_name, line)
                            if target_nid != func_nid:
                                add_edge(func_nid, target_nid, "references", line, context=ctx)
                return_node = node.child_by_field_name("type")
                if return_node is not None:
                    refs = []
                    _java_collect_type_refs(return_node, source, False, refs)
                    for ref_name, role in refs:
                        ctx = "generic_arg" if role == "generic_arg" else "return_type"
                        target_nid = ensure_named_node(ref_name, line)
                        if target_nid != func_nid:
                            add_edge(func_nid, target_nid, "references", line, context=ctx)
                for ref_name, role, local_line in _java_local_type_refs(node, source):
                    ctx = "generic_arg" if role == "generic_arg" else "local_type"
                    target_nid = ensure_named_node(ref_name, local_line)
                    if target_nid != func_nid:
                        add_edge(func_nid, target_nid, "references", local_line,
                                 context=ctx)
                annotation_targets: set[str] = set()
                for anno_name, anno_raw in _java_annotation_names(node, source):
                    # Inline-qualified: keep the dotted name (#2504); see the
                    # class-level annotation handling above.
                    target_nid = ensure_named_node(
                        anno_raw if "." in anno_raw else anno_name, line)
                    if target_nid != func_nid and target_nid not in annotation_targets:
                        add_edge(func_nid, target_nid, "references", line, context="attribute")
                        annotation_targets.add(target_nid)
                for ref_name in _java_annotation_class_literal_refs(node, source):
                    target_nid = ensure_named_node(ref_name, line)
                    if target_nid != func_nid and target_nid not in annotation_targets:
                        add_edge(func_nid, target_nid, "references", line,
                                 context="attribute")
                        annotation_targets.add(target_nid)

            if config.ts_module == "tree_sitter_php":
                params_container = None
                for c in node.children:
                    if c.type == "formal_parameters":
                        params_container = c
                        break
                if params_container is not None:
                    for p in params_container.children:
                        # PHP 8 constructor property promotion (`__construct(private
                        # Repo $repo)`) parses the promoted param as
                        # property_promotion_parameter, not simple_parameter. Its
                        # type sits in the same direct named child shape, so accept
                        # both here; a promoted param is additionally a class field.
                        if p.type not in ("simple_parameter", "property_promotion_parameter",
                                          "variadic_parameter"):
                            continue
                        is_promoted = p.type == "property_promotion_parameter"
                        type_node = None
                        for sub in p.children:
                            if sub.type in ("named_type", "primitive_type", "nullable_type",
                                             "union_type", "intersection_type", "optional_type"):
                                type_node = sub
                                break
                        refs: list[tuple[str, str]] = []
                        raws: list[str] = []
                        _php_collect_type_refs(type_node, source, False, refs, raws)
                        for (ref_name, role), raw_name in zip(refs, raws):
                            ctx = "generic_arg" if role == "generic_arg" else "parameter_type"
                            target_nid = php_type_reference(
                                func_nid, parent_class_nid, ref_name, raw_name, ctx, line)
                            # A promoted param declares a real class field; mirror
                            # the property_declaration field-context edge so the
                            # type is discoverable as a class field too.
                            if (is_promoted and parent_class_nid and target_nid
                                    and target_nid != parent_class_nid):
                                fctx = "generic_arg" if role == "generic_arg" else "field"
                                add_edge(parent_class_nid, target_nid, "references",
                                         line, context=fctx)
                                if ref_name.lower() not in ("self", "static"):
                                    edges[-1]["_php_raw"] = raw_name
                        # #4648: a Scope::MEMBER in a parameter default is outside
                        # the body, so emit its references_constant edge here.
                        const_src = parent_class_nid or func_nid
                        seen_param: set[str] = set()
                        pstack = list(p.children)
                        while pstack:
                            psub = pstack.pop()
                            if psub.type == "class_constant_access_expression":
                                ptgt = _php_const_ref_target(psub)
                                if ptgt is not None and ptgt != const_src and ptgt not in seen_param:
                                    seen_param.add(ptgt)
                                    add_edge(const_src, ptgt, "references_constant",
                                             psub.start_point[0] + 1)
                            pstack.extend(psub.children)
                return_node = _php_method_return_type_node(node)
                if return_node is not None:
                    refs = []
                    raws = []
                    _php_collect_type_refs(return_node, source, False, refs, raws)
                    for (ref_name, role), raw_name in zip(refs, raws):
                        ctx = "generic_arg" if role == "generic_arg" else "return_type"
                        php_type_reference(func_nid, parent_class_nid, ref_name,
                                           raw_name, ctx, line)

            if config.ts_module == "tree_sitter_kotlin":
                params_container = None
                for c in node.children:
                    if c.type == "function_value_parameters":
                        params_container = c
                        break
                if params_container is not None:
                    for p in params_container.children:
                        if p.type != "parameter":
                            continue
                        param_type_node = None
                        for sub in p.children:
                            if sub.type in ("user_type", "nullable_type", "type_reference"):
                                param_type_node = sub
                                break
                        refs: list[tuple[str, str]] = []
                        _kotlin_collect_type_refs(param_type_node, source, False, refs)
                        for ref_name, role in refs:
                            ctx = "generic_arg" if role == "generic_arg" else "parameter_type"
                            target_nid = ensure_named_node(ref_name, line)
                            if target_nid != func_nid:
                                add_edge(func_nid, target_nid, "references", line, context=ctx)
                return_type_node = _kotlin_function_return_type_node(node)
                if return_type_node is not None:
                    refs = []
                    _kotlin_collect_type_refs(return_type_node, source, False, refs)
                    for ref_name, role in refs:
                        ctx = "generic_arg" if role == "generic_arg" else "return_type"
                        target_nid = ensure_named_node(ref_name, line)
                        if target_nid != func_nid:
                            add_edge(func_nid, target_nid, "references", line, context=ctx)
                annotation_targets: set[str] = set()
                for anno_name, anno_raw in _kotlin_annotation_names(node, source):
                    target_nid = ensure_named_node(anno_name, line)
                    if target_nid != func_nid and target_nid not in annotation_targets:
                        add_edge(func_nid, target_nid, "references", line, context="attribute")
                        annotation_targets.add(target_nid)

            if config.ts_module == "tree_sitter_swift":
                for p in node.children:
                    if p.type != "parameter":
                        continue
                    type_node = p.child_by_field_name("type")
                    refs: list[tuple[str, str]] = []
                    _swift_collect_type_refs(type_node, source, False, refs)
                    param_type = _swift_receiver_type_name(type_node, source)
                    for ref_name, role in refs:
                        ctx = "generic_arg" if role == "generic_arg" else "parameter_type"
                        target_nid = ensure_named_node(ref_name, line)
                        if target_nid != func_nid:
                            add_edge(func_nid, target_nid, "references", line, context=ctx)
                        if param_type is None and role == "type":
                            param_type = ref_name
                    # #1356 Stage 2a: record param name -> type (flat per-file
                    # table; later params with the same name win, which is fine
                    # for the depth-1 member-call resolution we do).
                    if param_type:
                        name_node = p.child_by_field_name("name")
                        pname = _read_text(name_node, source) if name_node else None
                        if pname:
                            type_table[pname] = param_type
                return_node = node.child_by_field_name("return_type")
                if return_node is not None:
                    refs = []
                    _swift_collect_type_refs(return_node, source, False, refs)
                    # #2561: a plain concrete return (`-> Type`, node type
                    # user_type — NOT `some P`/`[T]`/`T?`, which parse as
                    # opaque_type/array_type/optional_type) with exactly one
                    # role=="type" ref is marked so the factory-receiver pass
                    # can read the method's return label corpus-side.
                    plain_return = (return_node.type == "user_type"
                                    and sum(1 for _, r in refs if r == "type") == 1)
                    for ref_name, role in refs:
                        ctx = "generic_arg" if role == "generic_arg" else "return_type"
                        target_nid = ensure_named_node(ref_name, line)
                        if target_nid != func_nid:
                            add_edge(func_nid, target_nid, "references", line,
                                     context=ctx,
                                     metadata={"swift_plain_return": True}
                                     if plain_return and role == "type" else None)

            if (config.ts_module in ("tree_sitter_javascript", "tree_sitter_typescript")
                    and func_name == "constructor"):
                params_node = node.child_by_field_name("parameters")
                if params_node is not None:
                    for p in params_node.children:
                        if p.type != "required_parameter":
                            continue
                        has_modifier = any(
                            c.type in ("accessibility_modifier", "readonly")
                            for c in p.children
                        )
                        if not has_modifier:
                            continue
                        name_n = p.child_by_field_name("pattern")
                        type_n = p.child_by_field_name("type")
                        if name_n is None or type_n is None:
                            continue
                        pname = _read_text(name_n, source)
                        for tc in type_n.children:
                            if tc.type == "type_identifier":
                                ptype = _read_text(tc, source)
                                if pname and ptype:
                                    type_table[pname] = ptype
                                break

            if config.ts_module in ("tree_sitter_c", "tree_sitter_cpp"):
                if config.ts_module == "tree_sitter_cpp":
                    def collect(node, source: bytes, generic: bool,
                                out: list[tuple[str, str]]) -> None:
                        _cpp_collect_type_refs(node, source, generic, out, None,
                                               dialect_type_quals)
                else:
                    collect = _c_collect_type_refs
                return_node = node.child_by_field_name("type")
                if return_node is not None:
                    refs: list[tuple[str, str]] = []
                    collect(return_node, source, False, refs)
                    for ref_name, role in refs:
                        ctx = "generic_arg" if role == "generic_arg" else "return_type"
                        target_nid = ensure_named_node(ref_name, line)
                        if target_nid != func_nid:
                            add_edge(func_nid, target_nid, "references", line, context=ctx)
                # function_declarator may be wrapped in pointer/reference declarators
                decl = node.child_by_field_name("declarator")
                while decl is not None and decl.type in (
                        "pointer_declarator", "reference_declarator"):
                    decl = decl.child_by_field_name("declarator")
                if decl is not None and decl.type == "function_declarator":
                    params_node = decl.child_by_field_name("parameters")
                    if params_node is not None:
                        for p in params_node.children:
                            if p.type != "parameter_declaration":
                                continue
                            ptype = p.child_by_field_name("type")
                            if ptype is None:
                                continue
                            refs = []
                            collect(ptype, source, False, refs)
                            for ref_name, role in refs:
                                ctx = "generic_arg" if role == "generic_arg" else "parameter_type"
                                target_nid = ensure_named_node(ref_name, line)
                                if target_nid != func_nid:
                                    add_edge(func_nid, target_nid, "references",
                                             line, context=ctx)

            if config.ts_module == "tree_sitter_scala":
                params_node = None
                for c in node.children:
                    if c.type == "parameters":
                        params_node = c
                        break
                if params_node is not None:
                    for p in params_node.children:
                        if p.type != "parameter":
                            continue
                        ptype = p.child_by_field_name("type")
                        if ptype is None:
                            continue
                        refs: list[tuple[str, str]] = []
                        _scala_collect_type_refs(ptype, source, False, refs)
                        for ref_name, role in refs:
                            ctx = "generic_arg" if role == "generic_arg" else "parameter_type"
                            target_nid = ensure_named_node(ref_name, line)
                            if target_nid != func_nid:
                                add_edge(func_nid, target_nid, "references",
                                         line, context=ctx)
                return_node = node.child_by_field_name("return_type")
                if return_node is not None:
                    refs = []
                    _scala_collect_type_refs(return_node, source, False, refs)
                    for ref_name, role in refs:
                        ctx = "generic_arg" if role == "generic_arg" else "return_type"
                        target_nid = ensure_named_node(ref_name, line)
                        if target_nid != func_nid:
                            add_edge(func_nid, target_nid, "references",
                                     line, context=ctx)
                # Context bounds (`def sort[A: Ordering]`) are the sugar for
                # typeclass-parameter wiring and name a real dependency, so they
                # get their own `type_bound` context rather than being folded
                # into `parameter_type` (#2046). Found by node type, never by
                # field name: `type_parameters` and `parameters` share the field
                # name "parameters" on function_definition, so a field lookup
                # here would return the type parameters and read the function's
                # real parameters as if they were bounds.
                for c in node.children:
                    if c.type != "type_parameters":
                        continue
                    bound_refs: list[tuple[str, str]] = []
                    _scala_collect_context_bounds(c, source, bound_refs)
                    for ref_name, role in bound_refs:
                        ctx = ("generic_arg" if role == "generic_arg"
                               else "type_bound")
                        target_nid = ensure_named_node(ref_name, line)
                        if target_nid != func_nid:
                            add_edge(func_nid, target_nid, "references",
                                     line, context=ctx)

            if (config.ts_module == "tree_sitter_java" and parent_class_nid
                    and node.type == "method_declaration"):
                # Overloads share one node: keep a return type they all declare.
                ret = _java_receiver_type_name(node.child_by_field_name("type"), source) or ""
                java_return_types[func_nid] = (
                    ret if java_return_types.get(func_nid, ret) == ret else ""
                )

            body = _find_body(node, config)
            # C++: a constructor's member-initializer list (`S() : v(make()) {}`)
            # sits beside the body, not inside it, so its calls were never
            # walked. Walk it as an initializer owned by the constructor, as a
            # Kotlin `init` block is (#4935), not as a second body: per-body
            # tables keyed by the function id (local bindings) stay the body's.
            # A constructor written as a function-try-block (`S::S() try : v(make())
            # {} catch (...) {}`) has no return type, and tree-sitter-cpp then
            # leaves its `try_statement` off the `body` field, so the whole
            # constructor had no body; that statement holds the list, the body
            # and the handlers, and is the body, as it is for `void f() try {}`.
            if config.ts_module == "tree_sitter_cpp" and node.type == "function_definition":
                for child in node.children:
                    if child.type == "field_initializer_list":
                        initializer_nodes.append((func_nid, child))
                    elif body is None and child.type == "try_statement":
                        body = child
            # JS/TS: capture callable members assigned directly in a function
            # body. Besides constructor-style `this.X = fn`, factories commonly
            # create an object literal and assign its public surface with
            # `api.X = fn`. These statements otherwise live only in a body that
            # is walked for calls, so their symbols vanish from the graph.
            if body is not None and config.ts_module in (
                "tree_sitter_javascript", "tree_sitter_typescript"
            ):
                function_owner_nid = parent_class_nid if parent_class_nid else func_nid
                _js_scan_member_assignments(
                    body, function_owner_nid, source, this_as_method=True,
                    add_node_fn=add_node, add_edge_fn=add_edge,
                    function_bodies=function_bodies,
                    closure_locals_by_body=closure_locals_by_body,
                )
            if body:
                if config.ts_module == "tree_sitter_java" and parent_class_nid:
                    java_method_scopes[id(body)] = (node, parent_class_nid)
                if config.ts_module == "tree_sitter_c_sharp" and parent_class_nid:
                    csharp_method_scopes[id(body)] = (node, parent_class_nid)
                function_bodies.append((func_nid, body))
                if config.ts_module in (
                    "tree_sitter_javascript", "tree_sitter_typescript"
                ):
                    _scan_js_nested_function_declarations(
                        body, func_nid, source=source, config=config,
                        add_node=add_node, add_edge=add_edge,
                        callable_def_nids=callable_def_nids,
                        local_bound_names=local_bound_names,
                        function_bodies=function_bodies,
                        scope_parents=scope_parents,
                        lexical_nids_by_scope=lexical_nids_by_scope,
                        ts_scopes=ts_callable_scopes,
                    )
                if config.ts_module == "tree_sitter_python":
                    _scan_python_nested_function_declarations(
                        body, func_nid, source=source, config=config,
                        add_node=add_node, add_edge=add_edge,
                        callable_def_nids=callable_def_nids,
                        local_bound_names=local_bound_names,
                        function_bodies=function_bodies,
                        scope_parents=scope_parents,
                        lexical_nids_by_scope=lexical_nids_by_scope,
                    )
                if lua_function_name:
                    # What is declared inside keeps its own node, as in a callback.
                    walk(body, parent_class_nid)
                if config.ts_module == "tree_sitter_php":
                    # Manually walk the body to find nested closures, passing the 
                    # body node itself so `walk()` visits its children.
                    if php_own_scope is not None:  # a closure inside a callable
                        no_this = php_own_scope["no_this"]
                        in_trait = php_own_scope["in_trait"]
                    else:  # a plain function, or a static method, has no `$this`
                        no_this = t != "method_declaration" or any(
                            c.type == "static_modifier" for c in node.children)
                        owner = node.parent
                        while owner is not None and owner.type not in (
                                "class_declaration", "trait_declaration", "interface_declaration",
                                "enum_declaration", "anonymous_class", "program"):
                            owner = owner.parent
                        in_trait = owner is not None and owner.type == "trait_declaration"
                    php_callable_stack.append((func_nid, no_this, in_trait))
                    try:
                        walk(body, parent_class_nid=parent_class_nid)
                    finally:
                        php_callable_stack.pop()
                if config.ts_module == "tree_sitter_kotlin":
                    # #2347: Kotlin anonymous objects (`object : Foo { … }`,
                    # node type `object_literal`). The function branch never
                    # recurses into bodies and object_literal is not a
                    # class_type, so the literal's members (and every call
                    # inside them) got no nodes at all. Scan this body for
                    # object_literal descendants — without crossing a nested
                    # function_declaration boundary (a local fun's literals
                    # are not this function's) and without descending into a
                    # found literal — then emit an owner node per literal and
                    # walk its class_body exactly like the class branch, so
                    # members and their calls flow through the normal
                    # machinery (walk_calls' function_boundary_types already
                    # keep the enclosing function from absorbing them).
                    _kt_literals = []
                    _kt_stack = list(body.children)
                    while _kt_stack:
                        _kt_node = _kt_stack.pop()
                        if _kt_node.type == "function_declaration":
                            continue
                        if _kt_node.type == "object_literal":
                            _kt_literals.append(_kt_node)
                            continue
                        _kt_stack.extend(_kt_node.children)
                    _kt_literals.sort(key=lambda n: n.start_byte)
                    for lit in _kt_literals:
                        lit_line = lit.start_point[0] + 1
                        # Supertypes from the literal's delegation_specifiers,
                        # shaped like the Kotlin class-branch handling:
                        # constructor_invocation -> inherits, bare user_type
                        # (or explicit_delegation) -> implements.
                        lit_bases: list[tuple[str, str]] = []
                        for dchild in lit.children:
                            if dchild.type != "delegation_specifiers":
                                continue
                            for spec in dchild.children:
                                if spec.type != "delegation_specifier":
                                    continue
                                relation = "implements"
                                user_type_node = None
                                for sub in spec.children:
                                    if sub.type == "constructor_invocation":
                                        relation = "inherits"
                                        for inner in sub.children:
                                            if inner.type == "user_type":
                                                user_type_node = inner
                                                break
                                        break
                                    if sub.type == "user_type":
                                        user_type_node = sub
                                        break
                                    if sub.type == "explicit_delegation":
                                        for inner in sub.children:
                                            if inner.type == "user_type":
                                                user_type_node = inner
                                                break
                                        break
                                base = _kotlin_user_type_name(
                                    user_type_node, source
                                )
                                if base:
                                    lit_bases.append((base, relation))
                        obj_label = (
                            lit_bases[0][0] if lit_bases
                            else f"object@L{lit_line}"
                        )
                        obj_nid = _make_id(
                            func_nid, f"object:{obj_label}", f"L{lit_line}"
                        )
                        add_node(obj_nid, obj_label, lit_line)
                        add_edge(func_nid, obj_nid, "contains", lit_line)
                        kotlin_anonymous_owners.add(obj_nid)
                        callable_def_nids.add(obj_nid)
                        callable_class_nids.add(obj_nid)
                        for base, relation in lit_bases:
                            base_nid = ensure_named_node(base, lit_line)
                            if base_nid != obj_nid:
                                add_edge(obj_nid, base_nid, relation, lit_line)
                        lit_body = next(
                            (c for c in lit.children if c.type == "class_body"),
                            None,
                        )
                        if lit_body is not None:
                            for child in lit_body.children:
                                walk(child, parent_class_nid=obj_nid)
                if config.ts_module in ("tree_sitter_java", "tree_sitter_groovy"):
                    # Java/Groovy anonymous classes (`new Runnable() { … }`): the
                    # body hangs off an `object_creation_expression` as a
                    # `class_body`. The function branch never recurses into
                    # bodies and object_creation_expression is not a class_type,
                    # so the anonymous class's methods — and every call inside
                    # them — got no nodes at all (the Java/Groovy twin of Kotlin
                    # #2347). Scan this body for anonymous classes without
                    # crossing a nested method/lambda boundary and without
                    # descending into a found one, then emit an owner node per
                    # anonymous class and walk its class_body like the class
                    # branch so members and their calls flow through the normal
                    # machinery. The base type is recorded only as the node's
                    # label, not an implements/inherits edge: an anonymous class
                    # usually realises a library interface/class whose kind is
                    # unknowable from this file, so a guessed subtype relation is
                    # withheld (fail-closed).
                    _jv_anon = []
                    _jv_stack = list(body.children)
                    while _jv_stack:
                        _jv_node = _jv_stack.pop()
                        if _jv_node.type in ("method_declaration",
                                             "lambda_expression"):
                            continue
                        if _jv_node.type == "object_creation_expression" and any(
                            c.type == "class_body" for c in _jv_node.children
                        ):
                            _jv_anon.append(_jv_node)
                            continue
                        _jv_stack.extend(_jv_node.children)
                    _jv_anon.sort(key=lambda n: n.start_byte)
                    for anon in _jv_anon:
                        anon_line = anon.start_point[0] + 1
                        type_node = anon.child_by_field_name("type")
                        base = _read_text(type_node, source).strip() if type_node else ""
                        obj_label = base or f"object@L{anon_line}"
                        obj_nid = _make_id(
                            func_nid, f"object:{obj_label}", f"L{anon_line}"
                        )
                        add_node(obj_nid, obj_label, anon_line)
                        add_edge(func_nid, obj_nid, "contains", anon_line)
                        callable_def_nids.add(obj_nid)
                        callable_class_nids.add(obj_nid)
                        java_anonymous_nids.add(obj_nid)
                        anon_body = next(
                            (c for c in anon.children if c.type == "class_body"),
                            None,
                        )
                        if anon_body is not None:
                            for child in anon_body.children:
                                walk(child, parent_class_nid=obj_nid)
            return

        # JS/TS arrow functions and C# namespaces — language-specific extra handling
        if config.ts_module in ("tree_sitter_javascript", "tree_sitter_typescript"):
            if _js_extra_walk(node, source, file_nid, stem, str_path,
                              nodes, edges, seen_ids, function_bodies,
                              parent_class_nid, add_node, add_edge,
                              callable_def_nids, local_bound_names,
                              closure_locals_by_body, config=config,
                              decl_node_fn=decl_node,
                              decl_lookup_fn=decl_registry.lookup,
                              js_member_groups=js_member_groups,
                              scope_parents=scope_parents,
                              lexical_nids_by_scope=lexical_nids_by_scope,
                              ts_scopes=ts_callable_scopes):
                return

        # TS enum members, and namespace / module containers
        if config.ts_module == "tree_sitter_typescript":
            if _ts_extra_walk(node, source, file_nid, stem, str_path,
                              nodes, edges, seen_ids, function_bodies,
                              parent_class_nid, add_node, add_edge, walk,
                              decl_node_fn=decl_node, namespace_stack=namespace_stack):
                return

        if config.ts_module == "tree_sitter_c_sharp":
            if _csharp_extra_walk(node, source, file_nid, stem, str_path,
                                   nodes, edges, seen_ids, function_bodies,
                                   parent_class_nid, add_node, add_edge, walk,
                                   namespace_stack, scope_stack, csharp_member_groups):
                return

        if config.ts_module == "tree_sitter_swift":
            if _swift_extra_walk(node, source, file_nid, stem, str_path,
                                  nodes, edges, seen_ids, function_bodies,
                                  parent_class_nid, add_node, add_edge,
                                  ensure_named_node):
                return

        if config.ts_module == "tree_sitter_java" and parent_class_nid:
            # An enum constant's arguments (`RED(load())`) and an interface
            # constant's value (`int X = load();`) run when the type is set up,
            # like a static field's: credit their calls to the type. Not handled
            # here otherwise, so the walk below still sees these nodes.
            type_inits = []
            if t == "enum_constant":
                type_inits = [c for c in node.children if c.type == "argument_list"]
            elif t == "constant_declaration":
                type_inits = [value for declarator in node.children_by_field_name("declarator")
                              if (value := declarator.child_by_field_name("value")) is not None]
            for type_init in type_inits:
                initializer_nodes.append((parent_class_nid, type_init))
                java_method_scopes[id(type_init)] = (type_init, parent_class_nid)

        # Groovy shares Java's `enum_constant` node shape (name field + optional
        # class_body), so it reuses the Java enum-constant handler to emit a node
        # per member with a `case_of` edge instead of leaving the enum a leaf.
        if config.ts_module in ("tree_sitter_java", "tree_sitter_groovy"):
            if _java_extra_walk(node, source, file_nid, stem, str_path,
                                nodes, edges, seen_ids, function_bodies,
                                parent_class_nid, add_node, add_edge, walk):
                return

        if config.ts_module == "tree_sitter_kotlin":
            if _kotlin_extra_walk(node, source, file_nid, stem, str_path,
                                  nodes, edges, seen_ids, function_bodies,
                                  parent_class_nid, add_node, add_edge, walk):
                return

        # PHP 8.1 enum cases (`case Hearts = 'H';`) inside an enum body.
        if config.ts_module == "tree_sitter_php":
            if _php_extra_walk(node, source, file_nid, stem, str_path,
                               nodes, edges, seen_ids, function_bodies,
                               parent_class_nid, add_node, add_edge):
                return

        # Scala 3 enum cases (`case Red`, `case Add(x: Int)`) nest under an
        # `enum_case_definitions` wrapper; emit a node + case_of edge per case.
        if config.ts_module == "tree_sitter_scala":
            if _scala_extra_walk(node, source, file_nid, stem, str_path,
                                 nodes, edges, seen_ids, function_bodies,
                                 parent_class_nid, add_node, add_edge, walk,
                                 ensure_named_node):
                return

        # C++ enumerators (`Red`, `Green = 2`) inside an enum / enum class body.
        if config.ts_module == "tree_sitter_cpp":
            if _cpp_extra_walk(node, source, file_nid, stem, str_path,
                               nodes, edges, seen_ids, function_bodies,
                               parent_class_nid, add_node, add_edge,
                               decl_node_fn=decl_node,
                               qualify_fn=cpp_record_qualified):
                return

        if config.ts_module == "tree_sitter_ruby":
            if _ruby_extra_walk(node, source, file_nid, stem, str_path,
                                nodes, edges, seen_ids, function_bodies,
                                parent_class_nid, add_node, add_edge, walk,
                                callable_def_nids, callable_class_nids,
                                ruby_namespace, ruby_lexical_scopes):
                return

        # An explicit module-level type alias declares a type name: give it a
        # node so annotations using it reference it instead of minting a
        # sourceless stub. The statement is then walked as usual.
        if (t in ("type_alias_statement", "expression_statement")
                and config.ts_module == "tree_sitter_python" and parent_class_nid is None
                and node.parent is not None and node.parent.type == "module"):
            alias_name = _python_alias_name(node, source)
            if alias_name:
                alias_line = node.start_point[0] + 1
                alias_nid = _underscore_salted_nid(
                    _make_id(stem, alias_name), alias_name, python_underscore_groups
                )
                add_node(alias_nid, alias_name, alias_line)
                add_edge(file_nid, alias_nid, "contains", alias_line)

        # Python's `@property` / `@staticmethod` / `@classmethod` wrap the
        # inner function_definition in a `decorated_definition` node. The
        # default recurse below clears parent_class_nid, which would cause the
        # inner method to be emitted with a class-unqualified node id (e.g.
        # `file_baz` instead of `file_bar_baz`). That diverges from the
        # class-qualified id the rationale walker uses for the same method's
        # docstring, leaving the rationale edge dangling and the docstring
        # node orphaned (#1050). Treat decorated_definition as a transparent
        # wrapper so parent_class_nid propagates to the real function node.
        if t == "decorated_definition":
            # Applying a decorator emitted no edge to the decorator symbol, so
            # `affected <decorator>` reported nothing for the functions it wraps
            # (#2154). Emit the same shape TS/JS already emits in
            # `_ts_emit_decorator_edges`: a `references` edge (context=
            # "decorator") from the decorated function/class to each decorator,
            # resolved via ensure_named_node so an imported decorator becomes a
            # sourceless stub the corpus rewire collapses onto its definition.
            # The owner ids mirror the definition branches below/above verbatim,
            # so the edge lands on the node the walk is about to create.
            if config.ts_module == "tree_sitter_python":
                inner = node.child_by_field_name("definition")
                inner_name = None
                if inner is not None:
                    name_node = inner.child_by_field_name("name")
                    inner_name = _read_text(name_node, source) if name_node else None
                # A name that normalizes to nothing is skipped by the definition
                # branches (#1899), so an edge to it would dangle.
                if inner_name and normalize_id(inner_name):
                    if inner.type in config.class_types:
                        owner_nid = _make_id(stem, ".".join(namespace_stack), inner_name)
                        if config.ts_module == "tree_sitter_python" and parent_class_nid:
                            owner_nid = _make_id(parent_class_nid, inner_name)
                    elif parent_class_nid:
                        owner_nid = _make_id(parent_class_nid, inner_name)
                    else:
                        owner_nid = _make_id(stem, inner_name)
                    for child in node.children:
                        if child.type != "decorator":
                            continue
                        # `@x.setter` / `@x.getter` / `@x.deleter` is the
                        # property-descriptor protocol, not a reference to a
                        # corpus symbol; emitting an edge mints a sourceless
                        # stub (and a `deleter`/`getter` god node).
                        deco_expr = next(iter(child.named_children), None)
                        deco_text = _read_text(deco_expr, source) if deco_expr is not None else ""
                        if deco_text.endswith(_PYTHON_PROPERTY_ACCESSOR_SUFFIXES):
                            continue
                        deco_name = _python_decorator_name(child, source)
                        # Builtin/stdlib decorators are noise: no stub nodes,
                        # no false rewires onto same-named local definitions.
                        if not deco_name or deco_name in _PYTHON_DECORATOR_NOISE:
                            continue
                        deco_line = child.start_point[0] + 1
                        target = ensure_named_node(deco_name, deco_line)
                        if target != owner_nid:
                            add_edge(owner_nid, target, "references", deco_line,
                                     context="decorator")
            for child in node.children:
                walk(child, parent_class_nid=parent_class_nid)
            return

        # #2565: a `companion object` is not an attribution scope of its own —
        # its members belong to the enclosing class in Kotlin. The default
        # recurse below would strip parent_class_nid, orphaning companion
        # property initializers (and leaving companion `fun`s file-level).
        # Recurse transparently, entering the class_body's children directly
        # since a bare class_body would itself default-recurse and drop the
        # parent link. Companion `fun`s thereby become class-attributed methods.
        if config.ts_module == "tree_sitter_kotlin" and t == "companion_object":
            for child in node.children:
                if child.type == "class_body":
                    for member in child.children:
                        walk(member, parent_class_nid=parent_class_nid)
                else:
                    walk(child, parent_class_nid=parent_class_nid)
            return

        # A Java enum wraps its fields, constructors and methods in an
        # `enum_body_declarations` node, nested under `enum_body` after the
        # constant list. The default recurse below drops parent_class_nid (an
        # unknown wrapper usually IS a scope boundary), which orphaned every
        # enum method, field and constructor onto the file instead of the enum.
        # It is not a scope of its own — its members belong to the enum — so
        # recurse transparently, keeping the enum linkage (mirrors the Kotlin
        # companion_object handling above).
        if t == "enum_body_declarations":
            for child in node.children:
                walk(child, parent_class_nid=parent_class_nid)
            return

        # #2551: tree-sitter ERROR recovery can wrap declarations that plainly
        # sit inside a class body (e.g. the Kotlin grammar choking on a one-line
        # sibling member). The default recurse below deliberately drops
        # parent_class_nid (an unknown wrapper usually IS a scope boundary), but
        # an ERROR node is a parse artifact, not a scope — keep the enclosing
        # class linkage for whatever declarations were recovered inside it.
        if t == "ERROR":
            for child in node.children:
                walk(child, parent_class_nid=parent_class_nid)
            return

        # A C++ template wraps its declaration without introducing a class scope.
        if config.ts_module == "tree_sitter_cpp" and t == "template_declaration":
            for child in node.children:
                walk(child, parent_class_nid=parent_class_nid)
            return

        # Ruby `private def x` / `private_class_method def self.x` pass the
        # definition as a call argument. It is still a member of the class
        # body it sits in, so keep the class link for those arguments only.
        if (config.ts_module == "tree_sitter_ruby" and t == "call"
                and parent_class_nid
                and node.child_by_field_name("receiver") is None):
            args = node.child_by_field_name("arguments")
            if args is not None and any(
                    c.type in config.function_types for c in args.children):
                for child in node.children:
                    if child == args:
                        for arg in args.children:
                            walk(arg, parent_class_nid=(
                                parent_class_nid
                                if arg.type in config.function_types else None))
                    else:
                        walk(child, parent_class_nid=None)
                return

        # Default: recurse
        for child in node.children:
            walk(child, parent_class_nid=None)

    walk(root)

    ts_destructured_names, ts_alias_writes = (
        _ts_destructuring_facts(root, source) if ts_callable_scopes is not None else (set(), {})
    )
    ts_destructured_methods: dict[tuple[Node, str], tuple[int, str, str, bool] | None] = {}

    # #4334: a forward reference to a same-named class defined later in this
    # file resolves to that class. Anything else (an imported name, a function
    # with the same id) keeps the sourceless stub for the cross-file rewire.
    for stub_nid, local_nid in stem_forward_refs.items():
        if local_nid not in callable_class_nids:
            continue
        for edge in edges:
            if edge["target"] == stub_nid:
                edge["target"] = local_nid
        nodes[:] = [n for n in nodes if not (n["id"] == stub_nid and not n["source_file"])]
        seen_ids.discard(stub_nid)

    # ── Call-graph pass ───────────────────────────────────────────────────────
    label_to_nid: dict[str, str] = {}     # case-sensitive (Ruby, C#, Java, Kotlin, etc.)
    label_to_nid_ci: dict[str, str] = {}  # case-insensitive (PHP functions/classes)
    # nid -> source_file, so the indirect-dispatch guard can tell a genuine local
    # non-callable (reject) from an import-resolved foreign symbol whose definition
    # lives in another file (defer to the cross-file resolver). JS/TS named imports
    # surface the imported symbol's REAL node into this file's label map.
    nid_to_sf: dict[str, str] = {}
    # Lua: method nid -> the table it is attached to (`Animal` for `Animal:speak`),
    # so a `self:other()` call in its body can be rewritten to the sibling method's
    # table-qualified label and resolved (#3991).
    lua_self_table: dict[str, str] = {}
    # An enum member can never be the target of a call in any language that
    # reaches this shared map (Java/Kotlin/Swift/C#/Scala/C++/PHP all emit a
    # node per case with a `case_of` edge). Mirrors the exclusion
    # _build_csharp_type_def_index already applies for TYPE lookup (#3795);
    # without it here too, a bare call whose name happens to match a
    # same-named enum case (`Delegate(t)` invoking a delegate-typed field
    # next to `enum Kind { ..., Delegate }`) silently bound to the case
    # instead of getting no edge (#4245).
    _case_of_targets = {
        e.get("target") for e in edges if e.get("relation") == "case_of"
    }
    # Python, JS/TS, and PHP: a bare `f()` never names a class method (except
    # inside a Python class body itself); methods require a receiver (`self`/
    # `cls`/`this`/`obj`/`$obj->`/`Cls::`). The file-wide map lets a method
    # shadow a same-named module function, import, or global (such as `fetch()`),
    # so bare calls and JS/TS indirect references fall back to this method-free
    # map instead (#4933, #6298).
    free_label_to_nid: dict[str, str] = {}
    _bare_call_method_nids = (
        {e["target"] for e in edges if e.get("relation") == "method"}
        if config.ts_module in (
            "tree_sitter_python", "tree_sitter_javascript", "tree_sitter_typescript",
            "tree_sitter_php",
            "tree_sitter_swift",
        ) else set()
    )
    for n in nodes:
        nid_to_sf[n["id"]] = str(n.get("source_file") or "")
        if n.get("type") == "namespace":
            continue
        # Alias signatures are reachable through a typed receiver, not by bare name.
        if (n.get("metadata") or {}).get("kind") == "type_alias_method":
            continue
        if n["id"] in _case_of_targets:
            continue
        # A C# constructor shares its type's name; it is reached through `new`
        # or an initializer, never a bare call, and must not shadow the type.
        if config.ts_module == "tree_sitter_c_sharp" and (
            (n.get("metadata") or {}).get("kind") == "constructor"
        ):
            continue
        # An explicit interface implementation (`int IA.Get()`) is called only
        # through the interface, never by its name on the class.
        if config.ts_module == "tree_sitter_c_sharp" and (
            (n.get("metadata") or {}).get("explicit_interface")
        ):
            continue
        raw = n["label"]
        normalised = raw.strip("()").lstrip(".")
        if config.ts_module == "tree_sitter_lua":
            sep = ":" if ":" in normalised else ("." if "." in normalised else None)
            if sep:
                lua_self_table[n["id"]] = normalised.rsplit(sep, 1)[0]
        # For languages with lexical nesting (Python), nested functions should not overwrite
        # module-level definitions in the module/file-level label_to_nid map (#3405).
        if n["id"] not in scope_parents:
            label_to_nid[normalised] = n["id"]
            label_to_nid_ci[normalised.lower()] = n["id"]
            if config.ts_module in (
                "tree_sitter_python", "tree_sitter_javascript", "tree_sitter_typescript",
                "tree_sitter_php",
                "tree_sitter_swift",
            ) and n["id"] not in _bare_call_method_nids:
                free_label_to_nid[normalised] = n["id"]
        elif config.ts_module in ("tree_sitter_javascript", "tree_sitter_typescript"):
            # A JS/TS nested function is only visible inside its parent, and the
            # scoped lookup already finds it there. Kept out of the file-wide map,
            # a same-named call elsewhere (top-level, imported, or another
            # function's inner) can no longer bind to it.
            continue
        else:
            label_to_nid.setdefault(normalised, n["id"])
            label_to_nid_ci.setdefault(normalised.lower(), n["id"])

    # method nid -> its overloads (declaration order), for the call walk.
    # Explicit interface implementations are not call targets by name, so
    # they are no one's overload peer either.
    _csharp_callable_groups = [
        [p for p in group.values() if not (p.get("metadata") or {}).get("explicit_interface")]
        for group in csharp_overloads.values()
    ]
    csharp_overload_peers: dict[str, list[dict]] = {
        peer["id"]: peers
        for peers in _csharp_callable_groups if len(peers) > 1
        for peer in peers
    }
    # Java overloads (#5251) pick their peer the same way.
    for _java_group in java_overloads.values():
        _java_peers = list(_java_group.values())
        if len(_java_peers) > 1:
            for _peer in _java_peers:
                csharp_overload_peers[_peer["id"]] = _java_peers
    # Kotlin overloads (#6117) too.
    for _kotlin_group in kotlin_overloads.values():
        _kotlin_peers = list(_kotlin_group.values())
        if len(_kotlin_peers) > 1:
            for _peer in _kotlin_peers:
                csharp_overload_peers[_peer["id"]] = _kotlin_peers

    seen_call_pairs: set[tuple[str, str]] = set()
    seen_indirect_pairs: set[tuple[str, str]] = set()  # Python indirect_call dedup
    seen_dyn_import_pairs: set[tuple[str, str]] = set()
    seen_static_ref_pairs: set[tuple[str, str, str]] = set()
    seen_helper_ref_pairs: set[tuple[str, str, str]] = set()
    seen_bind_pairs: set[tuple[str, str, str]] = set()
    raw_calls: list[dict] = []  # unresolved calls for cross-file resolution in extract()
    # Ruby: per-method `var -> ClassName` table from `var = Const.new` bindings,
    # populated before walk_calls runs. Lets member-call raw_calls carry a
    # receiver_type so the cross-file pass resolves `var.method` by type (#ruby).
    ruby_var_types: dict[str, dict[str, str | None]] = {}
    # Python: per-function `name -> ClassName` for typed parameters and locals,
    # stamped on member calls so the corpus resolver can type `obj.method()`.
    python_var_types: dict[str, dict[str, str | None]] = {}
    # caller -> parameters pytest may fill with a fixture (tests and fixtures in
    # test modules / conftest.py only)
    python_fixture_params: dict[str, set[str]] = {}
    # Ruby: per-method set of bound local/parameter names, so the call-walk can
    # tell a paren-less self-send (`build`) from a plain variable read (`x`).
    ruby_local_names: dict[str, frozenset[str]] = {}
    # Fields declared on a SUPERCLASS type receivers in a subclass too (#3151):
    # fold each class's table with its ancestors', nearest declaration winning.
    # Local `inherits` edges only - the cross-file half lives in the corpus
    # member-call resolvers, which see the whole graph.
    _local_bases: dict[str, list[str]] = {}
    for _e in edges:
        if _e.get("relation") == "inherits":
            _local_bases.setdefault(_e["source"], []).append(_e["target"])

    # Class membership for self-calls (see _self_call_target): Python
    # self/cls/super and JS/TS this/super. Unqualified calls in the
    # _LEXICAL_CALL_LANGUAGES read it too, with the class around each class.
    method_owner: dict[str, str] = {}
    methods_by_owner: dict[tuple[str, str], str] = {}
    class_parent: dict[str, str] = {}
    lexical_bases: dict[str, list[str]] = {}
    lexical_calls = config.ts_module in _LEXICAL_CALL_LANGUAGES
    # JS/TS only (#4598): the enclosing scope of a factory-object owner node
    # (`const store = {}` inside `makeStore()`), so a sibling call like
    # `store.get()` inside `store.set = ...` can be told apart from a call on
    # some unrelated same-named receiver elsewhere, without walking back to
    # the bare file-wide name map that caused the false self-loops.
    js_factory_scope: dict[str, str] = {}
    if config.ts_module in _SELF_CALL_LANGUAGES or lexical_calls:
        label_by_nid = {n["id"]: n["label"] for n in nodes}
        # A C# explicit interface implementation owns its calls but is never
        # what an unqualified or `this.` call by that name means.
        csharp_explicit_nids = {
            n["id"] for n in nodes
            if (n.get("metadata") or {}).get("explicit_interface")
        } if config.ts_module == "tree_sitter_c_sharp" else set()
        for e in edges:
            if (
                config.ts_module == "tree_sitter_c_sharp"
                and e["relation"] == "defines"
                and e.get("context") == "field"
            ):
                # A property/indexer whose accessors make calls: an
                # unqualified call in them looks in its type first, like a
                # method's. Owner only: it is never a call target by name.
                method_owner.setdefault(e["target"], e["source"])
            if e["relation"] == "method":
                # Returned arrows are object members but capture the factory's
                # 'this'. They do not use the returned object as the receiver.
                if ts_callable_scopes is None or e["target"] not in ts_callable_scopes.returned_arrows:
                    method_owner[e["target"]] = e["source"]
                name = label_by_nid.get(e["target"], "").strip("()").lstrip(".")
                if config.ts_module == "tree_sitter_php":
                    name = name.casefold()
                if e["target"] not in csharp_explicit_nids:
                    methods_by_owner.setdefault((e["source"], name), e["target"])
            elif (
                config.ts_module in ("tree_sitter_javascript", "tree_sitter_typescript")
                and e["relation"] == "contains"
            ):
                js_factory_scope.setdefault(e["target"], e["source"])
            elif lexical_calls and e["relation"] == "contains":
                # two nested classes of one name are one node: which class lies around it is unknown
                if class_parent.setdefault(e["target"], e["source"]) != e["source"]:
                    class_parent[e["target"]] = ""
        if lexical_calls:
            lexical_bases = _lexical_class_bases(
                edges, _LEXICAL_CALL_LANGUAGES[config.ts_module], label_by_nid, nid_to_sf,
                method_owner, methods_by_owner, class_parent, csharp_interface_names,
            )
    # Scala: this file's types by name, for `x.m()` on a typed receiver, and the
    # classes nested in each, for `Outer.Inner(...)`.
    scala_types: dict[str, list[str]] = {}
    scala_nested: dict[tuple[str, str], str] = {}
    scala_scopes = _ScalaScopes(source)
    scala_concrete = {nid for nid, _ in function_bodies}
    scala_orders: dict[str, list[str]] = {}
    if config.ts_module == "tree_sitter_scala":
        for nid in dict.fromkeys([*method_owner.values(), *lexical_bases, *class_parent]):
            scala_types.setdefault(label_by_nid.get(nid, ""), []).append(nid)
        for nid, outer in class_parent.items():
            scala_nested[outer, label_by_nid.get(nid, "")] = nid

    # C#: index sourced types by (namespace, name) so `new Type()` and qualified
    # `new Ns.Type()` do not collapse onto the last same-named type in the file.
    csharp_node_ns: dict[str, str] = {}
    csharp_types_by_ns: dict[tuple[str, str], list[str]] = {}
    csharp_types_by_name: dict[str, list[str]] = {}
    if config.ts_module == "tree_sitter_c_sharp":
        for _n in nodes:
            _meta = _n.get("metadata") or {}
            _ns = str(_meta.get("namespace") or "")
            if _ns:
                csharp_node_ns[_n["id"]] = _ns
            if _n.get("source_file") and _meta.get("type_path"):
                _lbl = _n["label"]
                csharp_types_by_ns.setdefault((_ns, _lbl), []).append(_n["id"])
                csharp_types_by_name.setdefault(_lbl, []).append(_n["id"])

    # `self.class.m()` skips a class's instance `m`, so it can't hide an
    # inherited singleton `m`. A name a class declares both ways stays in: its
    # one node stands for the singleton method too, as for `Klass.m()`.
    ruby_class_methods = {
        key: nid for key, nid in methods_by_owner.items()
        if ruby_method_kinds.get(nid) != {"instance"}
    } if config.ts_module == "tree_sitter_ruby" else {}

    # Kotlin: this file's types by name and their methods, for `x.m()` on a typed receiver,
    # and how many declarations share each callable name.
    kotlin_types_by_label: dict[str, list[str]] = {}
    kotlin_methods_by_owner: dict[tuple[str, str], str] = {}
    kotlin_overloaded_methods: set[str] = set()
    kotlin_callable_counts: dict[str, int] = {}
    kotlin_method_owner: dict[str, str] = {}
    kotlin_return_types: dict[str, str] = {}
    kotlin_factory_targets: dict[Node, str | None] = {}
    if config.ts_module == "tree_sitter_kotlin":
        kotlin_labels = {n["id"]: n["label"] for n in nodes}
        for e in edges:
            if e["relation"] == "method":
                name = kotlin_labels.get(e["target"], "").strip("()").lstrip(".")
                # Overloads can share a node ID. Check for repeated method edges on the same owner.
                key = (e["source"], name)
                if key in kotlin_methods_by_owner:
                    kotlin_overloaded_methods.add(kotlin_methods_by_owner[key])
                else:
                    kotlin_methods_by_owner[key] = e["target"]
                kotlin_method_owner.setdefault(e["target"], e["source"])
            elif e.get("context") == "return_type":
                # A later declaration may still have a temporary ID here. Follow aliases by name
                # for call resolution only, keeping the original return-type edge intact.
                target = e["target"]
                name = type_paths.get(target, kotlin_labels.get(target, ""))
                if name in kotlin_aliases and (expanded := _kotlin_alias_target(name, kotlin_aliases)):
                    resolved = decl_registry.lookup(expanded, kinds=("type",))
                    if resolved and type_paths.get(resolved) == expanded:
                        target = resolved
                kotlin_return_types[e["source"]] = target
        for method, body in function_bodies:
            owner = kotlin_method_owner.get(method)
            if owner and _kotlin_returns_this(body, kotlin_labels.get(owner, ""), source):
                kotlin_return_types[method] = owner
        for owner in {owner for owner, _ in kotlin_methods_by_owner}:
            kotlin_types_by_label.setdefault(kotlin_labels.get(owner, ""), []).append(owner)
        for n in nodes:
            if n["label"].endswith("()"):
                name = n["label"].strip("()").lstrip(".")
                kotlin_callable_counts[name] = kotlin_callable_counts.get(name, 0) + 1

    def _kotlin_object_fallback(receiver: str, name: str) -> str | None:
        # Preserve unique inherited members and extensions, never a method on an unrelated type.
        if kotlin_callable_counts.get(name) != 1:
            return None
        target = label_to_nid.get(name)
        if not target:
            return None
        owner = type_paths.get(kotlin_method_owner.get(target, ""))
        pending = [receiver]
        seen: set[str] = set()
        while pending:
            current = pending.pop()
            if current in seen:
                continue
            if current == owner or current in kotlin_extensions.get(target, set()):
                return target
            seen.add(current)
            pending.extend(kotlin_bases.get(current, ()))
        return None

    def _kotlin_factory_method(parts: list[str], call, owner: str | None) -> str | None:
        if len(parts) == 1:
            if not owner:
                return None
            factory_owner = owner
        elif len(parts) == 2:
            # A binding can shadow the object in Registry.active().value().
            qualifier = parts[0]
            type_name = _kotlin_receiver_type(call, qualifier, source)
            if type_name is None and qualifier[:1].isupper():
                type_name = qualifier
            candidates = kotlin_types_by_label.get(type_name, []) if type_name else []
            if len(candidates) != 1:
                return None
            factory_owner = candidates[0]
        else:
            return None
        return kotlin_methods_by_owner.get((factory_owner, parts[-1]))

    # Every table is complete by now and no caller mutates the result, so each
    # (table, class) is merged once: a class with thousands of fields has as
    # many initializer scopes, and re-merging per scope is quadratic.
    _fields_up_chain_memo: dict = {}

    def _fields_up_chain(tables: dict, class_nid) -> dict:
        if not class_nid:
            return {}
        key = (id(tables), class_nid)
        cached = _fields_up_chain_memo.get(key)
        if cached is not None:
            return cached
        merged: dict = {}
        seen: set = set()
        queue = [class_nid]
        while queue:
            cls = queue.pop(0)
            if cls in seen:
                continue
            seen.add(cls)
            for _name, _tname in tables.get(cls, {}).items():
                merged.setdefault(_name, _tname)
            queue.extend(_local_bases.get(cls, []))
        _fields_up_chain_memo[key] = merged
        return merged

    _java_fields_only_tables: dict = {}

    def _java_fields_only_table(class_nid) -> dict[str, str]:
        if class_nid not in _java_fields_only_tables:
            fields = _fields_up_chain(java_field_types, class_nid)
            table = dict(fields)
            table.update({f"this.{name}": type_name for name, type_name in fields.items()})
            _java_fields_only_tables[class_nid] = table
        return _java_fields_only_tables[class_nid]

    java_receiver_types = {
        body_id: _java_method_receiver_types(
            method_node,
            source,
            _fields_up_chain(java_field_types, class_nid),
            _java_fields_only_table(class_nid),
        )
        for body_id, (method_node, class_nid) in java_method_scopes.items()
    }
    # Names a Java receiver can be without being an inherited field. Keyed by
    # caller node: overloads share one node, so their names are pooled. A
    # class's initializers share the class's node but not their locals: each
    # one's own names reach walk_calls as its extra_locals instead.
    java_bound_names: dict[str, set[str]] = {}
    java_local_names_by_body = {
        body_id: _java_bound_names(method_node, source)
        for body_id, (method_node, _) in java_method_scopes.items()
    }
    _java_body_caller = {id(body): nid for nid, body in function_bodies}
    _java_initializer_ids = {id(init) for _, init in initializer_nodes}
    _java_body_caller.update((id(init), owner) for owner, init in initializer_nodes)
    _java_field_name_tables = {c: dict.fromkeys(names, "") for c, names in java_field_names.items()}
    _java_caller_classes: set = set()
    for body_id, (_, class_nid) in java_method_scopes.items():
        caller = _java_body_caller.get(body_id)
        if caller:
            bound_names = java_bound_names.setdefault(caller, set())
            if body_id not in _java_initializer_ids:
                bound_names.update(java_local_names_by_body[body_id])
            if (caller, class_nid) not in _java_caller_classes:
                _java_caller_classes.add((caller, class_nid))
                bound_names.update(_fields_up_chain(_java_field_name_tables, class_nid))
    csharp_receiver_types = {
        body_id: _csharp_method_receiver_types(
            method_node,
            source,
            _fields_up_chain(csharp_field_types, class_nid),
        )
        for body_id, (method_node, class_nid) in csharp_method_scopes.items()
    }

    def _emit_indirect_by_name(ident_name: str, loc_node, scope_nid: str,
                               context: str, ref_nid: str | None = None) -> None:
        """Resolve a name that is referenced AS A VALUE to a real callable def and emit
        one INFERRED ``indirect_call`` edge — deferring an unknown / foreign name to the
        cross-file resolver, which applies the single-definition god-node guard and the
        GLOBAL callable-target check. The name is already extracted; scope filtering is
        the CALLER's job: an identifier reference must reject param/local shadows (a bare
        name IS a binding — see ``_emit_indirect_ref``), whereas a ``getattr(obj, "x")``
        string names an ATTRIBUTE and is never shadowed by a local, so that path passes
        the name straight through. ``loc_node`` supplies the source line. A caller
        that already knows which same-file definition is meant passes ``ref_nid``.
        """
        if config.ts_module in (
            "tree_sitter_javascript", "tree_sitter_typescript", "tree_sitter_python",
        ):
            # A nested function in scope wins over the file-wide name map, the
            # same lookup the direct-call path does (#6159 for Python).
            curr_scope = scope_nid
            while curr_scope and ref_nid is None:
                ref_nid = lexical_nids_by_scope.get(curr_scope, {}).get(ident_name)
                curr_scope = scope_parents.get(curr_scope)
        if ref_nid is None:
            ref_nid = (
                free_label_to_nid.get(ident_name)
                if config.ts_module in ("tree_sitter_javascript", "tree_sitter_typescript")
                else label_to_nid.get(ident_name)
            )
        # Defer to the cross-file resolver when the name is not defined in this file
        # (`from .h import fn`), or resolves to an import-surfaced FOREIGN symbol whose
        # definition (and callability) lives in another file (JS/TS named imports map
        # the real node into this file's label map). The cross-file pass applies the
        # single-definition god-node guard plus the GLOBAL callable-target check, so a
        # foreign non-callable (an imported data const) still produces no edge.
        if ref_nid is None or (
            ref_nid not in callable_def_nids and nid_to_sf.get(ref_nid, "") != str_path
        ):
            raw_calls.append({
                "caller_nid": scope_nid,
                "callee": ident_name,
                "is_member_call": False,
                "indirect": True,
                "context": context,
                "source_file": str_path,
                "source_location": f"L{loc_node.start_point[0] + 1}",
            })
            return
        if ref_nid == scope_nid or ref_nid not in callable_def_nids:
            return  # self-ref, or a same-named LOCAL non-callable data node — no edge
        if ref_nid in callable_class_nids:
            # A class referenced as a value (`select(Model)`, `db.get(Model, id)`,
            # an exception tuple) is a descriptor, not an invocation — no edge (#2137).
            return
        if (scope_nid, ref_nid) in seen_call_pairs:
            return  # already a direct call to this target
        if not preserve_call_sites and (scope_nid, ref_nid) in seen_indirect_pairs:
            return
        seen_indirect_pairs.add((scope_nid, ref_nid))
        edges.append({
            "source": scope_nid,
            "target": ref_nid,
            "relation": "indirect_call",
            "context": context,
            "confidence": "INFERRED",
            # 0.85 = "strong inference" on the extraction-spec rubric. The symbol
            # link is direct — the function is named right here — but that it is
            # ever INVOKED is the inference, which is why this is not the 0.95
            # tier. Previously no score was emitted at all and the edge inherited
            # the 0.5 default the rubric forbids (#2813).
            "confidence_score": 0.85,
            "source_file": str_path,
            "source_location": f"L{loc_node.start_point[0] + 1}",
            "weight": 1.0,
        })

    python_lambda_bindings: dict[int, tuple[str, set[str]]] = {}

    def _python_private_prefix(node) -> str:
        # A nested class's bases and decorators still use the outer class's
        # private names. A class supplies its own prefix inside its body.
        while (parent := node.parent) is not None:
            if parent.type == "class_definition" and node == parent.child_by_field_name("body"):
                class_name = parent.child_by_field_name("name")
                if class_name is None:
                    return ""
                name = normalize("NFKC", _read_text(class_name, source)).lstrip("_")
                return f"_{name}" if name else ""
            node = parent
        return ""

    def _python_binding_name(name: str, private_prefix: str) -> str:
        name = normalize("NFKC", name)
        if name.startswith("__") and not name.endswith("__"):
            return private_prefix + name
        return name

    python_module_rebound: dict[bool, set[str]] = {}

    def _python_ctor_local_import(node, name: str) -> "str | None":
        """The module an import in a function around ``node`` takes class ``name`` from.

        "" when no function imports ``name``; None when the import binds something
        else to it (an alias, a module) or several imports disagree.
        """
        func = node.parent
        while func is not None and not (
            func.type == "function_definition" and name in _python_local_import_names(func, source)
        ):
            func = func.parent
        if func is None:
            return ""
        origins: set[str | None] = set()
        pending = [func.child_by_field_name("body")]
        while pending:
            current = pending.pop()
            if current is None or current.type in ("function_definition", "class_definition", "lambda"):
                continue
            if current.type in ("import_statement", "import_from_statement"):
                if name in _python_import_bound_names(current, source):
                    module = current.child_by_field_name("module_name")
                    plain = any(_read_text(item, source) in (name, f"{name} as {name}")
                                for item in current.children_by_field_name("name"))
                    origins.add(_read_text(module, source) if module is not None and plain else None)
                continue
            pending.extend(current.named_children)
        return origins.pop() if len(origins) == 1 else None

    def _python_ctor_name_shadowed(node, name: str) -> bool:
        """Whether a parameter or local around ``node``, or a module rebinding, binds ``name``."""
        if name in ("self", "cls"):
            return False
        if _python_lambda_param_shadows(node, name):
            return True
        nearest = True
        func = node.parent
        while func is not None:
            if func.type == "function_definition":
                if name in _python_local_bound_names(func, source, comprehension_targets=nearest):
                    return True
                nearest = False
            func = func.parent
        if nearest not in python_module_rebound:
            python_module_rebound[nearest] = _python_module_bound_names(
                root, source, comprehension_targets=nearest)
        return name in python_module_rebound[nearest]

    def _python_lambda_param_shadows(node, name: str) -> bool:
        """Check lambda body bindings. Defaults cannot see that lambda's own parameters."""
        while (parent := node.parent) is not None:
            if parent.type in ("function_definition", "class_definition", "module"):
                break
            if parent.type == "lambda" and node == parent.child_by_field_name("body"):
                if parent.id not in python_lambda_bindings:
                    prefix = _python_private_prefix(parent)
                    parameters = _python_param_names(parent.child_by_field_name("parameters"), source)
                    python_lambda_bindings[parent.id] = (
                        prefix, {_python_binding_name(param, prefix) for param in parameters},
                    )
                prefix, parameters = python_lambda_bindings[parent.id]
                if _python_binding_name(name, prefix) in parameters:
                    return True
            node = parent
        return False

    def _emit_indirect_ref(ident, scope_nid: str, enclosing_locals, context: str) -> None:
        """A function referenced BY NAME — passed as a call argument, or listed as a
        value in a dispatch table — is an indirect dependency of ``scope_nid``. Emit
        it as a distinct INFERRED ``indirect_call`` (kept out of the precise ``calls``
        relation) only when the name resolves to a real callable and is NOT shadowed
        by a parameter / local binding. A callback defined in another file is deferred
        to the cross-file resolver via an ``indirect`` raw_call carrying its context.
        Language-agnostic; shared by the call-argument and dispatch-table capture
        paths for Python and JS/TS (#1565, #1566).
        """
        if ident is None or ident.type not in ("identifier", "shorthand_property_identifier"):
            return
        ident_name = _read_text(ident, source)
        # shadowing: a param / local binding names a local value, not the module fn
        if ident_name in enclosing_locals or ident_name in ("self", "cls"):
            return
        # An import from outside the corpus binds the name for the whole module, so
        # it shadows in every scope — no unique same-named definition elsewhere in
        # the corpus is what this identifier refers to.
        if ident_name in js_external_imports:
            return
        if config.ts_module == "tree_sitter_python" and _python_lambda_param_shadows(ident, ident_name):
            return
        # A function-local import binds the name for this scope, so a same-named
        # definition in this file is not what it names. Nothing here knows the
        # import's own target, so fail closed exactly as the direct-call path
        # does rather than let the cross-file pass fall back to that same-file
        # twin (#5421, #6159). Without a twin the name resolves normally.
        if (
            config.ts_module == "tree_sitter_python"
            and ident_name in label_to_nid
            and _python_call_shadowed_by_local_import(ident, ident_name, source)
        ):
            return
        _emit_indirect_by_name(ident_name, ident, scope_nid, context)

    def _python_dispatch_value_idents(coll_node):
        """Yield the identifier value-nodes of a dict/list/set/tuple literal that are
        function-reference candidates: dict VALUES (never keys), and the elements of a
        list/set/tuple. Nested collections are reached by the caller's own recursion."""
        if coll_node.type == "dictionary":
            for pair in coll_node.children:
                if pair.type == "pair":
                    val = pair.child_by_field_name("value")
                    if val is not None and val.type == "identifier":
                        yield val
        else:  # list / set / tuple
            for el in coll_node.children:
                if el.type == "identifier":
                    yield el

    def _python_dispatch_value_attrs(coll_node):
        """Yield the ``module.func`` value-nodes of a dict/list/set/tuple literal: the
        same value positions as ``_python_dispatch_value_idents``, written with a module
        prefix (``{"card": card.card_charge}``). Only a bare-name receiver qualifies; a
        longer chain (``a.b.c``) or a call result has no single receiver to resolve."""
        if coll_node.type == "dictionary":
            values = (p.child_by_field_name("value") for p in coll_node.children if p.type == "pair")
        else:  # list / set / tuple
            values = iter(coll_node.children)
        for val in values:
            if val is None or val.type != "attribute":
                continue
            obj = val.child_by_field_name("object")
            if obj is not None and obj.type == "identifier" and val.child_by_field_name("attribute") is not None:
                yield val

    def _emit_indirect_member_ref(attr_node, scope_nid: str, enclosing_locals, context: str) -> None:
        """``module.func`` listed in a dispatch table: defer it to the Python member-call
        resolver as an ``indirect`` member raw_call. That resolver binds it only when the
        receiver is a module imported into this file holding exactly one callable of that
        name, and emits an INFERRED ``indirect_call`` like the bare-name path. A receiver
        bound as a param/local (or ``self``/``cls``) names a value, not a module."""
        receiver = _read_text(attr_node.child_by_field_name("object"), source)
        if receiver in enclosing_locals or receiver in ("self", "cls"):
            return
        raw_calls.append({
            "caller_nid": scope_nid,
            "callee": _read_text(attr_node.child_by_field_name("attribute"), source),
            "is_member_call": True,
            "receiver": receiver,
            "indirect": True,
            "context": context,
            "source_file": str_path,
            "source_location": f"L{attr_node.start_point[0] + 1}",
        })

    def _python_ref_value_idents(value_node):
        """Identifiers on the VALUE side of an assignment RHS or a return: a bare name
        (`cb = handler`, `return handler`) or the elements of a bare unpack
        (`a, b = f, g`). A collection LITERAL on the RHS (`cb = [f]`, `cb = (f, g)`) is a
        dispatch table reached by the normal recursion, so it is not handled here."""
        if value_node is None:
            return
        if value_node.type == "identifier":
            yield value_node
        elif value_node.type == "expression_list":
            for ch in value_node.children:
                if ch.type == "identifier":
                    yield ch

    def _getattr_ref_name(call_node):
        """If ``call_node`` is a builtin ``getattr(obj, "name"[, default])`` whose name
        argument is a PLAIN string literal, return ``(name, string_node)``: the string
        names an attribute looked up by that exact name, so it resolves to a callable
        def of the same label. A dynamic name — a variable, an f-string, a concatenation,
        any expression — is not statically resolvable and yields ``None`` (no edge is
        manufactured), as do the 1-arg form and ``obj.getattr(...)`` (a method, not the
        builtin). Unlike an identifier, a string is an attribute name and is never
        shadowed by a param/local, so callers resolve it without the shadow guard.
        """
        fn = call_node.child_by_field_name("function")
        if fn is None or fn.type != "identifier" or _read_text(fn, source) != "getattr":
            return None
        args = call_node.child_by_field_name("arguments")
        if args is None:
            return None
        positional = [c for c in args.children
                      if c.is_named and c.type not in ("keyword_argument", "comment")]
        if len(positional) < 2:
            return None
        name_node = positional[1]
        if name_node.type != "string" or any(
            ch.type == "interpolation" for ch in name_node.children
        ):
            return None  # variable, f-string, concatenation, or expression — dynamic
        content = next(
            (ch for ch in name_node.children if ch.type == "string_content"), None)
        if content is None:
            return None  # empty string "" — no attribute name
        return _read_text(content, source), name_node

    def _php_class_const_scope(n) -> str | None:
        scope = n.child_by_field_name("scope")
        if scope is None:
            for c in n.children:
                if c.is_named and c.type in ("name", "qualified_name", "identifier", "relative_scope"):
                    scope = c
                    break
        if scope is None:
            return None
        return _read_text(scope, source)

    def _php_class_const_parts(n) -> tuple[str, str] | None:
        # `Scope::MEMBER` is two named children: the scope (`name`,
        # `qualified_name`, or `relative_scope` for self/static/parent) and the
        # member `name`. `Foo::class` is the class-name literal, not a member.
        named = [c for c in n.children if c.is_named and c.type != "comment"]
        if len(named) != 2 or named[1].type != "name":
            return None
        scope_text = _read_text(named[0], source)
        member = _read_text(named[1], source)
        if not scope_text or not member or member == "class":
            return None
        return scope_text, member

    # PHP `self::class` / `static::class`: only a real class (one with members or a
    # property initializer) can be the enclosing class; a free function cannot.
    _php_class_owners: set[str] = set(method_owner.values()) | {o for o, _ in initializer_nodes}

    def _php_emit_class_constant(n, caller_nid: str) -> None:
        """`Foo::class` -> references_constant edge from ``caller_nid`` to the class.

        `self`/`static` name the enclosing class (the caller itself for a property
        default). Any other name is handed to `_resolve_php_type_references` as
        written (`_php_raw`: use alias, same namespace or leading-`\\` FQCN); the
        target here is only a placeholder id, and an unresolved name drops the edge.

        `Foo::BAR` (any member but `class`) is NOT emitted here: it is parked as a
        ``php_const_ref`` raw_call and bound once, by `_resolve_php_class_constant_refs`
        (to the enum case node, else to the class), so one access never yields two
        edges. That resolver takes the scope's class from the PHP name rules the
        type-reference pass applies (`php_scope_nid`).
        """
        class_name = _php_class_const_scope(n)
        if not class_name:
            return
        const_parts = _php_class_const_parts(n)
        if const_parts is not None:
            if caller_nid:
                # Carried in raw_calls (no `callee`, so every call pass skips it)
                # because that is the list whose `caller_nid` and `source_file`
                # the id remaps and cache portability rewrite.
                raw_calls.append({
                    "caller_nid": caller_nid,
                    "php_const_ref": True,
                    "receiver": const_parts[0],
                    "const_name": const_parts[1],
                    "source_file": str_path,
                    "source_location": f"L{n.start_point[0] + 1}",
                })
            return
        lowered = class_name.lower()
        raw_name = None
        if lowered in ("self", "static"):
            owner_nid = method_owner.get(caller_nid, caller_nid)
            if owner_nid not in _php_class_owners:
                return
            tgt_nid, dedupe_key = owner_nid, owner_nid
        elif lowered == "parent":
            return
        else:
            raw_name = class_name
            tgt_nid = _make_id(class_name.rsplit("\\", 1)[-1])
            dedupe_key = lowered
        if tgt_nid == caller_nid:
            return
        pair3 = (caller_nid, dedupe_key, "references_constant")
        if pair3 in seen_static_ref_pairs:
            return
        seen_static_ref_pairs.add(pair3)
        edge3 = {
            "source": caller_nid,
            "target": tgt_nid,
            "relation": "references_constant",
            "confidence": "EXTRACTED",
            "confidence_score": 1.0,
            "source_file": str_path,
            "source_location": f"L{n.start_point[0] + 1}",
            "weight": 1.0,
        }
        if raw_name:
            edge3["_php_raw"] = raw_name
        edges.append(edge3)

    def _php_scan_constants(n, caller_nid: str) -> None:
        """Emit class-constant edges under ``n`` for top-level code no body owns.

        Routes and bootstrap files attribute them to the file node. Declarations are
        skipped (their bodies and defaults are walked with their own owner), as are
        closures: each is already its own caller.
        """
        for c in n.children:
            if c.type in ("class_declaration", "interface_declaration", "enum_declaration",
                          "trait_declaration", "function_definition", "method_declaration",
                          "namespace_use_declaration"):
                continue
            if c.type in ("anonymous_function", "arrow_function"):
                continue
            if c.type == "class_constant_access_expression":
                _php_emit_class_constant(c, caller_nid)
            _php_scan_constants(c, caller_nid)

    _tracked_body_ids: set[object] = set()
    _JS_CLOSURE_TYPES = ("arrow_function", "function_expression")
    # #2575: nested NAMED functions get the same descent as closures. walk()
    # appends only the OUTER declaration's body to function_bodies and never
    # recurses into it, so `function outer(){ function inner(){ helper() } }`
    # hit this boundary and dropped every call (and dynamic import) inside
    # inner. Nested declarations are never in function_bodies, so the
    # _tracked_body_ids guard below still prevents double-walking the
    # top-level ones (those are entered via their own function_bodies entry).
    _JS_DESCEND_TYPES = _JS_CLOSURE_TYPES + (
        "function_declaration", "generator_function_declaration",
        "generator_function")

    def _java_stamp_receiver(rc_entry: dict, caller_nid: str, is_this_field: bool,
                             receiver_chain: list | None, receiver_types,
                             extra_locals: frozenset[str]) -> None:
        """Record on a Java raw call what types its receiver, for the resolver."""
        member_receiver = rc_entry["receiver"]
        field_names = _JavaFieldNames(_fields_up_chain(
            _java_field_name_tables, method_owner.get(caller_nid, caller_nid),
        ), extra_locals)
        if member_receiver and (is_this_field or member_receiver in field_names):
            rc_entry["receiver_field"] = member_receiver.removeprefix("this.")
        receiver_type = (receiver_types or {}).get(member_receiver or "")
        if receiver_type:
            rc_entry["receiver_type"] = receiver_type
        elif (rc_entry["is_member_call"] and member_receiver
                and member_receiver.isidentifier()
                and member_receiver not in java_bound_names.get(caller_nid, ())
                and member_receiver not in extra_locals):
            # Not a local, a parameter or a field of the class
            # here: a field it inherits from another file, whose
            # type only the resolver can see.
            rc_entry["receiver_unbound"] = True
        if receiver_chain:
            chain = _java_type_chain_leaf(
                receiver_chain,
                receiver_types if isinstance(receiver_types, dict) else {},
                _JavaNameUnion(java_bound_names.get(caller_nid, ()), extra_locals),
                field_names,
            )
            if chain:
                rc_entry["java_receiver_chain"] = chain

    def _java_enclosing_field(caller_nid: str, name: str) -> bool:
        cls = class_parent.get(method_owner.get(caller_nid, ""), "")
        seen: set[str] = set()
        while cls and cls not in seen:
            seen.add(cls)
            if name in _fields_up_chain(_java_field_name_tables, cls):
                return True
            cls = class_parent.get(cls, "")
        return False

    def _java_stamp_qualified_type(rc_entry: dict, expr_node, caller_nid: str,
                                   receiver_types, extra_locals: frozenset[str]) -> None:
        """Stamp `java_qualified_type` for `pkg.Type.m()` / `pkg.Type::m` when unshadowed."""
        if expr_node is None or rc_entry.get("receiver"):
            return
        dotted = _java_dotted_name(expr_node, source)
        if not dotted:
            return
        head = dotted.split(".", 1)[0]
        if (head != "this" and head not in extra_locals
                and head not in (receiver_types or {})
                and head not in java_bound_names.get(caller_nid, ())
                and not _java_enclosing_field(caller_nid, head)):
            rc_entry["java_qualified_type"] = dotted

    def _emit_kotlin_function_reference(name: str, loc_node, caller_nid: str) -> None:
        """`::name` is a method of the caller's own class, else one it inherits, else a
        top-level function of this file, else one in another file. The cross-file
        pass, which sees every base class, decides what this file cannot. A name that
        fits several overloads, or only another class's method, is no edge.
        """
        same_name = [n["id"] for n in nodes
                     if n["label"].endswith("()") and n["label"].strip("()").lstrip(".") == name]
        own_class = kotlin_method_owner.get(caller_nid)
        hits = [nid for nid in same_name if own_class and kotlin_method_owner.get(nid) == own_class]
        inherits = any(e["source"] == own_class and e["relation"] in ("inherits", "implements")
                       for e in edges) and name not in _LANGUAGE_BUILTIN_GLOBALS
        if not hits and not inherits:
            hits = [nid for nid in same_name if nid not in kotlin_method_owner]
        if len(hits) == 1:
            _emit_indirect_by_name(name, loc_node, caller_nid, "function_reference", hits[0])
        elif not hits:
            raw_calls.append({
                "caller_nid": caller_nid,
                "callee": name,
                "is_member_call": False,
                "indirect": True,
                "kotlin_function_reference": True,
                "context": "function_reference",
                "source_file": str_path,
                "source_location": f"L{loc_node.start_point[0] + 1}",
            })

    def walk_calls(
        node,
        caller_nid: str,
        # Java: flat name -> type. C#: the (scoped bindings, field base) pair
        # from _csharp_method_receiver_types, resolved positionally (#2472).
        receiver_types: dict[str, str] | tuple | None = None,
        extra_locals: frozenset[str] = frozenset(),
    ) -> None:
        if (lua_function_names and node in lua_function_names
                and node.child_by_field_name("body") in _tracked_body_ids):
            return  # `f = function() end` with a node of its own
        if node.type in config.function_boundary_types:
            # JS/TS: an inline/returned closure not separately tracked in
            # function_bodies would otherwise drop its calls at this boundary.
            # Descend into it with the enclosing caller so `return () =>
            # svc.doThing()` links to the caller (#1630). Tracked closures
            # (const-assigned arrows) are walked with their own nid — skip to
            # avoid double-counting.
            if (config.ts_module in ("tree_sitter_javascript", "tree_sitter_typescript")
                    and node.type in _JS_DESCEND_TYPES):
                body = node.child_by_field_name("body")
                if body is not None and body not in _tracked_body_ids:
                    # This closure's own params/locals (`(r) => c.get(r)`) are
                    # scoped to it, not to the enclosing caller_nid — but its
                    # calls ARE attributed to caller_nid right here, so a bare
                    # reference to one of them (e.g. passed on as a call
                    # argument) must still be recognized as local, not resolved
                    # against an unrelated same-named definition elsewhere in
                    # the corpus (#2241). Fold this closure's own bindings into
                    # extra_locals for its subtree only; deeper untracked
                    # closures compound the same way on their own recursion.
                    closure_locals = extra_locals | _js_local_bound_names(node, source)
                    for child in node.children:
                        walk_calls(child, caller_nid, receiver_types, closure_locals)
            # C/C++: tree-sitter does not expand macros, so a block macro such
            # as `FOR_EACH_ITEM(it) { work(it); }` inside a function body can
            # parse as a nested `function_definition`. C has no nested
            # functions and graphify makes no node for this one, so its calls
            # would be lost. Walk its body with the enclosing caller (#5999).
            # Only a definition sitting directly in a block qualifies, so a
            # method of a local class keeps its own boundary.
            elif (config.ts_module in ("tree_sitter_c", "tree_sitter_cpp")
                    and node.type == "function_definition"
                    and node.parent is not None
                    and node.parent.type == "compound_statement"):
                body = node.child_by_field_name("body")
                if body is not None and body not in _tracked_body_ids:
                    walk_calls(body, caller_nid, receiver_types, extra_locals)
            # Kotlin: a local function (`suspend fun runPass(...)` inside
            # another function's body) gets no node of its own, so without
            # this its calls vanish — the enclosing function's walk is the
            # only one that ever reaches them, and the boundary return drops
            # them (a real case lost the only call to the migration pool's
            # ranking step, flagged by callers' own rg cross-check). Walk
            # its children with the enclosing caller, like the JS closure
            # case above. Only a declaration sitting directly in a block or
            # statement list qualifies: a class member (parent class_body)
            # or a top-level function (parent source_file) is tracked and
            # keeps its boundary, and a tracked body is never re-walked.
            elif (config.ts_module == "tree_sitter_kotlin"
                    and node.type == "function_declaration"
                    and node.parent is not None
                    and node.parent.type in ("block", "statements")):
                body = _find_body(node, config)
                if body is None or body not in _tracked_body_ids:
                    for child in node.children:
                        walk_calls(child, caller_nid, receiver_types, extra_locals)
            return

        # CommonJS imports are valid at any lexical depth.  The module-level
        # pass records top-level require() declarations; this pass owns function
        # bodies, so detect lazy/cycle-breaking requires here and attribute the
        # dependency to the enclosing callable rather than silently dropping it.
        if (config.ts_module in ("tree_sitter_javascript", "tree_sitter_typescript")
                and node.type in ("lexical_declaration", "variable_declaration")):
            _require_imports_js(node, source, caller_nid, stem, edges, str_path)

        # Ruby paren-less self-send: `build` (no args, no parens) parses as a bare
        # `identifier`, indistinguishable in the grammar from a local read `x`.
        # It is a method call on `self` unless a local of that name is in scope —
        # Ruby's own disambiguation rule (see `_ruby_local_names`). Route it
        # through the normal callee path as a non-member call so it resolves
        # in-file (EXTRACTED) or becomes a raw_call the Ruby resolver can prove.
        _ruby_bare_self_send = False
        if config.ts_module == "tree_sitter_ruby" and node.type == "identifier":
            _parent = node.parent
            # The `method`/`receiver` of a `call` node are handled by the call
            # branch; don't also read them as bare sends here.
            _call_field = (
                _parent is not None
                and _parent.type == "call"
                and node in (
                    _parent.child_by_field_name("method"),
                    _parent.child_by_field_name("receiver"),
                )
            )
            if not _call_field:
                _bare_name = _read_text(node, source)
                if (
                    _bare_name
                    and _bare_name not in ruby_local_names.get(caller_nid, frozenset())
                    and _bare_name not in extra_locals
                ):
                    _ruby_bare_self_send = True

        if node.type in config.call_types or _ruby_bare_self_send:
            # JS/TS dynamic imports: await import('./foo.js')
            if config.ts_module in ("tree_sitter_javascript", "tree_sitter_typescript"):
                # #5731: a require() inside a body that is not a declaration's
                # value (`return require('./a')`, `[require('./a')]`) belongs to
                # the enclosing callable, like the declared form above.
                if _js_free_require_call(node, source):
                    made = _js_require_import_edge(
                        node, source, caller_nid, str_path, node.start_point[0] + 1)
                    if made is not None:
                        edges.append(made[0])
                if _dynamic_import_js(node, source, caller_nid, str_path,
                                      edges, seen_dyn_import_pairs):
                    # Still recurse into children (import().then(...) may have calls)
                    for child in node.children:
                        walk_calls(child, caller_nid, receiver_types, extra_locals)
                    return

            callee_name: str | None = None
            is_member_call: bool = False
            ruby_self_class_call = False
            ruby_new_class: str | None = None
            is_this_field_call: bool = False
            scala_receiver_type = ""
            # `this.m()` / `self.m()` / `super.m()` (and Swift's/Ruby's implicit
            # self): kept apart from member_receiver, which feeds the
            # receiver-typed resolvers and raw_calls.
            self_receiver: str | None = None
            is_scoped_call: bool = False
            swift_receiver: str | None = None
            swift_new_receiver = False
            member_receiver: str | None = None
            # Python `pkg.mod.f()`: the dotted module path the receiver spells.
            python_dotted_receiver: str | None = None
            # PHP: the receiver is the `$this` variable itself (`$this->m()`),
            # not a property that happens to be called `this`.
            php_this_receiver = False
            # Python `Cls().m()`: the class its constructor receiver names.
            python_ctor_receiver: str | None = None
            python_ctor_module = ""
            ts_property_receiver: tuple[str, bool] | None = None
            ts_property_path: list | None = None
            ts_destructured_method = False
            ts_new_receiver = False
            ts_new_namespace: str | None = None
            ts_destructured_scope = None
            kotlin_qualified_prefix: str | None = None
            kotlin_object_receiver: str | None = None
            # Kotlin `x.m()` / `this.x.m()`: the receiver variable and its declared type.
            kotlin_receiver: str | None = None
            kotlin_receiver_type: str | None = None
            kotlin_call_receiver: tuple[Node, list[str]] | None = None
            csharp_qualified_prefix: str | None = None
            csharp_receiver_chain: list[str] | None = None
            # `N.T.M()` / `N.T.P.M()`: the receiver as a dotted type path,
            # optionally ending in one static member, resolved cross-file.
            csharp_receiver_path: list[str] | None = None
            csharp_this_field = False  # the receiver was written `this.x`
            java_receiver_chain: list | None = None
            lua_self_qualified: bool = False  # Lua self:m() rewritten to Table:m

            # Special handling per language
            if _ruby_bare_self_send:
                # A bare `identifier` has no receiver and no method/argument
                # fields: the callee is the identifier itself, implicit `self`.
                callee_name = _read_text(node, source)
                self_receiver = "self"
            elif config.ts_module == "tree_sitter_swift":
                # Freestanding macro call `#stringify(...)`: `macro_invocation` is
                # `# simple_identifier call_suffix`. The macro is a free top-level
                # symbol, not a method on `self`, so resolve it by bare name without
                # a receiver (an unresolved `#name` stays unresolved — fail-closed).
                if node.type == "macro_invocation":
                    for child in node.children:
                        if child.type == "simple_identifier":
                            callee_name = _read_text(child, source)
                            break
                # Swift: first child may be simple_identifier or navigation_expression
                first = _swift_operand_tail(node.children[0]) if node.children else None
                if node.type != "macro_invocation" and first:
                    if first.type == "simple_identifier":
                        callee_name = _read_text(first, source)
                        # Inside a method a bare `save()` is `self.save()`.
                        self_receiver = "self"
                    elif first.type == "navigation_expression":
                        is_member_call = True
                        for child in first.children:
                            if child.type == "navigation_suffix":
                                for sc in child.children:
                                    if sc.type == "simple_identifier":
                                        callee_name = _read_text(sc, source)
                        # #1356: capture the receiver so the cross-file pass can
                        # resolve it through the file's type table.
                        recv_node = _swift_operand_tail(first.children[0]) if first.children else None
                        swift_receiver = _swift_receiver_name(recv_node, source)
                        if recv_node is not None and recv_node.type == "call_expression":
                            # `Service().fetch()`: the receiver is a new instance of
                            # the type it constructs, no local needed to type it.
                            swift_receiver = _swift_constructed_type(
                                _swift_operand_tail(recv_node.children[0]), source)
                            swift_new_receiver = swift_receiver is not None
                        if recv_node is not None and recv_node.type == "self_expression":
                            self_receiver = "self"
                        elif recv_node is not None and recv_node.type == "super_expression":
                            self_receiver = "super"
            elif config.ts_module == "tree_sitter_kotlin":
                # Kotlin: first child may be simple_identifier/identifier or
                # navigation_expression. PyPI's `tree_sitter_kotlin` produces
                # `identifier` for plain identifier nodes; older grammar
                # versions (including the JVM `io.github.bonede:tree-sitter-kotlin`
                # binding) produce `simple_identifier`. Accept both.
                first = node.children[0] if node.children else None
                # The grammar parses `!isEmpty()` / `-bonus()` as
                # `(!isEmpty)()`, putting the prefix operator in the callee
                # slot. The call belongs to the operand.
                while first is not None and first.type == "unary_expression":
                    first = first.child_by_field_name("argument")
                if first:
                    if first.type in ("simple_identifier", "identifier"):
                        callee_name = _read_text(first, source)
                        inputs = _kotlin_callback_inputs(node, callee_name, source, kotlin_local_types, kotlin_aliases)
                        if inputs is not None:
                            owner = kotlin_method_owner.get(caller_nid)
                            if inputs and owner and (owner, callee_name) in kotlin_methods_by_owner:
                                raw_calls.append({
                                    "lang": "kotlin", "caller_nid": caller_nid, "callee": callee_name,
                                    "is_member_call": True, "kotlin_callback_inputs": inputs,
                                    "source_file": str_path, "source_location": f"L{node.start_point[0] + 1}",
                                })
                            callee_name = None
                    elif first.type == "navigation_expression":
                        is_member_call = True
                        for child in reversed(first.children):
                            if child.type in ("simple_identifier", "identifier"):
                                callee_name = _read_text(child, source)
                                break
                        # #2550: `com.example.Foo.bar()` is a NESTED
                        # navigation_expression chain; the last identifier alone
                        # (`bar`) rarely matches in-file, so the call was dropped
                        # (the shared cross-file pass skips member calls). When
                        # EVERY chain segment is a plain identifier and there are
                        # >= 3 (a real dotted FQN, not `recv.method()`), stamp the
                        # dotted prefix for _resolve_kotlin_qualified_calls.
                        # member_receiver is deliberately NOT set: an uppercase
                        # receiver would trip the capitalized-receiver deferral
                        # below and regress in-file `Foo.bar()` resolution.
                        segments = _kotlin_nav_identifier_segments(first, source)
                        if segments is not None and len(segments) >= 3:
                            kotlin_qualified_prefix = ".".join(segments[:-1])
                        this_field = False
                        if segments is not None and len(segments) == 2:
                            # Resolve a local object through its owner, after checking for a shadowing value.
                            if segments[0][:1].isupper() and segments[0] not in kotlin_file_objects:
                                kotlin_object_receiver = segments[0]  # Cross-file object or class (#1698).
                            else:
                                kotlin_receiver = segments[0]
                        else:
                            head = next((c for c in first.children if c.is_named), None)
                            if head is not None and head.type == "super_expression":
                                self_receiver = "super"
                            else:
                                kotlin_call_receiver = _kotlin_receiver_call_parts(head, source)
                                parts = [c for c in head.children if c.is_named] if head is not None else []
                                if (head is not None and head.type == "navigation_expression" and len(parts) == 2
                                        and parts[0].type == "this_expression" and parts[1].type in _KOTLIN_IDENTIFIERS):
                                    kotlin_receiver, this_field = _read_text(parts[1], source), True
                        if kotlin_receiver:
                            kotlin_receiver_type = _kotlin_receiver_type(
                                node, kotlin_receiver, source, this_field=this_field
                            )
                            if (kotlin_receiver_type is None and not this_field
                                    and kotlin_receiver in kotlin_file_objects):
                                kotlin_receiver_type = kotlin_receiver
            elif config.ts_module == "tree_sitter_scala":
                # Scala: first child
                first = node.children[0] if node.children else None
                if first:
                    if first.type == "identifier":
                        callee_name = _read_text(first, source)
                    elif first.type == "field_expression":
                        is_member_call = True
                        field = first.child_by_field_name("field")
                        if field:
                            callee_name = _read_text(field, source)
                        else:
                            for child in reversed(first.children):
                                if child.type == "identifier":
                                    callee_name = _read_text(child, source)
                                    break
                        receiver = first.child_by_field_name("value")
                        if receiver is not None:
                            scala_self, scala_receiver_type = scala_scopes.receiver(node, receiver)
                            self_receiver = scala_self or None
            elif config.ts_module == "tree_sitter_php" and node.type == "object_creation_expression":
                # PHP `new Foo(...)` keeps the class in a bare name/qualified_name
                # child (no field), so the generic call path never names it and a
                # class a method only constructs stayed unlinked - the PHP twin of
                # Java's #1373 and C#'s #2997. The types this loses are the ones
                # handed straight to something else (`$bus->dispatch(new Cmd(...))`).
                # A qualified `new \App\Bar()` names the last segment, matching how
                # the PHP namespace pass keys classes; `new $cls()` is dynamic and
                # `new self()`/`static`/`parent` name no other class - all stay
                # unnamed rather than minting junk edges.
                for _oce_child in node.children:
                    if _oce_child.type in ("name", "qualified_name"):
                        _oce_text = _read_text(_oce_child, source).rsplit("\\", 1)[-1]
                        if _oce_text.lower() not in ("self", "static", "parent"):
                            callee_name = _oce_text
                        break
            elif config.ts_module == "tree_sitter_c_sharp" and node.type == "object_creation_expression":
                # `new Foo(...)` keeps the constructed type in the `type` field, so
                # the invocation path below never sees it and a type a method only
                # constructs stays unlinked — the C# twin of the Java gap in #1373.
                # Types reached solely through a method body are exactly the ones
                # this misses: message classes handed straight to a bus
                # (`Send(new OrderPlaced { ... })`) and locally built collaborators.
                # `_read_csharp_type_name` drops the generic arguments and the
                # namespace qualifier, so `new A.B.Cache<string>()` names `Cache`.
                # Target-typed `new()` parses as `implicit_object_creation_expression`
                # and stays out of `call_types`: naming it needs the declared type of
                # whatever it is being assigned to, which is a separate problem.
                # A qualifier written in source is kept for
                # `_resolve_csharp_qualified_calls`, so `new A.B.Cache()` can still
                # pick one of several `Cache` classes instead of hitting the
                # ambiguity guard on the bare name.
                type_info = _read_csharp_type_name(node.child_by_field_name("type"), source)
                if type_info and type_info[0]:
                    callee_name = type_info[0]
                    if type_info[1] and type_info[2]:
                        csharp_qualified_prefix = type_info[2]
            elif config.ts_module == "tree_sitter_c_sharp" and node.type == "invocation_expression":
                # C#: the invoked function is the `function` field. A member call
                # `recv.Method(...)` is a member_access_expression (receiver in its
                # `expression` field, method in `name`). Capture a simple-identifier
                # or `this` receiver + set is_member_call so the receiver-typed
                # resolver (_resolve_csharp_member_calls) can bind it to the
                # receiver's declared type. Without this the bare method name matched
                # any same-named method in the corpus, silently mis-resolving
                # `_server.Save()` to an unrelated `Cache.Save()` (#1609).
                fn_node = node.child_by_field_name("function")
                member_parts = _csharp_member_call_parts(fn_node)
                csharp_table = receiver_types if isinstance(receiver_types, tuple) else None
                if member_parts is not None:
                    mname, recv = member_parts
                    if mname is not None:
                        # `recv.Get<int>(...)`: the name field is a
                        # generic_name; its raw text carries the type-argument
                        # list, which is not part of the method's identity
                        # (#3406) — read the bare identifier instead.
                        callee_name = _csharp_bare_call_name(mname, source)
                        is_member_call = True
                        if recv is not None and recv.type == "identifier":
                            member_receiver = _read_text(recv, source)
                        elif recv is not None and recv.type in ("this", "this_expression"):
                            member_receiver = "this"
                        elif recv is not None and recv.type in ("base", "base_expression"):
                            # base.M(): resolved against the caller's single
                            # resolvable base class in the cross-file pass.
                            member_receiver = "base"
                        elif recv is not None and recv.type == "member_access_expression":
                            # this.field.M(): the explicit-`this` field access is
                            # typed exactly like a bare `field.M()` via the file
                            # table; any other chained receiver stays untyped
                            # (the resolver bails rather than guessing).
                            inner = recv.child_by_field_name("expression")
                            fname = recv.child_by_field_name("name")
                            if (
                                inner is not None
                                and inner.type in ("this", "this_expression")
                                and fname is not None
                                and fname.type == "identifier"
                            ):
                                member_receiver = _read_text(fname, source)
                                csharp_this_field = True
                            elif (
                                inner is not None
                                and inner.type == "identifier"
                                and fname is not None
                                and fname.type == "identifier"
                            ):
                                # x.F.M(): x's declared type, then the type of
                                # its field/property F, resolved cross-file
                                # (#4246).
                                root_type = _csharp_scoped_receiver_type(
                                    csharp_table, _read_text(inner, source),
                                    node.start_byte,
                                )
                                if isinstance(root_type, str):
                                    csharp_receiver_chain = [
                                        root_type, _read_text(fname, source)
                                    ]
                                elif (
                                    root_type is None
                                    and csharp_table is not None
                                    and not _csharp_receiver_is_declared(
                                        csharp_table, _read_text(inner, source),
                                        node.start_byte,
                                    )
                                ):
                                    # `T.P.M()` / `T.P?.M()` (#5376): no local,
                                    # parameter, field or property named `T` is in
                                    # scope, so `T` names a type and `P` is a
                                    # static member of it -- the singleton idiom
                                    # `Audio.Instance.Click()`. The resolver types
                                    # `P` from its declaration, like `x.F.M()`.
                                    csharp_receiver_chain = [
                                        _read_text(inner, source), _read_text(fname, source)
                                    ]
                                    # `N.T.M()`: the same two names may instead
                                    # be a qualified type; tried only when `T.P`
                                    # does not type the receiver.
                                    csharp_receiver_path = list(csharp_receiver_chain)
                            elif (
                                inner is not None
                                and inner.type == "member_access_expression"
                                and fname is not None
                                and fname.type == "identifier"
                                and csharp_table is not None
                            ):
                                # `Acme.Audio.Mixer.Reset()` and
                                # `Acme.Audio.Mixer.Instance.Play()`: a dotted
                                # receiver whose head no local, parameter, field
                                # or property names is a qualified type path,
                                # resolved cross-file by the namespace rules.
                                recv_path = _csharp_identifier_path(recv, source)
                                if recv_path and not _csharp_receiver_is_declared(
                                    csharp_table, recv_path[0], node.start_byte,
                                ):
                                    csharp_receiver_path = recv_path
                        elif recv is not None and recv.type == "element_access_expression":
                            # xs[i].M() on a `T[]` / `List<T>`: an element is a T
                            # (#4246).
                            inner = recv.child_by_field_name("expression")
                            if inner is not None and inner.type == "identifier":
                                elem_type = _csharp_scoped_receiver_type(
                                    csharp_table, _read_text(inner, source) + "[]",
                                    node.start_byte,
                                )
                                if isinstance(elem_type, str):
                                    csharp_receiver_chain = [elem_type]
                        elif recv is not None and recv.type == "object_creation_expression":
                            # new X(...).M(): the receiver is the constructed X
                            # (#1770), typed here now that a nameless receiver no
                            # longer falls back to the file's bare-name map.
                            type_info = _read_csharp_type_name(
                                recv.child_by_field_name("type"), source
                            )
                            if type_info and type_info[0]:
                                csharp_receiver_chain = [type_info[0]]
                        elif recv is not None and recv.type == "parenthesized_expression":
                            # ((IStore)x).M() / (x as IStore).M(): the cast names
                            # the receiver's type in source, so resolve it as
                            # IStore.M() (#3797).
                            inner = recv.named_children[0] if recv.named_children else None
                            cast_type = None
                            if inner is not None and inner.type == "cast_expression":
                                cast_type = inner.child_by_field_name("type")
                            elif inner is not None and inner.type == "as_expression":
                                cast_type = inner.child_by_field_name("right")
                            type_info = _read_csharp_type_name(cast_type, source)
                            if type_info and type_info[0]:
                                member_receiver = type_info[0]
                elif fn_node is not None and fn_node.type == "identifier":
                    callee_name = _read_text(fn_node, source)
                elif fn_node is not None and fn_node.type == "generic_name":
                    # Unqualified generic call `Get<int>(...)` / `Make<T>()`:
                    # without this arm the raw-text fallback captured
                    # `Get<int>` verbatim, so the call never matched the
                    # `.Get()` member and the edge was silently dropped —
                    # while the non-generic spelling resolved fine (#3406).
                    callee_name = _csharp_bare_call_name(fn_node, source)
                else:
                    # Fallback: original name-field / first-named-child scan.
                    name_node = node.child_by_field_name("name")
                    if name_node:
                        callee_name = _read_text(name_node, source)
                    else:
                        for child in node.children:
                            if child.is_named:
                                raw = _read_text(child, source)
                                if "." in raw:
                                    callee_name = raw.split(".")[-1]
                                    is_member_call = True
                                    parts = raw.split(".")
                                    if len(parts) == 2 and parts[0]:
                                        member_receiver = parts[0]
                                else:
                                    callee_name = raw
                                break
                # C#: emit a `references[generic_arg]` edge for every type
                # argument at the call site (`recv.Do<T>()`, the
                # `services.AddScoped<ISvc, Impl>()` DI shape, static
                # `Foo<IBar>()`). The property/return/parameter branches
                # already walk their declared type for the same reason; the
                # call-site branch didn't, so the type arguments never
                # became nodes and dependency edges were silently erased
                # (#2911). The C# class_declaration's field_declaration and
                # property_declaration branches above are the direct
                # analogue. The call-site function carries its type-arg list
                # either as a `type_argument_list` child on a `generic_name`
                # (static call) or as the same child on the
                # `member_access_expression`'s `name` `generic_name` (member
                # call); the fallback path uses raw text and never sees the
                # structured type-arg list. The class declaration's
                # field_declaration case is closed by the parallel fix in
                # #2913; this branch covers what that PR deliberately left
                # out.
                if fn_node is not None:
                    call_tal = None
                    if member_parts is not None:
                        ma_name = member_parts[0]
                        if ma_name is not None and ma_name.type == "generic_name":
                            for tal_child in ma_name.children:
                                if tal_child.type == "type_argument_list":
                                    call_tal = tal_child
                                    break
                    elif fn_node.type == "generic_name":
                        for tal_child in fn_node.children:
                            if tal_child.type == "type_argument_list":
                                call_tal = tal_child
                                break
                    if call_tal is not None:
                        call_type_params = _csharp_type_parameters_in_scope(node, source)
                        call_line = node.start_point[0] + 1
                        for call_arg in call_tal.children:
                            if not call_arg.is_named:
                                continue
                            call_refs: list[tuple[str, str, bool, str]] = []
                            _csharp_collect_type_refs(
                                call_arg, source, True, call_refs, call_type_params
                            )
                            for call_ref_name, _call_role, call_qualified, call_qualifier in call_refs:
                                call_target = ensure_named_node(call_ref_name, call_line)
                                if call_target == caller_nid:
                                    continue
                                call_meta = {"ref_token": call_ref_name}
                                if call_qualified:
                                    call_meta["qualified"] = True
                                if call_qualifier:
                                    call_meta["ref_qualifier"] = call_qualifier
                                add_edge(caller_nid, call_target, "references",
                                         call_line, context="generic_arg",
                                         metadata=call_meta)
            elif config.ts_module == "tree_sitter_php":
                # PHP: distinguish call expression subtypes
                if node.type == "function_call_expression":
                    func_node = node.child_by_field_name("function")
                    if func_node:
                        callee_name = _read_text(func_node, source)
                        # PHP names are case-insensitive, so `EMPTY($x)` is the
                        # same construct. Dropping the name here skips the
                        # in-file bind and keeps it out of raw_calls.
                        if callee_name.lower() in _PHP_LANGUAGE_CONSTRUCTS:
                            callee_name = None
                elif node.type == "scoped_call_expression":
                    # Static method call: Helper::format() — the callee is the
                    # actual method (`format`), not the scope (`Helper`). Using
                    # the scope as callee_name previously bound every static call
                    # to whatever node was labeled after the scope text (usually
                    # the class definition itself), never the called method, and
                    # skipped member-call handling entirely so the cross-file
                    # bare-name pass resolved it by class name coincidence
                    # rather than the real callee (#3872). Capture the scope as
                    # the receiver instead, like every other language's
                    # qualified-call branch here, so a dedicated PHP resolver can
                    # bind it to the actual method on that class.
                    is_member_call = True
                    is_scoped_call = True
                    name_node = node.child_by_field_name("name")
                    if name_node:
                        callee_name = _read_text(name_node, source)
                    scope_node = node.child_by_field_name("scope")
                    if scope_node:
                        member_receiver = _read_text(scope_node, source)
                else:
                    # member_call_expression: $obj->method(), and its nullsafe
                    # twin $obj?->method(), which has the same fields
                    is_member_call = True
                    name_node = node.child_by_field_name("name")
                    if name_node:
                        callee_name = _read_text(name_node, source)
                    receiver = node.child_by_field_name("object")
                    if (receiver is not None
                            and _read_text(receiver, source) == "$this"
                            and callee_name
                            and callee_name.casefold() in _LANGUAGE_BUILTIN_GLOBALS):
                        self_receiver = "this"
                    # `$this->greeter->greet()` types the receiver by the property name,
                    # `$greeter->greet()` by the variable; a longer chain names neither.
                    obj = node.child_by_field_name("object")
                    if obj is not None and obj.type == "variable_name":
                        member_receiver = _php_variable_text(obj, source)
                        php_this_receiver = member_receiver == "this"
                    elif obj is not None and obj.type in (
                            "member_access_expression", "nullsafe_member_access_expression"):
                        inner = obj.child_by_field_name("object")
                        if inner is not None and inner.type == "variable_name" and (
                                _php_variable_text(inner, source) == "this"):
                            member_receiver = _read_text(
                                obj.child_by_field_name("name"), source)
            elif config.ts_module == "tree_sitter_cpp":
                # C++: function field, then field_expression/qualified_identifier
                cpp_chain = []
                cpp_binding = None
                func_node = node.child_by_field_name(config.call_function_field) if config.call_function_field else None
                if func_node:
                    if func_node.type in ("identifier", "template_function"):
                        callee_name = _cpp_call_name(func_node, source)
                        if callee_name and any(start <= node.start_byte < end for start, end, *_ in
                               cpp_local_bindings.get(caller_nid, {}).get(callee_name, ())):
                            callee_name = None
                    elif func_node.type == "field_expression":
                        # `f.bar()` / `f->bar()` / `this->bar()`: receiver is the
                        # `argument` (object) field, callee is the `field` (#1547).
                        # Preserve the full chain for class-scoped cross-file lookup.
                        is_member_call = True
                        name = func_node.child_by_field_name("field")
                        if name:
                            callee_name = _cpp_call_name(name, source)
                        cpp_chain = _cpp_receiver_chain(func_node, source)
                        if cpp_chain:
                            member_receiver = cpp_chain[0][0]
                            bindings = [b for b in cpp_local_bindings.get(caller_nid, {}).get(
                                member_receiver, ()) if b[0] <= node.start_byte < b[1]]
                            cpp_binding = max(bindings, key=lambda b: b[0]) if bindings else None
                    elif func_node.type == "qualified_identifier":
                        # `Foo::bar()`: the scope (`Foo`) is the receiver type named
                        # explicitly in source (EXTRACTED), the name is the callee.
                        is_member_call = True
                        name = func_node.child_by_field_name("name")
                        if name:
                            callee_name = _cpp_call_name(name, source)
                        scope = func_node.child_by_field_name("scope")
                        if scope is not None:
                            member_receiver = _read_text(scope, source)
                            if _cpp_type_is_dependent(scope, source):
                                callee_name = None
            elif config.ts_module == "tree_sitter_java":
                if node.type == "object_creation_expression":
                    # `new Foo(...)` — the constructed type is in the `type` field,
                    # not `name`, so the generic path misses it (#1373).
                    type_node = node.child_by_field_name("type")
                    if type_node is not None:
                        callee_name = _java_creation_type(type_node, source)
                        # Defer qualified names to Java's lexical type lookup (#6248).
                        is_member_call = "." in callee_name
                elif node.type == "method_invocation":
                    name_node = node.child_by_field_name("name")
                    if name_node is not None:
                        callee_name = _read_text(name_node, source)
                    receiver = node.child_by_field_name("object")
                    if receiver is not None:
                        is_member_call = True
                        member_receiver, is_this_field_call, java_receiver_chain = (
                            _java_member_receiver(receiver, source)
                        )
            elif config.ts_module == "tree_sitter_ruby":
                # Ruby's `call` node carries `receiver` and `method` as direct
                # fields (no intermediate accessor node), so the generic accessor
                # model doesn't apply. Read them directly and capture a simple
                # receiver (`p` in `p.run`, `Processor` in `Processor.new`) so the
                # cross-file pass can resolve member calls by the receiver's type.
                meth = node.child_by_field_name("method")
                if meth is not None:
                    callee_name = _read_text(meth, source)
                recv = node.child_by_field_name("receiver")
                if recv is None or recv.type == "self":
                    # `save(x)` and `self.save` both send to the current object.
                    self_receiver = "self"
                if recv is not None:
                    is_member_call = True
                    if recv.type in ("identifier", "constant"):
                        member_receiver = _read_text(recv, source)
                    elif recv.type == "scope_resolution":
                        # Namespaced receiver `Billing::Processor.call` — keep the whole
                        # constant path. Truncating to the last segment discarded the
                        # namespace, so `ActiveRecord::Base.transaction` bound to
                        # whatever single class named `Base` the corpus defined: the
                        # god-node guard only catches an ambiguous match, not a
                        # unique-but-wrong one (#3078).
                        member_receiver = _ruby_const_full_name(recv, source) or None
                    else:
                        ruby_self_class_call = _ruby_is_own_class(recv, source)
                        # `Processor.new(x).run`: the receiver is an instance of
                        # the class it constructs, no local needed to type it.
                        ruby_new_class = _ruby_new_class_name(recv, source)
            else:
                # Generic: get callee from call_function_field (or constructor on new_expression)
                func_node = node.child_by_field_name(config.call_function_field) if config.call_function_field else None
                if func_node is None and node.type == "new_expression":
                    func_node = node.child_by_field_name("constructor")
                if node.type in _JSX_ELEMENT_TYPES:
                    # `<Comp />` / `<Comp>` renders Comp; the tag is the `name` field.
                    # Same rule as the JSX transform: a tag starting with a lowercase
                    # letter (`<div>`) is an intrinsic element, not a symbol in scope,
                    # so it must not bind by name to a same-named function.
                    # Only bare identifiers are handled. Member tags (`<icons.Close>`,
                    # `<props.Comp>`, `<Ctx.Provider>`) are skipped: with a lowercase
                    # receiver the member path falls back to the bare property name and
                    # binds to an unrelated local function. Fragments and namespaced
                    # tags (`<svg:rect>`) have no identifier name either.
                    func_node = node.child_by_field_name("name")
                    if (func_node is None
                            or func_node.type != "identifier"
                            or _read_text(func_node, source)[:1].islower()):
                        func_node = None
                if func_node:
                    if func_node.type == "identifier":
                        callee_name = _read_text(func_node, source)
                        if callee_name in ts_destructured_names:
                            ts_destructured_scope = _js_receiver_binding_scope(
                                func_node, callee_name, source, ts_property_receiver_bindings,
                                for_property_alias=True,
                            )
                            if (node.type == "call_expression" and ts_destructured_scope is not None
                                    and ts_destructured_scope.type == "statement_block"):
                                key = (ts_destructured_scope, callee_name)
                                if key not in ts_destructured_methods:
                                    ts_destructured_methods[key] = _ts_destructured_call_binding(
                                        *key, source, ts_property_receiver_bindings, ts_alias_writes, config,
                                    )
                                hit = ts_destructured_methods[key]
                                if hit is not None and func_node.start_byte >= hit[0]:
                                    _, callee_name, type_name, imported = hit
                                    ts_property_receiver = type_name, imported
                                    ts_destructured_method = is_member_call = True
                            if (ts_destructured_scope is not None
                                    and ts_destructured_scope.type != "program"
                                    and ts_callable_scopes is not None):
                                ts_callable_scopes.local_call_offsets.add(node.start_byte)
                    elif config.ts_module == "tree_sitter_c" and func_node.type == "field_expression":
                        # A C field callee is an indirect function-pointer call.
                        # Its field name gives no evidence for a free function.
                        callee_name = None
                    elif func_node.type in config.call_accessor_node_types:
                        is_member_call = True
                        if config.call_accessor_field:
                            attr = func_node.child_by_field_name(config.call_accessor_field)
                            if attr:
                                callee_name = _read_text(attr, source)
                        if config.call_accessor_object_field:
                            # Capture a simple-identifier receiver (e.g. `ClassName`
                            # in `ClassName.method()`) so cross-file member-call
                            # resolution can resolve qualified class-method calls
                            # (#1446). Preserve a TypeScript property path only
                            # when its initial receiver has an explicit type.
                            obj = func_node.child_by_field_name(config.call_accessor_object_field)
                            if obj is not None and obj.type == "identifier":
                                member_receiver = _read_text(obj, source)
                                if config.ts_module == "tree_sitter_typescript" and node.type == "call_expression":
                                    ts_property_receiver = ts_property_receiver_at(obj, member_receiver)
                                if (ts_property_receiver is None
                                        and config.ts_module in ("tree_sitter_javascript", "tree_sitter_typescript")):
                                    # `const { creator } = this; creator.m()` reads the
                                    # field the same way `this.creator.m()` does.
                                    _this_field = _ts_field_destructured_from_this(obj, member_receiver, source)
                                    if _this_field:
                                        member_receiver = _this_field
                                        is_this_field_call = True
                            elif (
                                obj is not None
                                and obj.type in ("this", "super")
                                and config.ts_module in _SELF_CALL_LANGUAGES
                            ):
                                self_receiver = obj.type
                            elif (
                                config.ts_module == "tree_sitter_python"
                                and obj is not None
                                and obj.type == "attribute"
                            ):
                                # `pkg.mod.f()` after `import pkg.mod`: keep the
                                # dotted path for the module arm (#6161). Only a
                                # chain of plain names qualifies; `receiver`
                                # stays unset, as for any other non-name object.
                                python_dotted_receiver = _python_dotted_name(obj, source)
                            elif (
                                config.ts_module == "tree_sitter_python"
                                and obj is not None
                                and obj.type == "call"
                            ):
                                # ``super().method()`` has a call node as its
                                # receiver. Preserve it as a known intra-class
                                # receiver instead of treating it as unresolved.
                                receiver_func = obj.child_by_field_name("function")
                                if (
                                    receiver_func is not None
                                    and receiver_func.type == "identifier"
                                    and _read_text(receiver_func, source) == "super"
                                ):
                                    member_receiver = "super"
                                elif receiver_func is not None and receiver_func.type in ("identifier", "attribute"):
                                    # `Cls().m()` / `mod.Cls().m()`: a fresh instance of
                                    # the class its constructor names, as `obj = Cls()`.
                                    # A parameter, local or module value of that name is
                                    # not the class; a local import may not be.
                                    ctor_root = receiver_func
                                    while ctor_root is not None and ctor_root.type == "attribute":
                                        ctor_root = ctor_root.child_by_field_name("object")
                                    if (ctor_root is None or ctor_root.type != "identifier"
                                            or not _python_ctor_name_shadowed(node, _read_text(ctor_root, source))):
                                        local_module = ""
                                        if ctor_root is not None and ctor_root.type == "identifier":
                                            local_module = _python_ctor_local_import(node, _read_text(ctor_root, source))
                                            if local_module and ctor_root != receiver_func:
                                                local_module = None  # `mod.Cls()` on a locally imported name
                                        if local_module is not None:
                                            python_ctor_receiver = _python_class_ref(receiver_func, source)
                                            python_ctor_module = local_module
                            elif (
                                config.ts_module in ("tree_sitter_javascript", "tree_sitter_typescript")
                                and obj is not None
                                and obj.type == "new_expression"
                            ):
                                ctor = obj.child_by_field_name("constructor")
                                if ctor is not None and ctor.type == "identifier":
                                    member_receiver = _read_text(ctor, source)
                                elif ctor is not None and ctor.type == "member_expression":
                                    ctor_obj = ctor.child_by_field_name("object")
                                    prop = ctor.child_by_field_name("property")
                                    if ctor_obj is not None and ctor_obj.type == "identifier" and prop is not None:
                                        ts_new_namespace = _read_text(ctor_obj, source)
                                        member_receiver = _read_text(prop, source)
                                if member_receiver:
                                    ts_new_receiver = True
                            elif (obj is not None
                                  and obj.type in config.call_accessor_node_types
                                  and config.call_accessor_object_field):
                                inner_obj = obj.child_by_field_name(config.call_accessor_object_field)
                                if inner_obj is not None and inner_obj.type == "this":
                                    inner_prop = obj.child_by_field_name(config.call_accessor_field)
                                    if inner_prop is not None:
                                        member_receiver = _read_text(inner_prop, source)
                                        is_this_field_call = True
                            if (config.ts_module == "tree_sitter_typescript" and node.type == "call_expression"
                                    and obj is not None and member_receiver is None
                                    and obj.type in ("member_expression", "non_null_expression")):
                                ts_property_path = ts_direct_property_receiver(
                                    obj, guarded=func_node.child_by_field_name("optional_chain") is not None,
                                )
                    else:
                        # Try reading the node directly (e.g. Java name field is the callee)
                        callee_name = _read_text(func_node, source)

            # Lua: a `self:other()` call in a method body is sugar for a call to a
            # sibling method on the same table. The receiver `self` carries no type
            # of its own, but the enclosing method's table name is known, so rewrite
            # the bare method name to its table-qualified label (`Animal:other`) so
            # it resolves like any other colon-method definition. Only the literal
            # `self` receiver is rewritten; an arbitrary receiver (`other:m()`) has
            # an unknown type and is left unqualified so the fail-closed guard below
            # keeps it from binding to an unrelated same-named bare function (#3991).
            if (config.ts_module == "tree_sitter_lua"
                    and is_member_call
                    and member_receiver == "self"
                    and callee_name):
                _self_table = lua_self_table.get(caller_nid)
                if _self_table:
                    _dot = f"{_self_table}.{callee_name}"
                    callee_name = f"{_self_table}:{callee_name}"
                    # A sibling defined with dot syntax (`function Animal.other()`)
                    # is the same method; prefer it when the colon label is absent.
                    if callee_name not in label_to_nid and _dot in label_to_nid:
                        callee_name = _dot
                    member_receiver = None
                    lua_self_qualified = True

            # _LANGUAGE_BUILTIN_GLOBALS is one union across every language, right for
            # a BARE call (String(x) really would become a god node) but wrong for a
            # MEMBER call: `open` is a Python builtin and `Set` a JavaScript one, so
            # session.open() in Swift or _server.Set() in C# named after another
            # language's builtin was silently discarded outright -- no same-file
            # edge, but also no raw_calls entry, so cross-file resolution never even
            # got a chance to try (#3381). A member call carries a receiver, so it
            # is not the ambiguous case the union guards against; letting it through
            # here while forcing tgt_nid = None below (same as the existing
            # receiver-typed defers just past this comment) means it can only ever
            # reach an edge through a guarded, receiver-typed resolver, never the
            # unguarded bare-name path a real god node would need.
            # A known PHP $this receiver resolves against its owning class's methods.
            _builtin_member_call = is_member_call and callee_name in _LANGUAGE_BUILTIN_GLOBALS
            php_builtin_self_call = config.ts_module == "tree_sitter_php" and self_receiver == "this"
            # A bare Python call through a parameter, own or captured, has an
            # unknown target: neither the same-file nor the cross-file lookup
            # may name one (#5418).
            _python_param_call = (
                python_param_shadowed is not None
                and not is_member_call
                and bool(callee_name)
                and python_param_shadowed(node, callee_name)
            )
            if (
                callee_name
                and not _python_param_call
                and (callee_name not in _LANGUAGE_BUILTIN_GLOBALS or _builtin_member_call)
                and not (
                    config.ts_module == "tree_sitter_python"
                    and not is_member_call
                    and _python_lambda_param_shadows(node, callee_name)
                )
            ):
                # Python member calls defer to receiver-based resolution unless the
                # receiver is known to stay in the current class. Falling back to a
                # bare method name for an unresolved/lowercase receiver (`d.get()` or
                # `self.store.get()`) can bind to an unrelated module function and
                # inflate it into a god node (#2417). Qualified class/module calls are
                # recovered later by _resolve_python_member_calls when the receiver
                # supplies enough evidence (#1446/#1883). Known recall trade (#2586):
                # a same-file `x = Thing(); x.method()` no longer gets an edge — it
                # came from the same evidence-free bare-name map and could bind wrong
                # under label collision; local-instantiation receiver typing is a
                # separate follow-up.
                # C#: ANY member call with a captured receiver defers to the
                # receiver-typed resolver — a bare method-name match ignores the
                # receiver's declared type and mis-binds to an unrelated same-named
                # method (#1609). The receiver may be lowercase (`_server.Save()`),
                # so this is broader than the capitalized/this-field Python rule.
                # A receiver with no capturable name (`run.Sequence.Apply()`,
                # `Make().Apply()`, `s.Items.Count()`) defers too: the bare-name
                # map would bind it to the caller's own same-named method. A typed
                # chain still resolves through `receiver_chain`; anything else
                # gets no edge.
                _csharp_defer = (
                    config.ts_module == "tree_sitter_c_sharp" and is_member_call
                )
                _python_defer = (
                    config.ts_module == "tree_sitter_python"
                    and is_member_call
                    and member_receiver not in {"self", "cls", "super"}
                )
                _java_defer = (
                    config.ts_module == "tree_sitter_java" and is_member_call
                )
                # Kotlin `x.m()` names a method of x's type. Picking whichever `m`
                # this file declares last bound `g.greet()` on a `Greeter` to one
                # implementer's `greet`; resolve through the type instead.
                _kotlin_member_defer = (
                    config.ts_module == "tree_sitter_kotlin" and is_member_call and kotlin_receiver is not None
                )
                # Scala `x.m()` names a method of x's type. The bare-name map bound
                # `def save(r) = repo.save(r)` to itself, a false EXTRACTED self-loop,
                # and `this.save(r)` to whichever class declared `save` last.
                _scala_member_defer = config.ts_module == "tree_sitter_scala" and is_member_call
                _swift_defer = (
                    config.ts_module == "tree_sitter_swift"
                    and is_member_call and not self_receiver
                )
                # Lua: a colon call that was NOT rewritten to a table-qualified name
                # above (`obj:m()` on an unknown receiver) must not fall back to the
                # bare-name map, or `m` would bind to any unrelated top-level
                # function named `m`. Defer it to stay fail-closed (#3991).
                _lua_member_defer = (
                    config.ts_module == "tree_sitter_lua"
                    and is_member_call
                    and not lua_self_qualified
                )
                # JS/TS: a member call whose receiver is not this/self (that
                # case is `self_receiver`, resolved below through the caller's
                # own class, unaffected here) must not fall back to the
                # bare-name map either, or a delegating wrapper of the form
                # `function appendFrame(e) { return history.appendFrame(e); }`
                # binds to itself: a false EXTRACTED self-loop, or to any other
                # same-named function in the file. Deferring sends it to
                # raw_calls, where the receiver's declared type (when TS gives
                # one) resolves it properly; an untyped receiver gets no edge
                # at all, matching every other language's member-call rule
                # here (#4598). The one exception is a call on the very
                # factory object the caller's own method hangs off (`store.get()`
                # inside `store.set = ...`): the receiver name reconstructs the
                # caller's own owner id exactly, so this is a genuine sibling
                # call, not a guess, and resolving it here (not through
                # raw_calls, which only sees whole-file state) keeps that
                # existing, already-scoped factory-object behavior intact.
                _js_factory_sibling_call = False
                if (
                    config.ts_module in (
                        "tree_sitter_javascript", "tree_sitter_typescript",
                    )
                    and is_member_call and member_receiver and ts_property_receiver is None
                ):
                    _owner = method_owner.get(caller_nid)
                    if _owner is not None and _make_id(
                        js_factory_scope.get(_owner, ""), member_receiver
                    ) == _owner:
                        _js_factory_sibling_call = True
                _js_member_defer = (
                    config.ts_module in (
                        "tree_sitter_javascript", "tree_sitter_typescript",
                    )
                    and is_member_call
                    and not self_receiver
                    and not _js_factory_sibling_call
                )
                # C++: `x.m()` / `x->m()` names a method of x's type, so the bare
                # name must not pick whichever `m` this file declares: through
                # `Base* b`, `b->draw()` bound to the file's `Derived::draw`.
                # Deferring sends it to _resolve_cpp_member_calls, which types x
                # from lexical bindings and class fields. Chains must defer even
                # when their root has no known type; bare-name matching is unsafe.
                _cpp_member_defer = (
                    config.ts_module == "tree_sitter_cpp"
                    and is_member_call
                    and not is_scoped_call
                    and func_node is not None and func_node.type == "field_expression"
                    and (len(cpp_chain) != 1 or member_receiver == "this" or member_receiver in type_table
                         or (name is not None and name.type != "field_identifier")
                         or (cpp_binding is not None and (bool(cpp_binding[2]) or cpp_binding[5]))
                         or (cpp_binding is None and member_receiver in cpp_unknown_fields.get(
                             method_owner.get(caller_nid, ""), ())))
                )
                # PHP: `$x->m()` / `$this->inner->m()` names a method of the
                # receiver's class, never "whatever `m` this file declares". The
                # bare-name map bound a delegating `save() { $this->inner->save(); }`
                # to itself, a false EXTRACTED self-loop, and `$x->helper()` to a
                # free function `helper()`. Defer it to _resolve_php_member_calls,
                # which types the receiver; an untyped one gets no edge. Only
                # `$this->m()` may bind in the file: it names the caller's class.
                _php_member_defer = (
                    config.ts_module == "tree_sitter_php"
                    and node.type in _PHP_MEMBER_CALL_TYPES
                    and not php_this_receiver
                )
                # Ruby: `x.m()` names a method of x's class. The bare-name map
                # bound a delegating `def save(rec) = rec.save` or
                # `def to_s = name.to_s` to itself, a false EXTRACTED self-loop,
                # even for a local already typed by `x = Klass.new`. Defer it to
                # resolve_ruby_member_calls, which binds by the receiver's class;
                # an untyped receiver gets no edge. A bare or `self.` call sets
                # `self_receiver` and still binds in the file, and so does
                # `self.class.m()`, to a singleton method of the caller's class.
                _ruby_member_defer = (
                    config.ts_module == "tree_sitter_ruby"
                    and is_member_call
                    and not self_receiver
                )
                ts_local_binding = None
                if (not is_member_call and ts_destructured_scope is not None
                        and ts_destructured_scope.type != "program"):
                    ts_local_binding = ts_destructured_scope
                if (ts_local_binding is None and ts_callable_scopes is not None and not is_member_call
                        and func_node is not None and func_node.type == "identifier"
                        and (caller_nid in ts_callable_scopes.body_owners
                             or callee_name in ts_callable_scopes.local_names)):
                    binding = _js_receiver_binding_scope(
                        func_node, callee_name, source, ts_property_receiver_bindings,
                        for_property_alias=True,
                    )
                    if binding is not None and binding.type != "program":
                        ts_local_binding = binding
                        ts_callable_scopes.local_call_offsets.add(node.start_byte)
                elif (ts_callable_scopes is not None and not is_member_call
                      and func_node is not None and func_node.type == "identifier"
                      and node.type == "call_expression"):
                    # A `const alias = localFn` call outside the indexed nested
                    # bodies: the alias binds in a nested scope, the target is a
                    # module-level function declaration. No offsets registered -
                    # this adds a channel without touching the #5614 machinery.
                    binding = _js_receiver_binding_scope(
                        func_node, callee_name, source, ts_property_receiver_bindings,
                        for_property_alias=True,
                    )
                    if binding is not None and binding.type != "program":
                        if local_target := ts_local_alias_at(binding, callee_name, node):
                            ts_callable_scopes.local_alias_calls.append(
                                (caller_nid, local_target, node.start_point[0] + 1)
                            )
                if kotlin_factory_targets and node in kotlin_factory_targets:
                    tgt_nid = kotlin_factory_targets.pop(node)
                    if tgt_nid is None:
                        # The overloads are local. Cross-file resolution would pick one by name again.
                        callee_name = None
                elif ts_local_binding is not None and ts_callable_scopes is not None:
                    tgt_nid = ts_callable_scopes.bindings.get(ts_local_binding, {}).get(callee_name)
                    if (tgt_nid is None and caller_nid in ts_callable_scopes.body_owners
                            and node.type == "call_expression"):
                        imported_name = ts_import_alias_at(ts_local_binding, callee_name, node)
                        if imported_name:
                            ts_callable_scopes.import_alias_calls.append(
                                (caller_nid, imported_name, node.start_point[0] + 1)
                            )
                        elif local_target := ts_local_alias_at(ts_local_binding, callee_name, node):
                            ts_callable_scopes.local_alias_calls.append(
                                (caller_nid, local_target, node.start_point[0] + 1)
                            )
                elif _python_defer or _java_defer or _csharp_defer or _kotlin_member_defer or _scala_member_defer or _swift_defer or _js_member_defer or _cpp_member_defer or (_builtin_member_call and not php_builtin_self_call) or _lua_member_defer or _php_member_defer or _ruby_member_defer or is_scoped_call or (
                    is_member_call
                    and member_receiver
                    and (
                        member_receiver[:1].isupper()
                        or is_this_field_call
                    )
                ):
                    tgt_nid = None
                    if _scala_member_defer and not _builtin_member_call:
                        owners = (
                            [method_owner[caller_nid]] if self_receiver and caller_nid in method_owner
                            else scala_types.get(scala_receiver_type, []) if scala_receiver_type else []
                        )
                        if len(owners) == 1:
                            tgt_nid = _scala_member_target(
                                owners[0], callee_name, methods_by_owner, lexical_bases,
                                scala_concrete, scala_orders, inherited=self_receiver == "super",
                            ) or scala_nested.get((owners[0], callee_name))
                    if ruby_self_class_call and ruby_method_kinds.get(caller_nid) == {"instance"}:
                        # The receiver is the caller's own class, so only its
                        # singleton methods, own or inherited, can be meant.
                        own = _self_call_target(
                            caller_nid, callee_name, "self",
                            label_to_nid, scope_parents, method_owner, ruby_class_methods,
                            _local_bases,
                        )
                        if own is not None and "singleton" in ruby_method_kinds.get(own, ()):
                            tgt_nid = own
                    if _kotlin_member_defer and not _builtin_member_call:
                        if kotlin_receiver_type:
                            owners = kotlin_types_by_label.get(kotlin_receiver_type, [])
                            if len(owners) == 1:
                                tgt_nid = kotlin_methods_by_owner.get((owners[0], callee_name))
                            if (not tgt_nid and kotlin_receiver_type == kotlin_receiver
                                    and kotlin_receiver_type in kotlin_file_objects):
                                tgt_nid = _kotlin_object_fallback(kotlin_receiver_type, callee_name)
                        elif (kotlin_receiver not in kotlin_file_objects
                              and kotlin_callable_counts.get(callee_name) == 1):
                            # Untyped receiver: the bare name, only when nothing else here shares it.
                            tgt_nid = label_to_nid.get(callee_name)
                else:
                    if config.ts_module in (
                        "tree_sitter_python", "tree_sitter_javascript", "tree_sitter_typescript",
                    ) and not is_member_call:
                        tgt_nid = None
                        # A function-local import shadows a same-named
                        # module-level function/class for the rest of this
                        # call's own lexical scope; neither the lexical-scope
                        # walk below nor the file-wide label fallback may
                        # name a target for it (#5421).
                        if not (
                            config.ts_module == "tree_sitter_python"
                            and _python_call_shadowed_by_local_import(node, callee_name, source)
                        ):
                            curr_scope = caller_nid
                            while curr_scope:
                                if curr_scope in lexical_nids_by_scope and callee_name in lexical_nids_by_scope[curr_scope]:
                                    tgt_nid = lexical_nids_by_scope[curr_scope][callee_name]
                                    break
                                curr_scope = scope_parents.get(curr_scope)
                            if not tgt_nid:
                                tgt_nid = label_to_nid.get(callee_name)
                        # A Python class-body call (`x = f()` beside `def f`) may
                        # still name the class's own method; a Python method body
                        # and any JS/TS bare call may not (#4933, #6298).
                        if tgt_nid in method_owner and (
                            (
                                config.ts_module == "tree_sitter_python"
                                and method_owner[tgt_nid] != caller_nid
                            )
                            or config.ts_module in (
                                "tree_sitter_javascript", "tree_sitter_typescript",
                            )
                        ):
                            tgt_nid = free_label_to_nid.get(callee_name)
                    elif self_receiver or (
                        config.ts_module == "tree_sitter_python"
                        and is_member_call
                        and member_receiver in ("self", "cls", "super")
                    ):
                        tgt_nid = _self_call_target(
                            caller_nid, callee_name.casefold() if php_builtin_self_call else callee_name,
                            self_receiver or member_receiver or "",
                            free_label_to_nid if config.ts_module == "tree_sitter_swift" else label_to_nid,
                            scope_parents, method_owner, methods_by_owner,
                            _local_bases,
                            walk_bases=config.ts_module not in (
                                "tree_sitter_javascript", "tree_sitter_typescript",
                            ),
                            require_method_owner=php_builtin_self_call,
                        )
                        if php_builtin_self_call and tgt_nid not in method_owner:
                            tgt_nid = None
                    elif lexical_calls and not is_member_call:
                        tgt_nid = _lexical_call_target(
                            caller_nid, callee_name, label_to_nid,
                            method_owner, methods_by_owner, lexical_bases, class_parent,
                        )
                    elif _js_factory_sibling_call:
                        # Resolve straight off the caller's own owner rather
                        # than the file-wide bare-name map, which could still
                        # pick an unrelated same-named method elsewhere.
                        tgt_nid = methods_by_owner.get(
                            (method_owner.get(caller_nid), callee_name)
                        )
                    else:
                        tgt_nid = (
                            free_label_to_nid.get(callee_name)
                            if (
                                config.ts_module == "tree_sitter_php"
                                and not is_member_call
                                and node.type == "function_call_expression"
                            )
                            else label_to_nid.get(callee_name)
                        )
                        # In value() = active().value(), the last name alone cannot
                        # prove recursion. Keep it only for a unique local factory
                        # known to return the caller's class.
                        # With per-overload nodes (#6118) the bare name can resolve
                        # to a SIBLING overload rather than the caller itself, so the
                        # guard fires when tgt is the caller OR any member of the
                        # caller's own class.
                        _caller_owner = kotlin_method_owner.get(caller_nid)
                        # The file-wide name lookup cannot prove that a call result is a particular
                        # anonymous object. Keep the existing same-owner factory check below.
                        if kotlin_call_receiver is not None and tgt_nid is not None:
                            target_owner = kotlin_method_owner.get(tgt_nid)
                            if target_owner in kotlin_anonymous_owners and target_owner != _caller_owner:
                                tgt_nid = None
                        if kotlin_call_receiver is not None and tgt_nid is not None:
                            factory, parts = kotlin_call_receiver
                            method = _kotlin_factory_method(parts, factory, _caller_owner)
                            if method:
                                # Record ambiguity too, so the inner call cannot fall back to a bare name.
                                if method in kotlin_overloaded_methods:
                                    method = None
                                kotlin_factory_targets[factory] = method
                            ret_owner = kotlin_return_types.get(method) if method else None
                            if ret_owner is not None:
                                resolved_tgt = kotlin_methods_by_owner.get((ret_owner, callee_name))
                                if resolved_tgt is None:
                                    ret_name = type_paths.get(ret_owner, kotlin_labels.get(ret_owner, ""))
                                    if ret_name in kotlin_aliases:
                                        expanded = _kotlin_alias_target(ret_name, kotlin_aliases)
                                        if expanded:
                                            ret_name = expanded
                                    if ret_name:
                                        level = [ret_name]
                                        seen_bases: set[str] = set()
                                        while level and resolved_tgt is None:
                                            seen_bases.update(level)
                                            hits = {
                                                kotlin_methods_by_owner[(cand, callee_name)]
                                                for bname in level
                                                for cand in kotlin_types_by_label.get(bname.rsplit(".", 1)[-1], ())
                                                if (cand, callee_name) in kotlin_methods_by_owner
                                            }
                                            if len(hits) == 1:
                                                resolved_tgt = hits.pop()
                                                break
                                            if len(hits) > 1:
                                                break
                                            level = [
                                                nxt
                                                for bname in level
                                                for nxt in kotlin_bases.get(bname, ())
                                                if nxt not in seen_bases
                                            ]
                                        if resolved_tgt is None:
                                            resolved_tgt = _kotlin_object_fallback(ret_name, callee_name)
                                tgt_nid = resolved_tgt
                            elif (
                                tgt_nid == caller_nid
                                or (_caller_owner is not None and kotlin_method_owner.get(tgt_nid) == _caller_owner)
                                or (kotlin_method_owner.get(tgt_nid) is not None and bool(parts))
                            ):
                                tgt_nid = None
                    # C#: disambiguate `new Type()` and qualified `new Ns.Type()`
                    # against this file's namespace index so a later sibling
                    # namespace's same-named type cannot win the bare-name map.
                    if (
                        config.ts_module == "tree_sitter_c_sharp"
                        and node.type == "object_creation_expression"
                        and callee_name
                    ):
                        if csharp_qualified_prefix:
                            _ns_hits = csharp_types_by_ns.get((csharp_qualified_prefix, callee_name), ())
                            if len(_ns_hits) == 1:
                                tgt_nid = _ns_hits[0]
                            elif tgt_nid and (
                                not nid_to_sf.get(tgt_nid)
                                or csharp_node_ns.get(tgt_nid, "") != csharp_qualified_prefix
                            ):
                                tgt_nid = None
                        elif len(csharp_types_by_name.get(callee_name, ())) > 1:
                            _ns = csharp_node_ns.get(caller_nid, "")
                            tgt_nid = None
                            while True:
                                _ns_hits = csharp_types_by_ns.get((_ns, callee_name), ())
                                if _ns_hits:
                                    tgt_nid = _ns_hits[0] if len(_ns_hits) == 1 else None
                                    break
                                if not _ns:
                                    break
                                _ns = _ns.rsplit(".", 1)[0] if "." in _ns else ""
                    # `new X()` constructs a type, never a method that shares X's
                    # name (`static Bounds Bounds(..) => new Bounds(..)` on a type
                    # outside the corpus). Defer so the cross-file pass can look
                    # for the type itself.
                    if (
                        config.ts_module == "tree_sitter_c_sharp"
                        and node.type == "object_creation_expression"
                        and tgt_nid in method_owner
                    ):
                        tgt_nid = None
                # A name-only reference can leave a source-less stub behind when
                # the target is outside the scanned corpus (for example,
                # ``HTTPException`` imported from FastAPI). It is useful for the
                # type/reference edge, but it is not a project-defined callable
                # and must not become a calls hub. Real definitions have a
                # source_file and continue through the normal call path.
                # The stub may also stand in for a real definition in another
                # file (an annotation elsewhere in this file created it), so the
                # call still goes to raw_calls for cross-file resolution, which
                # skips source-less candidates on its own (#3888).
                # C#: the name found one overload; the argument count picks
                # the one this call means, else the first declared that fits
                # it (#4584, #5920).
                if tgt_nid in csharp_overload_peers:
                    peers = csharp_overload_peers[tgt_nid]
                    picked = None
                    kotlin_pools: list[list[dict]] = []
                    if config.ts_module == "tree_sitter_java":
                        call_argc = _java_argc(node)
                    elif config.ts_module == "tree_sitter_kotlin":
                        call_argc = _kotlin_argc(node)
                        # A class and its companion may both declare the name.
                        # Inside the companion only its own functions are in
                        # scope; inside the class, `this` wins over the
                        # companion, which is reached only when nothing fits.
                        in_companion = _kotlin_in_companion(node)
                        scoped = [p for p in peers
                                  if str((p.get("metadata") or {}).get("signature", "")
                                         ).startswith("companion ") == in_companion]
                        if scoped and len(scoped) < len(peers):
                            if in_companion:
                                peers = scoped
                            kotlin_pools.append(scoped)
                        kotlin_pools.append(peers)
                        for pool in kotlin_pools:
                            # Drop overloads the arguments cannot bind to (a
                            # named argument they lack, a required parameter
                            # left without an argument).
                            pool = _kotlin_applicable(pool, node, source, kotlin_params) or pool
                            argc_fits = ([p for p in pool
                                          if _first_fitting_overload([p], call_argc)]
                                         if call_argc is not None else pool)
                            # Same-arity overloads differ by type: a literal
                            # argument can still tell them apart.
                            picked = (_csharp_pick_overload(pool, call_argc)
                                      or (_kotlin_pick_by_literals(argc_fits, node, source,
                                                                   kotlin_params)
                                          if len(argc_fits) > 1 else None)
                                      or _first_fitting_overload(pool, call_argc))
                            if picked is None and call_argc is None and node.type == "call_expression":
                                # Only a spread (`many(*items)`) leaves the count
                                # unknown, and it can only fill a vararg parameter;
                                # its named arguments must name real parameters,
                                # and their literal types can tell two apart.
                                named = _kotlin_named_args(node, source)
                                spread_fits = [p for p in pool
                                               if (p.get("metadata") or {}).get("variadic")
                                               and all(n in kotlin_params.get(p["id"], ((),))[0]
                                                       for n in named)]
                                picked = ((_kotlin_pick_by_literals(spread_fits, node, source, kotlin_params)
                                           if len(spread_fits) > 1 else None)
                                          or next(iter(spread_fits), None))
                            if picked is not None:
                                break
                    else:
                        call_argc = _csharp_argc(node)
                    picked = (picked or _csharp_pick_overload(peers, call_argc)
                              or _first_fitting_overload(peers, call_argc))
                    tgt_nid = (picked or peers[0])["id"]
                if (config.ts_module == "tree_sitter_c_sharp"
                        and node.type == "object_creation_expression" and callee_name):
                    # Which constructor runs is picked corpus-wide once the
                    # type is bound (_resolve_csharp_constructor_calls).
                    csharp_ctor_records.append({
                        "caller_nid": caller_nid,
                        "lang": "csharp",
                        "csharp_ctor_site": callee_name,
                        "arity": _csharp_creation_argc(node),
                        "source_file": str_path,
                        "source_location": f"L{node.start_point[0] + 1}",
                    })
                external_stub_target = bool(tgt_nid and not nid_to_sf.get(tgt_nid))
                if tgt_nid and not external_stub_target:
                    pair = (caller_nid, tgt_nid)
                    if preserve_call_sites or pair not in seen_call_pairs:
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
                elif callee_name and ts_local_binding is None and (not tgt_nid or external_stub_target):
                    # In Python, if an unqualified call names a local non-callable variable or parameter,
                    # do NOT append it to raw_calls (#3405 Part 3/4).
                    is_py_local_data = (
                        config.ts_module == "tree_sitter_python"
                        and not is_member_call
                        and callee_name in (local_bound_names.get(caller_nid, frozenset()) | extra_locals)
                    )
                    # Shadowed by a function-local import, with a same-named
                    # definition elsewhere in this very file: that same-file
                    # twin cannot be the target, but nothing here knows the
                    # import's own, so the call is dropped rather than risk
                    # the global cross-file pass falling back to the twin's
                    # label by coincidence (#5421). A callee with no same-file
                    # twin has nothing to wrongly fall back to, so it is left
                    # to resolve normally (including through a nearer import
                    # that does name a real cross-file target, #5418).
                    is_py_import_shadowed = (
                        config.ts_module == "tree_sitter_python"
                        and not is_member_call
                        and callee_name in label_to_nid
                        and _python_call_shadowed_by_local_import(node, callee_name, source)
                    )
                    if not is_py_local_data and not is_py_import_shadowed:
                        # Callee not in this file — save for cross-file resolution in extract()
                        rc_entry = {
                            "caller_nid": caller_nid,
                            "callee": callee_name,
                            "is_member_call": is_member_call,
                            "source_file": str_path,
                            "source_location": f"L{node.start_point[0] + 1}",
                            "receiver": swift_receiver or member_receiver,
                        }
                        if swift_new_receiver:
                            rc_entry["swift_new_receiver"] = True
                        if config.ts_module in (
                            "tree_sitter_javascript", "tree_sitter_typescript",
                        ) and is_member_call:
                            if self_receiver == "super":
                                rc_entry["receiver"] = "super"
                                rc_entry["_ts_super"] = True
                            if self_receiver == "this" and _ts_this_owner_is_class_method(node):
                                rc_entry["receiver"] = "this"
                                rc_entry["_ts_this"] = True
                                if _ts_in_static_method(node):
                                    rc_entry["ts_static_this"] = True
                            rc_entry["_js_receiver_shadowed"] = bool(
                                member_receiver and _js_receiver_binding_scope(
                                    node, member_receiver, source, js_receiver_bindings,
                                )
                            )
                            if member_receiver and not ts_new_namespace and (
                                (member_receiver[:1].isupper() or ts_new_receiver)
                                and (
                                    (ts_new_receiver and member_receiver in js_external_imports)
                                    or _js_type_receiver_shadowed(
                                        node, member_receiver, source, js_receiver_bindings,
                                    )
                                )
                            ):
                                rc_entry["_js_type_receiver_shadowed"] = True
                            rc_entry["_js_construct"] = node.type == "new_expression"
                            if ts_property_receiver is not None:
                                rc_entry["_ts_property_receiver"] = list(ts_property_receiver)
                            if ts_property_path is not None:
                                rc_entry["_ts_property_path"] = ts_property_path
                            if ts_destructured_method:
                                rc_entry["_ts_destructured_method"] = True
                            if ts_new_receiver:
                                rc_entry["_ts_new_receiver"] = True
                                if ts_new_namespace:
                                    rc_entry["_ts_new_namespace"] = ts_new_namespace
                                    if (
                                        ts_new_namespace in js_external_imports
                                        or _js_type_receiver_shadowed(
                                            node, ts_new_namespace, source, js_receiver_bindings,
                                        )
                                    ):
                                        rc_entry["_ts_new_namespace_shadowed"] = True
                        if python_receiver_shadowed is not None and is_member_call:
                            if python_dotted_receiver and not member_receiver:
                                # The chain's root name (`pkg`) is the binding
                                # the import made; it must not be rebound.
                                rc_entry["_python_dotted_receiver"] = python_dotted_receiver
                                rc_entry["_python_receiver_shadowed"] = python_receiver_shadowed(
                                    node, python_dotted_receiver.split(".", 1)[0], package_root=True
                                )
                            else:
                                rc_entry["_python_receiver_shadowed"] = python_receiver_shadowed(
                                    node, member_receiver or ""
                                )
                            if member_receiver and (
                                _python_lambda_param_shadows(node, member_receiver)
                                or _python_receiver_bound_locally(
                                    node, member_receiver, source, python_receiver_locals
                                )
                            ):
                                # A parameter or local of the calling function (or
                                # one it closes over): a value, never the module or
                                # class of that name imported at file level (#6163).
                                rc_entry["_python_receiver_local"] = True
                        # Python `self.X.m()`: stamp X's class when the
                        # enclosing class bound it to exactly one (#2860).
                        if config.ts_module == "tree_sitter_python" and is_member_call:
                            _fn = node.child_by_field_name("function")
                            _recv = _fn.child_by_field_name("object") if _fn is not None else None
                            _fields = python_attr_types.get(method_owner.get(caller_nid, ""), {})
                            _attr_type = _fields.get(_python_self_attr(_recv, source) or "")
                            if _attr_type:
                                rc_entry["_python_self_attr_type"] = _attr_type
                        # This file already named the callee as a type it does
                        # not define, so extract() binds it cross-file only with
                        # import or namespace evidence (#3888).
                        if external_stub_target:
                            rc_entry["via_stub"] = True
                        # Ruby: attach the receiver's inferred type from the method's
                        # local `var = Const.new` bindings, when unambiguously known.
                        if member_receiver and config.ts_module == "tree_sitter_ruby":
                            rc_entry["receiver_type"] = ruby_var_types.get(
                                caller_nid, {}
                            ).get(member_receiver)
                        elif ruby_new_class:
                            rc_entry["receiver_type"] = ruby_new_class
                        # Python: the same, from typed parameters and locals.
                        if member_receiver and config.ts_module == "tree_sitter_python":
                            _py_type = python_var_types.get(caller_nid, {}).get(member_receiver)
                            if _py_type:
                                rc_entry["receiver_type"] = _py_type
                            elif member_receiver in python_factory_bindings.get(caller_nid, {}):
                                rc_entry["_python_receiver_factory"] = python_factory_bindings[caller_nid][member_receiver]
                            elif member_receiver in python_fixture_params.get(caller_nid, ()):
                                # A fixture parameter: typed by the resolver from the
                                # fixture pytest would pick for it.
                                rc_entry["_python_fixture_param"] = True
                            elif member_receiver in python_module_instances:
                                class_name, shadowed = python_module_instances[member_receiver]
                                if not shadowed(node, member_receiver):
                                    rc_entry["receiver_type"] = class_name
                                    rc_entry["_python_module_instance"] = True
                        if config.ts_module == "tree_sitter_python":
                            rc_entry["_python_call_site"] = [node.start_byte, node.end_byte]
                        if python_ctor_receiver is not None and is_member_call:
                            rc_entry["_python_ctor_receiver"] = python_ctor_receiver
                            if python_ctor_module:
                                rc_entry["_python_ctor_module"] = python_ctor_module
                        # `super(Cls, obj).m()` starts the MRO after Cls, not after the
                        # caller's class; only bare `super()` may walk the caller's bases.
                        if member_receiver == "super" and config.ts_module == "tree_sitter_python":
                            _sfn = node.child_by_field_name("function")
                            _sobj = _sfn.child_by_field_name("object") if _sfn is not None else None
                            _sargs = _sobj.child_by_field_name("arguments") if _sobj is not None else None
                            if _sargs is not None and any(c.is_named for c in _sargs.children):
                                rc_entry["_python_super_args"] = True
                        # TS/JS `this.x.m()`: the receiver is a field of the caller's
                        # own class, which the per-class field table types.
                        if is_this_field_call and config.ts_module in (
                            "tree_sitter_javascript", "tree_sitter_typescript",
                        ):
                            rc_entry["ts_this_field"] = True
                            if _ts_in_static_method(node):
                                rc_entry["ts_static_this"] = True
                        # Tag the C++ raw_call's language so the cross-file C++ resolver
                        # claims it unambiguously: a `.h` file routes to extract_cpp or
                        # extract_objc by content, and both resolvers see `.h` in their
                        # suffix sets, so a source_file suffix alone can't separate them.
                        if config.ts_module == "tree_sitter_cpp":
                            rc_entry["lang"] = "cpp"
                            rc_entry["cpp_call_byte"] = node.start_byte
                            rc_entry["cpp_call_scope"] = _cpp_lookup_scope(node, source)
                            rc_entry["cpp_scoped_call"] = func_node is not None and func_node.type == "qualified_identifier"
                            if func_node is not None and func_node.type == "field_expression":
                                rc_entry["cpp_receiver_chain"] = cpp_chain
                                if cpp_binding is not None:
                                    rc_entry["cpp_receiver_type"] = cpp_binding[2]
                                    rc_entry["cpp_receiver_scope"] = cpp_binding[3]
                                    rc_entry["cpp_receiver_byte"] = cpp_binding[0]
                        # PHP: separate a scoped class call (`Helper::m()`, source-
                        # qualified) from an instance member call (`$g->m()`), whose
                        # receiver is a variable the resolver must type through the
                        # per-file table instead of reading it as a class name.
                        if config.ts_module == "tree_sitter_php":
                            rc_entry["php_scoped"] = is_scoped_call
                            if node.type in _PHP_MEMBER_CALL_TYPES:
                                # Typed after the walk, by the call's own scope.
                                rc_entry["php_this"] = php_this_receiver
                                rc_entry["php_call_byte"] = node.start_byte
                        # C#: tag the raw_call so _resolve_csharp_member_calls claims
                        # it, and stamp the receiver's type from the method's SCOPED
                        # bindings by the call's byte offset (#1609, per-method since
                        # #2299, position-aware since #2472). `this.field.M()` is
                        # covered too: member_receiver is the bare field name, and
                        # class fields/properties are the base scope.
                        if config.ts_module == "tree_sitter_c_sharp":
                            rc_entry["lang"] = "csharp"
                            argc = _csharp_argc(node)
                            if argc is not None:
                                rc_entry["arity"] = argc
                            # `new X()` can only construct a type, never an enum
                            # member or property that happens to share X's name.
                            if node.type == "object_creation_expression":
                                rc_entry["csharp_new"] = True
                            if csharp_qualified_prefix:
                                rc_entry["qualified_prefix"] = csharp_qualified_prefix
                            if csharp_receiver_chain:
                                rc_entry["receiver_chain"] = csharp_receiver_chain
                            if csharp_receiver_path:
                                rc_entry["receiver_path"] = csharp_receiver_path
                            # `this.x` is the field whatever local or parameter
                            # is named `x`; no binding spans offset -1.
                            receiver_byte = -1 if csharp_this_field else node.start_byte
                            receiver_type = _csharp_scoped_receiver_type(
                                receiver_types, member_receiver, receiver_byte
                            )
                            if isinstance(receiver_type, list) and receiver_type[0] == "member":
                                # `var a = T.P; a.M()` (#5376): `a` has P's declared
                                # type, resolved cross-file like `T.P.M()`. T is a
                                # typed value here, else a type name when nothing
                                # named T is in scope.
                                _, recv, member, _unused = receiver_type
                                csharp_scope = (
                                    receiver_types if isinstance(receiver_types, tuple) else None
                                )
                                recv_t = _csharp_scoped_receiver_type(
                                    csharp_scope, recv, node.start_byte
                                )
                                if "." in recv:
                                    # `var a = N.T.P; a.M()`: `N.T` is a
                                    # qualified type path unless a value
                                    # named like its head is in scope.
                                    recv_path = recv.split(".")
                                    if csharp_scope is not None and not _csharp_receiver_is_declared(
                                        csharp_scope, recv_path[0], node.start_byte
                                    ):
                                        rc_entry["receiver_var_path"] = recv_path + [member]
                                elif isinstance(recv_t, str):
                                    rc_entry["receiver_var_chain"] = [recv_t, member]
                                elif (
                                    recv_t is None
                                    and csharp_scope is not None
                                    and not _csharp_receiver_is_declared(
                                        csharp_scope, recv, node.start_byte
                                    )
                                ):
                                    rc_entry["receiver_var_chain"] = [recv, member]
                            elif isinstance(receiver_type, list):
                                # `var v = R.M<A>(); v.X()` (#4266): R is typed
                                # here, M's return type in the cross-file pass.
                                _, recv, method, targs = receiver_type
                                if recv and recv != "this":
                                    recv_t = _csharp_scoped_receiver_type(
                                        receiver_types if isinstance(receiver_types, tuple)
                                        else None, recv, node.start_byte,
                                    )
                                    if isinstance(recv_t, str):
                                        recv = recv_t
                                    elif recv_t is not None or not recv[:1].isupper():
                                        recv = None  # untyped local: no guess
                                if recv is not None:
                                    rc_entry["receiver_call"] = [recv, method, targs]
                            elif receiver_type:
                                rc_entry["receiver_type"] = receiver_type
                            elif member_receiver and not _csharp_receiver_is_declared(
                                receiver_types if isinstance(receiver_types, tuple)
                                else None, member_receiver, receiver_byte,
                            ):
                                # Not a value in scope: `_Pair.Make()` and
                                # `pair.Create()` name a type, whatever its case.
                                rc_entry["receiver_undeclared"] = True
                        if config.ts_module == "tree_sitter_java":
                            rc_entry["lang"] = "java"
                            if is_member_call and node.type == "object_creation_expression":
                                rc_entry["java_constructor"] = True
                            java_argc = _java_argc(node)
                            if java_argc is not None:
                                rc_entry["arity"] = java_argc
                            _java_stamp_receiver(
                                rc_entry, caller_nid, is_this_field_call,
                                java_receiver_chain, receiver_types, extra_locals,
                            )
                            if is_member_call and node.type == "method_invocation":
                                _java_stamp_qualified_type(
                                    rc_entry, node.child_by_field_name("object"),
                                    caller_nid, receiver_types, extra_locals,
                                )
                        # Kotlin fully-qualified call (#2550): the dotted prefix +
                        # lang tag let _resolve_kotlin_qualified_calls claim it.
                        if kotlin_qualified_prefix:
                            rc_entry["lang"] = "kotlin"
                            rc_entry["qualified_prefix"] = kotlin_qualified_prefix
                        # Kotlin object/class-qualified member call (#1698): the
                        # receiver + lang tag let _resolve_kotlin_member_calls
                        # claim it once the in-file bare-name lookup above (the
                        # only reason a real definition reaches raw_calls at
                        # all) has already failed.
                        if kotlin_object_receiver:
                            rc_entry["lang"] = "kotlin"
                            rc_entry["kotlin_object_receiver"] = kotlin_object_receiver
                        if kotlin_receiver_type:
                            rc_entry["lang"] = "kotlin"
                            rc_entry["kotlin_receiver_type"] = kotlin_receiver_type
                        if config.ts_module == "tree_sitter_kotlin" and self_receiver == "super":
                            rc_entry["lang"] = "kotlin"
                            rc_entry["kotlin_super"] = True
                        raw_calls.append(rc_entry)

            # Indirect dispatch: a function passed BY NAME as a call argument
            # (executor.submit(fn), Thread(target=fn), map(fn, xs)) is a real dependency
            # the callee-only scan above can't see. Emit it as a distinct `indirect_call`
            # relation so strict `calls` queries stay precise while affected/blast-radius
            # picks up the edge. Python only for now; dispatch via dict literals, getattr
            # or decorators lives in other AST nodes and is left to a follow-up.
            #
            # Emission is general across call targets (no submit/map/Thread allow-list):
            # the value is catching a callback passed to ANY function. Two guards keep
            # it sound — without them an identifier merely matching a node label produced
            # false edges for the idiomatic shadow case and for plain data variables:
            #   1. SHADOWING — skip an argument that is a parameter or local binding of
            #      the enclosing function; it names a local value, not the module fn.
            #   2. CALLABLE TARGET — resolve only to a function / method / class def, so
            #      `process(config)` can't point at a same-named non-callable node.
            if config.ts_module == "tree_sitter_python":
                args_node = node.child_by_field_name("arguments")
                if args_node is not None:
                    enclosing_locals = local_bound_names.get(caller_nid, frozenset()) | extra_locals
                    for arg in args_node.children:
                        if arg.type == "identifier":
                            _emit_indirect_ref(arg, caller_nid, enclosing_locals, "argument")
                        elif arg.type == "keyword_argument":
                            _emit_indirect_ref(
                                arg.child_by_field_name("value"),
                                caller_nid, enclosing_locals, "argument")
                # Reflective dispatch: getattr(obj, "handler") names a callable by
                # string literal (#1566 slice 3). The string is an ATTRIBUTE name, not
                # an identifier binding, so it is never shadowed by a param/local — it
                # resolves straight to the callable, bypassing the identifier shadow
                # guard. A dynamic name (getattr(obj, name)) is unresolvable → no edge.
                getattr_ref = _getattr_ref_name(node)
                if getattr_ref is not None:
                    ref_name, loc = getattr_ref
                    _emit_indirect_by_name(ref_name, loc, caller_nid, "getattr")
            elif config.ts_module in ("tree_sitter_javascript", "tree_sitter_typescript"):
                # JS/TS: a callback passed by name (`arr.map(fn)`, `setTimeout(fn)`,
                # `el.addEventListener("x", fn)`). Positional identifier args only —
                # inline arrows/function expressions are direct definitions, not a
                # by-name reference. No keyword args in JS (named args are objects,
                # handled by the collection pass).
                args_node = node.child_by_field_name("arguments")
                if args_node is not None:
                    enclosing_locals = local_bound_names.get(caller_nid, frozenset()) | extra_locals
                    for arg in args_node.children:
                        if arg.type == "identifier":
                            _emit_indirect_ref(arg, caller_nid, enclosing_locals, "argument")

            # Helper function calls: config('foo.bar') → uses_config edge to "foo"
            if (callee_name and callee_name in config.helper_fn_names):
                args_node = node.child_by_field_name("arguments")
                first_key: str | None = None
                if args_node:
                    for arg in args_node.children:
                        if arg.type != "argument":
                            continue
                        for inner in arg.children:
                            if inner.type == "string":
                                for sc in inner.children:
                                    if sc.type == "string_content":
                                        first_key = _read_text(sc, source)
                                        break
                                break
                        if first_key:
                            break
                if first_key:
                    segment = first_key.split(".")[0]
                    tgt_nid = (label_to_nid_ci.get(segment.lower())
                               or label_to_nid_ci.get(f"{segment}.php".lower()))
                    if tgt_nid and tgt_nid != caller_nid:
                        relation = f"uses_{callee_name}"
                        pair3 = (caller_nid, tgt_nid, relation)
                        if pair3 not in seen_helper_ref_pairs:
                            seen_helper_ref_pairs.add(pair3)
                            line = node.start_point[0] + 1
                            edges.append({
                                "source": caller_nid,
                                "target": tgt_nid,
                                "relation": relation,
                                "confidence": "EXTRACTED",
                                "confidence_score": 1.0,
                                "source_file": str_path,
                                "source_location": f"L{line}",
                                "weight": 1.0,
                            })

            # Service container bindings: $this->app->bind(Foo::class, Bar::class)
            if (node.type in _PHP_MEMBER_CALL_TYPES
                    and callee_name
                    and callee_name in config.container_bind_methods):
                args_node = node.child_by_field_name("arguments")
                class_args: list[str] = []
                if args_node:
                    for arg in args_node.children:
                        if arg.type != "argument":
                            continue
                        for inner in arg.children:
                            if inner.type == "class_constant_access_expression":
                                cls = _php_class_const_scope(inner)
                                if cls:
                                    class_args.append(cls)
                                break
                        if len(class_args) >= 2:
                            break
                if len(class_args) == 2:
                    contract_name, impl_name = class_args
                    contract_nid = label_to_nid_ci.get(contract_name.lower())
                    impl_nid = label_to_nid_ci.get(impl_name.lower())
                    if contract_nid and impl_nid and contract_nid != impl_nid:
                        pair3 = (contract_nid, impl_nid, "bound_to")
                        if pair3 not in seen_bind_pairs:
                            seen_bind_pairs.add(pair3)
                            line = node.start_point[0] + 1
                            edges.append({
                                "source": contract_nid,
                                "target": impl_nid,
                                "relation": "bound_to",
                                "confidence": "EXTRACTED",
                                "confidence_score": 1.0,
                                "source_file": str_path,
                                "source_location": f"L{line}",
                                "weight": 1.0,
                            })

        # Static property access: Foo::$bar → uses_static_prop edge
        if node.type in config.static_prop_types:
            scope_node = node.child_by_field_name("scope")
            if scope_node is None:
                for child in node.children:
                    if child.is_named and child.type in ("name", "qualified_name", "identifier"):
                        scope_node = child
                        break
            if scope_node is not None:
                class_name = _read_text(scope_node, source)
                tgt_nid = label_to_nid_ci.get(class_name.lower())
                if tgt_nid and tgt_nid != caller_nid:
                    pair3 = (caller_nid, tgt_nid, "uses_static_prop")
                    if pair3 not in seen_static_ref_pairs:
                        seen_static_ref_pairs.add(pair3)
                        line = node.start_point[0] + 1
                        edges.append({
                            "source": caller_nid,
                            "target": tgt_nid,
                            "relation": "uses_static_prop",
                            "confidence": "EXTRACTED",
                            "confidence_score": 1.0,
                            "source_file": str_path,
                            "source_location": f"L{line}",
                            "weight": 1.0,
                        })

        # PHP class constant access: Foo::BAR → references_constant edge
        if config.ts_module == "tree_sitter_php" and node.type == "class_constant_access_expression":
            _php_emit_class_constant(node, caller_nid)

        # Java method reference (`this::run`, `svc::build`): the method is handed
        # over to be called later, so it is an `indirect_call` like a callback
        # passed by name. Always left to _resolve_java_member_calls, which types
        # the receiver as it does for `svc.build()` (#5920).
        if config.ts_module == "tree_sitter_java" and node.type == "method_reference":
            reference = _java_method_reference(node, source)
            if reference is not None:
                ref_receiver, is_this_field, ref_chain = _java_member_receiver(reference[0], source)
                rc_entry = {
                    "caller_nid": caller_nid,
                    "callee": reference[1],
                    "is_member_call": True,
                    "indirect": True,
                    "context": "method_reference",
                    "source_file": str_path,
                    "source_location": f"L{node.start_point[0] + 1}",
                    "receiver": ref_receiver,
                    "lang": "java",
                }
                _java_stamp_receiver(
                    rc_entry, caller_nid, is_this_field, ref_chain, receiver_types, extra_locals,
                )
                # `demo.Svc::stat` parses like a field read. It can name a type
                # unless a local, parameter or field has its first name.
                _java_stamp_qualified_type(
                    rc_entry, reference[0], caller_nid, receiver_types, extra_locals,
                )
                raw_calls.append(rc_entry)

        # Kotlin function reference (`xs.filter(::isOk)`): the function is handed
        # over to be called later, like a callback passed by name elsewhere. Only
        # the unqualified form parses as callable_reference with a lone identifier.
        if config.ts_module == "tree_sitter_kotlin" and node.type == "callable_reference":
            parts = node.named_children
            if len(parts) == 1 and parts[0].type == "identifier":
                _emit_kotlin_function_reference(_read_text(parts[0], source), node, caller_nid)

        # Dispatch tables (#1566): a function listed as a value in a dict/list/set/
        # tuple literal inside this body is an indirect dependency of the enclosing
        # function. Reuses the shared resolve-and-emit guard (callable-target-only,
        # not shadowed by a param/local, cross-file deferral).
        if config.ts_module == "tree_sitter_python" and node.type in (
            "dictionary", "list", "set", "tuple"
        ):
            enclosing_locals = local_bound_names.get(caller_nid, frozenset()) | extra_locals
            for ident in _python_dispatch_value_idents(node):
                _emit_indirect_ref(ident, caller_nid, enclosing_locals, "collection")
            for attr in _python_dispatch_value_attrs(node):
                _emit_indirect_member_ref(attr, caller_nid, enclosing_locals, "collection")
        elif config.ts_module in ("tree_sitter_javascript", "tree_sitter_typescript") \
                and node.type in ("object", "array"):
            enclosing_locals = local_bound_names.get(caller_nid, frozenset()) | extra_locals
            for ident in _js_dispatch_value_idents(node):
                _emit_indirect_ref(ident, caller_nid, enclosing_locals, "collection")

        # Assignment / return references (#1566 slice 2): a function bound to a name
        # (cb = handler) or returned from a factory (return handler) is an indirect
        # dependency of the enclosing function. The VALUE side only -- the assignment
        # TARGET is a new local binding, not a reference -- so the shared shadow guard
        # still holds (a param/local named on the RHS is the local, not the module fn).
        if config.ts_module == "tree_sitter_python" and node.type == "assignment":
            enclosing_locals = local_bound_names.get(caller_nid, frozenset()) | extra_locals
            for ident in _python_ref_value_idents(node.child_by_field_name("right")):
                _emit_indirect_ref(ident, caller_nid, enclosing_locals, "assignment")
        elif config.ts_module == "tree_sitter_python" and node.type == "return_statement":
            enclosing_locals = local_bound_names.get(caller_nid, frozenset()) | extra_locals
            value = next((c for c in node.children if c.is_named), None)
            for ident in _python_ref_value_idents(value):
                _emit_indirect_ref(ident, caller_nid, enclosing_locals, "return")

        # `catch (e)` binds through the clause's own `parameter` field, never a
        # variable_declarator, so `_js_local_bound_names` never sees it: a one-letter
        # binding passed on as a call argument in the handler read as a by-name
        # reference to a same-named callable elsewhere in the corpus (minified bundles
        # supply one for nearly every letter). The binding is scoped to the clause, so
        # fold it into extra_locals for that subtree only — same shape as the untracked
        # closure fold above (#2241) — leaving references outside the block resolvable.
        if (
            config.ts_module in ("tree_sitter_javascript", "tree_sitter_typescript")
            and node.type == "catch_clause"
        ):
            param = node.child_by_field_name("parameter")  # absent for ES2019 `catch {}`
            if param is not None:
                caught: set[str] = set()
                _js_collect_pattern_idents(param, source, caught)
                extra_locals = extra_locals | frozenset(caught)

        # `let`/`const` are block-scoped, unlike `var` (function-scoped,
        # hoisted) -- _js_local_bound_names only tracks var into the
        # function-wide set now, so a name declared directly in a
        # statement_block or a C-style for loop's own initializer must be
        # folded into extra_locals for exactly that block/loop's subtree, or
        # a same-named module callable referenced outside it is wrongly
        # treated as shadowed everywhere in the function (#2822).
        if (
            config.ts_module in ("tree_sitter_javascript", "tree_sitter_typescript")
            and node.type in ("statement_block", "for_statement")
        ):
            block_locals = _js_direct_lexical_names(node, source)
            if block_locals:
                extra_locals = extra_locals | block_locals

        # `for (const entry of xs)` / `for (const {k} of xs)`: the loop
        # binding is the `left` pattern, not wrapped in a variable_declarator,
        # and is scoped to the whole loop (condition and body), never the
        # enclosing function (#2822) -- folding it here regardless of
        # var/let/const is harmless for the var case, already covered by the
        # function-wide set.
        if (
            config.ts_module in ("tree_sitter_javascript", "tree_sitter_typescript")
            and node.type == "for_in_statement"
        ):
            left = node.child_by_field_name("left")
            if left is not None:
                loop_locals: set[str] = set()
                _js_collect_pattern_idents(left, source, loop_locals)
                if loop_locals:
                    extra_locals = extra_locals | frozenset(loop_locals)

        # Java: a lambda's parameters and a nested class body's fields are in
        # scope only inside it, so they shadow a field for that subtree alone.
        if config.ts_module == "tree_sitter_java" and (
                node.type == "lambda_expression" or node.type in _JAVA_TYPE_BODIES):
            subtree_names = _java_subtree_names(node, source)
            if subtree_names:
                extra_locals = extra_locals | subtree_names

        for child in node.children:
            walk_calls(child, caller_nid, receiver_types, extra_locals)

    # Python: type `self.X` per class from the bindings in its methods so
    # `self.X.m()` can resolve corpus-side (#2860). Conflicting or untypable
    # bindings poison the field to None.
    python_attr_types: dict[str, dict[str, str | None]] = {}
    python_factory_bindings: dict[str, dict[str, list[int]]] = {}
    if config.ts_module == "tree_sitter_python":
        for caller_nid, body_node in function_bodies:
            factories: dict[str, list[int]] = {}
            python_var_types[caller_nid] = _python_local_class_bindings(
                body_node, source, factory_bindings=factories,
            )
            python_factory_bindings[caller_nid] = factories
            if caller_nid in method_owner:
                fields = python_attr_types.setdefault(method_owner[caller_nid], {})
                for attr, type_name in _python_self_attr_bindings(
                    body_node, source, python_var_types[caller_nid],
                ):
                    fields[attr] = type_name if fields.get(attr, type_name) == type_name else None

    if config.ts_module == "tree_sitter_ruby":
        for caller_nid, body_node in function_bodies:
            ruby_var_types[caller_nid] = _ruby_local_class_bindings(body_node, source)
            ruby_local_names[caller_nid] = _ruby_local_names(body_node, source)

    if config.ts_module == "tree_sitter_python":
        _py_node_by_id = {n["id"]: n for n in nodes}
        _py_test_module = _python_is_test_module(str_path)
        for caller_nid, body_node in function_bodies:
            func = getattr(body_node, "parent", None)
            if func is None or func.type != "function_definition":
                continue
            return_class = _python_class_ref(func.child_by_field_name("return_type"), source)
            if caller_nid in _py_node_by_id and return_class:
                _py_node_by_id[caller_nid]["_py_return_type"] = return_class
            if caller_nid in _py_node_by_id and _python_is_property(func, source):
                _py_node_by_id[caller_nid]["_py_property"] = True
            if not _py_test_module:
                continue
            is_fixture = _python_is_pytest_fixture(func, source)
            if is_fixture and caller_nid in _py_node_by_id:
                _py_node_by_id[caller_nid]["_py_fixture"] = _python_fixture_type(
                    func, source, python_var_types[caller_nid]
                )
            name_n = func.child_by_field_name("name")
            if is_fixture or (name_n is not None and _read_text(name_n, source).startswith("test")):
                python_fixture_params[caller_nid] = _python_untouched_params(func, source)

    # C++: build the per-file `var -> ClassName` table from local declarations in
    # every function body so the cross-file member-call pass can type a receiver
    # (#1547). File-scoped (not per-body): a later body's `Foo f;` doesn't clobber
    # an earlier binding (`var not in table`), keeping resolution conservative.
    cpp_local_bindings: dict[str, dict[str, list[tuple[int, int, str, str, str, bool]]]] = {}
    cpp_unknown_fields: dict[str, set[str]] = {}
    if config.ts_module == "tree_sitter_cpp":
        cpp_unknown_fields = {n["id"]: {name for name, value in n.get("_cpp_fields", {}).items() if not value}
                              for n in nodes if "_cpp_fields" in n}
        # Each function's table first: a local shadows a parameter there. The
        # file table is shared by every function, so a name typed differently in
        # two places (`Request& r` here, `Response r` there) is ambiguous and
        # dropped rather than letting whichever came first win (#3215).
        conflicting: set[str] = set()

        def _fold(table: dict[str, str]) -> None:
            for var, type_name in table.items():
                if not type_name or type_table.setdefault(var, type_name) != type_name:
                    conflicting.add(var)

        for _caller_nid, body_node in function_bodies:
            fn_table: dict[str, str] = {}
            _cpp_local_var_types(body_node, source, fn_table)
            _cpp_parameter_types(body_node, source, fn_table)
            _fold(fn_table)
            # Overloads share one id (`S(const std::string& s)`, `S(const char* s)`).
            # Assigning here let the last overload's table replace the others,
            # so `s.data()` in the first one found no binding for `s` and bound
            # by bare name to the file's `data()`. Each range covers only its own
            # declaration's scope, so merging the overloads' tables is exact.
            overload_bindings = cpp_local_bindings.setdefault(_caller_nid, {})
            for name, ranges in _cpp_local_binding_ranges(body_node, source).items():
                overload_bindings.setdefault(name, []).extend(ranges)
        field_table: dict[str, str] = {}
        _cpp_field_types(root, source, field_table)
        _fold(field_table)
        for var in conflicting:
            type_table.pop(var, None)

    # Swift: type local `let x = Type()` / `let x = Type.shared` bindings inside
    # method bodies so `x.method()` on a later line resolves — class-level
    # properties are typed in the walk, but method-body locals were not (#1604).
    if config.ts_module == "tree_sitter_swift":
        for _caller_nid, body_node in function_bodies:
            _swift_local_var_types(body_node, source, type_table,
                                   factory=swift_factory_bindings)

    # JS/TS: bodies already walked with their own caller_nid (const-assigned
    # arrows, methods). An INLINE/returned arrow or function-expression that is
    # NOT separately tracked (e.g. `return () => svc.doThing()`) is otherwise
    # skipped at the arrow boundary in walk_calls, losing its calls — so let
    # walk_calls descend into such untracked closures with the enclosing caller
    # (#1630 Pattern B). Guarding on the tracked set prevents double-walking.
    _tracked_body_ids.update(b for _, b in function_bodies)

    # Body ids are unique (one language per file), so the Java (flat) and C#
    # (scoped, #2472) per-method receiver tables merge without collision — the
    # stamp site branches on language to read the matching shape.
    receiver_types_by_body = {**java_receiver_types, **csharp_receiver_types}
    if ts_callable_scopes is not None:
        for body in ts_callable_scopes.body_owners.values():
            closure = body.parent
            if closure is not None:
                closure_locals_by_body[id(body)] = _js_enclosing_bound_names(closure, source)
    # Python: a nested function sees its enclosing functions' parameters and
    # locals (LEGB). Without them a captured variable (`source` bound in
    # `extract_file`, read in its nested `walk`) passed as an argument reads
    # as a free name and binds to any same-named function in the corpus
    # (#5658). Class scopes are skipped, as Python skips them. Walking outward,
    # a name a nearer scope imports or defines with `def` hides the same name
    # further out (`def outer(h): def inner(): from lib import h; h()` still
    # calls lib's h), and a nested def is not a variable binding here
    # (`_python_local_bound_names` stops at it), so it still resolves through
    # the lexical scope map. A name a scope declares `global` names the module
    # binding, so it hides the same name further out, and a comprehension
    # target is bound in the comprehension, not visible to a nested function.
    python_enclosing_locals: dict[str, frozenset[str]] = {}
    if config.ts_module == "tree_sitter_python":
        python_body_by_nid = {nid: body for nid, body in function_bodies}

        def _python_scope_func(scope_nid: str):
            func = getattr(python_body_by_nid.get(scope_nid), "parent", None)
            return func if func is not None and func.type == "function_definition" else None

        python_claims_cache: dict[str, frozenset[str]] = {}
        python_visible_cache: dict[str, frozenset[str]] = {}

        def _python_scope_claims(scope_nid: str) -> frozenset[str]:
            if scope_nid not in python_claims_cache:
                claims = set(lexical_nids_by_scope.get(scope_nid, {}))
                func = _python_scope_func(scope_nid)
                if func is not None:
                    claims |= _python_local_import_names(func, source)
                    claims |= _python_global_names(func, source)
                python_claims_cache[scope_nid] = frozenset(claims)
            return python_claims_cache[scope_nid]

        def _python_visible_locals(scope_nid: str) -> frozenset[str]:
            if scope_nid not in python_visible_cache:
                func = _python_scope_func(scope_nid)
                if func is None:
                    visible = frozenset(local_bound_names.get(scope_nid, frozenset()))
                else:
                    visible = frozenset(
                        _python_local_bound_names(func, source, comprehension_targets=False)
                        - _python_global_names(func, source)
                    )
                python_visible_cache[scope_nid] = visible
            return python_visible_cache[scope_nid]

        for caller_nid, _body in function_bodies:
            bound: set[str] = set()
            claimed = set(_python_scope_claims(caller_nid))
            seen_scopes = {caller_nid}
            scope = scope_parents.get(caller_nid)
            while scope and scope not in seen_scopes:
                seen_scopes.add(scope)
                scope_locals = _python_visible_locals(scope)
                bound |= scope_locals - claimed
                claimed |= scope_locals | _python_scope_claims(scope)
                scope = scope_parents.get(scope)
            if bound:
                python_enclosing_locals[caller_nid] = frozenset(bound)
    for caller_nid, body_node in function_bodies:
        walk_calls(
            body_node,
            caller_nid,
            receiver_types_by_body.get(id(body_node)),
            frozenset(closure_locals_by_body.get(id(body_node), ()))
            | frozenset(java_local_names_by_body.get(id(body_node), ()))
            | python_enclosing_locals.get(caller_nid, frozenset()),
        )

    # #1356: walk property/field initializers (collected above). walk_calls
    # self-guards against re-entering function bodies and dedups via
    # seen_call_pairs, so a closure inside an initializer is not double-walked.
    for owner_nid, init_node in initializer_nodes:
        walk_calls(
            init_node,
            owner_nid,
            receiver_types_by_body.get(id(init_node)),
            frozenset(java_local_names_by_body.get(id(init_node), ())),
        )

    # PHP top-level statements (routes/web.php, bootstrap/app.php) own no function
    # body: their `Foo::class` references belong to the file node.
    if config.ts_module == "tree_sitter_php":
        _php_scan_constants(root, file_nid)

    # ── Event listener pass ───────────────────────────────────────────────────
    seen_listen_pairs: set[tuple[str, str]] = set()
    for event_name, listener_name, line in pending_listen_edges:
        event_nid = label_to_nid_ci.get(event_name.lower())
        listener_nid = label_to_nid_ci.get(listener_name.lower())
        if not event_nid or not listener_nid or event_nid == listener_nid:
            continue
        pair2 = (event_nid, listener_nid)
        if pair2 in seen_listen_pairs:
            continue
        seen_listen_pairs.add(pair2)
        edges.append({
            "source": event_nid,
            "target": listener_nid,
            "relation": "listened_by",
            "confidence": "EXTRACTED",
            "confidence_score": 1.0,
            "source_file": str_path,
            "source_location": f"L{line}",
            "weight": 1.0,
        })

    # ── Module-level dispatch tables (#1566) ──────────────────────────────────
    # A function listed as a value in a TOP-LEVEL dict/list/set/tuple literal (a
    # route / handler registry) is an indirect dependency of the file. Attributed
    # to the file node. Function and class bodies are walked above, so this scan
    # stops at their boundaries — it must not re-attribute a method's local table
    # to the file, and class-attribute tables are a later refinement.
    if config.ts_module == "tree_sitter_python":
        module_bound = _python_module_bound_names(root, source)

        def _scan_module_dispatch(n) -> None:
            if n.type in ("function_definition", "class_definition"):
                return
            if n.type in ("dictionary", "list", "set", "tuple"):
                for ident in _python_dispatch_value_idents(n):
                    _emit_indirect_ref(ident, file_nid, module_bound, "collection")
                for attr in _python_dispatch_value_attrs(n):
                    _emit_indirect_member_ref(attr, file_nid, module_bound, "collection")
            elif n.type == "assignment":
                # Module-level alias / re-export: CALLBACK = handler
                for ident in _python_ref_value_idents(n.child_by_field_name("right")):
                    _emit_indirect_ref(ident, file_nid, module_bound, "assignment")
            elif n.type == "call":
                # Module-level reflective dispatch: HANDLER = getattr(mod, "handler")
                # (#1566 slice 3). Attributed to the file node, like a module table.
                getattr_ref = _getattr_ref_name(n)
                if getattr_ref is not None:
                    ref_name, loc = getattr_ref
                    _emit_indirect_by_name(ref_name, loc, file_nid, "getattr")
            for c in n.children:
                _scan_module_dispatch(c)

        _scan_module_dispatch(root)
    elif config.ts_module in ("tree_sitter_javascript", "tree_sitter_typescript"):
        js_module_bound = _js_module_bound_names(root, source)

        def _scan_js_module_dispatch(n) -> None:
            if n.type in _JS_SCOPE_BOUNDARY:
                return  # function / class bodies are walked separately
            if n.type in ("object", "array"):
                for ident in _js_dispatch_value_idents(n):
                    _emit_indirect_ref(ident, file_nid, js_module_bound, "collection")
            elif n.type in ("call_expression", "new_expression"):
                # #5731: a module-level require() outside a declaration
                # (`[require('./a')]`, `use(require('./a'))`, `require('./a');`)
                # is as much a dependency of the file as `const a = require(...)`.
                if _js_free_require_call(n, source):
                    made = _js_require_import_edge(
                        n, source, file_nid, str_path, n.start_point[0] + 1)
                    if made is not None:
                        edges.append(made[0])
                # Module-level callback registration is idiomatic in JS — Express
                # routes (`app.get("/", handler)`), event wiring (`emitter.on("e",
                # handler)`), `setTimeout(fn)`. Capture identifier args as indirect
                # refs of the file (inline arrows are direct defs, not by-name refs).
                margs = n.child_by_field_name("arguments")
                if margs is not None:
                    for marg in margs.children:
                        if marg.type == "identifier":
                            _emit_indirect_ref(marg, file_nid, js_module_bound, "argument")
            for c in n.children:
                _scan_js_module_dispatch(c)

        _scan_js_module_dispatch(root)

    # ── Clean edges ───────────────────────────────────────────────────────────
    valid_ids = seen_ids
    clean_edges = []
    # Byte-identical duplicates collapse to one edge (#3251): a signature that
    # annotates the same type twice (``def f(a: Path, b: Path)``) is ONE
    # reference relationship at one location, but the per-occurrence emission
    # loops above append it once per annotation — in every language block, since
    # neither add_edge nor the raw appends de-duplicate. The copies carry zero
    # information (build's dedup drops them anyway) and their only observable
    # effect is tripping diagnose_extraction's exact_duplicate_edges health
    # warning. Only edges whose ENTIRE payload is identical collapse; any
    # differing field (source_location, context, metadata, …) keeps both.
    _seen_edge_payloads: set[str] = set()
    for edge in edges:
        src, tgt = edge["source"], edge["target"]
        # A PHP written class name (`_php_raw`) targets a placeholder id until the
        # corpus resolver ties it to a declaration; unresolved ones are dropped there.
        if src in valid_ids and (tgt in valid_ids or edge["relation"] in ("imports", "imports_from", "re_exports")
                                 or edge.get("_php_raw")):
            payload = json.dumps(edge, sort_keys=True, default=str)
            if payload in _seen_edge_payloads:
                continue
            _seen_edge_payloads.add(payload)
            clean_edges.append(edge)

    # Ruby mixins were collected during the node walk (before raw_calls existed);
    # fold them in so the cross-file resolver sees them (#1668).
    if _ruby_mixin_calls:
        raw_calls.extend(_ruby_mixin_calls)
    if config.ts_module == "tree_sitter_python":
        raw_calls.extend(_python_property_reads(
            function_bodies, source, str_path, python_var_types, python_attr_types, method_owner,
        ))
    raw_calls.extend(csharp_ctor_records)
    result = {"nodes": nodes, "edges": clean_edges, "raw_calls": raw_calls}
    if ts_callable_scopes is not None and ts_callable_scopes.body_owners:
        result["_ts_owned_callable_bodies"] = {
            nid: (body.start_byte, body.end_byte)
            for nid, body in ts_callable_scopes.body_owners.items()
        }
    if ts_callable_scopes is not None and ts_callable_scopes.local_call_offsets:
        result["_ts_local_call_offsets"] = sorted(ts_callable_scopes.local_call_offsets)
    if ts_callable_scopes is not None and (ts_callable_scopes.import_alias_calls
                                           or ts_callable_scopes.local_alias_calls):
        result["_ts_import_alias_calls"] = ts_callable_scopes.import_alias_calls
        result["_ts_local_alias_calls"] = ts_callable_scopes.local_alias_calls
    # Export the per-file field->type tables for the corpus member-call
    # resolvers (#3151): a field declared on a superclass in ANOTHER file can
    # only be typed once the whole graph is visible. Keyed by class label +
    # source_file, never by node id - ids are rewritten by the #1529 remap
    # passes and the cache portability rewrite, which is exactly how the
    # id-keyed ObjC table went stale (#3150).
    _field_table_export = [
        {"lang": _lang, "class_label": _n.get("label"),
         "source_file": _n.get("source_file"), "fields": dict(_tbl),
         "type_path": type_paths.get(_cls),
         "namespace": (_n.get("metadata") or {}).get("namespace", "")}
        for _lang, _tables in (
            ("java", java_field_types),
            ("java_static", java_static_field_types),
            ("csharp", csharp_field_types),
            ("csharp_returns", csharp_method_returns),
        )
        for _cls, _tbl in _tables.items()
        if _tbl
        for _n in (next((x for x in nodes if x["id"] == _cls), None),)
        if _n is not None and _n.get("label")
    ]
    if _field_table_export:
        result["member_field_tables"] = _field_table_export
    for _n in nodes:
        if java_return_types.get(_n["id"]):
            _n["_java_ret"] = java_return_types[_n["id"]]
    # #2551: the parser recovered from syntax errors, so extraction may be
    # partial (in the worst case, nothing but the file node). Record the first
    # error's line so extract() can warn instead of reporting silent success.
    # Rides on the result dict, so it survives the per-file AST cache.
    if root.has_error:
        _multiline = _has_multiline_error(root)
        result["parse_errors"] = {
            "first_error_line": _first_parse_error_line(root),
            "multiline_error": _multiline,
        }
        if _multiline:
            # Report the region the warning gate selected on, not an earlier
            # fully-recovered one that would send the reader elsewhere (#4711).
            result["parse_errors"]["lossy_error_line"] = _first_multiline_error_line(root)
    # Kotlin (#2526/#2550): the declared package qualifies every node in the
    # file; the import-target and qualified-call resolvers key their per-package
    # symbol indexes off it.
    if config.ts_module == "tree_sitter_kotlin":
        _pkg = _kotlin_package_name(root, source)
        if _pkg:
            result["kotlin_package"] = _pkg
            for n in nodes:
                if n["id"] in callable_def_nids:
                    n["metadata"] = sanitize_metadata({
                        **(n.get("metadata") or {}), "namespace": _pkg,
                    })
            for entry in result.get("member_field_tables", []):
                entry["namespace"] = _pkg
    if cpp_qualified_names:
        # The qualified identity rides on every node that has one, callable or
        # not: a namespace-scope alias is a type, never a callable (#5219).
        for n in nodes:
            if n["id"] in cpp_qualified_names:
                n["_cpp_qualified"] = cpp_qualified_names[n["id"]]
    if callable_def_nids:
        # Mark function / method / class defs with a `_callable` attribute so the
        # cross-file indirect_call pass can resolve a by-name callback only to a real
        # callable (never a same-named data symbol). A marker rides on the node dict
        # and survives the id-remap / disambiguation passes in extract(); a pre-remap
        # id set would go stale and silently drop every cross-file indirect edge when
        # ids are relativized (#1566 regression). Stripped before output, like origin_file.
        for n in nodes:
            if n["id"] in callable_def_nids:
                n["_callable"] = True
                if n["id"] in callable_class_nids:
                    # Class def: callable only via constructor. The indirect_call
                    # guard excludes these to avoid false edges (#2137).
                    n["_callable_class"] = True
                    if n["id"] in java_anonymous_nids:
                        n["_java_anonymous"] = True
    if swift_extensions:
        result["swift_extensions"] = swift_extensions
    # TS/JS: augment the constructor-injection type table with local `new`
    # bindings and type-annotated parameters, so `const s = new Svc(); s.m()` and
    # a call on a typed param (incl. inside a closure) resolve (#1630). The
    # constructor-injection entries are populated during the walk above and win on
    # a name clash (first-binding-wins in the helper).
    # Class fields go on their class node (`_ts_fields`), never into the
    # file-wide name table: `this.x` reads the caller's class and its bases, which
    # may live in files a changed-files rebuild does not re-extract.
    ts_field_types: dict[str, dict[str, str]] = {}
    ts_factory_pending: dict[str, tuple[str, str]] = {}
    ts_static_returns: dict[tuple[str, str], str] = {}
    if config.ts_module in ("tree_sitter_javascript", "tree_sitter_typescript"):
        _ts_receiver_type_table(root, source, type_table, ts_field_types, ts_factory_pending)
        ts_static_returns = _ts_static_factory_returns(root, source)
        _ts_mark_public_twins(root, source, result)
        _ts_attach_class_fields(result, ts_field_types, str_path)
        _ts_attach_static_returns(result, ts_static_returns, str_path)
    if config.ts_module == "tree_sitter_cpp":
        file_node = next(n for n in nodes if n["id"] == file_nid)
        (file_node["_cpp_type_bindings"], file_node["_cpp_include_positions"],
         file_node["_cpp_include_paths"]) = _cpp_resolution_facts(root, source)
    if config.ts_module == "tree_sitter_php":
        php_types_at = None
        for rc in raw_calls:
            call_byte = rc.pop("php_call_byte", None)
            if call_byte is None:
                continue
            if php_types_at is None:
                php_types_at = _php_receiver_types_at_calls(root, source)
            hit = php_types_at.get(call_byte)
            # "" = untyped in the call's own scope: no edge.
            rc["php_receiver_type"] = (hit[1] or "") if hit and hit[0] == rc.get("receiver") else ""
        if php_closure_scopes:
            # By position in this file's node list, checked against label and
            # line, not by id. Ids are unique within this file (add_node keeps
            # the first node per id), but one that collides with another file's
            # is salted after this pass (_disambiguate_colliding_node_ids), which
            # rewrites the node in place. Label and line alone can repeat: two
            # one-line methods `f` on the same line.
            php_node_index = {n["id"]: i for i, n in enumerate(nodes)}

            def php_node_ref(nid: str) -> list | None:
                index = php_node_index.get(nid)
                if index is None:
                    return None
                found = nodes[index]
                return [found.get("label"), found.get("source_location"), index]

            php_closures = []
            for closure_nid, records in php_closure_scopes.items():
                for scope in records:
                    own, parent = php_node_ref(closure_nid), php_node_ref(scope["parent"])
                    if own and parent:
                        php_closures.append({"closure": own, "parent": parent,
                                             "no_this": scope["no_this"], "in_trait": scope["in_trait"],
                                             "rebound": scope["rebound"], "lines": scope["lines"]})
            if php_closures:
                result["php_closure_scopes"] = {"path": str_path, "closures": php_closures}
    if config.ts_module == "tree_sitter_swift":
        if type_table or swift_factory_bindings:
            result["swift_type_table"] = {"path": str_path, "table": type_table}
            if swift_factory_bindings:
                # Lists, not tuples: the value must round-trip the JSON AST cache.
                result["swift_type_table"]["factory"] = {
                    k: list(v) for k, v in swift_factory_bindings.items()
                }
    elif type_table or ts_factory_pending or ts_static_returns:
        if config.ts_module in ("tree_sitter_javascript", "tree_sitter_typescript"):
            result["ts_type_table"] = {"path": str_path, "table": type_table}
            if ts_factory_pending:
                # Lists, not tuples: the value must round-trip the JSON AST cache.
                result["ts_type_table"]["factory"] = {
                    k: list(v) for k, v in ts_factory_pending.items()
                }
            if ts_static_returns:
                # Tuple keys do not round-trip JSON either; join with a
                # separator no identifier can contain (#2023).
                result["ts_type_table"]["static_returns"] = {
                    f"{cls}\x00{method}": ret for (cls, method), ret in ts_static_returns.items()
                }
        elif config.ts_module == "tree_sitter_cpp":
            result["cpp_type_table"] = {"path": str_path, "table": type_table}
    return result

def _ts_mark_public_twins(root, source: bytes, result: dict) -> None:
    """Mark the member nodes that stand for both a public `name` and `#name`.

    A class's `foo` and `#foo` get one node id (ids drop `#`), labeled after
    whichever is declared first, and a public property (`newResponse = () => ..`)
    has no node of its own, so it shares the `#newResponse()` node. A call
    written `c.foo()` may only reach that node when the class really declares a
    public `foo`; with `#foo` alone the public `foo` comes from somewhere else (a
    base class), and the node is not its target. The mark lives on the node so
    a changed-files rebuild, which reads unchanged files from graph.json, sees it.
    """
    shared: dict[str, set[str]] = {}
    stack = [root]
    while stack:
        n = stack.pop()
        if n.type == "class_body" and n.parent is not None:
            cls = n.parent.child_by_field_name("name")
            public: set[str] = set()
            private: set[str] = set()
            for member in n.named_children:
                if member.type not in ("method_definition", "public_field_definition", "field_definition"):
                    continue
                name = member.child_by_field_name("name") or member.child_by_field_name("property")
                if name is None:
                    continue
                text = _read_text(name, source)
                if name.type == "private_property_identifier":
                    private.add(text.lstrip("#"))
                elif name.type == "property_identifier":
                    public.add(text)
            if cls is not None and public & private:
                shared.setdefault(_read_text(cls, source), set()).update(public & private)
        stack.extend(n.children)
    if not shared:
        return
    labels = {n["id"]: n.get("label", "") for n in result.get("nodes", [])}
    marked = {
        e["target"]
        for e in result.get("edges", [])
        if e.get("relation") == "method"
        and str(labels.get(e["target"], "")).strip("()").lstrip(".").lstrip("#")
        in shared.get(str(labels.get(e["source"], "")), set())
    }
    for n in result.get("nodes", []):
        if n["id"] in marked:
            n["_ts_public_twin"] = True


def _python_decorator_name(deco_node, source: bytes) -> str | None:
    """Return the head symbol of a Python `decorator` node.

    The Python twin of `_ts_decorator_name`, differing only in grammar node
    names: `@traced` -> the identifier; `@retry(times=3)` -> the `function` of
    the `call`; `@app.route("/")` / `@mod.deco` -> the `attribute` (the symbol
    itself, not the module alias it is reached through).
    """
    for child in deco_node.children:
        if not child.is_named:
            continue
        target = child
        if target.type == "call":
            target = target.child_by_field_name("function") or target
        if target.type == "attribute":
            attr = target.child_by_field_name("attribute")
            return _read_text(attr, source) if attr else None
        if target.type == "identifier":
            return _read_text(target, source)
        return None
    return None

def _ts_decorator_target_name(expr, source: bytes) -> str | None:
    """The symbol a decorator expression applies: the outermost call's name.

    `f` -> f; `f()` / `x.f()` -> f; `@Component({...})` -> Component. A
    parenthesized decorator is unwrapped first. tree-sitter-typescript 0.23.2
    cannot parse a call chain in decorator position (`@(Link().toMany())`): it
    wraps `Link().` in an ERROR and parses `toMany()` as a SIBLING of the ERROR
    inside the parentheses. The applied decorator is still that outermost call,
    which is the last named call child, never the one buried in the ERROR
    (#4711). Without this the whole parenthesized decorator contributed no edge,
    though most of its expression parsed.
    """
    if expr is None:
        return None
    if expr.type == "parenthesized_expression":
        calls = [c for c in expr.named_children if c.type == "call_expression"]
        if calls:
            return _ts_decorator_target_name(calls[-1], source)
        # A recovered non-call expression (an invalid `@(A, B)` sequence lands
        # here as ERROR + `B`) is not a decorator name: do not guess one.
        if any(c.type == "ERROR" for c in expr.named_children):
            return None
        named = [c for c in expr.named_children if c.type != "ERROR"]
        return _ts_decorator_target_name(named[0], source) if named else None
    if expr.type == "call_expression":
        fn = expr.child_by_field_name("function")
        if fn is None:
            return None
        if fn.type == "member_expression":
            prop = fn.child_by_field_name("property")
            return _read_text(prop, source) if prop else None
        if fn.type == "identifier":
            return _read_text(fn, source)
        return None
    if expr.type == "member_expression":
        prop = expr.child_by_field_name("property")
        return _read_text(prop, source) if prop else None
    if expr.type == "identifier":
        return _read_text(expr, source)
    return None


def _ts_decorator_name(deco_node, source: bytes) -> str | None:
    """Return the head symbol of a TS `decorator` node.

    `@Injectable` -> the identifier; `@Component({...})` / `@Input()` -> the
    `function` of the call_expression; `@ng.Component()` / `@core.Injectable` ->
    the `property` of the member_expression (the imported symbol, not the
    namespace alias); `@(Link().toMany())` -> the outermost call, `toMany`.
    """
    for child in deco_node.children:
        if not child.is_named:
            continue
        return _ts_decorator_target_name(child, source)
    return None

def _ts_method_name(method_node, source: bytes) -> str | None:
    """Name of a `method_definition`, matching the id the function-types branch
    builds (`_make_id(class_nid, name)`)."""
    name_node = method_node.child_by_field_name("name")
    return _read_text(name_node, source) if name_node else None

def _ts_descendant_decorators(node) -> list:
    """Collect `decorator` nodes under `node` (e.g. parameter decorators inside a
    method's formal_parameters, or a field's own decorator), without crossing into
    a nested class or a nested method, which own their own decorators."""
    out: list = []

    def rec(n, top: bool) -> None:
        for child in n.children:
            ct = child.type
            if ct == "decorator":
                out.append(child)
            elif ct in ("class_declaration", "abstract_class_declaration"):
                continue
            elif ct == "method_definition" and not top:
                continue
            else:
                rec(child, False)

    rec(node, True)
    return out

def _ts_emit_decorator_edges(class_node, class_nid: str, stem: str, source: bytes,
                             ensure_named_node, add_edge) -> None:
    """Emit `references` edges (context="decorator") from a class and its members
    to the symbols of the TS decorators applied to them.

    Decorators only occur on classes, class members, and parameters, so a single
    pass over the class declaration covers them. Members that are graph nodes
    (methods, incl. the constructor) own their decorators and their parameter
    decorators; members that are not nodes (fields, parameters) attribute to the
    enclosing class. Targets go through `ensure_named_node`, so a decorator
    imported from another module (the common case — `@Component` from
    `@angular/core`) becomes a sourceless stub the corpus rewire collapses onto
    the real definition.
    """
    def emit(deco_node, owner_nid: str) -> None:
        name = _ts_decorator_name(deco_node, source)
        if not name:
            return
        line = deco_node.start_point[0] + 1
        target = ensure_named_node(name, line)
        if target != owner_nid:
            add_edge(owner_nid, target, "references", line, context="decorator")

    # Class-level decorators: direct children of the class node (`@Deco class C`),
    # plus — when exported (`@Deco export class C`) — the decorators that sit on
    # the wrapping export_statement, before the class.
    for child in class_node.children:
        if child.type == "decorator":
            emit(child, class_nid)
    parent = class_node.parent
    if parent is not None and parent.type == "export_statement":
        for child in parent.children:
            if child.type == "decorator":
                emit(child, class_nid)
            elif child.type in ("class_declaration", "abstract_class_declaration"):
                break

    # Member decorators inside the class body.
    body = next((c for c in class_node.children if c.type == "class_body"), None)
    if body is None:
        return
    for member in body.children:
        mt = member.type
        if mt == "decorator":
            # A method decorator is a sibling preceding the method; skip past any
            # stacked decorators to find it.
            owner = class_nid
            sib = member.next_named_sibling
            while sib is not None and sib.type == "decorator":
                sib = sib.next_named_sibling
            if sib is not None and sib.type == "method_definition":
                mname = _ts_method_name(sib, source)
                if mname:
                    owner = _make_id(class_nid, mname)
            emit(member, owner)
        elif mt == "method_definition":
            mname = _ts_method_name(member, source)
            m_nid = _make_id(class_nid, mname) if mname else class_nid
            for deco in _ts_descendant_decorators(member):
                emit(deco, m_nid)
        else:
            # Fields / accessors: the member is not a node, so attribute its
            # decorators (e.g. `@Input()`, `@Column()`) to the class.
            for deco in _ts_descendant_decorators(member):
                emit(deco, class_nid)
