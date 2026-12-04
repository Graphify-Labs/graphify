"""Conservative structural extraction for classic Visual Basic 6 files.

This is deliberately line-oriented: VB6 has no maintained tree-sitter grammar,
and designer files contain a resource section that is not VB source. Unsupported
or ambiguous syntax is left unresolved rather than guessed.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from graphify.extractors.base import _file_stem, _make_id, _read_source_bytes


_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_CLASS_HEADER = re.compile(r"^\s*VERSION\s+1\.0\s+CLASS\s*$", re.I | re.M)
_VB_NAME = re.compile(r'^\s*Attribute\s+VB_Name\s*=\s*"[^"]+"', re.I | re.M)
_ATTRIBUTE_NAME = re.compile(r'^\s*Attribute\s+VB_Name\s*=\s*"([^"]+)"', re.I)
_FORM_HEADER = re.compile(r"^\s*Begin\s+VB\.Form\s+([A-Za-z_]\w*)", re.I | re.M)
_PROC = re.compile(
    r"^\s*(?:(Public|Private|Friend|Static)\s+)?"
    r"(Sub|Function|Property\s+(?:Get|Let|Set))\s+([A-Za-z_]\w*)\s*(\([^)]*\))?",
    re.I,
)
_DECLARE = re.compile(
    r'^\s*(?:(Public|Private|Friend)\s+)?Declare\s+(?:PtrSafe\s+)?'
    r'(Sub|Function)\s+([A-Za-z_]\w*)\b.*?\bLib\s+"([^"]+)"'
    r'(?:\s+Alias\s+"([^"]+)")?',
    re.I,
)
_MODULE_DECL = re.compile(
    r"^\s*(?:(Public|Private|Friend|Global|Dim|Static)\s+)?"
    r"(Const|Dim|Static|Type|Enum|Event|WithEvents)\s+([A-Za-z_]\w*)\b",
    re.I,
)
_MODULE_VAR = re.compile(
    r"^\s*(Public|Private|Friend|Global)\s+([A-Za-z_]\w*)\s*(?:\([^)]*\))?(?:\s+As\b.*)?$",
    re.I,
)
_CALL_PAREN = re.compile(r"(?<![.\w])([A-Za-z_]\w*)\s*\(")
_CALL_BARE = re.compile(
    r"^\s*(?:Call\s+)?([A-Za-z_]\w*)\s+([^=].*)$", re.I
)
_CALL_BARE_NOARGS = re.compile(r"^\s*(?:Call\s+)?([A-Za-z_]\w*)\s*$", re.I)
_KEYWORDS = {
    "if", "elseif", "while", "wend", "for", "each", "next", "do", "loop",
    "select", "case", "with", "end", "exit", "on", "error", "resume",
    "goto", "gosub", "return", "let", "set", "const", "dim", "redim",
    "erase", "open", "close", "print", "put", "get", "input", "line",
    "option", "attribute", "public", "private", "friend", "static",
    "function", "sub", "property", "declare", "type", "enum", "event",
    "raiseevent", "implements", "event", "addressof", "call", "else", "then",
    "until", "to", "step", "as", "is", "not", "and", "or", "xor", "mod",
    "byval", "byref", "optional", "paramarray", "nothing", "true", "false",
    "me", "mybase", "myclass", "new", "stop",
}


def is_vb6_class_file(data: bytes) -> bool:
    """High-confidence .cls discriminator; Apex/ObjectScript remain untouched."""
    head = data[:256 * 1024].decode("latin-1", errors="ignore").lstrip("\ufeffï»¿")
    first_line = next((line.strip() for line in head.splitlines() if line.strip()), "")
    return first_line.casefold() == "version 1.0 class" and bool(_VB_NAME.search(head))


def _logical_lines(source: str) -> list[tuple[int, str]]:
    """Join VB line continuations while preserving the first physical line."""
    physical = source.splitlines()
    result: list[tuple[int, str]] = []
    pending = ""
    start = 1
    for number, raw in enumerate(physical, 1):
        line = raw.strip()
        if not pending:
            start = number
        if line.endswith("_"):
            pending += line[:-1].rstrip() + " "
            continue
        result.append((start, pending + line))
        pending = ""
    if pending:
        result.append((start, pending.rstrip()))
    return result


def _strip_comment(line: str) -> str:
    """Remove apostrophe comments without treating apostrophes in strings as comments."""
    quoted = False
    i = 0
    while i < len(line):
        if line[i] == '"':
            if quoted and i + 1 < len(line) and line[i + 1] == '"':
                i += 2
                continue
            quoted = not quoted
        elif line[i] == "'" and not quoted:
            return line[:i].rstrip()
        i += 1
    return line.rstrip()


def _code_start(lines: list[tuple[int, str]], suffix: str) -> int:
    """Return the first code-line index, excluding designer/resource headers."""
    if suffix == ".bas":
        for i, (_line, text) in enumerate(lines):
            if _ATTRIBUTE_NAME.match(text):
                return i + 1
        return 0
    for i, (_line, text) in enumerate(lines):
        if _ATTRIBUTE_NAME.match(text):
            return i + 1
    # A malformed designer file without Attribute VB_Name is not safe to parse:
    # its BEGIN/END resource tree can look like source declarations.
    return len(lines)


def _argument_count(arguments: str | None) -> int:
    if not arguments:
        return 0
    body = arguments.strip()[1:-1].strip()
    if not body:
        return 0
    # Parameter and call lists are comma-separated at top level. This small
    # scanner respects strings and nested parentheses; it does not parse types.
    depth = 0
    quoted = False
    count = 1
    i = 0
    while i < len(body):
        char = body[i]
        if char == '"':
            if quoted and i + 1 < len(body) and body[i + 1] == '"':
                i += 2
                continue
            quoted = not quoted
        elif not quoted:
            if char == "(":
                depth += 1
            elif char == ")":
                depth = max(0, depth - 1)
            elif char == "," and depth == 0:
                count += 1
        i += 1
    return count


def extract_vb6(path: Path) -> dict:
    """Extract VB6 modules/classes and the code section of form files."""
    suffix = path.suffix.lower()
    try:
        source = _read_source_bytes(path).decode("utf-8", errors="replace").lstrip("\ufeff")
    except (OSError, UnicodeError) as exc:
        return {"nodes": [], "edges": [], "error": f"VB6 source read failed: {exc}"}

    if suffix == ".cls" and not is_vb6_class_file(source.encode("latin-1", errors="ignore")):
        return {"nodes": [], "edges": [], "error": "ambiguous .cls file is not a recognized VB6 class module"}
    lines = _logical_lines(source)
    code_index = _code_start(lines, suffix)
    if suffix == ".frm" and code_index == len(lines):
        return {"nodes": [], "edges": [], "error": "VB6 form has no Attribute VB_Name code boundary"}

    attribute_name = next(
        (m.group(1) for _n, line in lines if (m := _ATTRIBUTE_NAME.match(line))),
        None,
    )
    form_match = _FORM_HEADER.search(source) if suffix == ".frm" else None
    module_name = attribute_name or (form_match.group(1) if form_match else path.stem)
    owner_kind = {".bas": "module", ".cls": "class", ".frm": "form"}.get(suffix)
    if owner_kind is None:
        return {"nodes": [], "edges": [], "error": f"unsupported VB6 suffix: {suffix}"}

    source_file = str(path)
    file_id = _make_id(source_file)
    owner_id = _make_id(_file_stem(path), "vb6", owner_kind, module_name.casefold())
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    raw_calls: list[dict[str, Any]] = []
    seen_nodes: set[str] = set()
    seen_edges: set[tuple[str, str, str]] = set()
    methods: dict[str, list[str]] = {}
    current_method: str | None = None

    def add_node(
        nid: str, label: str, line: int, kind: str, *,
        callable_node: bool = False, metadata: dict[str, Any] | None = None,
    ) -> str:
        if nid not in seen_nodes:
            seen_nodes.add(nid)
            details: dict[str, Any] = {"language": "vb6", "kind": kind}
            if metadata:
                details.update(metadata)
            node: dict[str, Any] = {
                "id": nid, "label": label, "file_type": "code",
                "source_file": source_file, "source_location": f"L{line}",
                "metadata": details,
            }
            if callable_node:
                node["_callable"] = True
            nodes.append(node)
        return nid

    def add_edge(source_id: str, target_id: str, relation: str, line: int) -> None:
        key = (source_id, target_id, relation)
        if not source_id or not target_id or source_id == target_id or key in seen_edges:
            return
        seen_edges.add(key)
        edges.append({
            "source": source_id, "target": target_id, "relation": relation,
            "confidence": "EXTRACTED", "source_file": source_file,
            "source_location": f"L{line}", "weight": 1.0,
        })

    add_node(file_id, path.name, 1, "file")
    add_node(
        owner_id, module_name, 1, owner_kind,
        metadata={"name": module_name, "full_name": module_name},
    )
    add_edge(file_id, owner_id, "contains", 1)

    active_lines = lines[code_index:]
    for line_number, raw in active_lines:
        text = _strip_comment(raw).strip()
        if not text:
            continue

        declare = _DECLARE.match(text)
        if declare:
            visibility, declared_kind, name, library, alias = declare.groups()
            external_id = _make_id(owner_id, "declare", name.casefold(), str(line_number))
            node_id = add_node(
                external_id, name, line_number, "external_declaration",
                metadata={
                    "visibility": (visibility or "private").lower(),
                    "declaration_kind": declared_kind.lower(),
                    "library": library,
                    "alias": alias,
                },
            )
            add_edge(owner_id, node_id, "contains", line_number)
            continue

        proc = _PROC.match(text)
        if proc:
            visibility, proc_kind, name, arguments = proc.groups()
            normalized_kind = "property" if proc_kind.lower().startswith("property") else proc_kind.lower()
            method_id = _make_id(
                owner_id, "method", name.casefold(), normalized_kind, str(line_number)
            )
            method_id = add_node(
                method_id, f"{name}()", line_number, normalized_kind,
                callable_node=True,
                metadata={
                    "owner": module_name.casefold(), "name": name,
                    "visibility": (visibility or "private").lower(),
                    "arity": _argument_count(arguments),
                    "accessor": proc_kind.lower() if normalized_kind == "property" else None,
                },
            )
            add_edge(owner_id, method_id, "method", line_number)
            methods.setdefault(name.casefold(), []).append(method_id)
            current_method = method_id
            continue

        if re.match(r"^End\s+(?:Sub|Function|Property)\b", text, re.I):
            current_method = None
            continue

        if current_method is None:
            declaration = _MODULE_DECL.match(text)
            variable = _MODULE_VAR.match(text) if declaration is None else None
            if declaration or variable:
                if declaration:
                    visibility, declaration_kind, name = declaration.groups()
                    kind = "constant" if declaration_kind.lower() == "const" else "declaration"
                else:
                    visibility, name = variable.groups()
                    declaration_kind = "variable"
                    kind = "declaration"
                member_id = _make_id(owner_id, kind, name.casefold(), str(line_number))
                member_id = add_node(
                    member_id, name, line_number, kind,
                    metadata={
                        "visibility": (visibility or "private").lower(),
                        "declaration_kind": declaration_kind.lower(),
                    },
                )
                add_edge(owner_id, member_id, "contains", line_number)
            continue

        # Ignore quoted string contents so text such as "Foo(" is not a call.
        scan_text = re.sub(r'"(?:[^"]|"")*"', '""', text)
        candidates: list[tuple[str, int]] = []
        for match in _CALL_PAREN.finditer(scan_text):
            name = match.group(1)
            if name.casefold() not in _KEYWORDS:
                candidates.append((name, 0))
        bare = _CALL_BARE.match(scan_text)
        if bare:
            name = bare.group(1)
            if name.casefold() not in _KEYWORDS and "." not in scan_text.split()[0]:
                candidates.append((name, 1))
        elif (bare_noargs := _CALL_BARE_NOARGS.match(scan_text)):
            name = bare_noargs.group(1)
            if name.casefold() not in _KEYWORDS and "." not in scan_text.split()[0]:
                candidates.append((name, 0))
        seen_call_names: set[str] = set()
        for name, arity_hint in candidates:
            folded = name.casefold()
            if folded in seen_call_names:
                continue
            seen_call_names.add(folded)
            raw_calls.append({
                "caller_nid": current_method,
                "callee": name,
                "arity": arity_hint,
                "language": "vb6",
                "source_file": source_file,
                "source_location": f"L{line_number}",
            })

    return {"nodes": nodes, "edges": edges, "raw_calls": raw_calls}


def resolve_vb6_calls(
    per_file: list[dict], all_nodes: list[dict], all_edges: list[dict]
) -> None:
    """Bind a VB6 call only when exactly one source-backed procedure matches."""
    targets: dict[str, list[str]] = {}
    for node in all_nodes:
        metadata = node.get("metadata")
        if not isinstance(metadata, dict) or metadata.get("language") != "vb6":
            continue
        if metadata.get("kind") not in {"sub", "function", "property"}:
            continue
        name = metadata.get("name")
        if isinstance(name, str):
            targets.setdefault(name.casefold(), []).append(node["id"])

    existing = {
        (edge.get("source"), edge.get("target"))
        for edge in all_edges if edge.get("relation") == "calls"
    }
    for result in per_file:
        for call in result.get("raw_calls", []):
            if call.get("language") != "vb6":
                continue
            caller = call.get("caller_nid")
            candidates = targets.get(str(call.get("callee", "")).casefold(), [])
            if not isinstance(caller, str) or len(candidates) != 1:
                continue
            target = candidates[0]
            if target == caller or (caller, target) in existing:
                continue
            existing.add((caller, target))
            all_edges.append({
                "source": caller, "target": target, "relation": "calls",
                "context": "call", "confidence": "EXTRACTED",
                "confidence_score": 1.0, "source_file": call.get("source_file", ""),
                "source_location": call.get("source_location"),
                "weight": 1.0,
            })
