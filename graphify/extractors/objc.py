"""objc — moved verbatim from graphify/extract.py."""
from __future__ import annotations

from graphify.extractors.base import _file_stem, _make_id, _read_source_bytes, _read_text
from graphify.extractors.engine import (
    _cpp_declarator_name,
    _semantic_reference_edge,
    _underscore_salted_nid,
)
from graphify.extractors.resolution import _resolve_c_include_path
from graphify.security import sanitize_metadata
from pathlib import Path
from typing import Any
import re

# A category stem splits only when both halves look like plain ObjC identifiers, so
# `C++Bridge.h` and `Foo+.h` are left intact.
_OBJC_STEM_PART = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

# Header routing and member extraction must agree on annotations between the closing brace and semicolon.
# API_AVAILABLE can contain a comma-separated list of platform versions, e.g. ios(13.0), macos(10.15).
_ENUM_PLATFORM_VERSION = rb"[a-zA-Z_]\w*\s*\(\s*\d+(?:\.\d+)*\s*\)"
_OBJC_ENUM_TRAILER_RE = re.compile(
    rb"\}(?:\s*(?:"
    rb"API_AVAILABLE\s*\(\s*" + _ENUM_PLATFORM_VERSION + rb"(?:\s*,\s*" + _ENUM_PLATFORM_VERSION + rb")*\s*\)"
    rb"|NS_SWIFT_NAME\s*\(\s*[a-zA-Z_]\w*(?:\.[a-zA-Z_]\w*)*\s*\)"
    rb"))*\s*;"
)

# Declaration markers, matching what the generic engine puts on every other
# language's definitions (#2438): `_callable` says "a real callable, not a
# same-named data symbol", and `_callable_class` narrows that to a type, which is
# callable only through a constructor. Passes that index declarations gate on
# these, so a node without them is invisible to them.
_CALLABLE = ("_callable",)
_CALLABLE_CLASS = ("_callable", "_callable_class")

# Preprocessor conditional branches: the parser sees every branch, but only one
# is compiled, so a reference inside one is not a certain source-backed fact.
_PREPROC_CONDITIONAL_TYPES = frozenset({
    "preproc_if", "preproc_ifdef", "preproc_else", "preproc_elif", "preproc_elifdef",
})


def _preproc_identifier_text(node, source: bytes) -> str | None:
    ident = next((c for c in node.children if c.type == "identifier"), None)
    if ident is None:
        return None
    return source[ident.start_byte:ident.end_byte].decode("utf-8", errors="replace")


def _is_include_guard(node, source: bytes) -> bool:
    """True when *node* is a whole-file include guard, not a conditional branch.

    A guard is a top-level ``#ifndef NAME`` / ``#if !defined(NAME)`` that
    wraps the file body (only comments, includes and directives may sit
    outside it) and opens with ``#define NAME`` for the same name. A header
    wrapped in one is compiled unconditionally when included, so its
    declarations are not conditional. ``#ifdef NAME`` is never a guard: a
    matching ``#define NAME`` inside it does not make the body unconditional.
    """
    if node.type not in ("preproc_ifdef", "preproc_if"):
        return False
    parent = node.parent
    if parent is None or parent.type != "translation_unit":
        return False
    for sibling in parent.children:
        if sibling == node or sibling.type in ("comment", "preproc_include", "preproc_call"):
            continue
        return False
    if node.type == "preproc_ifdef":
        directive = node.children[0].type if node.children else ""
        if directive != "#ifndef":
            return False
        guard_name = _preproc_identifier_text(node, source)
    else:
        cond = next((c for c in node.children if c.type == "unary_expression"), None)
        if cond is None or not any(c.type == "!" for c in cond.children):
            return False
        defined = next((c for c in cond.children if c.type == "preproc_defined"), None)
        if defined is None:
            return False
        guard_name = _preproc_identifier_text(defined, source)
    if not guard_name:
        return False
    for child in node.children:
        if not child.is_named or child.type in (
            "identifier", "unary_expression", "preproc_defined", "preproc_include",
            "preproc_call", "comment",
        ):
            continue
        if child.type == "preproc_def":
            return _preproc_identifier_text(child, source) == guard_name
        return False
    return False


def _inside_preproc_conditional(node, source: bytes) -> bool:
    """True when *node* sits inside a preprocessor conditional branch.

    A whole-file include guard is not a branch: it wraps the entire file and is
    compiled unconditionally when the header is included.
    """
    parent = node.parent
    while parent is not None:
        if parent.type in _PREPROC_CONDITIONAL_TYPES and not _is_include_guard(parent, source):
            return True
        parent = parent.parent
    return False


def _objc_enum_text(data: bytes) -> bytes:
    """Splice lines and strip comments for matching only. Keep the parser's source bytes intact."""
    text = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    text = text.replace(b"\\\n", b"")
    # A bounded sample may end inside a comment. Consume that suffix once
    # instead of searching for a missing terminator from each later opener.
    return re.sub(rb"/\*.*?(?:\*/|\Z)|//[^\n]*", b" ", text, flags=re.DOTALL)


def _objc_category_base_stem(stem: str) -> str:
    """Strip an ObjC category/extension suffix from a file stem (``Foo+Cat`` -> ``Foo``).

    A category (``@interface Foo (Cat)``) or class extension (``@interface Foo ()``)
    declares members of an EXISTING class, so its class node must key to the same id
    as ``Foo.h``'s ``@interface Foo`` instead of minting a second class node (#1556).
    Only the final path segment is considered, and only a well-formed
    ``Name+Suffix`` pair is split.

    Mirrors ``_decldef_class_stem``, which already compares sibling header/impl files
    by the stem before ``+``.
    """
    head, sep, tail = stem.rpartition("/")
    base, plus, suffix = tail.partition("+")
    if not plus or not _OBJC_STEM_PART.fullmatch(base) or not _OBJC_STEM_PART.fullmatch(suffix):
        return stem
    return f"{head}{sep}{base}"


def _objc_is_category(node) -> bool:
    """True for ``@interface/@implementation Foo (Cat)`` and ``Foo ()``.

    The grammar emits the parentheses as anonymous children only for a category or
    class extension; a generic class (``@interface Box<T>``) uses
    ``parameterized_arguments`` instead, so it is not matched.
    """
    return any(c.type == "(" for c in node.children)


def _objc_local_var_types(body_node, source: bytes, table: dict[str, str]) -> dict[Any, tuple[str, str]]:
    """Collect ``var -> ClassName`` from ObjC local declarations (``Foo *f = ...;``)
    in a method body, for receiver typing in the cross-file message-send pass
    (#1556). Only a capitalized ``type_identifier`` with a single named declarator
    is recorded; a built-in/lower-cased type or an un-nameable declarator is skipped
    (precision over recall). Keep the declaration sites of capitalized locals
    so a variable can shadow a class only inside its own scope.
    """
    declarations = {}
    stack = [body_node]
    while stack:
        n = stack.pop()
        if n.type == "method_definition" and n is not body_node:
            continue
        if n.type == "declaration":
            type_node = n.child_by_field_name("type")
            if type_node is None:
                for c in n.children:
                    if c.type == "type_identifier":
                        type_node = c
                        break
            if type_node is not None and type_node.type == "type_identifier":
                type_name = _read_text(type_node, source).strip()
                declarators = [
                    c for c in n.children
                    if c.type in ("identifier", "pointer_declarator", "init_declarator")
                ]
                if type_name and type_name[:1].isupper() and len(declarators) == 1:
                    var = _cpp_declarator_name(declarators[0], source)
                    if var:
                        table.setdefault(var, type_name)
                        if var[:1].isupper():
                            declarations[n] = (var, type_name)
        for c in n.children:
            stack.append(c)
    return declarations

def extract_objc(path: Path) -> dict:
    """Extract interfaces, implementations, protocols, methods, and imports from .m/.mm/.h files."""
    try:
        import tree_sitter_objc as tsobjc
        from tree_sitter import Language, Parser
    except ImportError:
        return {"nodes": [], "edges": [], "error": "tree_sitter_objc not installed"}

    try:
        language = Language(tsobjc.language())
        parser = Parser(language)
        source = _read_source_bytes(path)
        # A directive in a CR-only source file otherwise consumes the entire file.
        if b"\r" in source and b"\n" not in source:
            source = source.replace(b"\r", b"\n")
        # tree-sitter-objc cannot expand these argument-less annotation macros (no
        # trailing ';'), and their presence before @interface makes the parser fail to
        # emit a class_interface node (#1475). Blank them to equal-length spaces so byte
        # offsets / line numbers are preserved and the interface parses.
        _OBJC_BLANK_MACROS = (b"NS_ASSUME_NONNULL_BEGIN", b"NS_ASSUME_NONNULL_END")
        for _m in _OBJC_BLANK_MACROS:
            source = source.replace(_m, b" " * len(_m))
        tree = parser.parse(source)
        root = tree.root_node
    except Exception as e:
        return {"nodes": [], "edges": [], "error": str(e)}

    stem = _file_stem(path)
    str_path = str(path)
    nodes: list[dict] = []
    edges: list[dict] = []
    seen_ids: set[str] = set()
    method_bodies: list[tuple[str, Any, str]] = []
    selectors: dict[tuple[str, str, tuple[str, ...], int], str] = {}
    # #1556: unresolved message sends saved for the cross-file ObjC resolver, plus a
    # per-file `var -> ClassName` table from `Foo *f = ...;` local declarations.
    raw_calls: list[dict] = []
    objc_type_table: dict[str, str] = {}
    # #1556: per-CLASS `field -> ClassName` tables from `@property Bar *bar;` and
    # ivar `Bar *_bar;` declarations, keyed by the class nid the .h/.m pair share
    # (preserved by _merge_decl_def_classes), so the cross-file resolver can type a
    # `[self.bar doIt]` / `[_bar doIt]` receiver. A conflicting redeclaration of the
    # same (class, field) tombstones the entry (None) — drop, don't guess.
    objc_field_types: dict[str, dict[str, str | None]] = {}
    # #6304: complete same-file protocol definitions an `@protocol(Name)`
    # literal may reference. Keyed by node id so a class/protocol name
    # collision, a duplicate declaration, or a conditional declaration all
    # fail closed instead of binding to an ambiguous identity.
    protocol_defs: dict[str, str] = {}
    protocol_nids: set[str] = set()
    ambiguous_protocol_nids: set[str] = set()
    class_nids: set[str] = set()
    other_type_nids: set[str] = set()
    container_base_ids: dict[str, str] = {}

    def add_node(nid: str, label: str, line: int, markers: tuple[str, ...] = (),
                 extra: dict | None = None) -> None:
        if nid not in seen_ids:
            seen_ids.add(nid)
            node = {"id": nid, "label": label, "file_type": "code",
                    "source_file": str_path, "source_location": f"L{line}"}
            for marker in markers:
                node[marker] = True
            if extra:
                node.update(extra)
            nodes.append(node)

    def add_edge(src: str, tgt: str, relation: str, line: int,
                 confidence: str = "EXTRACTED", weight: float = 1.0,
                 context: str | None = None,
                 metadata: dict | None = None) -> None:
        edge = {"source": src, "target": tgt, "relation": relation,
                "confidence": confidence, "source_file": str_path,
                "source_location": f"L{line}", "weight": weight}
        if context:
            edge["context"] = context
        if metadata:
            edge["metadata"] = metadata
        edges.append(edge)

    file_nid = _make_id(str(path))
    add_node(file_nid, path.name, 1)

    def _read(node) -> str:
        return source[node.start_byte:node.end_byte].decode("utf-8", errors="replace")

    def _get_name(node, field: str) -> str | None:
        n = node.child_by_field_name(field)
        return _read(n) if n else None

    def _protocol_literal_name(node) -> str | None:
        """Return the protocol name in an `@protocol(Name)` expression, else None."""
        if node.type != "at_expression":
            return None
        call = next((c for c in node.children if c.type == "call_expression"), None)
        if call is None:
            return None
        callee = next((c for c in call.children if c.type == "identifier"), None)
        if callee is None or _read(callee) != "protocol":
            return None
        args = next((c for c in call.children if c.type == "argument_list"), None)
        if args is None:
            return None
        named = [c for c in args.named_children if c.type != "comment"]
        if len(named) != 1 or named[0].type != "identifier":
            return None
        return _read(named[0])

    def _is_instance_pointer(method_type, class_name: str) -> bool:
        """Match one pointer to this class, ignoring Objective-C parameter qualifiers."""
        typ = next((c for c in method_type.named_children if c.type == "type_name"), None)
        if typ is None or method_type.has_error:
            return False
        parts = [
            c for c in typ.named_children
            if c.type not in ("type_qualifier", "protocol_qualifier", "comment")
        ]
        # The grammar can parse these leading nullability specifiers as type identifiers.
        if len(parts) == 3 and _read(parts[0]) in ("nonnull", "null_unspecified"):
            parts = parts[1:]
        return (
            len(parts) == 2
            and parts[0].type == "type_identifier" and _read(parts[0]) == class_name
            and parts[1].type == "abstract_pointer_declarator"
            and parts[1].child_by_field_name("declarator") is None
        )

    def _type_identifiers(node):
        """Yield every type_identifier under a property's type node, descending
        through generic_specifier/type_name so NSArray<Product *> yields both
        NSArray and the element type Product (the generic case was invisible
        because the type was wrapped in a generic_specifier, not a bare
        type_identifier child) (#1475)."""
        if node.type == "type_identifier":
            yield node
            return
        for c in node.children:
            yield from _type_identifiers(c)

    def ensure_named_node(name: str, line: int) -> str:
        nid = _make_id(stem, name)
        if nid in seen_ids:
            return nid
        nid = _make_id(name)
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

    def _field_decl_entry(sd) -> tuple[str, str] | None:
        """``(field, TypeName)`` from a property/ivar ``struct_declaration``, else None.

        Precision gates (#1556): the type must be a BARE capitalized
        ``type_identifier`` DIRECTLY under the struct_declaration — a
        ``generic_specifier`` (``NSArray<Bar *>``) or ``typedefed_specifier``
        (``id<P>``) wraps its type_identifier, so both are naturally excluded and
        never type a receiver — and there must be exactly one ``struct_declarator``
        whose name unwraps via the C++ declarator unwrapper (identical grammar).
        """
        type_ids = [s for s in sd.children if s.type == "type_identifier"]
        declarators = [s for s in sd.children if s.type == "struct_declarator"]
        if len(type_ids) != 1 or len(declarators) != 1:
            return None
        type_name = _read(type_ids[0]).strip()
        if not type_name or not type_name[:1].isupper():
            return None
        # struct_declarator wraps ONE pointer_declarator (`*bar`) or identifier
        # (`bar`); anything else (bitfields, arrays) has more children -> bail.
        inner = declarators[0].children
        if len(inner) != 1:
            return None
        field = _cpp_declarator_name(inner[0], source)
        if not field:
            return None
        return field, type_name

    def _record_field_type(cls_nid: str, field: str, type_name: str) -> None:
        table = objc_field_types.setdefault(cls_nid, {})
        if field in table:
            if table[field] != type_name:
                table[field] = None  # conflicting redeclaration -> drop, don't guess
        else:
            table[field] = type_name

    def _collect_instance_variables(ivars_node, cls_nid: str) -> None:
        """Record field types from an ``instance_variables`` block (``{ Bar *_b; }``)
        under an @interface or @implementation. No nodes/edges are emitted here;
        the table only feeds receiver typing in the cross-file resolver (#1556).
        """
        for iv in ivars_node.children:
            if iv.type != "instance_variable":
                continue
            for sd in iv.children:
                if sd.type == "struct_declaration":
                    entry = _field_decl_entry(sd)
                    if entry is not None:
                        _record_field_type(cls_nid, *entry)

    def _emit_enum(enum_spec, name: str, line: int,
                   mapped_members: list[tuple[str, int]] | None = None) -> None:
        """Emit a C-style enum type node plus a node + `case_of` edge per
        enumerator, mirroring how every other language with enums models them
        (Java #1719, C++ #3939, Swift). Objective-C is an object-oriented
        extractor that already emits @interface/@protocol types, but plain
        `enum`/`typedef enum` definitions were dropped entirely.
        """
        enum_nid = _make_id(stem, name)
        other_type_nids.add(enum_nid)
        add_node(enum_nid, name, line)
        add_edge(file_nid, enum_nid, "contains", line)
        if mapped_members is None:
            body = next((c for c in enum_spec.children if c.type == "enumerator_list"), None)
            if body is None:
                return
            mapped_members = []
            for member in body.children:
                if member.type != "enumerator":
                    continue
                mname = next((_read(c) for c in member.children if c.type == "identifier"), None)
                if mname:
                    mapped_members.append((mname, member.start_point[0] + 1))
        for mname, m_line in mapped_members:
            member_nid = _make_id(enum_nid, mname)
            add_node(member_nid, mname, m_line)
            add_edge(enum_nid, member_nid, "case_of", m_line)

    def _macro_enum_members() -> list[tuple[str, int, list[tuple[str, int]]]]:
        """Validate selected typedef macros without changing the original parse tree.

        The Objective-C grammar does not expose these bodies as enum_specifiers.
        Its macro header still has structural fields and tokens; use those to
        select a declaration, then parse only its brace-delimited body
        as a standalone enum. Every member must map back to the same source bytes.
        """
        def descendants(node, kind: str):
            if node.type == kind:
                yield node
            for child in node.children:
                yield from descendants(child, kind)

        def leaves(node):
            if node.type == "comment":
                return
            if not node.children:
                yield node
            else:
                for child in node.children:
                    yield from leaves(child)

        source_leaves = list(leaves(root))
        accepted = []
        for macro in descendants(root, "macro_type_specifier"):
            macro_name = macro.child_by_field_name("name")
            if macro_name is None or _read(macro_name) not in (
                "NS_ENUM", "NS_OPTIONS", "NS_CLOSED_ENUM"
            ):
                continue

            # The closest preceding structural token in an enclosing node must
            # be typedef. This excludes bare macro uses and text in definitions.
            ancestor = macro.parent
            while ancestor is not None:
                preceding = [token for token in leaves(ancestor)
                             if token.end_byte <= macro.start_byte]
                if preceding and preceding[-1].type == "typedef":
                    break
                ancestor = ancestor.parent
            if ancestor is None:
                continue

            tokens = list(leaves(macro))
            opens = [token for token in tokens if token.type == "("]
            closes = [token for token in tokens if token.type == ")"]
            commas = [token for token in tokens if token.type == ","]
            if len(opens) != 1 or len(closes) != 1 or len(commas) != 1:
                continue
            opening, closing, comma = opens[0], closes[0], commas[0]
            if not (opening.end_byte <= comma.start_byte < comma.end_byte <= closing.start_byte):
                continue
            underlying = [node for node in descendants(macro, "type_descriptor")
                          if opening.end_byte <= node.start_byte
                          and node.end_byte <= comma.start_byte]
            outer_types = [node for node in underlying if not any(
                other is not node and other.start_byte <= node.start_byte
                and node.end_byte <= other.end_byte for other in underlying
            )]
            names = [token for token in tokens
                     if comma.end_byte <= token.start_byte < closing.start_byte
                     and token.is_named]
            if len(outer_types) != 1 or len(names) != 1 or names[0].type not in (
                "identifier", "type_identifier"
            ):
                continue
            # Valid headers also have grammar ERROR wrappers. Check complete
            # argument spans rather than ignoring extra tokens inside them.
            underlying_type = outer_types[0]
            if any(token.is_missing for token in tokens) or any(
                opening.end_byte <= token.start_byte < comma.start_byte
                and not (underlying_type.start_byte <= token.start_byte
                         and token.end_byte <= underlying_type.end_byte)
                or comma.end_byte <= token.start_byte < closing.start_byte
                and not (names[0].start_byte <= token.start_byte
                         and token.end_byte <= names[0].end_byte)
                for token in tokens
            ):
                continue

            following = [token for token in source_leaves
                         if token.start_byte >= macro.end_byte]
            if not following or following[0].type != "{":
                continue
            open_brace = following[0]
            depth = 0
            close_brace = None
            for token in following:
                if token.type == "{":
                    depth += 1
                elif token.type == "}":
                    depth -= 1
                    if depth == 0:
                        close_brace = token
                        break
                if depth < 0:
                    break
            if close_brace is None:
                continue
            # Between two annotations the grammar can insert a missing semicolon.
            end = next((t.end_byte for t in following
                        if t.start_byte >= close_brace.end_byte and t.type == ";" and not t.is_missing), None)
            if end is None:
                continue
            trailer = _objc_enum_text(source[close_brace.start_byte:end])
            if not _OBJC_ENUM_TRAILER_RE.fullmatch(trailer):
                continue

            name_bytes = source[names[0].start_byte:names[0].end_byte]
            body_bytes = source[open_brace.start_byte:close_brace.end_byte]
            prefix = b"enum " + name_bytes + b" "
            fragment = prefix + body_bytes + b";"
            fragment_root = parser.parse(fragment).root_node
            if fragment_root.has_error and b"__attribute__" in fragment:
                # The grammar splits "Name __attribute__((...)) = value" into
                # an enumerator, a valid attribute and an error at the assignment.
                # Mask just that attribute, preserving byte offsets and lines, then
                # require the entire enum to pass the same checks as a plain body.
                masked = bytearray(fragment)
                for attr in descendants(fragment_root, "attribute_specifier"):
                    prev = attr.prev_named_sibling
                    if (attr.has_error or attr.parent is None or attr.parent.type != "enumerator_list"
                            or prev is None or prev.type != "enumerator"
                            or prev.child_by_field_name("value") is not None
                            or not fragment[attr.end_byte:].lstrip().startswith(b"=")):
                        continue
                    span = slice(attr.start_byte, attr.end_byte)
                    masked[span] = re.sub(rb"[^\r\n]", b" ", fragment[span])
                if masked != fragment:
                    fragment_root = parser.parse(bytes(masked)).root_node
            enum_specs = list(descendants(fragment_root, "enum_specifier"))
            if fragment_root.has_error or len(enum_specs) != 1:
                continue
            enum_spec = enum_specs[0]
            enum_name = enum_spec.child_by_field_name("name")
            body = enum_spec.child_by_field_name("body")
            if (enum_name is None or fragment[enum_name.start_byte:enum_name.end_byte] != name_bytes
                    or enum_spec.has_error or body is None or body.type != "enumerator_list"
                    or body.has_error or body.start_byte != len(prefix)
                    or body.end_byte != len(prefix) + len(body_bytes)):
                continue
            # Conditional members need preprocessor handling. Do not emit a
            # partial enum when a clean body contains unsupported child nodes.
            if any(child.type not in {"{", "}", ",", "comment", "enumerator", "attribute_specifier"}
                   for child in body.children):
                continue

            members: list[tuple[str, int]] = []
            previous_member_end = None
            for member in body.children:
                if member.type != "enumerator":
                    continue
                # This grammar can accept `Bad Other` as two clean enumerators.
                # Require the separator token before every later member.
                if previous_member_end is not None and not any(
                    token.type == "," and previous_member_end <= token.start_byte < member.start_byte
                    for token in body.children
                ):
                    break
                identifier = member.child_by_field_name("name")
                if identifier is None:
                    identifier = next((c for c in member.children if c.type == "identifier"), None)
                if identifier is None or member.has_error or identifier.start_byte < body.start_byte:
                    break
                original_start = open_brace.start_byte + identifier.start_byte - body.start_byte
                original_end = open_brace.start_byte + identifier.end_byte - body.start_byte
                name = fragment[identifier.start_byte:identifier.end_byte]
                if original_end > close_brace.end_byte or source[original_start:original_end] != name:
                    break
                line = open_brace.start_point[0] + identifier.start_point[0] - body.start_point[0] + 1
                members.append((name.decode("utf-8", errors="replace"), line))
                previous_member_end = member.end_byte
            else:
                accepted.append((_read(names[0]), macro.start_point[0] + 1, members))
        return accepted

    macro_enums = _macro_enum_members()

    # A protocol and a class with the same name may share one file (e.g. a
    # header declaring both, or a .m with @protocol + @implementation). They are
    # distinct entities, so the class container gets a salted id when its plain
    # id collides with a protocol declared in the same file; the merge pass
    # folds the salted class node back with its sibling files via the recorded
    # base id.
    protocol_container_ids: set[str] = set()
    class_container_ids: set[str] = set()

    def _scan_container_ids(node) -> None:
        t = node.type
        if t == "class_interface":
            identifiers = [c for c in node.children if c.type == "identifier"]
            if identifiers:
                cls_stem = _objc_category_base_stem(stem) if _objc_is_category(node) else stem
                class_container_ids.add(_make_id(cls_stem, _read(identifiers[0])))
        elif t == "class_implementation":
            name = next((_read(c) for c in node.children if c.type == "identifier"), None)
            if name:
                impl_stem = _objc_category_base_stem(stem) if _objc_is_category(node) else stem
                class_container_ids.add(_make_id(impl_stem, name))
        elif t == "protocol_declaration":
            name = next((_read(c) for c in node.children if c.type == "identifier"), None)
            if name:
                protocol_container_ids.add(_make_id(stem, name))
        for child in node.children:
            _scan_container_ids(child)

    _scan_container_ids(root)
    colliding_class_ids = protocol_container_ids & class_container_ids

    # make_id casefolds and strips leading/trailing underscores, and a method's id
    # was minted as plain _make_id(container, name) with no collision check, unlike
    # every other object-oriented extractor (#3302, #4415, #5058, #5151, #5380). Two
    # methods of one @interface/@implementation/@protocol differing only by a leading
    # underscore or by case, such as -setup and -_setup (a common ObjC convention for
    # a public method and its private helper), minted one node id; the second
    # declaration overwrote the first, and its own calls were credited to the
    # survivor instead.
    #
    # Pre scan every container's direct method/selector names, grouped by the id
    # each name would fold to (one level down from the container, the same shape
    # _make_id(stem, name) groups file level declarations by elsewhere), so a
    # collision within one container's method set is told apart from an unrelated
    # collision in a different container that happens to share a selector name.
    method_name_groups: dict[str, set[str]] = {}

    def _scan_method_groups(node, container_nid: str | None = None) -> None:
        t = node.type
        if t == "class_interface":
            identifiers = [c for c in node.children if c.type == "identifier"]
            if not identifiers:
                for child in node.children:
                    _scan_method_groups(child, container_nid)
                return
            name = _read(identifiers[0])
            cls_stem = _objc_category_base_stem(stem) if _objc_is_category(node) else stem
            container_nid = _make_id(cls_stem, name)
            if container_nid in colliding_class_ids:
                container_nid = _make_id(cls_stem, name, "class")
        elif t == "class_implementation":
            name = next((_read(c) for c in node.children if c.type == "identifier"), None)
            if not name:
                for child in node.children:
                    _scan_method_groups(child, container_nid)
                return
            impl_stem = _objc_category_base_stem(stem) if _objc_is_category(node) else stem
            container_nid = _make_id(impl_stem, name)
            if container_nid in colliding_class_ids:
                container_nid = _make_id(impl_stem, name, "class")
        elif t == "protocol_declaration":
            name = next((_read(c) for c in node.children if c.type == "identifier"), None)
            if name:
                container_nid = _make_id(stem, name)
        elif t in ("method_declaration", "method_definition"):
            if container_nid is not None:
                parts = [_read(c) for c in node.children if c.type == "identifier"]
                method_name = "".join(parts) if parts else None
                if method_name:
                    key = _make_id(container_nid, method_name)
                    method_name_groups.setdefault(key, set()).add(method_name)
            return
        for child in node.children:
            _scan_method_groups(child, container_nid)

    _scan_method_groups(root)

    def walk(node, parent_nid: str | None = None,
             container_kind: str | None = None) -> None:
        t = node.type
        line = node.start_point[0] + 1

        if t == "preproc_include":
            # #import <Foundation/Foundation.h> or #import "MyClass.h"
            for child in node.children:
                if child.type == "system_lib_string":
                    raw = _read(child).strip("<>")
                    module = raw.split("/")[-1].replace(".h", "")
                    if module:
                        tgt_nid = _make_id(module)
                        add_edge(file_nid, tgt_nid, "imports", line, context="import")
                elif child.type == "string_literal":
                    # recurse into string_literal to find string_content
                    for sub in child.children:
                        if sub.type == "string_content":
                            raw = _read(sub)
                            # Resolve the quoted include to a real file so the target id
                            # matches the (possibly disambiguated) node id _make_id gives
                            # that file; the bare-stem id never survives
                            # _disambiguate_colliding_node_ids when a .h/.m pair exists,
                            # so the edge dangled and was dropped (#1475).
                            resolved = _resolve_c_include_path(raw, str_path)
                            if resolved is not None:
                                add_edge(file_nid, _make_id(str(resolved)), "imports", line, context="import")
                            else:
                                module = raw.split("/")[-1].replace(".h", "")
                                if module:
                                    add_edge(
                                        file_nid,
                                        _make_id(module),
                                        "imports",
                                        line,
                                        context="import",
                                        metadata=sanitize_metadata({
                                            "raw_include": raw,
                                            "include_kind": "quoted",
                                        }),
                                    )
            return

        if t == "module_import":
            # @import Foundation;  /  @import Foundation.NSString;
            path_node = node.child_by_field_name("path")
            if path_node is not None:
                module = _read(path_node).split(".")[0].strip()
                if module:
                    add_edge(file_nid, _make_id(module), "imports", line, context="import")
            return

        if t == "class_interface":
            # @interface ClassName : SuperClass <Protocols>
            # children: @interface, identifier(name), ':', identifier(super), parameterized_arguments, ...
            identifiers = [c for c in node.children if c.type == "identifier"]
            if not identifiers:
                for child in node.children:
                    walk(child, parent_nid, container_kind)
                return
            name = _read(identifiers[0])
            # A category / class extension extends an existing class, so key its
            # class node off the BASE stem (`Foo+Cat.h` -> `Foo`). Without this,
            # `Foo+Cat.h` minted a SECOND node labelled `Foo`, which made every
            # `[Foo ...]` receiver ambiguous and tripped the resolver's
            # single-definition god-node guard — destroying edges the same corpus
            # produced fine when the members lived in `Foo.h` (#1556).
            cls_stem = _objc_category_base_stem(stem) if _objc_is_category(node) else stem
            cls_nid = _make_id(cls_stem, name)
            base_cls_nid = cls_nid
            if cls_nid in colliding_class_ids:
                cls_nid = _make_id(cls_stem, name, "class")
                container_base_ids[cls_nid] = base_cls_nid
            class_nids.add(base_cls_nid)
            add_node(cls_nid, name, line, _CALLABLE_CLASS,
                     extra={"_objc_class_base_id": base_cls_nid} if cls_nid != base_cls_nid else None)
            add_edge(file_nid, cls_nid, "contains", line)
            # superclass is second identifier after ':'
            colon_seen = False
            for child in node.children:
                if child.type == ":":
                    colon_seen = True
                elif colon_seen and child.type == "identifier":
                    super_nid = ensure_named_node(_read(child), line)
                    add_edge(cls_nid, super_nid, "inherits", line)
                    colon_seen = False
                elif child.type == "parameterized_arguments":
                    # protocols adopted: @interface Foo : Bar <Proto1, Proto2>
                    for sub in child.children:
                        if sub.type == "type_name":
                            for s in sub.children:
                                if s.type == "type_identifier":
                                    proto_nid = ensure_named_node(_read(s), line)
                                    add_edge(cls_nid, proto_nid, "implements", line)
                elif child.type == "property_declaration":
                    prop_line = child.start_point[0] + 1
                    for sub in child.children:
                        if sub.type == "struct_declaration":
                            # The type is either a direct type_identifier
                            # (NSString *x) or wrapped in a generic_specifier
                            # (NSArray<Product *> *xs). Walk every type name in the
                            # type portion, skipping the declarator (the *field
                            # name), so generic collections are no longer invisible.
                            seen_types: set[str] = set()
                            for s in sub.children:
                                if s.type in ("struct_declarator", ";"):
                                    continue
                                for ti in _type_identifiers(s):
                                    tname = _read(ti)
                                    if tname in seen_types:
                                        continue
                                    seen_types.add(tname)
                                    type_nid = ensure_named_node(tname, prop_line)
                                    edges.append(_semantic_reference_edge(
                                        cls_nid, type_nid, "field", str_path, prop_line))
                            # #1556: a bare capitalized property type also types the
                            # `[self.field msg]` receiver in the cross-file resolver.
                            entry = _field_decl_entry(sub)
                            if entry is not None:
                                _record_field_type(cls_nid, *entry)
                elif child.type == "instance_variables":
                    _collect_instance_variables(child, cls_nid)
                elif child.type == "method_declaration":
                    walk(child, cls_nid, "class")
            return

        if t == "class_implementation":
            # @implementation ClassName
            name = None
            for child in node.children:
                if child.type == "identifier":
                    name = _read(child)
                    break
            if not name:
                for child in node.children:
                    walk(child, parent_nid, container_kind)
                return
            impl_stem = _objc_category_base_stem(stem) if _objc_is_category(node) else stem
            impl_nid = _make_id(impl_stem, name)
            base_impl_nid = impl_nid
            if impl_nid in colliding_class_ids:
                impl_nid = _make_id(impl_stem, name, "class")
                container_base_ids[impl_nid] = base_impl_nid
            class_nids.add(base_impl_nid)
            if impl_nid not in seen_ids:
                add_node(impl_nid, name, line, _CALLABLE_CLASS,
                         extra={"_objc_class_base_id": base_impl_nid} if impl_nid != base_impl_nid else None)
                add_edge(file_nid, impl_nid, "contains", line)
            for child in node.children:
                if child.type == "instance_variables":
                    _collect_instance_variables(child, impl_nid)
                elif child.type == "implementation_definition":
                    for sub in child.children:
                        walk(sub, impl_nid, "class")
            return

        if t == "protocol_declaration":
            name = None
            for child in node.children:
                if child.type == "identifier":
                    name = _read(child)
                    break
            if name:
                proto_nid = _make_id(stem, name)
                if _inside_preproc_conditional(node, source):
                    ambiguous_protocol_nids.add(proto_nid)
                elif proto_nid in protocol_nids:
                    ambiguous_protocol_nids.add(proto_nid)
                else:
                    protocol_nids.add(proto_nid)
                    protocol_defs[name] = proto_nid
                # A protocol is a type declaration like any other interface, and
                # the engine marks a Java/C# interface the same way.
                add_node(proto_nid, f"<{name}>", line, _CALLABLE_CLASS)
                add_edge(file_nid, proto_nid, "contains", line)
                # Adopted protocols: `@protocol Derived <Base, Other>`. These
                # nest under a protocol_reference_list node (distinct from the
                # parameterized_arguments node used by @interface adoption), so
                # they were never emitted. Emit an `implements` edge for each,
                # matching how @interface protocol adoption is handled.
                for child in node.children:
                    if child.type == "protocol_reference_list":
                        for sub in child.children:
                            if sub.type == "identifier":
                                base_nid = ensure_named_node(_read(sub), line)
                                if base_nid != proto_nid:
                                    add_edge(proto_nid, base_nid, "implements", line)
                for child in node.children:
                    walk(child, proto_nid, "protocol")
            return

        if t in ("method_declaration", "method_definition"):
            container = parent_nid or file_nid
            # Class methods start with '+', instance methods with '-' (the grammar
            # emits the sigil as the first child). The selector is the concatenation
            # of the direct identifier children: one for a simple selector (-go),
            # several for a compound one (-tableView:numberOfRowsInSection: ->
            # "tableViewnumberOfRowsInSection"); method_parameter holds the arg
            # types/names, not selector keywords, so it is correctly skipped.
            prefix = "-"
            for child in node.children:
                if child.type in ("+", "-"):
                    prefix = child.type
                    break
            parts = [_read(c) for c in node.children if c.type == "identifier"]
            method_name = "".join(parts) if parts else None
            if method_name:
                method_nid = _underscore_salted_nid(
                    _make_id(container, method_name), method_name, method_name_groups,
                )
                markers = _CALLABLE
                if container_kind == "protocol":
                    markers = _CALLABLE + ("_objc_protocol_member",)
                elif container_kind == "class":
                    markers = _CALLABLE + ("_objc_class_member",)
                base_container = container_base_ids.get(container)
                extra = {"_objc_container_id": base_container or container}
                if base_container:
                    salted_nid = _underscore_salted_nid(
                        _make_id(container, method_name), method_name, method_name_groups,
                    )
                    base_method_nid = _make_id(base_container, method_name)
                    if salted_nid != _make_id(container, method_name):
                        base_method_nid = _make_id(base_method_nid, salted_nid.rsplit("_", 1)[-1])
                    extra["_objc_base_id"] = base_method_nid
                add_node(method_nid, f"{prefix}{method_name}", line, markers, extra=extra)
                arity = sum(c.type == "method_parameter" for c in node.children)
                selectors[container, prefix, tuple(parts), arity] = method_nid
                add_edge(container, method_nid, "method", line)
                if t == "method_definition":
                    method_bodies.append((method_nid, node, container))
            return

        if t == "type_definition":
            # `typedef enum { ... } Name;` / `typedef enum Tag { ... } Name;`.
            # The enum body sits on a child enum_specifier that carries no usable
            # name; the name callers reference is the typedef alias (the trailing
            # type_identifier). NS_ENUM/NS_OPTIONS/NS_CLOSED_ENUM are handled separately through
            # their structural macro headers and isolated enum body fragments.
            enum_spec = next((c for c in node.children if c.type == "enum_specifier"), None)
            if enum_spec is not None and any(
                c.type == "enumerator_list" for c in enum_spec.children
            ):
                alias = next(
                    (_read(c) for c in reversed(node.children) if c.type == "type_identifier"),
                    None,
                )
                if alias is None:
                    alias = next(
                        (_read(c) for c in enum_spec.children if c.type == "type_identifier"),
                        None,
                    )
                if alias:
                    _emit_enum(enum_spec, alias, line)
                    return
            # Not an enum typedef: fall through to the generic recursion.

        if t == "enum_specifier":
            # A named C-style enum definition: `enum Color { Red, Green };`. Skip
            # a bare reference / forward declaration (no enumerator_list) and an
            # anonymous enum (no name): neither is a nameable definition.
            name = next(
                (_read(c) for c in node.children if c.type == "type_identifier"), None
            )
            if name and any(c.type == "enumerator_list" for c in node.children):
                _emit_enum(node, name, line)
            return

        for child in node.children:
            walk(child, parent_nid, container_kind)

    walk(root)
    for name, line, members in macro_enums:
        _emit_enum(None, name, line, members)

    # #6304: only a unique, complete, unconditional same-file protocol
    # definition whose node id did not collide with a class or enum is a safe
    # `@protocol(Name)` target.
    node_by_id = {n["id"]: n for n in nodes}
    resolvable_protocols: dict[str, str] = {}
    for pname, pnid in protocol_defs.items():
        if pnid in ambiguous_protocol_nids or pnid in class_nids or pnid in other_type_nids:
            continue
        pnode = node_by_id.get(pnid)
        if pnode is None or pnode.get("label") != f"<{pname}>" or not pnode.get("_callable_class"):
            continue
        resolvable_protocols[pname] = pnid

    # Second pass: resolve calls inside method bodies
    local_classes = {n["label"]: n["id"] for n in nodes if n.get("_callable_class")}
    bases = {e["source"]: e["target"] for e in edges if e["relation"] == "inherits"}

    # The cross-file index lacks arity and method kind. Do not let it
    # retry a local declaration rejected on those grounds.
    local_names = {(owner, "".join(parts)) for owner, _, parts, _ in selectors}
    class_names = {nid: name for name, nid in local_classes.items()}
    class_method_nids: dict[str, set[str]] = {}
    for m_nid, _, container_nid in method_bodies:
        class_method_nids.setdefault(container_nid, set()).add(m_nid)
    seen_calls: set[tuple[str, str]] = set()
    # A dot read and an explicit message to its getter each have their own first location.
    seen_accesses: set[tuple[str, str]] = set()

    for caller_nid, body_node, container_nid in method_bodies:
        declarations = _objc_local_var_types(body_node, source, objc_type_table)
        sibling_nids = class_method_nids.get(container_nid, set())
        caller_kind = next((c.type for c in body_node.children if c.type in ("+", "-")), "-")

        class_name = class_names.get(container_nid)

        def walk_calls(n, local_types: dict[str, str], dot_receivers: dict[str, str]) -> None:
            # Keep evidence for sibling getters lexical. The file-wide type table
            # can contain a same-named local from an entirely different method.
            if n.type in ("compound_statement", "for_statement", "block_literal"):
                dot_receivers = dot_receivers.copy()
            if n.type == "method_parameter":
                param = next((c for c in n.children if c.type == "identifier"), None)
                declared = next((c for c in n.children if c.type == "method_type"), None)
                if param and declared and class_name:
                    dot_receivers[_read(param)] = "-" if _is_instance_pointer(declared, class_name) else ""
            elif n.type in ("declaration", "parameter_declaration", "for_statement"):
                # Fast enumeration puts the declarator directly on the for statement.
                decls = n.children_by_field_name("declarator")
                if n.type == "for_statement" and n.child_by_field_name("type") is not None:
                    decls = [c for c in n.children if c.type in ("identifier", "pointer_declarator")][:1]
                for decl in decls:
                    if decl.type == "init_declarator":
                        decl = decl.child_by_field_name("declarator")
                    if decl is None:
                        continue
                    var = _cpp_declarator_name(decl, source)
                    if var:
                        inner = decl.child_by_field_name("declarator")
                        pointer = decl.type == "pointer_declarator" and inner and inner.type == "identifier"
                        same_class = class_name and _get_name(n, "type") == class_name
                        dot_receivers[var] = "-" if pointer and same_class else ""

            if declarations:
                if n.type in ("compound_statement", "for_statement"):
                    local_types = local_types.copy()
                if n in declarations:
                    var, type_name = declarations[n]
                    local_types[var] = type_name
            if n.type == "message_expression":
                # `[[Foo alloc] init]` is a message_expression whose method is the
                # identifier `alloc` and whose receiver is the bare class identifier
                # `Foo`; resolve that class name and emit a `references` edge so the
                # allocating method links to the allocated type. ensure_named_node
                # emits a sourceless stub for unknown names, which the corpus rewire
                # collapses ONLY when exactly one real class of that name exists, so an
                # unknown/ambiguous class produces no false resolved edge (#1475).
                meth = n.child_by_field_name("method")
                recv = n.child_by_field_name("receiver")
                name = _read(recv) if recv is not None and recv.type == "identifier" else ""
                local_type = local_types.get(name)
                if (name and not local_type and meth is not None and meth.type == "identifier"
                        and _read(meth) == "alloc"):
                    ref_line = n.start_point[0] + 1
                    type_nid = ensure_named_node(name, ref_line)
                    if type_nid != caller_nid:
                        edges.append(_semantic_reference_edge(
                            caller_nid, type_nid, "type", str_path, ref_line))
                # [receiver sel] and [receiver kw1:a kw2:b] both parse to a
                # message_expression whose selector parts carry the field name
                # "method" (one for a simple selector, several for a compound one);
                # the receiver carries field name "receiver". Reconstruct the
                # selector from every "method" child so self/super/ClassName
                # receivers are never mistaken for a selector, and compound sends
                # resolve too (the whole second pass was previously dead code for
                # ObjC because the grammar emits these as `identifier`, not
                # `selector`/`keyword_argument_list`) (#1475).
                sel_parts = [
                    _read(child)
                    for i, child in enumerate(n.children)
                    if n.field_name_for_child(i) == "method" and child.type == "identifier"
                ]
                method_name = "".join(sel_parts)
                if method_name:
                    # Match the written selector on a known receiver. An id suffix
                    # such as "init" also matches unrelated methods like "tabInit".
                    owner, kind = None, "-"
                    if name:
                        if name == "self":
                            owner, kind = container_nid, caller_kind
                        elif name == "super":
                            owner, kind = bases.get(container_nid), caller_kind
                        elif local_type:
                            owner = local_classes.get(local_type)
                        elif name in local_classes:
                            owner, kind = local_classes[name], "+"
                    elif recv is not None and recv.type == "message_expression":
                        inner = recv.child_by_field_name("receiver")
                        selector = recv.child_by_field_name("method")
                        if (inner is not None and inner.type == "identifier" and _read(inner) not in local_types
                                and selector is not None and _read(selector) == "alloc"):
                            owner = local_classes.get(_read(inner))
                    arity = sum(c.type == ":" for c in n.children)
                    local_name = (owner, method_name) in local_names
                    candidate = None
                    visited: set[str] = set()
                    while owner and owner not in visited:
                        visited.add(owner)
                        candidate = selectors.get((owner, kind, tuple(sel_parts), arity))
                        if candidate:
                            break
                        owner = bases.get(owner)
                    if candidate and candidate != caller_nid and (caller_nid, candidate) not in seen_calls:
                        seen_calls.add((caller_nid, candidate))
                        add_edge(caller_nid, candidate, "calls", n.start_point[0] + 1, context="call")
                    # #1556: also emit a raw_call so the cross-file resolver can type
                    # the receiver and link to a method in ANOTHER file. A bare
                    # identifier receiver (`f`, `self`, `Foo`) is captured; a nested
                    # message send (`[[Foo alloc] init]`) has no simple receiver name
                    # to type, so it is left to the alloc/init `references` edge above.
                    if name and not local_name and not candidate:
                        raw_calls.append({
                            "caller_nid": caller_nid,
                            "callee": method_name,
                            "is_member_call": True,
                            "source_file": str_path,
                            "source_location": f"L{n.start_point[0] + 1}",
                            "receiver": name,
                            "lang": "objc",
                        })
                        if local_type:
                            raw_calls[-1]["objc_local_type"] = local_type
                    elif recv is not None and recv.type == "field_expression":
                        # `[self.bar doIt]`: capture ONLY the exact `self.<field>`
                        # shape and stamp the BARE field name, typed via the class's
                        # property/ivar table. Anything else (`obj.prop`, chains,
                        # `Foo.shared`) stays dropped: passing the dotted text
                        # through would let a capitalized `Foo.shared` enter the
                        # explicit-class arm, where _key strips the dot and collides
                        # with a real class `FooShared` — a fabricated edge (#1556).
                        kids = recv.children
                        if (len(kids) == 3 and kids[0].type == "identifier"
                                and _read(kids[0]) == "self" and kids[1].type == "."
                                and kids[2].type == "field_identifier"):
                            raw_calls.append({
                                "caller_nid": caller_nid,
                                "callee": method_name,
                                "is_member_call": True,
                                "source_file": str_path,
                                "source_location": f"L{n.start_point[0] + 1}",
                                "receiver": _read(kids[2]),
                                "receiver_kind": "self_field",
                                "lang": "objc",
                            })
            elif n.type == "field_expression":
                # Only the immediate receiver of a dot can establish the owner.
                # Still descend into chains so self.child.name keeps self.child.
                recv = n.child_by_field_name("argument")
                while recv is not None and recv.type == "parenthesized_expression" and recv.named_child_count == 1:
                    recv = recv.named_child(0)
                if recv is not None and recv.type == "identifier" and _get_name(n, "operator") == ".":
                    kind = dot_receivers.get(_read(recv))
                    field_name = _get_name(n, "field")
                    if kind and field_name:
                        target = selectors.get((container_nid, kind, (field_name,), 0))
                        if target and target in sibling_nids and target != caller_nid:
                            pair = (caller_nid, target)
                            if pair not in seen_accesses:
                                seen_accesses.add(pair)
                                add_edge(caller_nid, target, "accesses",
                                         n.start_point[0] + 1,
                                         confidence="EXTRACTED", weight=1.0)
            elif n.type == "at_expression":
                # #6304: `@protocol(Feature)` is a compile-time protocol object
                # literal. Link the enclosing method to a unique, complete,
                # same-file protocol definition; a conditional-compilation
                # branch, forward-only declaration or colliding identity adds
                # nothing.
                if not _inside_preproc_conditional(n, source):
                    proto_name = _protocol_literal_name(n)
                    target = resolvable_protocols.get(proto_name) if proto_name else None
                    if target and target != caller_nid:
                        edges.append(_semantic_reference_edge(
                            caller_nid, target, "value", str_path, n.start_point[0] + 1))
            elif n.type == "selector_expression":
                # @selector(doSomething:withParam:) — compile-time method ref.
                # Match the selector name EXACTLY (a method id is
                # _make_id(container, name)) against every class's methods, and emit
                # only when exactly one method matches, to avoid ambiguous fan-out.
                # Exact match (not a suffix) keeps -doThing distinct from
                # -reallyDoThing (#1475).
                sel_parts = [_read(c) for c in n.children if c.type == "identifier"]
                sel_name = "".join(sel_parts)
                if sel_name:
                    matches = sorted({
                        m for m, _, cont in method_bodies
                        if m == _make_id(cont, sel_name) and m != caller_nid
                    })
                    if len(matches) == 1:
                        pair = (caller_nid, matches[0])
                        if pair not in seen_calls:
                            seen_calls.add(pair)
                            add_edge(caller_nid, matches[0], "calls",
                                     n.start_point[0] + 1,
                                     confidence="EXTRACTED", weight=1.0,
                                     context="call")
            for child in n.children:
                walk_calls(child, local_types, dot_receivers)
        receivers = {"self": caller_kind}
        if class_name:
            receivers[class_name] = "+"
        walk_calls(body_node, {}, receivers)

    result = {"nodes": nodes, "edges": edges, "raw_calls": raw_calls,
              "input_tokens": 0, "output_tokens": 0}
    if objc_type_table:
        result["objc_type_table"] = {"path": str_path, "table": objc_type_table}
    # Drop tombstoned (conflicting) entries and empty tables before export.
    field_tables = {
        cls: {f: t for f, t in tbl.items() if t}
        for cls, tbl in objc_field_types.items()
    }
    field_tables = {cls: tbl for cls, tbl in field_tables.items() if tbl}
    if field_tables:
        result["objc_field_types"] = {"path": str_path, "tables": field_tables}
    return result
