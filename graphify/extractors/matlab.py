"""Source-backed MATLAB definitions and conservative same-file lexical calls."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any

from graphify.extractors.base import (
    _file_stem,
    _make_id,
    _read_source_bytes,
    _read_text,
    active_scan_root,
)


_DECLARATIONS = {"function_definition", "function_signature", "class_definition"}
_WORKSPACE_CHANGES = {"eval", "evalc", "evalin", "assignin", "load", "clear"}
_MATLAB_IDENTIFIER = re.compile(r"[^\W\d_]\w*", re.UNICODE)
_MATLAB_NAME = re.compile(r"[^\W\d_]\w*(?:\.[^\W\d_]\w*)*", re.UNICODE)


@dataclass
class _Scope:
    syntax: Any
    name: str
    kind: str
    owner: _Scope | None
    record: dict | None = None
    children: list[_Scope] = field(default_factory=list)
    bindings: set[str] = field(default_factory=set)
    unsafe: bool = False
    primary: bool = False
    valid: bool = False


def _node_text(node, source: bytes) -> str:
    return _read_text(node, source) if node is not None else ""


def _node_key(node) -> tuple[str, int, int]:
    return node.type, node.start_byte, node.end_byte


def _collect_declarations(
    syntax, owner: _Scope, chain: list[str], source: bytes, scopes: list[_Scope],
    in_methods: bool = False,
) -> None:
    for child in syntax.named_children:
        if child.type in _DECLARATIONS:
            name_node = child.child_by_field_name("name")
            name = _node_text(name_node, source).strip()
            kind = "class" if child.type == "class_definition" else (
                "method" if in_methods and owner.kind == "class" else "function"
            )
            scope = _Scope(child, name, kind, owner)
            owner.children.append(scope)
            scopes.append(scope)

            header = [
                part for part in child.named_children
                if part.type not in {
                    "block", "methods", "properties", "events", "enumeration",
                    "superclasses",
                }
            ]
            trustworthy_name = (
                name_node is not None
                and name_node.type == "identifier"
                and not name_node.has_error
                and not name_node.is_missing
                and bool(name)
            )
            trustworthy_header = kind == "class" or not any(
                part.has_error or part.is_missing for part in header
            )
            scope.valid = trustworthy_name and trustworthy_header
            if not scope.valid:
                scope.unsafe = True
            if owner.kind in {"function", "method"} and not scope.valid:
                owner.unsafe = True
            next_chain = [*chain, name] if name else chain
            _collect_declarations(child, scope, next_chain, source, scopes)
        elif syntax.type in {"source_file", "function_definition"} and child.type == "block":
            _collect_declarations(child, owner, chain, source, scopes)
        elif syntax.type == "class_definition" and child.type == "methods":
            _collect_declarations(child, owner, chain, source, scopes, True)


def _discover_scopes(root, source: bytes) -> tuple[_Scope, list[_Scope]]:
    file_scope = _Scope(root, "", "file", None, valid=True)
    scopes = [file_scope]
    _collect_declarations(root, file_scope, [], source, scopes)
    return file_scope, scopes


def _scope_chain(scope: _Scope) -> list[str]:
    chain = []
    current = scope.owner
    while current is not None and current.kind != "file":
        if current.name:
            chain.append(current.name)
        current = current.owner
    return list(reversed(chain))


def _analyze_lexical_calls(
    file_scope: _Scope, scopes: list[_Scope], source: bytes, path: Path,
) -> list[tuple[_Scope, _Scope, Any]]:
    def text(node) -> str:
        return _node_text(node, source)

    known_scope_keys = {_node_key(scope.syntax) for scope in scopes[1:]}

    def lvalue_roots(node) -> set[str]:
        if node is None:
            return set()
        if node.type == "identifier":
            return {text(node)}
        if node.type == "multioutput_variable":
            return set().union(*(lvalue_roots(child) for child in node.named_children))
        if node.type == "function_call":
            return lvalue_roots(node.child_by_field_name("name"))
        if node.type == "field_expression":
            return lvalue_roots(node.child_by_field_name("object"))
        return set()

    def parameter_names(node) -> set[str]:
        names = set()
        stack = list(node.named_children)
        while stack:
            child = stack.pop()
            if child.type == "identifier":
                names.add(text(child))
            else:
                stack.extend(child.named_children)
        return names

    def is_call_site(node, scope_node) -> bool:
        """A direct unqualified call expression, not an index or dynamic callee."""
        if not any(child.type == "(" for child in node.children):
            return False
        if any(child.type in {"{", "superclass"} for child in node.children):
            return False
        parent = node.parent
        while parent is not None and _node_key(parent) != _node_key(scope_node):
            if parent.type == "field_expression":
                field = parent.child_by_field_name("field")
                if field is not None and _node_key(field) == _node_key(node):
                    return False
            if parent.type in {"lambda", "handle_operator", "arguments_statement"}:
                return False
            if parent.type == "assignment":
                # Suppress only the LHS spine (target/index operation itself,
                # through name/object links); calls in its index arguments
                # are real calls, e.g. `a(idx()) = 42`.
                cursor = parent.child_by_field_name("left")
                while cursor is not None:
                    if _node_key(cursor) == _node_key(node):
                        return False
                    if cursor.type == "function_call":
                        cursor = cursor.child_by_field_name("name")
                    elif cursor.type == "field_expression":
                        cursor = cursor.child_by_field_name("object")
                    else:
                        break
            if parent.type == "function_call":
                outer_name = parent.child_by_field_name("name")
                if outer_name is not None and _node_key(outer_name) == _node_key(node):
                    return False
            parent = parent.parent
        return True

    def inspect_scope(scope: _Scope) -> list[tuple[str, Any]]:
        """Collect whole-scope bindings and uncertainty barriers."""
        calls: list[tuple[str, Any]] = []
        root_key = _node_key(scope.syntax)
        for child in scope.syntax.named_children:
            if child.type == "function_output":
                for output in child.named_children:
                    scope.bindings.update(lvalue_roots(output))
            elif child.type == "function_arguments":
                scope.bindings.update(parameter_names(child))

        def mark_uncertain_subtree(node) -> None:
            stack = [node]
            while stack:
                child = stack.pop()
                if child.type == "ERROR" or child.is_missing:
                    scope.unsafe = True
                if child.type in {"command", "import_statement", "import_declaration"}:
                    scope.unsafe = True
                if child.type == "function_call":
                    callee = child.child_by_field_name("name")
                    if (
                        callee is not None
                        and callee.type == "identifier"
                        and text(callee) in _WORKSPACE_CHANGES
                    ):
                        scope.unsafe = True
                if child.type not in _DECLARATIONS:
                    stack.extend(child.children)

        # Iterative preorder: reversed children on an explicit stack visits
        # in the same order as the recursive walk, without recursion depth.
        stack = [scope.syntax]
        while stack:
            node = stack.pop()
            if _node_key(node) != root_key and node.type in _DECLARATIONS:
                if _node_key(node) not in known_scope_keys:
                    scope.unsafe = True
                continue
            if node.type == "ERROR" or node.is_missing:
                scope.unsafe = True
            if node.type in {"command", "import_statement", "import_declaration"}:
                scope.unsafe = True
            if node.type == "arguments_statement" and node.has_error:
                scope.unsafe = True
            if node.type == "arguments_statement":
                for prop in node.named_children:
                    if prop.type != "property":
                        continue
                    name_node = prop.child_by_field_name("name")
                    if name_node is not None and name_node.type == "identifier":
                        scope.bindings.add(text(name_node))
                mark_uncertain_subtree(node)
                continue
            if node.type == "assignment":
                scope.bindings.update(lvalue_roots(node.child_by_field_name("left")))
            elif node.type == "iterator":
                first = next((child for child in node.named_children), None)
                if first is not None and first.type == "identifier":
                    scope.bindings.add(text(first))
            elif node.type == "catch_clause":
                identifier = next(
                    (child for child in node.named_children if child.type == "identifier"),
                    None,
                )
                if identifier is not None:
                    scope.bindings.add(text(identifier))
            elif node.type in {"global_operator", "persistent_operator"}:
                scope.bindings.update(
                    text(child) for child in node.named_children if child.type == "identifier"
                )

            if node.type == "lambda":
                mark_uncertain_subtree(node)
                continue
            if node.type == "handle_operator":
                continue
            if node.type == "function_call":
                name_node = node.child_by_field_name("name")
                if name_node is not None and name_node.type == "identifier":
                    name = text(name_node)
                    if name in _WORKSPACE_CHANGES:
                        scope.unsafe = True
                    if name != "feval" and is_call_site(node, scope.syntax):
                        calls.append((name, node))
            stack.extend(reversed(node.children))
        return calls

    calls_by_scope = [
        (scope, inspect_scope(scope))
        for scope in scopes[1:]
        if scope.kind in {"function", "method"}
    ]

    def callable_ancestors(scope: _Scope):
        current: _Scope | None = scope
        while current is not None and current.kind not in {"file", "class"}:
            yield current
            current = current.owner

    def caller_is_unsafe(scope: _Scope) -> bool:
        return any(ancestor.unsafe for ancestor in callable_ancestors(scope))

    def lexical_tiers(scope: _Scope):
        current: _Scope | None = scope
        while current is not None:
            yield [child for child in current.children if child.kind == "function"]
            parent = current.owner
            if parent is None or parent.kind in {"file", "class"}:
                return
            current = parent

    def file_target(name: str) -> _Scope | None:
        declarations = [
            child for child in file_scope.children
            if child.kind == "function" and child.name == name
        ]
        if len(declarations) != 1:
            return None
        target = declarations[0]
        if not target.valid or (target.primary and target.name != path.stem):
            return None
        return target

    def resolves_to_enclosing_class(scope: _Scope, name: str) -> bool:
        """True if `name` is caller's enclosing class or one of its methods."""
        current: _Scope | None = scope
        while current is not None and current.kind != "file":
            if current.kind == "class":
                return current.name == name or any(
                    child.kind == "method" and child.name == name
                    for child in current.children
                )
            current = current.owner
        return False

    call_facts = []
    for caller, sites in calls_by_scope:
        if not caller.valid or caller_is_unsafe(caller):
            continue
        for name, syntax in sites:
            if any(name in ancestor.bindings for ancestor in callable_ancestors(caller)):
                continue
            target = None
            found_nearest = False
            for tier in lexical_tiers(caller):
                declarations = [candidate for candidate in tier if candidate.name == name]
                if declarations:
                    found_nearest = True
                    if len(declarations) == 1 and declarations[0].valid:
                        target = declarations[0]
                    break
            if not found_nearest:
                # Lexical tiers stop at the enclosing class; a same-class
                # method/constructor shadows a same-named file function,
                # but unrelated classes' methods do not.
                if resolves_to_enclosing_class(caller, name):
                    continue
                target = file_target(name)
            if target is not None and target.valid:
                call_facts.append((caller, target, syntax))
    return call_facts


def extract_matlab(path: Path) -> dict:
    """Extract declarations and only statically justified same-file calls."""
    try:
        import tree_sitter_matlab
        from tree_sitter import Language, Parser
    except ImportError:
        return {"nodes": [], "edges": [], "error": "tree-sitter-matlab not installed"}

    try:
        source = _read_source_bytes(path)
        root = Parser(Language(tree_sitter_matlab.language())).parse(source).root_node
    except Exception as exc:
        return {"nodes": [], "edges": [], "error": str(exc)}

    scan_root = active_scan_root()
    relative = path
    if scan_root is not None:
        try:
            relative = path.resolve().relative_to(scan_root.resolve())
        except ValueError:
            pass
    stem = _file_stem(relative)
    # Namespace comes from the file's own directory chain, not the
    # scan-relative path: scanning `<repo>/+pkg` itself relativizes
    # `relative` to `Base.m` and would strip the package. The contiguous
    # `+dir` tail is identical under a repo-root scan.
    full_path = path if path.is_absolute() else Path.cwd() / path
    directory = full_path.parent
    filename_stem = full_path.stem
    if (
        full_path.suffix.lower() == ".m"
        and directory.name == f"@{filename_stem}"
        and _MATLAB_IDENTIFIER.fullmatch(filename_stem)
    ):
        directory = directory.parent
    namespace_parts: list[str] = []
    for part in reversed(directory.parts):
        if not part.startswith("+") or not _MATLAB_IDENTIFIER.fullmatch(part[1:]):
            break
        namespace_parts.append(part[1:])
    namespace = ".".join(reversed(namespace_parts))
    nodes: list[dict] = []
    edges: list[dict] = []

    def text(node) -> str:
        return _node_text(node, source)

    def add_node(nid: str, name: str, syntax, kind: str, chain: list[str]) -> dict:
        metadata = {
            "language": "matlab",
            "kind": f"matlab_{kind}",
            "scope_chain": chain,
            "namespace": namespace,
        }
        record = {
            "id": nid,
            "label": name,
            "file_type": "code",
            "source_file": str(path),
            "source_location": f"L{syntax.start_point.row + 1}",
            "metadata": metadata,
        }
        nodes.append(record)
        return record

    def add_edge(source_id: str, target_id: str, relation: str, syntax) -> None:
        edges.append({
            "source": source_id,
            "target": target_id,
            "relation": relation,
            "confidence": "EXTRACTED",
            "weight": 1.0,
            "source_file": str(path),
            "source_location": f"L{syntax.start_point.row + 1}",
        })

    file_scope, scopes = _discover_scopes(root, source)
    file_scope.record = add_node(
        _make_id(relative.as_posix()), path.name, root, "file", []
    )

    def exact_superclass_name(value: str) -> bool:
        return bool(_MATLAB_NAME.fullmatch(value))

    def superclass_facts(class_node) -> list[dict[str, str]]:
        facts: list[dict[str, str]] = []
        groups = [child for child in class_node.named_children if child.type == "superclasses"]
        for group in groups:
            bases = [
                base for base in group.named_children
                if base.type not in {"comment", "line_continuation"}
            ]
            if bases:
                for base in bases:
                    spelling = text(base).strip()
                    parsed = (
                        not group.has_error
                        and not base.has_error
                        and not base.is_missing
                        and base.type == "property_name"
                        and exact_superclass_name(spelling)
                    )
                    facts.append({
                        "name" if parsed else "raw": spelling,
                        "source_location": f"L{base.start_point.row + 1}",
                    })
            elif group.has_error:
                raw = text(group).strip().lstrip("<").strip()
                if raw:
                    facts.append({
                        "raw": raw,
                        "source_location": f"L{group.start_point.row + 1}",
                    })
        if not groups:
            for child in class_node.named_children:
                if child.type != "ERROR" or "<" not in text(child):
                    continue
                raw = text(child).split("<", 1)[1].strip()
                if raw:
                    facts.append({
                        "raw": raw,
                        "source_location": f"L{child.start_point.row + 1}",
                    })
        return facts

    meaningful = [
        child for child in root.named_children
        if child.type not in {"comment", "line_continuation"}
    ]
    if meaningful:
        first = meaningful[0]
        while first.type == "block":
            nested = next(
                (child for child in first.named_children
                 if child.type not in {"comment", "line_continuation"}),
                None,
            )
            if nested is None:
                break
            first = nested
        primary = next((scope for scope in file_scope.children if scope.syntax == first), None)
        if primary is not None and primary.valid:
            primary.primary = True
            file_scope.record["metadata"].update(
                matlab_file_kind=primary.kind,
                matlab_primary_name=primary.name,
            )
        elif first.type not in {"ERROR", *_DECLARATIONS}:
            file_scope.record["metadata"]["matlab_file_kind"] = "script"

    for scope in scopes[1:]:
        if not scope.valid:
            continue
        chain = _scope_chain(scope)
        nid = _make_id(
            stem,
            "matlab",
            scope.kind,
            *chain,
            scope.name,
            f"L{scope.syntax.start_point.row + 1}",
            f"C{scope.syntax.start_point.column + 1}",
        )
        scope.record = add_node(nid, scope.name, scope.syntax, scope.kind, chain)
        if scope.syntax.type == "function_signature":
            scope.record["metadata"]["matlab_declaration_only"] = True
        if scope.kind == "class":
            scope.record["metadata"]["matlab_superclasses"] = superclass_facts(scope.syntax)

    for scope in scopes[1:]:
        if scope.record is None:
            continue
        owner = scope.owner
        while owner is not None and owner.record is None:
            owner = owner.owner
        if owner is None:
            continue
        add_edge(
            owner.record["id"],
            scope.record["id"],
            "method" if scope.kind == "method" and owner.kind == "class" else "contains",
            scope.syntax,
        )

    for caller, target, syntax in _analyze_lexical_calls(file_scope, scopes, source, path):
        add_edge(caller.record["id"], target.record["id"], "calls", syntax)

    return {"nodes": nodes, "edges": edges}


