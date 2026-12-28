"""Blood extractor (tree-sitter AST).

A tree-sitter-backed replacement for the regex extractor in
``graphify.extractors.blood``. It emits the *identical* node/edge/raw_calls
schema and node-id conventions, so the two are interchangeable, but it drives
off a real parse tree (Anomaly's Blood grammar, packaged as the optional
``tree_sitter_blood`` wheel) instead of brace/paren matching.

Why a second extractor rather than a rewrite: the ``tree_sitter_blood`` binding
is an *optional* dependency. When it is importable this module is the preferred
path; when it is absent (or a file trips the parser badly) ``extract_blood``
falls back to the regex extractor, so Blood support keeps working everywhere.

What the AST buys over the regex pass, at identical output schema:

- Call classification is exact. A call's callee is read from the parse tree
  (``member_expr`` vs a single-segment ``path``) instead of inferred from a
  ``name(`` regex, so ``obj.m()`` / ``std.sys.Fs.open()`` member calls and bare
  free-function calls are told apart without heuristics, and ``@attr(...)``
  annotations are structurally excluded (they are ``attribute`` nodes, never
  ``call_expr``).
- Item boundaries are the parser's, not a hand-rolled brace matcher, so the
  files where the regex pass mis-pairs a brace (effect clauses, nested generics,
  string-embedded braces) no longer shift every item after them.

Type-reference and manifest handling deliberately reuse the regex module's
helpers (``_TYPE_TOK_RE``, ``_simple_type_name``, and ``extract_blood`` itself
for manifest files) so the two extractors stay byte-for-byte aligned on those.
"""
from __future__ import annotations

from pathlib import Path

from graphify.extractors.base import _file_stem, _make_id, _read_source_text
from graphify.extractors.blood import (
    _BLOOD_KEYWORDS,
    _TEST_NAME_RE,
    _TYPE_TOK_RE,
    _simple_type_name,
    _unraw,
    extract_blood as _extract_blood_regex,
)

# Item node types that declare a named type whose body may hold methods, fields,
# or variants. Mirrors the regex extractor's keyword set.
_TYPE_DECLS = frozenset({
    "struct_item", "enum_item", "trait_item",
    "service_item", "layer_item", "bundle_item",
})
# Of those, the ones whose body holds function *items* (-> ``method`` nodes),
# as opposed to struct fields or enum variants.
_METHOD_CONTAINERS = frozenset({
    "trait_item", "service_item", "layer_item", "bundle_item",
})
_NAME_TOKENS = frozenset({"identifier", "raw_identifier"})


# --- Optional grammar binding -------------------------------------------------

_LANG = None
_LANG_TRIED = False


def _load_language():
    """Return the compiled Blood ``Language``, or ``None`` if the optional
    ``tree_sitter_blood`` wheel (or ``tree_sitter`` itself) is not installed.
    Cached: the import is attempted once per process."""
    global _LANG, _LANG_TRIED
    if _LANG_TRIED:
        return _LANG
    _LANG_TRIED = True
    try:  # pragma: no cover - exercised only where the wheel is present
        import tree_sitter_blood
        from tree_sitter import Language

        _LANG = Language(tree_sitter_blood.language())
    except Exception:
        _LANG = None
    return _LANG


def ts_blood_available() -> bool:
    """Whether the AST path can run (the grammar binding imports)."""
    return _load_language() is not None


# --- Small AST helpers --------------------------------------------------------


def _txt(node, src: bytes) -> str:
    return src[node.start_byte:node.end_byte].decode("utf-8", "replace")


def _named(node):
    return [c for c in node.children if c.is_named]


def _name_field(node, src: bytes) -> list[str]:
    """Identifier segments of a node's ``name`` field, ``r#`` stripped. Dotted
    names (``fn std.Ordering.then``) yield one segment per identifier."""
    out = []
    for c in node.children_by_field_name("name"):
        if c.is_named and c.type in _NAME_TOKENS:
            out.append(_unraw(_txt(c, src)))
    return out


def _ns_segments(node, src: bytes) -> list[str]:
    """Identifier segments of a ``namespace_item`` (which has no ``name`` field)."""
    return [_unraw(_txt(c, src)) for c in node.children
            if c.is_named and c.type in _NAME_TOKENS]


def _kw_line(node, kw: str, src: bytes) -> int:
    """1-based line of the item keyword token (``fn``/``struct``/...), matching
    the regex extractor which anchors each item's line on its keyword rather
    than on a leading attribute or ``pub`` that may sit on an earlier line."""
    for c in node.children:
        if not c.is_named and _txt(c, src) == kw:
            return c.start_point[0] + 1
    return node.start_point[0] + 1


def _is_raw(node) -> bool:
    return node.type == "raw_identifier"


def _pure_path_segments(node, src: bytes) -> list[str] | None:
    """The dotted identifier path of a callee expression, e.g. ``Cart.new`` ->
    ``["Cart", "new"]`` and ``std.num.by_key`` -> ``["std", "num", "by_key"]``.

    Returns ``None`` the moment any part is not a plain identifier -- a call, an
    index, or a parenthesised expression (``names().contains``) -- so the
    dispatch pass only ever sees a receiver it can name. Raw identifiers are
    unraw-ed so the segments match declared names."""
    if node is None:
        return None
    t = node.type
    if t == "member_expr":
        base = _pure_path_segments(node.child_by_field_name("object"), src)
        prop = node.child_by_field_name("property")
        if base is None or prop is None or prop.type not in _NAME_TOKENS:
            return None
        return base + [_unraw(_txt(prop, src))]
    if t == "primary":
        named = [c for c in node.children if c.is_named]
        if len(named) != 1:
            return None
        return _pure_path_segments(named[0], src)
    if t == "path":
        segs: list[str] = []
        for seg in node.children:
            if seg.type != "path_segment":
                continue
            ids = [c for c in seg.children if c.type in _NAME_TOKENS]
            if not ids:
                return None
            segs.append(_unraw(_txt(ids[0], src)))
        return segs or None
    if t in _NAME_TOKENS:
        return [_unraw(_txt(node, src))]
    return None


def _callee(fn_node, src: bytes):
    """Resolve a ``call_expr``'s function expression to ``(callee, is_member,
    is_raw, segments)`` or ``None``. A ``member_expr`` (``obj.m``) is a member
    call; a single-segment ``path`` is a bare call; a multi-segment ``path``
    (``std.num.by_key``) is a member call. ``segments`` is the full dotted
    identifier path (``["Cart", "new"]``) when the whole callee is a pure path,
    else ``None``; the dispatch pass binds the former by receiver and leaves the
    latter (a method on a value) alone. Any other expression (calling the result
    of an index/call, etc.) has no name to bind and is skipped -- the regex pass,
    matching only ``name(``, skips these too."""
    if fn_node is None:
        return None
    segments = _pure_path_segments(fn_node, src)
    if fn_node.type == "member_expr":
        prop = fn_node.child_by_field_name("property")
        if prop is None or prop.type not in _NAME_TOKENS:
            return None
        return (_unraw(_txt(prop, src)), True, _is_raw(prop), segments)

    node = fn_node
    if node.type == "primary":
        paths = [c for c in node.children if c.type == "path"]
        if not paths:
            return None
        node = paths[0]
    if node.type != "path":
        return None

    idents = []
    for seg in node.children:
        if seg.type != "path_segment":
            continue
        ids = [c for c in seg.children if c.type in _NAME_TOKENS]
        if ids:
            idents.append(ids[0])
    if not idents:
        return None
    last = idents[-1]
    return (_unraw(_txt(last, src)), len(idents) > 1, _is_raw(last), segments)


def _find_body_block(node):
    """The ``{ ... }`` body block of a function/test, recovering it when the
    grammar misattributes it.

    When a clause expression ends in a call (``requires ... && end <= b.len() {
    body }``), the grammar greedily parses the body as that call's *trailing
    block* (a ``call_block_expr``) and the ``body`` field is left unset. The
    real body is still a ``block`` whose closing brace is the function's own
    last byte, so recover it by that anchor. A bodyless forward declaration
    (``fn f(...) -> T;``) has no such block and correctly yields ``None``."""
    body = node.child_by_field_name("body")
    if body is not None:
        return body
    end = node.end_byte
    found = None
    stack = [node]
    while stack:
        cur = stack.pop()
        for c in cur.children:
            if c.type == "block" and c.end_byte == end:
                if found is None or c.start_byte < found.start_byte:
                    found = c
            stack.append(c)
    return found


_CALL_EXPR_TYPES = frozenset({"call_expr", "generic_call_expr"})


def _iter_call_exprs(node):
    """Yield every call in a subtree (nested calls included), mirroring the regex
    pass's ``finditer`` over the whole body text. A ``generic_call_expr`` is a
    call with type arguments (``same<u64>(x)``, ``obj.conv<u64>(x)``); it carries
    the same ``function`` field as a plain ``call_expr``, so callers treat the
    two alike."""
    stack = [node]
    while stack:
        cur = stack.pop()
        for c in cur.children:
            if c.type in _CALL_EXPR_TYPES:
                yield c
            stack.append(c)


# --- Extractor ----------------------------------------------------------------


def extract_blood_ast(path: Path) -> dict | None:
    """Extract a ``.blood`` file via the tree-sitter grammar, emitting the same
    schema as ``graphify.extractors.blood.extract_blood``.

    Returns ``None`` (not an empty result) when the grammar binding is
    unavailable, so the caller can fall back to the regex extractor. A read
    error is reported in-band as ``{"nodes": [], "edges": [], "error": ...}``
    to match the regex extractor."""
    lang = _load_language()
    if lang is None:
        return None
    try:
        from tree_sitter import Parser
    except Exception:
        return None

    try:
        text = _read_source_text(path, warn=False)
    except Exception as exc:
        return {"nodes": [], "edges": [], "error": str(exc)}

    src = text.encode("utf-8")
    try:
        tree = Parser(lang).parse(src)
    except Exception:
        return None
    root = tree.root_node

    str_path = str(path)
    stem = _file_stem(path)

    nodes: list[dict] = []
    edges: list[dict] = []
    seen_ids: set[str] = set()
    seen_edges: set[tuple[str, str, str]] = set()
    seen_call_pairs: set[tuple[str, str]] = set()
    raw_calls: list[dict] = []
    free_fns: dict[str, str | None] = {}
    func_bodies: list[tuple[str, object]] = []
    type_name_to_nid: dict[str, str | None] = {}
    type_ref_sites: list[tuple[str, str, int, str]] = []

    def add_node(nid: str, label: str, line: int) -> None:
        if nid not in seen_ids:
            seen_ids.add(nid)
            nodes.append({
                "id": nid, "label": label, "file_type": "code",
                "source_file": str_path, "source_location": f"L{line}",
            })

    def add_edge(src_nid: str, tgt: str, relation: str, line: int,
                 context: str | None = None) -> None:
        key = (src_nid, tgt, relation)
        if key in seen_edges:
            return
        seen_edges.add(key)
        edge: dict = {
            "source": src_nid, "target": tgt, "relation": relation,
            "confidence": "EXTRACTED", "source_file": str_path,
            "source_location": f"L{line}", "weight": 1.0,
        }
        if context:
            edge["context"] = context
        edges.append(edge)

    def reg_type(name: str, nid: str) -> None:
        if name in type_name_to_nid and type_name_to_nid[name] != nid:
            type_name_to_nid[name] = None
        else:
            type_name_to_nid[name] = nid

    def add_free_fn(name: str, nid: str) -> None:
        label = f"{name}()"
        free_fns[label] = None if label in free_fns else nid

    file_nid = _make_id(str_path)
    add_node(file_nid, path.name, 1)

    top = _named(root)

    # A manifest file (``package.blood`` / ``workspace.blood`` / a migration)
    # leads with a ``Capitalized { ... }`` construct, which the grammar parses
    # as a ``manifest_item`` with a loose brace body (often preceded by ``///``
    # doc comments, so it is not necessarily the first child). The regex
    # extractor already handles manifests cleanly; defer to it rather than
    # duplicate that (rarely exercised) logic here.
    if any(c.type == "manifest_item" for c in top):
        return _extract_blood_regex(path)

    # A file's top-level ``namespace`` is its module container (items hang off
    # it, not the file node). Mirror the regex rule: the first top-level
    # namespace, provided no ``{`` opens before it.
    module_nid = file_nid
    for c in top:
        if c.type == "namespace_item":
            if b"{" not in src[:c.start_byte]:
                nn = ".".join(_ns_segments(c, src))
                module_nid = _make_id(stem, "namespace", nn)
            break

    def walk(items, container_nid: str, in_type: bool) -> None:
        for it in items:
            t = it.type

            if t == "namespace_item":
                nn = ".".join(_ns_segments(it, src))
                nnid = _make_id(stem, "namespace", nn)
                line = _kw_line(it, "namespace", src)
                add_node(nnid, nn, line)
                add_edge(file_nid, nnid, "contains", line)
                continue

            if t == "fn_item":
                parts = _name_field(it, src)
                if not parts:
                    continue
                name = parts[-1]
                owner = (parts[-2] if len(parts) >= 2 and parts[-2][:1].isupper()
                         else None)
                line = _kw_line(it, "fn", src)
                body = _find_body_block(it)
                if in_type:
                    nid = _make_id(container_nid, name)
                    add_node(nid, f".{name}()", line)
                    add_edge(container_nid, nid, "method", line)
                elif owner:
                    owner_nid = _make_id(stem, owner)
                    add_node(owner_nid, owner, line)
                    reg_type(owner, owner_nid)
                    nid = _make_id(owner_nid, name)
                    add_node(nid, f".{name}()", line)
                    add_edge(owner_nid, nid, "method", line)
                else:
                    nid = _make_id(stem, name)
                    add_node(nid, f"{name}()", line)
                    add_edge(container_nid, nid, "contains", line)
                    add_free_fn(name, nid)
                name_nodes = [c for c in it.children_by_field_name("name")
                              if c.is_named]
                sig_start = name_nodes[-1].end_byte if name_nodes else it.start_byte
                sig_end = body.start_byte if body is not None else it.end_byte
                region = src[sig_start:sig_end].decode("utf-8", "replace")
                type_ref_sites.append((nid, region, line, "signature_type"))
                if body is not None:
                    func_bodies.append((nid, body))
                continue

            if t in _TYPE_DECLS:
                parts = _name_field(it, src)
                if not parts:
                    continue
                name = parts[-1]
                kw = t[:-5]  # "struct_item" -> "struct"
                line = _kw_line(it, kw, src)
                nid = _make_id(stem, name)
                add_node(nid, name, line)
                add_edge(container_nid, nid, "contains", line)
                reg_type(name, nid)
                if t == "enum_item":
                    for v in it.children:
                        if v.type != "variant":
                            continue
                        vparts = _name_field(v, src)
                        if not vparts:
                            continue
                        vname = vparts[0]
                        vline = v.start_point[0] + 1
                        vnid = _make_id(nid, vname)
                        add_node(vnid, vname, vline)
                        add_edge(nid, vnid, "case_of", vline)
                if t in _METHOD_CONTAINERS:
                    walk([c for c in it.children if c.type == "fn_item"],
                         nid, in_type=True)
                if t in ("struct_item", "enum_item"):
                    name_nodes = [c for c in it.children_by_field_name("name")
                                  if c.is_named]
                    rs = name_nodes[-1].end_byte if name_nodes else it.start_byte
                    region = src[rs:it.end_byte].decode("utf-8", "replace")
                    type_ref_sites.append((nid, region, line, "field_type"))
                continue

            if t == "impl_item":
                type_node = it.child_by_field_name("type")
                if type_node is None:
                    continue
                type_name = _simple_type_name(_txt(type_node, src))
                if not type_name:
                    continue
                line = _kw_line(it, "impl", src)
                type_nid = _make_id(stem, type_name)
                add_node(type_nid, type_name, line)
                reg_type(type_name, type_nid)
                trait_node = it.child_by_field_name("trait")
                if trait_node is not None:
                    trait_name = _simple_type_name(_txt(trait_node, src))
                    if trait_name:
                        same = _make_id(stem, trait_name)
                        trait_nid = same if same in seen_ids else _make_id(trait_name)
                        if trait_nid not in seen_ids:
                            add_node(trait_nid, trait_name, line)
                        add_edge(type_nid, trait_nid, "implements", line,
                                 context="impl")
                walk([c for c in it.children if c.type == "fn_item"],
                     type_nid, in_type=True)
                continue

            if t in ("const_item", "type_item"):
                parts = _name_field(it, src)
                if not parts:
                    continue
                name = parts[0]
                kw = "const" if t == "const_item" else "type"
                line = _kw_line(it, kw, src)
                nid = _make_id(stem, name)
                add_node(nid, name, line)
                add_edge(container_nid, nid, "contains", line)
                if t == "type_item":
                    reg_type(name, nid)
                continue

            if t == "test_item":
                kw = _txt(it.children[0], src) if it.children else "test"
                if kw not in ("test", "prop"):
                    kw = "test"
                name_node = it.child_by_field_name("name")
                tname = ""
                if name_node is not None:
                    # Reuse the regex pass's quoted-string capture so the two
                    # agree on the whole name, including ``$``-interpolation
                    # spans (``"... to $0 ..."``) that a single ``string_content``
                    # child would cut short.
                    nm = _TEST_NAME_RE.match(_txt(name_node, src))
                    tname = nm.group(1) if nm else ""
                line = _kw_line(it, kw, src)
                nid = _make_id(stem, kw, tname or str(line))
                add_node(nid, f'{kw} "{tname}"', line)
                add_edge(module_nid, nid, "contains", line)
                body = _find_body_block(it)
                if body is not None:
                    func_bodies.append((nid, body))
                continue

    walk(top, module_nid, in_type=False)

    # Call edges. A bare same-file free-function call binds to its node; a member
    # call (``obj.m()`` / dotted path) is reported for the cross-file resolver.
    for caller_nid, body in func_bodies:
        for call in _iter_call_exprs(body):
            res = _callee(call.child_by_field_name("function"), src)
            if res is None:
                continue
            callee, is_member, is_raw, segments = res
            if not callee or (not is_raw and callee in _BLOOD_KEYWORDS):
                continue
            call_line = call.start_point[0] + 1
            if is_member:
                rc = {
                    "caller_nid": caller_nid, "callee": callee,
                    "is_member_call": True, "source_file": str_path,
                    "source_location": f"L{call_line}",
                }
                # A pure dotted path (`Cart.new`, `std.num.by_key`) carries its
                # segments so the Blood dispatch pass can bind it by receiver; a
                # method on a value (`cart.total()`) has no such path.
                if segments and len(segments) >= 2:
                    rc["blood_path"] = segments
                raw_calls.append(rc)
                continue
            tgt = free_fns.get(f"{callee}()")
            if tgt and tgt != caller_nid:
                pair = (caller_nid, tgt)
                if pair not in seen_call_pairs:
                    seen_call_pairs.add(pair)
                    add_edge(caller_nid, tgt, "calls", call_line, context="call")
            else:
                raw_calls.append({
                    "caller_nid": caller_nid, "callee": callee,
                    "is_member_call": False, "source_file": str_path,
                    "source_location": f"L{call_line}",
                })

    # Type-reference edges: a signature or field type that resolves to a type
    # declared in this file. Reuses the regex pass's token scan over the exact
    # AST-delimited region, so the two extractors agree on which refs are kept.
    for src_nid, frag, ln, ctx in type_ref_sites:
        for tm in _TYPE_TOK_RE.finditer(frag):
            tname = _unraw(tm.group(0)).split(".")[-1]
            if not tname[:1].isupper():
                continue
            tgt = type_name_to_nid.get(tname)
            if tgt and tgt != src_nid:
                add_edge(src_nid, tgt, "references", ln, context=ctx)

    clean_edges = [e for e in edges
                   if e["source"] in seen_ids and e["target"] in seen_ids]
    return {"nodes": nodes, "edges": clean_edges, "input_tokens": 0,
            "output_tokens": 0, "raw_calls": raw_calls}


def extract_blood(path: Path) -> dict:
    """Public Blood extractor: the tree-sitter AST path when the optional
    ``tree-sitter-blood`` grammar is installed, the regex extractor otherwise.

    The AST path is strictly more accurate (correct method/free-function split
    across ``impl``/``service`` bodies, calls inside string interpolation and
    effect-clause-wrapped bodies, enum variants the regex brace matcher missed),
    but the grammar is an optional dependency (``pip install graphifyy[blood]``).
    So this prefers it and falls back to the always-available regex extractor
    when the wheel is absent or the AST path raises -- mirroring ``extract_pascal``
    / ``_extract_pascal_regex``. The fallback re-runs from scratch, never on a
    partial AST result."""
    try:
        result = extract_blood_ast(path)
    except Exception:
        result = None
    if result is not None:
        return result
    return _extract_blood_regex(path)
