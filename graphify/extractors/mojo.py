"""Mojo extractor (tree-sitter).

Mojo is a Python-descended language (`def`, `struct`, `trait`, `comptime`),
so two grammars can parse it:

- `tree_sitter_mojo` (dmitry-salin/tree-sitter-mojo, not on PyPI yet) - the
  real Mojo grammar: `struct_declaration`, `trait_declaration`,
  `function_declaration`, `call`/`member_call` nodes. Installed via the
  `mojo` extra in pyproject.toml.
- `tree_sitter_python` (a core dependency, always present) - fallback when
  the Mojo grammar is not installed. `def` functions, `class` types, calls
  and imports still extract; `struct`/`trait` headers become ERROR nodes
  and their members are recovered best-effort by walking through them.

Both grammars predate Mojo's `fn` keyword (most Mojo code today): the
grammar only knows `def`, so `fn` declarations parse as ERROR nodes with no
`function_declaration`. `_normalize_fn` rewrites a line-start `fn name(`
declaration head to `def name(` before parsing; line numbers are preserved
(the extractor only reports lines, never columns), and every text read uses
the normalized source, so names stay consistent.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from graphify.extractors.base import _file_stem, _make_id, _read_source_bytes, _read_text

_TYPE_DECLS = ("struct_declaration", "trait_declaration", "enumlike_declaration",
               "extension_declaration", "class_definition")
_FUNC_DECLS = ("function_declaration", "function_definition")
# Python-grammar fallback reaches Mojo `struct`/`trait` bodies only through
# ERROR wrappers; the walker recurses through every other node type anyway.
_IMPORT_DECLS = ("module_import_statement", "selective_import_statement",
                 "import_statement", "import_from_statement")


def _decl_name(node, source: bytes) -> str | None:
    """Name of a type/function declaration in either grammar's shape.

    Mojo grammar: the name field sits on the header/signature child
    (`struct_header`, `trait_header`, `function_signature`). Python grammar:
    the name field is on the declaration node itself.
    """
    name_node = node.child_by_field_name("name")
    if name_node is None:
        for child in node.children:
            if child.type in ("struct_header", "trait_header",
                              "enumlike_header", "extension_header",
                              "function_signature"):
                name_node = child.child_by_field_name("name")
                if name_node is not None:
                    break
    if name_node is None:
        return None
    return _read_text(name_node, source) or None


def _conformance_names(node, source: bytes) -> list[str]:
    """Type names in a Mojo `conformance` clause: `struct S(Copyable, Movable)`."""
    names: list[str] = []

    def visit(n) -> None:
        if n.type == "conformance":
            for param in n.named_children:
                ident = next((c for c in param.named_children
                              if c.type == "identifier"), None)
                if ident is not None:
                    names.append(_read_text(ident, source))
                else:
                    visit(param)
            return
        for c in n.children:
            visit(c)

    visit(node)
    return [n for n in names if n]


# A `fn` declaration head at line start: `fn name(`, `    fn __init__(out self,`.
# The call-shape lookahead keeps identifiers/strings that merely start a line
# with `fn` from being rewritten.
_FN_DECL_HEAD = re.compile(rb"(?m)^([ \t]*)fn(?=[ \t]+[A-Za-z_][A-Za-z0-9_]*[ \t]*\()")


def _normalize_fn(source: bytes) -> bytes:
    return _FN_DECL_HEAD.sub(rb"\1def", source)


def extract_mojo(path: Path) -> dict:
    """Extract types, functions, imports and calls from a .mojo file."""
    try:
        from tree_sitter import Language, Parser
    except ImportError:
        return {"nodes": [], "edges": [], "error": "tree_sitter not installed"}

    language = None
    try:
        import tree_sitter_mojo as tsmojo  # noqa: PLC0415

        language = Language(tsmojo.language())
    except ImportError:
        try:
            import tree_sitter_python as tspython  # noqa: PLC0415

            language = Language(tspython.language())
        except ImportError:
            return {"nodes": [], "edges": [],
                    "error": "tree_sitter_mojo or tree_sitter_python not installed"}

    try:
        parser = Parser(language)
        source = _normalize_fn(_read_source_bytes(path))
        root = parser.parse(source).root_node
    except Exception as e:  # noqa: BLE001
        return {"nodes": [], "edges": [], "error": str(e)}

    stem = _file_stem(path)
    str_path = str(path)
    nodes: list[dict] = []
    edges: list[dict] = []
    seen_ids: set[str] = set()
    function_bodies: list[tuple[str, Any, str | None]] = []
    # (owner type id or None, function name) -> function id, and owner -> methods.
    funcs: dict[tuple[str | None, str], str] = {}
    methods_by_name: dict[str, set[str]] = {}
    type_ids: dict[str, str] = {}

    def add_node(nid: str, label: str, line: int) -> None:
        if nid not in seen_ids:
            seen_ids.add(nid)
            nodes.append({"id": nid, "label": label, "file_type": "code",
                          "source_file": str_path, "source_location": f"L{line}"})

    def add_edge(src: str, tgt: str, relation: str, line: int,
                 confidence: str = "EXTRACTED", weight: float = 1.0) -> None:
        edges.append({"source": src, "target": tgt, "relation": relation,
                      "confidence": confidence, "source_file": str_path,
                      "source_location": f"L{line}", "weight": weight})

    file_nid = _make_id(str(path))
    add_node(file_nid, path.name, 1)

    def add_import(module_text: str, line: int) -> None:
        module_name = module_text.strip().split(".")[-1].strip()
        if module_name:
            add_edge(file_nid, _make_id(module_name), "imports_from", line)

    def walk(node, owner_nid: str | None = None) -> None:
        t = node.type
        line = node.start_point[0] + 1

        if t in _IMPORT_DECLS:
            module_node = node.child_by_field_name("module")
            if module_node is not None:
                add_import(_read_text(module_node, source), line)
            else:  # `import a.b` (Mojo) / `import a.b` (Python)
                for child in node.named_children:
                    if child.type in ("dotted_identifier", "dotted_name"):
                        add_import(_read_text(child, source), line)
            return

        if t == "decorated_declaration":  # Mojo grammar wraps `@decorator` decls
            decl = node.child_by_field_name("declaration")
            if decl is not None:
                walk(decl, owner_nid)
            return

        if t in _TYPE_DECLS:
            name = _decl_name(node, source)
            if name is None:
                for child in node.children:
                    walk(child, owner_nid)
                return
            type_nid = _make_id(owner_nid, name) if owner_nid else _make_id(stem, name)
            type_ids.setdefault(name, type_nid)
            add_node(type_nid, name, line)
            if owner_nid:
                add_edge(owner_nid, type_nid, "contains", line)
            else:
                add_edge(file_nid, type_nid, "contains", line)
            for conf_name in _conformance_names(node, source):
                # Trait conformances on a struct; refinement on a trait.
                relation = "inherits" if t == "trait_declaration" else "implements"
                add_edge(type_nid, _make_id(conf_name), relation, line)
            body = node.child_by_field_name("body")
            if body is not None:
                for child in body.children:
                    walk(child, type_nid)
            return

        if t in _FUNC_DECLS:
            name = _decl_name(node, source)
            if name is None:
                return
            if owner_nid:
                func_nid = _make_id(owner_nid, name)
                add_node(func_nid, f".{name}()", line)
                add_edge(owner_nid, func_nid, "method", line)
            else:
                func_nid = _make_id(stem, name)
                add_node(func_nid, f"{name}()", line)
                add_edge(file_nid, func_nid, "contains", line)
            funcs.setdefault((owner_nid, name), func_nid)
            if owner_nid:
                methods_by_name.setdefault(name, set()).add(func_nid)
            body = node.child_by_field_name("body")
            if body is not None:
                function_bodies.append((func_nid, body, owner_nid))
            return

        for child in node.children:
            walk(child, owner_nid)

    walk(root)

    seen_call_pairs: set[tuple[str, str]] = set()
    raw_calls: list[dict] = []

    def record_call(caller_nid: str, callee: str, is_member: bool,
                    line: int, owner_nid: str | None, receiver: str | None) -> None:
        tgt: str | None = None
        inferred = False
        if is_member:
            if receiver in ("self", "Self") and owner_nid:
                tgt = funcs.get((owner_nid, callee))
            elif receiver is not None and receiver in type_ids:
                tgt = funcs.get((type_ids[receiver], callee))
            else:
                candidates = methods_by_name.get(callee, set())
                if len(candidates) == 1:
                    tgt = next(iter(candidates))
                    inferred = True
        else:
            tgt = funcs.get((None, callee)) or type_ids.get(callee)
        if tgt and tgt != caller_nid:
            pair = (caller_nid, tgt)
            if pair not in seen_call_pairs:
                seen_call_pairs.add(pair)
                add_edge(caller_nid, tgt, "calls", line,
                         confidence="INFERRED" if inferred else "EXTRACTED",
                         weight=0.75 if inferred else 1.0)
        elif callee:
            raw_calls.append({
                "caller_nid": caller_nid,
                "callee": callee,
                "is_member_call": is_member,
                "source_file": str_path,
                "source_location": f"L{line}",
            })

    def walk_calls(node, caller_nid: str, owner_nid: str | None) -> None:
        t = node.type
        if t in _FUNC_DECLS:
            return  # nested bodies are walked as their own function_bodies entry
        line = node.start_point[0] + 1
        if t == "call":
            fn = node.child_by_field_name("function")
            if fn is not None and fn.type == "identifier":
                record_call(caller_nid, _read_text(fn, source), False,
                            line, owner_nid, None)
        elif t == "member_call":
            # Mojo grammar: `p.dist_sq()` is member_access(value: p,
            # member: member_call(function: dist_sq)). The member_call node
            # itself does not carry the receiver, so resolve via its parent.
            fn = node.child_by_field_name("function")
            receiver = None
            parent = node.parent
            if parent is not None and parent.type == "member_access":
                value = parent.child_by_field_name("value")
                if value is not None:
                    receiver = _read_text(value, source)
            if fn is not None and fn.type == "identifier":
                record_call(caller_nid, _read_text(fn, source), True,
                            line, owner_nid, receiver)
        elif t == "attribute" and node.parent is not None and node.parent.type == "call":
            # Python grammar fallback: `call(function: attribute(...))`.
            value = node.child_by_field_name("object")
            attr = node.child_by_field_name("attribute")
            if attr is not None:
                record_call(caller_nid, _read_text(attr, source), True, line,
                            owner_nid,
                            _read_text(value, source) if value is not None else None)
        for child in node.children:
            walk_calls(child, caller_nid, owner_nid)

    for caller_nid, body, owner_nid in function_bodies:
        walk_calls(body, caller_nid, owner_nid)

    clean_edges = [e for e in edges if e["source"] in seen_ids and
                   (e["target"] in seen_ids or e["relation"] == "imports_from")]
    return {"nodes": nodes, "edges": clean_edges, "raw_calls": raw_calls}
