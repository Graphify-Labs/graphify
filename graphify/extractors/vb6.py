"""Deterministic line-oriented extractor for classic Visual Basic 6 (.frm, .bas, .cls)."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from graphify.extractors.base import _make_id, _read_source_text

_ATTR_NAME_RE = re.compile(r'^\s*Attribute\s+VB_Name\s*=\s*"([^"]+)"', re.IGNORECASE)
_BEGIN_FORM_RE = re.compile(r"^\s*Begin\s+(VB\.\w+|\w+\.\w+)\s+(\w+)\s*$", re.IGNORECASE)
_END_BLOCK_RE = re.compile(r"^\s*End\s*$", re.IGNORECASE)
_PROC_START_RE = re.compile(
    r"^\s*(?:(Public|Private|Friend)\s+)?(?:Static\s+)?"
    r"(Sub|Function|Property\s+Get|Property\s+Let|Property\s+Set)\s+([A-Za-z_]\w*)"
    r"(?:\s*\(|\s+As\b|\s*$)",
    re.IGNORECASE,
)
_PROC_END_RE = re.compile(r"^\s*End\s+(Sub|Function|Property)\b", re.IGNORECASE)
_DECLARE_RE = re.compile(
    r'^\s*(?:(Public|Private)\s+)?Declare\s+(Sub|Function)\s+([A-Za-z_]\w*)\s+'
    r'Lib\s+"([^"]+)"(?:\s+Alias\s+"([^"]+)")?',
    re.IGNORECASE,
)
_MODULE_DECL_RE = re.compile(
    r"^\s*(Public|Private|Global)\s+(?:(Const|Type|Enum)\s+)?([A-Za-z_]\w*)\b",
    re.IGNORECASE,
)
_TYPE_OR_ENUM_END_RE = re.compile(r"^\s*End\s+(Type|Enum)\b", re.IGNORECASE)
_CALL_STMT_RE = re.compile(
    r"\bCall\s+([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)\b",
    re.IGNORECASE,
)
_FUNC_CALL_RE = re.compile(
    r"\b([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)\s*\(",
)
_BARE_STMT_CALL_RE = re.compile(
    r"^\s*([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)(?:\s+[^=:\s].*)?$",
)

_VB6_KEYWORDS = frozenset({
    "and", "appactivate", "as", "beep", "byref", "byval", "call", "case", "chdir",
    "chdrive", "close", "const", "date", "debug", "declare", "defbool", "defbyte",
    "defcur", "defdate", "defdbl", "defdec", "defint", "deflng", "defobj", "defsng",
    "defstr", "defvar", "dim", "do", "doevents", "each", "else", "elseif", "empty",
    "end", "enum", "eqv", "erase", "error", "event", "exit", "false", "filecopy",
    "for", "friend", "function", "get", "global", "gosub", "goto", "if", "imp",
    "implements", "in", "input", "is", "kill", "let", "lib", "like", "line", "load",
    "lock", "loop", "lset", "me", "mkdir", "mod", "msgbox", "name", "new", "next",
    "not", "nothing", "null", "on", "open", "option", "optional", "or", "paramarray",
    "preserve", "print", "private", "property", "public", "put", "raiseevent",
    "randomize", "redim", "rem", "reset", "resume", "return", "rmdir", "rset",
    "seek", "select", "sendkeys", "set", "setattr", "static", "step", "stop", "sub",
    "then", "to", "true", "type", "typeof", "unload", "unlock", "until", "wend",
    "while", "width", "with", "withevents", "write", "xor",
})


def is_vb6_class_bytes(data: bytes) -> bool:
    """Return True when raw header bytes match a classic VB6 .cls module."""
    # Ignore C/Apex-style block and line comments so documented Apex .cls files
    # mentioning VB6 headers are not misrouted to the VB6 extractor.
    cleaned = re.sub(rb"/\*.*?\*/", b" ", data, flags=re.DOTALL)
    cleaned = re.sub(rb"(?m)^\s*//.*$", b"", cleaned)
    return (
        re.search(rb"(?im)^\s*VERSION\s+1\.0\s+CLASS\b", cleaned) is not None
        and re.search(rb'(?im)^\s*Attribute\s+VB_Name\s*=\s*"[^"]+"', cleaned) is not None
    )


def _strip_comment_and_strings(line: str) -> str:
    """Strip VB6 string literals and trailing `' ...` / `Rem ...` comments."""
    out: list[str] = []
    in_str = False
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == '"':
            if in_str and i + 1 < n and line[i + 1] == '"':
                i += 2
                continue
            in_str = not in_str
            out.append(" ")
            i += 1
            continue
        if not in_str and ch == "'":
            break
        out.append(" " if in_str else ch)
        i += 1
    cleaned = "".join(out)
    rem_match = re.match(r"^(\s*)Rem(?:\s|$)", cleaned, re.IGNORECASE)
    if rem_match:
        return rem_match.group(1)
    return cleaned


def _join_continuations(lines: list[str]) -> list[tuple[int, str]]:
    """Join VB6 ` _` line continuations, preserving starting 1-based line number."""
    joined: list[tuple[int, str]] = []
    buf: list[str] = []
    start_line = 1
    for lineno, raw in enumerate(lines, 1):
        stripped = raw.rstrip("\r\n")
        if not buf:
            start_line = lineno
        if stripped.endswith(" _") or stripped == "_":
            buf.append(stripped[:-1] if stripped.endswith(" _") else "")
            continue
        if buf:
            buf.append(stripped)
            joined.append((start_line, " ".join(buf)))
            buf = []
        else:
            joined.append((lineno, stripped))
    if buf:
        joined.append((start_line, " ".join(buf)))
    return joined


def _extract_call_targets(stmt: str) -> list[str]:
    """Extract candidate call targets from a single VB6 statement."""
    targets: list[str] = []
    seen: set[str] = set()

    def _record(name: str) -> None:
        base = name.split(".")[-1].lower()
        if not base or base in _VB6_KEYWORDS:
            return
        key = name.lower()
        if key not in seen:
            seen.add(key)
            targets.append(name)

    for m in _CALL_STMT_RE.finditer(stmt):
        _record(m.group(1))
    for m in _FUNC_CALL_RE.finditer(stmt):
        _record(m.group(1))
    if "=" not in stmt:
        m = _BARE_STMT_CALL_RE.match(stmt)
        if m:
            _record(m.group(1))
    return targets


def extract_vb6(path: Path) -> dict[str, Any]:
    """Extract nodes, calls, declares, controls, and declarations from a VB6 file."""
    try:
        source = _read_source_text(path)
    except OSError as exc:
        return {"nodes": [], "edges": [], "error": str(exc)}

    source_file = str(path)
    suffix = path.suffix.lower()
    raw_lines = source.splitlines()

    module_name = path.stem
    for line in raw_lines[:80]:
        m = _ATTR_NAME_RE.match(line)
        if m:
            module_name = m.group(1)
            break

    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    raw_calls: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_edges: set[tuple[str, str, str]] = set()

    def add_node(
        nid: str,
        label: str,
        line: int,
        *,
        kind: str,
        callable_node: bool = False,
        extra_meta: dict[str, Any] | None = None,
    ) -> str:
        if nid not in seen_ids:
            seen_ids.add(nid)
            meta: dict[str, Any] = {"language": "vb6", "kind": kind}
            if extra_meta:
                meta.update(extra_meta)
            item: dict[str, Any] = {
                "id": nid,
                "label": label,
                "file_type": "code",
                "source_file": source_file,
                "source_location": f"L{line}",
                "metadata": meta,
            }
            if callable_node:
                item["_callable"] = True
            nodes.append(item)
        return nid

    def add_edge(
        src: str,
        tgt: str,
        relation: str,
        line: int,
        *,
        confidence: str = "EXTRACTED",
    ) -> None:
        key = (src, tgt, relation)
        if key not in seen_edges:
            seen_edges.add(key)
            edges.append({
                "source": src,
                "target": tgt,
                "relation": relation,
                "confidence": confidence,
                "source_file": source_file,
                "source_location": f"L{line}",
            })

    container_kind = {".frm": "form", ".cls": "class", ".bas": "module"}.get(suffix, "module")
    container_id = add_node(
        _make_id(source_file, module_name),
        module_name,
        1,
        kind=container_kind,
    )

    # Phase 1: .frm Begin ... End control tree (precedes Attribute VB_Name / code)
    code_start_idx = 0
    if suffix == ".frm":
        depth = 0
        saw_begin = False
        parent_stack: list[str] = [container_id]
        for idx, raw in enumerate(raw_lines):
            if _ATTR_NAME_RE.match(raw) or _PROC_START_RE.match(raw):
                code_start_idx = idx
                break
            m_begin = _BEGIN_FORM_RE.match(raw)
            if m_begin:
                saw_begin = True
                ctrl_type, ctrl_name = m_begin.group(1), m_begin.group(2)
                if depth == 0 and ctrl_type.lower().endswith(".form"):
                    parent_stack.append(container_id)
                else:
                    ctrl_id = add_node(
                        _make_id(source_file, f"{module_name}.{ctrl_name}"),
                        ctrl_name,
                        idx + 1,
                        kind="control",
                        extra_meta={"control_type": ctrl_type},
                    )
                    add_edge(parent_stack[-1], ctrl_id, "contains", idx + 1)
                    parent_stack.append(ctrl_id)
                depth += 1
            elif saw_begin and _END_BLOCK_RE.match(raw):
                depth = max(0, depth - 1)
                if len(parent_stack) > 1:
                    parent_stack.pop()
                if depth == 0:
                    code_start_idx = idx + 1
                    break

    logical_lines = _join_continuations(raw_lines[code_start_idx:])
    line_offset = code_start_idx

    # Phase 2: Collect procedures, declares, and module-level declarations
    local_callables: dict[str, str] = {}
    proc_bodies: list[tuple[str, str, str, int, str]] = []
    current_proc_id: str | None = None
    current_proc_name: str = ""
    current_proc_kind: str = ""
    in_type_or_enum = False

    for rel_line, stmt_raw in logical_lines:
        lineno = line_offset + rel_line
        m_decl = _DECLARE_RE.match(stmt_raw) if current_proc_id is None and not in_type_or_enum else None
        if m_decl:
            decl_vis = (m_decl.group(1) or "public").lower()
            decl_name = m_decl.group(3)
            lib_name = m_decl.group(4)
            decl_id = add_node(
                _make_id(source_file, f"declare.{decl_name}"),
                decl_name,
                lineno,
                kind="declare",
                callable_node=True,
                extra_meta={"lib": lib_name, "module": module_name, "vb6_kind": "declare", "visibility": decl_vis},
            )
            add_edge(container_id, decl_id, "contains", lineno)
            local_callables.setdefault(decl_name.lower(), decl_id)
            continue

        stmt = _strip_comment_and_strings(stmt_raw).strip()
        if not stmt:
            continue
        if re.match(r"^(?:VERSION|BEGIN|END|Attribute|Option)\b", stmt, re.IGNORECASE) and current_proc_id is None and not _PROC_START_RE.match(stmt):
            if not _PROC_END_RE.match(stmt) and not _TYPE_OR_ENUM_END_RE.match(stmt):
                continue

        if in_type_or_enum:
            if _TYPE_OR_ENUM_END_RE.match(stmt):
                in_type_or_enum = False
            continue

        if current_proc_id is not None:
            if _PROC_END_RE.match(stmt):
                current_proc_id = None
                current_proc_name = ""
                current_proc_kind = ""
            else:
                for sub_stmt in stmt.split(":"):
                    sub_stmt = sub_stmt.strip()
                    if sub_stmt:
                        proc_bodies.append((current_proc_id, current_proc_name, current_proc_kind, lineno, sub_stmt))
            continue

        m_proc = _PROC_START_RE.match(stmt)
        if m_proc:
            proc_vis = (m_proc.group(1) or "public").lower()
            proc_kind_raw = " ".join(m_proc.group(2).lower().split())
            proc_name = m_proc.group(3)
            kind = "property" if proc_kind_raw.startswith("property") else proc_kind_raw
            proc_id = add_node(
                _make_id(source_file, f"{module_name}.{proc_name}.{proc_kind_raw}"),
                proc_name,
                lineno,
                kind=kind,
                callable_node=True,
                extra_meta={"module": module_name, "vb6_kind": proc_kind_raw, "visibility": proc_vis},
            )
            add_edge(container_id, proc_id, "contains", lineno)
            local_callables.setdefault(proc_name.lower(), proc_id)
            current_proc_id = proc_id
            current_proc_name = proc_name
            current_proc_kind = proc_kind_raw
            continue

        m_mod = _MODULE_DECL_RE.match(stmt)
        if m_mod:
            decl_subkind = (m_mod.group(2) or "declaration").lower()
            decl_name = m_mod.group(3)
            decl_id = add_node(
                _make_id(source_file, f"{module_name}.{decl_name}"),
                decl_name,
                lineno,
                kind=decl_subkind,
            )
            add_edge(container_id, decl_id, "contains", lineno)
            if decl_subkind in ("type", "enum"):
                in_type_or_enum = True

    # Phase 3: Extract local calls and defer cross-module calls
    for proc_id, proc_name, proc_kind_raw, lineno, sub_stmt in proc_bodies:
        for target in _extract_call_targets(sub_stmt):
            t_lower = target.lower()
            if "." not in target:
                if t_lower == proc_name.lower():
                    continue
                local_target = local_callables.get(t_lower)
                if local_target is not None:
                    add_edge(proc_id, local_target, "calls", lineno)
                    continue
            raw_calls.append({
                "caller_id": proc_id,
                "caller_name": proc_name,
                "caller_kind": proc_kind_raw,
                "target": target,
                "source_file": source_file,
                "line": lineno,
            })

    return {
        "nodes": nodes,
        "edges": edges,
        "vb6_calls": raw_calls,
        "vb6_module": module_name,
    }


def resolve_vb6_calls(
    extractions: list[dict],
    all_nodes: list[dict] | None = None,
    all_edges: list[dict] | None = None,
) -> list[dict]:
    """Resolve cross-module VB6 calls, failing closed on ambiguous bare names."""
    qualified_index: dict[tuple[str, str], list[str]] = {}
    bare_index: dict[str, list[str]] = {}
    indexed_nids: set[str] = set()

    def _index_callable(node: dict[str, Any], mod_name: str | None) -> None:
        meta = node.get("metadata") or {}
        if isinstance(meta, dict) and str(meta.get("visibility", "")).lower() == "private":
            return
        label = node.get("label")
        nid = node.get("id")
        if not label or not nid or nid in indexed_nids:
            return
        indexed_nids.add(nid)
        bare_index.setdefault(str(label).lower(), []).append(nid)
        if mod_name:
            qualified_index.setdefault((str(mod_name).lower(), str(label).lower()), []).append(nid)

    for ext in extractions:
        mod_name = ext.get("vb6_module")
        if not mod_name:
            continue
        for node in ext.get("nodes", []):
            if node.get("_callable"):
                _index_callable(node, str(mod_name))

    if all_nodes:
        for node in all_nodes:
            meta = node.get("metadata") or {}
            if not isinstance(meta, dict):
                continue
            mod_name = meta.get("module")
            source_file_lower = str(node.get("source_file", "")).lower()
            is_vb6_callable = source_file_lower.endswith((".frm", ".bas", ".cls")) and (
                "vb6_kind" in meta
                or (
                    meta.get("kind") in {"sub", "function", "property", "declare"}
                    and bool(mod_name)
                )
            )
            if is_vb6_callable:
                _index_callable(node, str(mod_name) if mod_name else None)

    new_edges: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = {
        (e["source"], e["target"], e["relation"])
        for e in (all_edges or ())
        if isinstance(e, dict) and "source" in e and "target" in e and "relation" in e
    }
    for ext in extractions:
        local_callers_by_kind: dict[tuple[str, str], dict[str, Any]] = {}
        local_callers_by_name: dict[str, dict[str, Any]] = {}
        for node in ext.get("nodes", []):
            if not (node.get("_callable") and node.get("label") and node.get("id")):
                continue
            lname = str(node["label"]).lower()
            vb6_kind = str((node.get("metadata") or {}).get("vb6_kind", "")).lower()
            if vb6_kind:
                local_callers_by_kind.setdefault((lname, vb6_kind), node)
            local_callers_by_name.setdefault(lname, node)

        for call in ext.get("vb6_calls", []):
            cname = str(call.get("caller_name", "")).lower()
            ckind = str(call.get("caller_kind", "")).lower()
            caller_node = (
                local_callers_by_kind.get((cname, ckind))
                if ckind
                else None
            ) or local_callers_by_name.get(cname)
            caller_id = caller_node["id"] if caller_node is not None else call["caller_id"]
            source_file = caller_node.get("source_file", call["source_file"]) if caller_node is not None else call["source_file"]
            target = str(call["target"])
            if "." in target:
                mod_part, sym_part = target.split(".", 1)
                matches = qualified_index.get((mod_part.lower(), sym_part.lower()), [])
            else:
                matches = bare_index.get(target.lower(), [])
            if len(matches) != 1:
                continue
            target_id = matches[0]
            if target_id == caller_id:
                continue
            key = (caller_id, target_id, "calls")
            if key in seen:
                continue
            seen.add(key)
            edge = {
                "source": caller_id,
                "target": target_id,
                "relation": "calls",
                "confidence": "INFERRED",
                "source_file": source_file,
                "source_location": f"L{call['line']}",
                "_vb6_resolved": True,
            }
            new_edges.append(edge)
            if all_edges is not None:
                all_edges.append(edge)
    return new_edges
