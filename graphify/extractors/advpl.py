"""AdvPL/TLPP structural extractor (scanner based, no tree-sitter).

Also holds ``resolve_advpl_references``, the cross-file pass for the language.
Protheus names have visibility rules the shared bare-name pass does not know:

- ``U_Name()`` reaches a ``User Function Name`` and nothing else;
- a bare ``Name()`` reaches a ``Function`` or a ``Static Function`` of the same
  file, never a method: ``Date()`` is a built-in even when a class declares one;
- ``Class():Method()``, ``Self:Method()`` and ``::Method()`` name their class.

Not covered: macro expansion (``&cName.()``), conditional compilation, methods
called on a value whose class is not visible in the same function, and tables
used only through an alias (``SA1->A1_COD``), which may be a work area.
"""
from __future__ import annotations

import re
from bisect import bisect_right
from collections import defaultdict
from pathlib import Path

from graphify.extractors.base import _file_stem, _make_id, _read_source_text
from graphify.paths import disambiguate_ambiguous_candidates


# One left-to-right scan, so a quote inside a comment does not open a string and
# a comment marker inside a string does not open a comment. A line that starts
# with `*` is a comment unless the previous line continues with `;`.
_COMMENT_OR_STRING_RE = re.compile(
    r"(?P<comment>/\*[\s\S]*?\*/|//[^\n]*|&&[^\n]*"
    r"|(?<!;\n)^[ \t]*\*[^\n]*)"
    r"|\"[^\"\n]*\"|'[^'\n]*'",
    re.MULTILINE,
)
_EMBEDDED_SQL_RE = re.compile(r"\bbeginsql\b[\s\S]*?\bendsql\b", re.IGNORECASE)
# `.And.Name()` would read as a dotted name otherwise.
_DOTTED_LITERAL_RE = re.compile(r"\.(?:and|or|not|t|f)\.", re.IGNORECASE)

_INCLUDE_RE = re.compile(
    r"^\s*#\s*include\s*[<\"']([^>\"'\n]+)[>\"']", re.IGNORECASE | re.MULTILINE
)
_FUNCTION_RE = re.compile(
    r"^[ \t]*(?:(user|static|main)[ \t]+)?function[ \t]+([A-Za-z_]\w*)[ \t]*(?:\(|$)",
    re.IGNORECASE | re.MULTILINE,
)
_CLASS_RE = re.compile(
    r"^[ \t]*class[ \t]+([A-Za-z_]\w*)"
    r"(?:[ \t]+from[ \t]+(?:longnameclass[ \t]+)?([A-Za-z_][\w.]*))?",
    re.IGNORECASE | re.MULTILINE,
)
_ENDCLASS_RE = re.compile(r"^\s*end\s*class\b", re.IGNORECASE | re.MULTILINE)
_METHOD_DECL_RE = re.compile(
    r"^\s*(?:(?:public|private|protected|static)\s+)*method\s+([A-Za-z_]\w*)\s*\(",
    re.IGNORECASE | re.MULTILINE,
)
_METHOD_IMPL_RE = re.compile(
    r"^\s*method\s+([A-Za-z_]\w*)\s*\([^\n]*?\)"
    r"(?:\s+as\s+[A-Za-z_][\w.]*)?\s+class\s+([A-Za-z_]\w*)\b",
    re.IGNORECASE | re.MULTILINE,
)
# Web services: `WSRESTFUL Name` / `WSSERVICE Name` declare a class and
# `WSMETHOD GET [id] [WSRECEIVE ...] WSSERVICE Name` implements a method of it.
_WS_CLASS_RE = re.compile(
    r"^[ \t]*ws(?:restful|service|client|struct)[ \t]+([A-Za-z_]\w*)",
    re.IGNORECASE | re.MULTILINE,
)
_WS_METHOD_IMPL_RE = re.compile(
    r"^[ \t]*wsmethod[ \t]+(\w+)(?:[ \t]+(?!ws(?:receive|send|service|rest|restful|client)\b)(\w+))?"
    r"(?:[^;\n]|;[ \t]*\n)*?[ \t]ws(?:service|restful|rest|client)[ \t]+([A-Za-z_]\w*)",
    re.IGNORECASE | re.MULTILINE,
)

_CALL_RE = re.compile(r"(?<![\w:>.&])(?:[A-Za-z_]\w*\.)*([A-Za-z_]\w*)\s*\(")
_STATIC_CALL_RE = re.compile(
    r"\bstaticcall\s*\(\s*(\w+)\s*,\s*([A-Za-z_]\w*)", re.IGNORECASE
)
_NEW_LOCAL_RE = re.compile(
    r"\b([A-Za-z_]\w*)\s*:=\s*(?:([A-Za-z_]\w*)\s*\(\s*\)\s*:\s*new\s*\()?", re.IGNORECASE
)
_MEMBER_CALL_RE = re.compile(
    r"(?:(?<![\w.:)\]])(?P<ctor>[A-Za-z_]\w*)\s*\(\s*\)\s*:"
    r"|(?<![\w.:>])(?P<var>[A-Za-z_]\w*)\s*:"
    r"|(?<![\w:)\]])(?P<self>::))\s*(?P<name>[A-Za-z_]\w*)\s*\("
)

# Names carried by string literals.
_USER_STRING_RE = re.compile(
    r"\bexecblock\s*\(\s*[\"']\s*(?:u_)?([A-Za-z_]\w*)|[\"']\s*u_([A-Za-z_]\w*)", re.IGNORECASE
)
# MVC loads `ViewDef`/`ModelDef`/`MenuDef` of the named source file.
_MVC_STRING_RE = re.compile(
    r"\bfwload(model|view|menu)(?:def)?\s*\(\s*[\"'](\w+)[\"']"
    r"|[\"'](view|model|menu)def\.(\w+)[\"']",
    re.IGNORECASE,
)
_PARAMETER_RE = re.compile(
    r"\b(?:getmv|supergetmv|getnewpar|putmv|putmvpar)\s*\(\s*[\"']\s*([A-Za-z]\w*)\s*[\"']",
    re.IGNORECASE,
)
_TABLE_RE = re.compile(
    r"\b(?:retsqlname|xfilial|fwxfilial|posicione)\s*\(\s*[\"']([A-Za-z]\w{2})[\"']"
    r"|%table:([A-Za-z]\w{2})\b",
    re.IGNORECASE,
)

_NON_CALLS = frozenset({
    "and", "begin", "case", "catch", "class", "do", "else", "elseif",
    "end", "endcase", "endclass", "enddo", "endif", "endsequence",
    "endtry", "exit", "for", "function", "if", "method", "next", "or",
    "recover", "return", "sequence", "static", "staticcall", "switch", "try",
    "user", "while",
})


def _mask(match: re.Match[str]) -> str:
    """Hide syntax while preserving offsets and line numbers."""
    return re.sub(r"[^\n]", " ", match.group(0))


def _resolve_include(path: Path, reference: str) -> Path | None:
    relative = Path(reference.replace("\\", "/"))
    candidate = path.parent / relative
    if candidate.is_file():
        return candidate.resolve()
    # Protheus sources commonly uppercase include paths. Resolve each relative
    # component locally without guessing external AppServer include paths.
    current = path.parent
    try:
        for part in relative.parts:
            if part == "..":
                current = current.parent
                continue
            current = next(
                child for child in current.iterdir()
                if child.name.casefold() == part.casefold()
            )
        return current.resolve() if current.is_file() else None
    except (OSError, StopIteration):
        return None


def extract_advpl(path: Path) -> dict:
    """Extract AdvPL/TLPP declarations, includes, calls, parameters and tables."""
    try:
        # cp1252 is the normal encoding of these files, not worth a warning.
        source = _read_source_text(path, warn=False).removeprefix("\ufeff")
    except OSError:
        return {"nodes": [], "edges": []}

    str_path = str(path)
    stem = _file_stem(path)
    file_nid = _make_id(str_path)
    nodes: list[dict] = []
    edges: list[dict] = []
    raw_calls: list[dict] = []
    seen_nodes: set[str] = set()
    seen_edges: set[tuple[str, str, str]] = set()
    seen_calls: set[tuple] = set()

    # `text` keeps strings, `code` does not; both keep every offset of `source`.
    text = _COMMENT_OR_STRING_RE.sub(lambda m: _mask(m) if m["comment"] else m[0], source)
    code = _COMMENT_OR_STRING_RE.sub(_mask, source)
    code = _DOTTED_LITERAL_RE.sub(_mask, _EMBEDDED_SQL_RE.sub(_mask, code))
    newlines = [match.start() for match in re.finditer("\n", source)]

    def line_at(offset: int) -> int:
        return bisect_right(newlines, offset - 1) + 1

    def add_node(
        nid: str,
        label: str,
        line: int | None,
        *,
        source_file: str = str_path,
        kind: str | None = None,
        file_type: str = "code",
    ) -> None:
        if nid in seen_nodes:
            return
        seen_nodes.add(nid)
        node: dict = {
            "id": nid,
            "label": label,
            "file_type": file_type,
            "source_file": source_file,
            "source_location": f"L{line}" if line is not None else "",
        }
        if kind:
            node["metadata"] = {"language": "advpl", "kind": kind}
        nodes.append(node)

    def add_edge(
        source_id: str, target_id: str, relation: str, line: int, context: str | None = None
    ) -> None:
        key = (source_id, target_id, relation)
        if key in seen_edges:
            return
        seen_edges.add(key)
        edges.append({
            "source": source_id,
            "target": target_id,
            "relation": relation,
            "context": context,
            "confidence": "EXTRACTED",
            "confidence_score": 1.0,
            "source_file": str_path,
            "source_location": f"L{line}",
            "weight": 1.0,
        })

    def add_raw_call(caller: str, form: str, callee: str, scope: str, offset: int) -> None:
        key = (caller, form, callee.casefold(), scope.casefold())
        if key in seen_calls:
            return
        seen_calls.add(key)
        raw_calls.append({
            "callee": callee.casefold(),
            "caller_nid": caller,
            "language": "advpl",
            "source_file": str_path,
            "source_location": f"L{line_at(offset)}",
            "is_member_call": form in ("member", "typed_member"),
            "advpl_form": form,
            "advpl_scope": scope.casefold(),
        })

    add_node(file_nid, path.name, 1)

    for match in _INCLUDE_RE.finditer(text):
        reference = match.group(1).strip()
        resolved = _resolve_include(path, reference)
        if resolved is None:
            target_nid = _make_id("advpl-include", reference.casefold())
            add_node(target_nid, reference, None, source_file="")
        else:
            target_nid = _make_id(str(resolved))
            add_node(target_nid, resolved.name, 1, source_file=str(resolved))
        add_edge(file_nid, target_nid, "imports", line_at(match.start(1)), "import")

    # (start, body start, node, class name for a method)
    callables: list[tuple[int, int, str, str]] = []
    # (visibility, name) -> node; a `U_` name and a bare one never meet.
    functions: dict[tuple[bool, str], str] = {}
    for match in _FUNCTION_RE.finditer(code):
        kind = (match.group(1) or "public").lower()
        name = match.group(2)
        nid = _make_id(stem, name.casefold())
        line = line_at(match.start())
        add_node(nid, f"{name}()", line, kind=f"{kind}_function")
        add_edge(file_nid, nid, "contains", line)
        functions[(kind == "user", name.casefold())] = nid
        callables.append((match.start(), match.end(), nid, ""))

    classes: dict[str, str] = {}

    def add_class(name: str, offset: int) -> str:
        nid = classes.get(name.casefold())
        if nid is None:
            nid = _make_id(stem, name.casefold())
            if nid in seen_nodes:  # sources often pair a class with a same-named function
                nid = _make_id(stem, name.casefold(), "class")
            classes[name.casefold()] = nid
            add_node(nid, name, line_at(offset), kind="class")
            add_edge(file_nid, nid, "contains", line_at(offset))
        return nid

    def add_method(class_nid: str, name: str, offset: int) -> str:
        nid = _make_id(class_nid, name.casefold())
        add_node(nid, f".{name}()", line_at(offset), kind="method")
        add_edge(class_nid, nid, "method", line_at(offset))
        return nid

    class_starts: list[int] = []
    for match in _CLASS_RE.finditer(code):
        class_nid = add_class(match.group(1), match.start())
        class_starts.append(match.start())
        if match.group(2):
            base = match.group(2)
            line = line_at(match.start())
            base_nid = _make_id(base.casefold())
            if base_nid not in seen_nodes:
                # Same stub shape as the other extractors, so the corpus pass
                # rewires it to the real class even when a file shares its id.
                add_node(base_nid, base, None, source_file="")
                nodes[-1]["origin_file"] = str_path
            add_edge(class_nid, base_nid, "inherits", line)
        end_match = _ENDCLASS_RE.search(code, match.end())
        body_end = end_match.start() if end_match else len(code)
        for method_match in _METHOD_DECL_RE.finditer(code, match.end(), body_end):
            add_method(class_nid, method_match.group(1), method_match.start(1))
    for match in _WS_CLASS_RE.finditer(code):
        add_class(match.group(1), match.start())
        class_starts.append(match.start())

    for match in _METHOD_IMPL_RE.finditer(code):
        name, class_name = match.groups()
        nid = add_method(add_class(class_name, match.start(1)), name, match.start(1))
        callables.append((match.start(1), match.end(), nid, class_name))
    for match in _WS_METHOD_IMPL_RE.finditer(code):
        verb, identifier, class_name = match.groups()
        name = f"{verb} {identifier}" if identifier else verb
        nid = add_method(add_class(class_name, match.start(1)), name, match.start(1))
        callables.append((match.start(1), match.end(), nid, class_name))

    boundaries = sorted({entry[0] for entry in callables} | set(class_starts) | {len(code)})
    for start, body_start, caller, class_name in callables:
        body_end = boundaries[bisect_right(boundaries, start)]

        for match in _CALL_RE.finditer(code, body_start, body_end):
            name = match.group(1).casefold()
            if name in _NON_CALLS:
                continue
            # `Static Function U_Name` exists too: there the prefix is the name.
            is_user = name.startswith("u_") and (False, name) not in functions
            if is_user:
                name = name[2:]
            elif "." in match.group(0):
                continue
            target = functions.get((is_user, name))
            if target is not None:
                add_edge(caller, target, "calls", line_at(match.start(1)), "call")
            else:
                add_raw_call(caller, "user" if is_user else "public", name, "", match.start(1))
        for match in _STATIC_CALL_RE.finditer(code, body_start, body_end):
            add_raw_call(caller, "in_file", match.group(2), match.group(1), match.start())

        # A local has a known class only when every assignment builds the same one.
        built: dict[str, set[str]] = defaultdict(set)
        for match in _NEW_LOCAL_RE.finditer(code, body_start, body_end):
            built[match.group(1).casefold()].add((match.group(2) or "").casefold())
        for match in _MEMBER_CALL_RE.finditer(code, body_start, body_end):
            variable = (match["var"] or "").casefold()
            if match["ctor"]:
                form, scope = "member", match["ctor"]
            elif match["self"] or variable == "self":
                form, scope = "member", class_name
            else:
                types = built.get(variable, set())
                form, scope = "typed_member", next(iter(types)) if len(types) == 1 else ""
            if scope:
                add_raw_call(caller, form, match["name"], scope, match.start("name"))

        for match in _USER_STRING_RE.finditer(text, body_start, body_end):
            add_raw_call(caller, "user_string", match.group(1) or match.group(2), "", match.start())
        for match in _MVC_STRING_RE.finditer(text, body_start, body_end):
            part = match.group(1) or match.group(3)
            source_name = match.group(2) or match.group(4)
            add_raw_call(caller, "in_file", f"{part}def", source_name, match.start())

        for pattern, kind in ((_PARAMETER_RE, "parameter"), (_TABLE_RE, "table")):
            for match in pattern.finditer(text, body_start, body_end):
                name = next(group for group in match.groups() if group).upper()
                nid = _make_id(f"advpl-{kind}", name.casefold())
                add_node(nid, name, None, source_file="", kind=kind, file_type="concept")
                add_edge(caller, nid, "references", line_at(match.start()), kind)

    return {
        "nodes": nodes,
        "edges": edges,
        "raw_calls": raw_calls,
        "input_tokens": 0,
        "output_tokens": 0,
    }


def resolve_advpl_references(
    per_file: list[dict], all_nodes: list[dict], all_edges: list[dict]
) -> None:
    """Bind AdvPL/TLPP calls to declarations in other files; see the module docs."""
    functions: dict[tuple[str, str], list[str]] = defaultdict(list)
    classes: dict[str, list[str]] = defaultdict(list)
    label_of: dict[str, str] = {}
    source_of: dict[str, str] = {}
    for node in all_nodes:
        nid = node["id"]
        label_of[nid] = str(node.get("label") or "")
        metadata = node.get("metadata") or {}
        if metadata.get("language") != "advpl" or not node.get("source_file"):
            continue
        source_of[nid] = str(node["source_file"])
        kind = metadata.get("kind")
        if kind == "class":
            classes[label_of[nid].casefold()].append(nid)
        elif kind in ("user_function", "static_function", "public_function", "main_function"):
            form = {"user_function": "user", "static_function": "static"}.get(kind, "public")
            functions[(form, label_of[nid][:-2].casefold())].append(nid)

    container: dict[str, str] = {}
    imports: dict[str, set[str]] = defaultdict(set)
    bases: dict[str, list[str]] = defaultdict(list)
    methods: dict[str, dict[str, str]] = defaultdict(dict)
    linked: set[tuple[str, str]] = set()
    for edge in all_edges:
        relation, source, target = edge.get("relation"), edge["source"], edge["target"]
        if relation in ("contains", "method"):
            container[target] = source
            if relation == "method":
                methods[source][label_of.get(target, "")[1:-2].casefold()] = target
        elif relation == "imports":
            imports[source].add(target)
        elif relation == "inherits":
            bases[source].append(target)
        elif relation in ("calls", "indirect_call"):
            linked.add((source, target))

    def file_of(nid: str) -> str:
        while nid in container:
            nid = container[nid]
        return nid

    def pick(candidates: list[str], call: dict) -> tuple[str | None, bool]:
        """The one declaration meant, and whether an include names its file."""
        file_nid = file_of(call["caller_nid"])
        local = [nid for nid in candidates if file_of(nid) == file_nid]
        included = [nid for nid in candidates if file_of(nid) in imports[file_nid]]
        for evident in (local, included):
            if len(evident) == 1:
                return evident[0], True
        return disambiguate_ambiguous_candidates(
            candidates, {nid: source_of[nid] for nid in candidates}, call["source_file"]
        ), False

    def find_method(class_nid: str, name: str, call: dict) -> str | None:
        visited: set[str] = set()
        while class_nid not in visited:
            visited.add(class_nid)
            if name in methods[class_nid]:
                return methods[class_nid][name]
            if not bases[class_nid]:
                return None
            base = bases[class_nid][0]
            if base not in source_of:
                # `From LongNameClass name.space.Base`: classes are labelled bare.
                short_name = label_of.get(base, "").rsplit(".", 1)[-1].casefold()
                base = pick(classes.get(short_name, []), call)[0] or base
            class_nid = base
        return None

    for result in per_file:
        for call in result.get("raw_calls", []):
            if call.get("language") != "advpl":
                continue
            caller, name = call["caller_nid"], call["callee"]
            form, scope = call["advpl_form"], call["advpl_scope"]
            relation, evident = "calls", False
            if form in ("member", "typed_member"):
                class_nid, _ = pick(classes.get(scope, []), call)
                target = find_method(class_nid, name, call) if class_nid else None
                if target is None and name == "new":
                    target = class_nid  # built with a constructor it does not declare
                evident = form == "member"
            elif form == "in_file":
                target, _ = pick([
                    nid for nid in functions.get(("static", name), [])
                    if Path(source_of[nid].replace("\\", "/")).stem.casefold() == scope
                ], call)
            elif form == "user_string":
                target, _ = pick(functions.get(("user", name), []), call)
                relation = "indirect_call"
            else:
                target, evident = pick(functions.get((form, name), []), call)
            if target is None or target == caller or (caller, target) in linked:
                continue
            linked.add((caller, target))
            all_edges.append({
                "source": caller,
                "target": target,
                "relation": relation,
                "context": "call" if relation == "calls" else "string",
                "confidence": "EXTRACTED" if evident else "INFERRED",
                "confidence_score": 1.0 if evident else 0.85,
                "source_file": call["source_file"],
                "source_location": call["source_location"],
                "weight": 1.0,
            })
