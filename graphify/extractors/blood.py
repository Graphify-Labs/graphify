"""Blood extractor (regex).

Blood is a systems language from Anomaly (https://github.com/anomalyco/blood):
compile-time memory safety, no garbage collector, no lifetime syntax. Its surface
is Rust-like -- ``fn``/``struct``/``enum``/``trait``/``impl``/``type``/``const``
items, ``obj.method()`` calls, full-path references (``std.sys.Fs.open()``) in
place of imports -- plus a few Blood-specific items (``service``/``layer``/
``bundle``/``namespace``) and effect clauses (``needs { ... }``/``fails { ... }``/
``provide { ... }``) between a function's return type and its body.

This is the regex fallback, in the Pascal-fallback mould: ``.blood`` dispatches
through ``graphify.extractors.blood_ts``, which prefers the tree-sitter grammar
(the optional ``graphifyy[blood]`` dependency ``tree-sitter-blood``, Graphify
Labs' fork of Anomaly's grammar) and falls back here when that wheel is absent.
This pass emits the same node/edge/raw_calls schema as the AST path and the other
extractors, so the two are interchangeable.

Produces nodes for: the file, each ``namespace``, free functions, methods
(``fn`` inside an ``impl``/``trait``), structs, enums (with a ``case_of`` edge
per variant), traits, type aliases, consts, and ``service``/``layer``/``bundle``
declarations, and ``test``/``prop`` blocks.

Produces edges for:
- file (or namespace) --contains--> each top-level item
- type/trait/service/layer/bundle --method--> its functions
- enum --case_of--> each variant
- ``impl Trait for Type`` --implements--> the trait (context ``impl``)
- caller --calls--> a same-file free function it invokes (context ``call``)

Cross-file and member (``obj.m()``) calls are reported as ``raw_calls`` for the
shared resolvers instead of being guessed here.
"""
from __future__ import annotations

import bisect
import re
from pathlib import Path

from graphify.extractors.base import _file_stem, _make_id, _read_source_text

# Comments (``//`` line, ``///`` doc -- Blood has no block comments), string
# literals (triple-quoted first, then ordinary, honouring ``\"`` escapes) and
# char literals, blanked to equal-length runs of spaces (newlines kept) so brace
# and call matching never trips over a ``{`` or ``(`` living inside a comment or
# string. Offsets and line numbers are preserved exactly.
_BLANK_RE = re.compile(
    r'(?P<line>//[^\n]*)'
    r'|(?P<triple>"""(?:\\.|[^\\])*?""")'
    r'|(?P<str>"(?:\\.|[^"\\\n])*")'
    r"|(?P<char>'(?:\\.|[^'\\\n])')",
    re.DOTALL,
)

# An identifier segment, optionally a raw identifier (``r#test`` escapes a
# keyword for use as a name, as in Rust). ``std.r#test.Asserts`` is the path
# ``std.test.Asserts``; the ``r#`` is dropped by _unraw once parsed.
_SEG = r'(?:r#)?[A-Za-z_]\w*'
# ``(?<!r#)`` keeps a keyword inside a raw identifier (the ``test`` of ``r#test``)
# from being read as the item keyword.
_ITEM_RE = re.compile(
    r'(?<!r#)\b(?P<kw>fn|struct|enum|trait|impl|const|type|service|layer|bundle'
    r'|namespace|test|prop)\b'
)
_IDENT_RE = re.compile(r'\s*(' + _SEG + r')')
_DOTTED_RE = re.compile(r'\s*(' + _SEG + r'(?:\.' + _SEG + r')*)')
_NS_RE = re.compile(r'\bnamespace\b\s+(' + _SEG + r'(?:\.' + _SEG + r')*)')
_TEST_NAME_RE = re.compile(r'\s*"((?:\\.|[^"\\\n])*)"')
# A call site: a (possibly dotted) path followed by ``(``.
_CALL_RE = re.compile(r'(' + _SEG + r'(?:\s*\.\s*' + _SEG + r')*)\s*\(')
# A type-name token inside a signature or field-type region: a (possibly
# dotted, possibly raw) identifier path. The reference pass keeps only those
# whose final segment is Capitalized and resolves to a type declared in-file.
_TYPE_TOK_RE = re.compile(_SEG + r'(?:\.' + _SEG + r')*')


def _unraw(s: str) -> str:
    """Drop ``r#`` raw-identifier escapes (``std.r#test`` -> ``std.test``). ``#``
    appears nowhere else in Blood source once comments and strings are blanked."""
    return s.replace("r#", "")

# A manifest file (``package.blood``/``workspace.blood``/a migration) leads with
# a ``Capitalized { ... }`` construct instead of an item keyword. A code file
# never starts this way (it opens with ``namespace``/``pub``/``fn``/``@attr``/a
# lowercase keyword), so matching the first meaningful token is unambiguous.
_MANIFEST_HEAD_RE = re.compile(r'([A-Z]\w*)\s*\{')
_DEPS_RE = re.compile(r'\bdeps\s*:\s*\[')
_NAME_FIELD_RE = re.compile(r'\bname\s*:\s*"([^"\n]+)"')

# Words that look like a callee but are control flow, declarations, operators,
# effect clauses, or (``recur``) the loop self-call that the preview grammar
# parses as an ordinary call -- never a real function target.
_BLOOD_KEYWORDS = frozenset({
    "if", "else", "while", "for", "match", "loop", "return", "let", "const",
    "fn", "struct", "enum", "trait", "impl", "type", "test", "prop", "needs",
    "fails", "provide", "where", "requires", "ensures", "from", "defer",
    "errdefer", "move", "mut", "view", "as", "in", "is", "break", "continue",
    "and", "or", "not", "true", "false", "self", "Self", "recur", "namespace",
    "race", "linear", "pub", "extern", "export", "async", "unsafe", "await",
    "yield", "throw", "catch", "service", "layer", "bundle",
})

# Container kinds whose body holds function *items* (which become ``method``
# nodes), as opposed to struct fields or enum variants.
_METHOD_CONTAINERS = frozenset({"trait", "service", "layer", "bundle"})


def _skip_ws(s: str, i: int, n: int) -> int:
    while i < n and s[i].isspace():
        i += 1
    return i


def _prev_word(s: str, i: int) -> str:
    """The identifier immediately before position ``i`` (skipping whitespace)."""
    j = i - 1
    while j >= 0 and s[j].isspace():
        j -= 1
    end = j + 1
    while j >= 0 and (s[j].isalnum() or s[j] == "_"):
        j -= 1
    return s[j + 1:end]


def _match_brace(s: str, i: int, n: int) -> int:
    """Index of the ``}`` matching the ``{`` at ``i`` (or ``n`` if unbalanced)."""
    depth = 0
    while i < n:
        c = s[i]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return n


def _match_paren(s: str, i: int, n: int) -> int:
    depth = 0
    while i < n:
        c = s[i]
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return n


def _match_bracket(s: str, i: int, n: int) -> int:
    depth = 0
    while i < n:
        c = s[i]
        if c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return n


def _match_angle(s: str, i: int, n: int) -> int:
    """Index of the ``>`` closing the generic list opened by ``<`` at ``i``.

    ``->`` is stepped over so a ``-> T`` arrow inside a generic bound does not
    unbalance the count."""
    depth = 0
    while i < n:
        if s[i:i + 2] == "->":
            i += 2
            continue
        c = s[i]
        if c == "<":
            depth += 1
        elif c == ">":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return n


def _expr_end(s: str, i: int, n: int) -> int:
    """End of a bracket-balanced expression/statement: a depth-0 ``;`` or newline,
    or the closing bracket of the enclosing group."""
    depth = 0
    while i < n:
        c = s[i]
        if c in "([{":
            depth += 1
        elif c in ")]}":
            if depth == 0:
                return i
            depth -= 1
        elif c == ";" and depth == 0:
            return i + 1
        elif c == "\n" and depth == 0:
            return i
        i += 1
    return n


def _find_fn_body(s: str, p: int, n: int) -> tuple[int | None, int | None, int]:
    """Locate a function/test/prop body starting at ``p`` (just after the name).

    Steps over an optional generic list, the parameter ``(...)``, the return
    type, and the ``needs``/``fails``/``provide`` effect clauses (whose own
    braces must not be mistaken for the body). Returns
    ``(scan_start, scan_end, item_end)``: the half-open span to scan for calls
    (the brace interior, or an ``= expr`` body), and the index to resume the
    item scan from. ``scan_start`` is ``None`` for a bodyless declaration.
    """
    q = _skip_ws(s, p, n)
    if q < n and s[q] == "<":
        q = _skip_ws(s, _match_angle(s, q, n) + 1, n)
    if q < n and s[q] == "(":
        q = _match_paren(s, q, n) + 1
    i = q
    while i < n:
        c = s[i]
        if c == "{":
            if _prev_word(s, i) in ("needs", "fails", "provide"):
                i = _match_brace(s, i, n) + 1
                continue
            bend = _match_brace(s, i, n)
            return i + 1, bend, bend + 1
        if c == ";":
            return None, None, i + 1
        if c == "}":
            return None, None, i
        if c == "=" and not (i + 1 < n and s[i + 1] == "=") and not (
            i > 0 and s[i - 1] in "!<>="
        ):
            j = _expr_end(s, i + 1, n)
            return i + 1, j, j
        i += 1
    return None, None, n


def _simple_type_name(s: str) -> str:
    """Leading bare type name of a header fragment: ``Vec<User>`` -> ``Vec``,
    ``a.b.Type`` -> ``Type``."""
    m = re.match(r'\s*((?:r#)?[A-Za-z_][\w.#]*)', s)
    if not m:
        return ""
    return m.group(1).replace("r#", "").split(".")[-1]


def extract_blood(path: Path) -> dict:
    """Extract items, type/method structure, and calls from a ``.blood`` file."""
    try:
        text = _read_source_text(path, warn=False)
    except Exception as exc:
        return {"nodes": [], "edges": [], "error": str(exc)}

    # Blank a leading ``#!`` shebang, then comments and string/char literals.
    prefix = ""
    if text.startswith("#!"):
        nl = text.find("\n")
        cut = len(text) if nl == -1 else nl
        prefix = "".join("\n" if ch == "\n" else " " for ch in text[:cut])
        body = text[cut:]
    else:
        body = text

    def _blank(m: re.Match) -> str:
        return "".join("\n" if ch == "\n" else " " for ch in m.group(0))

    blanked = prefix + _BLANK_RE.sub(_blank, body)
    n = len(blanked)
    str_path = str(path)
    stem = _file_stem(path)

    nodes: list[dict] = []
    edges: list[dict] = []
    seen_ids: set[str] = set()
    seen_edges: set[tuple[str, str, str]] = set()
    seen_call_pairs: set[tuple[str, str]] = set()
    raw_calls: list[dict] = []
    # label -> nid for same-file free functions, used to resolve bare calls.
    # A value of None marks a name declared by more than one free function,
    # which is therefore ambiguous and left to the cross-file resolver.
    free_fns: dict[str, str | None] = {}
    # (caller_nid, scan_start, scan_end) bodies to scan for calls once every
    # free function node is known.
    func_bodies: list[tuple[str, int, int]] = []
    # Declared type name -> its node id (None when the name is declared more than
    # once in this file, so a reference to it is ambiguous and dropped). Used to
    # resolve type references in signatures and fields to same-file type nodes.
    type_name_to_nid: dict[str, str | None] = {}
    # (source_nid, signature/field fragment, line, context) sites to scan for
    # type references once every type node is known (types may be forward-used).
    type_ref_sites: list[tuple[str, str, int, str]] = []

    def reg_type(name: str, nid: str) -> None:
        if name in type_name_to_nid and type_name_to_nid[name] != nid:
            type_name_to_nid[name] = None
        else:
            type_name_to_nid[name] = nid

    # Precomputed newline offsets: a file with thousands of call sites would
    # otherwise rescan from the start for every one (quadratic).
    _nl_offsets = [i for i, ch in enumerate(blanked) if ch == "\n"]

    def line_of(off: int) -> int:
        return bisect.bisect_left(_nl_offsets, off) + 1

    def add_node(nid: str, label: str, line: int) -> None:
        if nid not in seen_ids:
            seen_ids.add(nid)
            nodes.append({
                "id": nid, "label": label, "file_type": "code",
                "source_file": str_path, "source_location": f"L{line}",
            })

    def add_edge(src: str, tgt: str, relation: str, line: int,
                 context: str | None = None) -> None:
        key = (src, tgt, relation)
        if key in seen_edges:
            return
        seen_edges.add(key)
        edge: dict = {
            "source": src, "target": tgt, "relation": relation,
            "confidence": "EXTRACTED", "source_file": str_path,
            "source_location": f"L{line}", "weight": 1.0,
        }
        if context:
            edge["context"] = context
        edges.append(edge)

    file_nid = _make_id(str_path)
    add_node(file_nid, path.name, 1)

    # A file's ``namespace`` (declared at top level) is its module container, as
    # a Pascal unit header is. Items below hang off it rather than the file node.
    module_nid = file_nid
    nsm = _NS_RE.search(blanked)
    if nsm and blanked.count("{", 0, nsm.start()) == 0:
        ns_name = _unraw(nsm.group(1))
        ns_line = line_of(nsm.start())
        module_nid = _make_id(stem, "namespace", ns_name)
        add_node(module_nid, ns_name, ns_line)
        add_edge(file_nid, module_nid, "contains", ns_line)

    def add_free_fn(name: str, nid: str) -> None:
        label = f"{name}()"
        free_fns[label] = None if label in free_fns else nid

    def scan(start: int, end: int, container_nid: str, in_type: bool) -> None:
        """Walk items in ``[start, end)`` at one nesting level. ``in_type`` is
        True inside an ``impl``/``trait``/``service``/``layer``/``bundle`` body,
        where an ``fn`` is a method rather than a free function."""
        pos = start
        while pos < end:
            m = _ITEM_RE.search(blanked, pos, end)
            if not m:
                break
            kw = m.group("kw")
            kw_end = m.end()
            line = line_of(m.start())

            if kw == "namespace":
                dm = _DOTTED_RE.match(blanked, kw_end, end)
                if dm:
                    nn = _unraw(dm.group(1))
                    nnid = _make_id(stem, "namespace", nn)
                    add_node(nnid, nn, line)
                    add_edge(file_nid, nnid, "contains", line)
                    pos = _expr_end(blanked, dm.end(), end)
                else:
                    pos = kw_end
                continue

            if kw == "fn":
                # A function name may be dotted: ``fn std.Ordering.then(...)`` is
                # the method ``then`` on type ``Ordering`` (the capitalized last
                # qualifier), while ``fn std.num.by_key(...)`` is a free function
                # in module ``std.num`` (no capitalized qualifier).
                dm = _DOTTED_RE.match(blanked, kw_end, end)
                if not dm:
                    pos = kw_end
                    continue
                parts = _unraw(dm.group(1)).split(".")
                name = parts[-1]
                owner = (parts[-2] if len(parts) >= 2 and parts[-2][:1].isupper()
                         else None)
                bstart, bend, item_end = _find_fn_body(blanked, dm.end(), end)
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
                # The signature (params, return type, effect clauses) up to the
                # body is scanned later for references to declared types.
                sig_end = bstart if bstart is not None else item_end
                type_ref_sites.append((nid, blanked[dm.end():sig_end], line,
                                       "signature_type"))
                if bstart is not None:
                    func_bodies.append((nid, bstart, bend))
                pos = max(item_end, kw_end)
                continue

            if kw in ("struct", "enum", "trait", "service", "layer", "bundle"):
                # A type name may be namespace-qualified (``pub enum std.Option``,
                # ``service std.r#test.Asserts``); the last segment is the type.
                dm = _DOTTED_RE.match(blanked, kw_end, end)
                if not dm:
                    pos = kw_end
                    continue
                name = _unraw(dm.group(1)).split(".")[-1]
                nid = _make_id(stem, name)
                add_node(nid, name, line)
                add_edge(container_nid, nid, "contains", line)
                reg_type(name, nid)
                # Find the body ``{``: step over generics and any ``: Super``
                # clause (a ``layer``/``service`` can name a parent). A bodyless
                # forward declaration ends at ``;`` before any ``{``.
                q = _skip_ws(blanked, dm.end(), end)
                if q < end and blanked[q] == "<":
                    q = _match_angle(blanked, q, end) + 1
                bo = blanked.find("{", q, end)
                sc = blanked.find(";", q, end)
                if bo != -1 and (sc == -1 or bo < sc):
                    bend = _match_brace(blanked, bo, end)
                    if kw == "enum":
                        _scan_variants(bo + 1, bend, nid)
                    elif kw in _METHOD_CONTAINERS:
                        scan(bo + 1, bend, nid, in_type=True)
                    # A struct/enum body carries field and variant-payload types;
                    # link the type to each declared type it names.
                    if kw in ("struct", "enum"):
                        type_ref_sites.append(
                            (nid, blanked[bo + 1:bend], line, "field_type"))
                    pos = bend + 1
                else:
                    pos = sc + 1 if sc != -1 else max(q, kw_end)
                continue

            if kw == "impl":
                q = _skip_ws(blanked, kw_end, end)
                if q < end and blanked[q] == "<":
                    q = _skip_ws(blanked, _match_angle(blanked, q, end) + 1, end)
                brace = blanked.find("{", q, end)
                header = blanked[q:(brace if brace != -1 else end)]
                fm = re.search(r'\bfor\b', header)
                if fm:
                    trait_name = _simple_type_name(header[:fm.start()])
                    type_name = _simple_type_name(header[fm.end():])
                else:
                    trait_name = ""
                    type_name = _simple_type_name(header)
                if not type_name:
                    pos = brace + 1 if brace != -1 else end
                    continue
                type_nid = _make_id(stem, type_name)
                add_node(type_nid, type_name, line)
                reg_type(type_name, type_nid)
                if fm and trait_name:
                    same = _make_id(stem, trait_name)
                    trait_nid = same if same in seen_ids else _make_id(trait_name)
                    if trait_nid not in seen_ids:
                        add_node(trait_nid, trait_name, line)
                    add_edge(type_nid, trait_nid, "implements", line, context="impl")
                if brace != -1:
                    bend = _match_brace(blanked, brace, end)
                    scan(brace + 1, bend, type_nid, in_type=True)
                    pos = bend + 1
                else:
                    pos = end
                continue

            if kw in ("test", "prop"):
                tm = _TEST_NAME_RE.match(text, kw_end)
                tname = tm.group(1) if tm else ""
                nid = _make_id(stem, kw, tname or str(line))
                add_node(nid, f'{kw} "{tname}"', line)
                add_edge(module_nid, nid, "contains", line)
                after = tm.end() if tm else kw_end
                bstart, bend, item_end = _find_fn_body(blanked, after, end)
                if bstart is not None:
                    func_bodies.append((nid, bstart, bend))
                pos = max(item_end, kw_end)
                continue

            # const / type alias: a named declaration with no scannable body.
            im = _IDENT_RE.match(blanked, kw_end, end)
            if im:
                name = _unraw(im.group(1)).split(".")[-1]
                nid = _make_id(stem, name)
                add_node(nid, name, line)
                add_edge(container_nid, nid, "contains", line)
                if kw == "type":
                    reg_type(name, nid)
                pos = _expr_end(blanked, im.end(), end)
            else:
                pos = kw_end

    def _scan_variants(start: int, end: int, enum_nid: str) -> None:
        """Enum variants: the leading identifier of each depth-0 comma segment."""
        depth = 0
        seg_start = start
        bounds: list[tuple[int, int]] = []
        i = start
        while i < end:
            c = blanked[i]
            if c in "([{":
                depth += 1
            elif c in ")]}":
                depth -= 1
            elif c == "," and depth == 0:
                bounds.append((seg_start, i))
                seg_start = i + 1
            i += 1
        bounds.append((seg_start, end))
        for s, e in bounds:
            vm = _IDENT_RE.match(blanked, s, e)
            if not vm:
                continue
            vname = _unraw(vm.group(1))
            vline = line_of(vm.start(1))
            vnid = _make_id(enum_nid, vname)
            add_node(vnid, vname, vline)
            add_edge(enum_nid, vnid, "case_of", vline)

    # Manifest files (package.blood / workspace.blood / a migration) lead with
    # a ``Capitalized { ... }`` construct. Emit a node for it -- labelled by the
    # package ``name`` for a Package -- and a dependency edge per entry in its
    # ``deps`` list. String values come from ``text`` (blanked blanks their
    # interiors). The item scan then resumes after the manifest body.
    scan_start = 0
    first = _skip_ws(blanked, 0, n)
    mh = _MANIFEST_HEAD_RE.match(blanked, first)
    if mh:
        head = mh.group(1)
        bopen = mh.end() - 1
        bend = _match_brace(blanked, bopen, n)
        mline = line_of(mh.start())
        nmatch = _NAME_FIELD_RE.search(text, bopen, bend) if head == "Package" else None
        man_nid = _make_id(stem, head)
        add_node(man_nid, nmatch.group(1) if nmatch else head, mline)
        add_edge(file_nid, man_nid, "contains", mline)
        dm = _DEPS_RE.search(blanked, bopen, bend)
        if dm:
            lb = dm.end() - 1
            rb = _match_bracket(blanked, lb, bend)
            for d in _NAME_FIELD_RE.finditer(text, lb, rb):
                depname = d.group(1)
                dline = line_of(d.start())
                dep_nid = _make_id("pkg", depname)
                add_node(dep_nid, depname, dline)
                add_edge(man_nid, dep_nid, "imports", dline, context="dependency")
        scan_start = bend + 1

    scan(scan_start, n, module_nid, in_type=False)

    # Call edges. A bare ``helper()`` binds to a unique same-file free function;
    # a dotted ``obj.m()`` / ``std.sys.Fs.open()`` names a method on a receiver
    # whose type regex cannot resolve, so it is reported for the cross-file
    # resolver rather than guessed.
    for caller_nid, bstart, bend in func_bodies:
        for cm in _CALL_RE.finditer(blanked, bstart, bend):
            # An ``@name(...)`` is an attribute/annotation (@derive, @inline,
            # @intrinsic, @overflow, ...), not a function call.
            if cm.start() > 0 and blanked[cm.start() - 1] == "@":
                continue
            pathtext = re.sub(r'\s+', '', cm.group(1))
            raw_last = pathtext.split(".")[-1]
            callee = _unraw(raw_last)
            # A raw-identifier callee (``r#type()``) is deliberately a name, not
            # the keyword, so it is not filtered.
            if not callee or (not raw_last.startswith("r#")
                              and callee in _BLOOD_KEYWORDS):
                continue
            is_member = "." in _unraw(pathtext)
            call_line = line_of(cm.start())
            if is_member:
                raw_calls.append({
                    "caller_nid": caller_nid, "callee": callee,
                    "is_member_call": True, "source_file": str_path,
                    "source_location": f"L{call_line}",
                })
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

    # Type-reference edges. A function references the types in its signature
    # (parameters, return, effect clauses); a struct/enum references its field
    # and variant-payload types. Only names that resolve to a type declared in
    # this file are linked -- primitives, generic parameters and external types
    # have no local node and are skipped, which keeps precision high and avoids
    # god nodes. Cross-file type resolution is left to the shared resolvers.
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
