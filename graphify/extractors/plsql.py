"""Oracle PL/SQL call flow.

``extract_sql`` finds the packages, routines and triggers of a SQL file and the
span of each body. This module reads the calls out of such a body
(:func:`plsql_body_calls`) and binds them once every file is extracted
(:func:`resolve_plsql_calls`).

A PL/SQL call looks like other things: ``f(1)`` may index a collection and
``a.b`` may be a record field. So a reference counts only when it is not hidden
by a parameter, local declaration, cursor or table alias, and it becomes an edge
only when exactly one known routine answers to the name. Dynamic SQL, database
links, methods of object types and an unqualified function used without
parentheses in an expression are not resolved.
"""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

# The extensions Oracle tools give PL/SQL sources; `.sql` may hold any dialect.
PLSQL_SUFFIXES = frozenset({".pks", ".pkb", ".pck", ".pls", ".plsql", ".prc", ".fnc", ".trg"})
SQL_SUFFIXES = PLSQL_SUFFIXES | {".sql"}

# DDL only Oracle has, or a statement ended by SQL*Plus's `/` line.
_PLSQL_FILE_RX = re.compile(
    r"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:NON)?EDITIONABLE\s|PACKAGE\s)|;\s*^[ \t]*/[ \t\r]*$",
    re.IGNORECASE | re.MULTILINE,
)

_IDENT = r"(?:\"[^\"\n]+\"|[^\W\d][\w$#]*)"
_NAME = _IDENT + r"(?:\s*\.\s*" + _IDENT + r")*"
# The lookahead keeps a match from stopping short of the whole name, and drops
# `f@link` and `t.c%TYPE`; the lookbehind drops `:new.id` and `f(x).y`.
_REF_RX = re.compile(r"(?<![\w$#.:%@\"])(" + _NAME + r")(?![\w$#\"%]|\s*[.@])")
_PART_RX = re.compile(r"\"(?:[^\"]|\"\")*\"|[^\".]+")
_AFTER_RX = re.compile(r"\s*(\(|;|:=|=>)?")
_PREV_WORD_RX = re.compile(r"([\w$#]+)\s*$")
_END_LOOP_RX = re.compile(r"\bEND\s+LOOP\s*$", re.IGNORECASE)

# `name type` at the start of a declaration or parameter.
_DECLARED_RX = re.compile(
    r"(?:(?<=[;(,])|\b(?:IS|AS|DECLARE|COMPOUND\s+TRIGGER)\b)\s*(" + _IDENT + r")\s+(?=[\w\"])", re.IGNORECASE)
_DECLARED_KEYWORD_RX = re.compile(r"\b(?:CURSOR|SUBTYPE|TYPE|FOR)\s+(" + _IDENT + r")", re.IGNORECASE)
_SUBPROGRAM_RX = re.compile(r"\b(?:PROCEDURE|FUNCTION)\s+(" + _IDENT + r")", re.IGNORECASE)
# `FROM t a`, `, t a` and `(SELECT ...) a`. Lookaheads, so that `INTO x FROM t a`
# still yields the alias after `FROM t`. A keyword is no table: `f(a, NOT pkg.g(b))`.
_NOT_A_TABLE = r"(?!(?:NOT|CASE|DISTINCT|UNIQUE|ALL|PRIOR|CONNECT_BY_ROOT|NEW|IN|OUT)\b)"
_ALIAS_RX = re.compile(
    r"(?:\b(?:FROM|JOIN|INTO|UPDATE|USING)\b|,)(?=\s*" + _NOT_A_TABLE + _NAME + r"\s+(?:AS\s+)?(" + _IDENT + r"))"
    r"|\)(?=\s*(?:AS\s+)?(" + _IDENT + r"))", re.IGNORECASE)
_CTE_RX = re.compile(r"(?:\bWITH\s+|,\s*)(" + _IDENT + r")\s*(?:\([^()]*\)\s*)?AS\s*\(", re.IGNORECASE)

# After one of these a name is a table, cursor, label, type or exception.
_NOT_A_CALL_AFTER = frozenset({
    "into", "open", "fetch", "close", "update", "join", "procedure", "function", "cursor",
    "type", "subtype", "end", "goto", "exit", "continue", "raise", "of",
})
_STATEMENT_START = frozenset({"begin", "then", "else", "loop"})
# Words that stand before `(` or alone as a statement and never name a routine.
_KEYWORDS = frozenset({
    "and", "or", "not", "in", "if", "elsif", "while", "when", "case", "return", "values", "select",
    "where", "from", "on", "using", "over", "as", "is", "exists", "any", "all", "some", "between",
    "like", "by", "set", "table", "number", "varchar2", "varchar", "char", "nvarchar2", "raw",
    "null", "end", "commit", "rollback", "exit", "continue", "raise", "union", "minus", "intersect",
})


def is_plsql_source(masked: str, suffix: str) -> bool:
    """Whether a comment- and string-masked SQL file is Oracle PL/SQL."""
    return suffix.lower() in PLSQL_SUFFIXES or _PLSQL_FILE_RX.search(masked) is not None


def _parts(name: str) -> tuple[str, ...]:
    """`"HR" . Pay_Pkg` -> ("hr", "pay_pkg"); quoted case is folded, as for tables.
    A dot inside quotes belongs to the name: `"hr.eu".pkg` -> ("hr.eu", "pkg")."""
    parts = (p.strip() for p in _PART_RX.findall(name))
    return tuple(p.strip('"').lower() for p in parts if p) or ("",)


def _dotted(parts: Iterable[str]) -> str:
    """The inverse of :func:`_parts`: a part holding a dot is quoted."""
    return ".".join(f'"{p}"' if "." in p else p for p in parts)


def declared_names(text: str, *, subprograms: bool = True) -> set[str]:
    """Names that masked PL/SQL declares: variables, parameters, cursors, types
    and, with ``subprograms``, nested routines. It may return too much (any
    `name word` after a comma counts), which can only drop a call."""
    patterns = [_DECLARED_RX, _DECLARED_KEYWORD_RX, _CTE_RX]
    if subprograms:
        patterns.append(_SUBPROGRAM_RX)
    return {_parts(m.group(1))[0] for rx in patterns for m in rx.finditer(text)}


def plsql_body_calls(masked: str, start: int, end: int, hidden: Iterable[str]) -> Iterator[tuple[str, int]]:
    """(dotted lower-case name, offset) for each possible call in masked[start:end].

    ``hidden`` holds the names in scope that are not routines. These forms count:
    `name(...)`, `name;` as a statement, and a qualified `pkg.name` anywhere a
    value may stand, since PL/SQL calls a function without arguments that way.
    """
    hidden = set(hidden)
    aliases = {_parts(m.group(1) or m.group(2))[0] for m in _ALIAS_RX.finditer(masked, start, end)}
    for m in _REF_RX.finditer(masked, start, end):
        parts = _parts(m.group(1))
        if parts[0] in hidden or parts[0] in (_KEYWORDS if len(parts) == 1 else aliases):
            continue
        # A masked comment is whitespace of any length: step over it first.
        before_end = m.start()
        while before_end > start and masked[before_end - 1].isspace():
            before_end -= 1
        before = masked[max(start, before_end - 80):before_end]
        word = _PREV_WORD_RX.search(before)
        previous = word.group(1).lower() if word else ""
        if previous in _NOT_A_CALL_AFTER:
            continue
        following = _AFTER_RX.match(masked, m.end(), end)
        after = following.group(1) if following else None
        if after != "(":
            statement = after == ";" and (
                before.endswith((";", ">>"))
                or (previous in _STATEMENT_START and not _END_LOOP_RX.search(before))
            )
            if not statement and (len(parts) == 1 or after in (":=", "=>") or previous == "from"):
                continue
        yield _dotted(parts), m.start()


@dataclass(frozen=True)
class _Routine:
    nid: str
    name: str
    package: str | None
    schema: str | None
    is_definition: bool
    source_file: str


def _plsql_metadata(node: dict) -> dict:
    metadata = node.get("metadata")
    return metadata if isinstance(metadata, dict) and metadata.get("language") == "plsql" else {}


def _of_schema(routines: list[_Routine], schema: str) -> list[_Routine]:
    """Those declared in ``schema``, else those whose DDL names no schema."""
    return [r for r in routines if r.schema == schema] or [r for r in routines if r.schema is None]


def _only(routines: list[_Routine], caller: _Routine) -> _Routine | None:
    """The single routine meant, or None. The caller's schema decides first, so
    that nothing below can pick another schema's routine over its own. Then a
    body's definition stands for the spec's declaration, unless the two name
    different schemas, and last the caller's own file breaks a tie."""
    if caller.schema:
        routines = [r for r in routines if r.schema == caller.schema] or routines
    defined = {r.schema for r in routines if r.is_definition}
    routines = [
        r for r in routines
        if r.is_definition or not defined
        or not (r.schema is None or None in defined or r.schema in defined)
    ]
    if len(routines) > 1:
        routines = [r for r in routines if r.source_file == caller.source_file]
    return routines[0] if len(routines) == 1 else None


def resolve_plsql_calls(per_file: list[dict], all_nodes: list[dict], all_edges: list[dict]) -> None:
    """Bind the calls :func:`plsql_body_calls` found, and link a package body to
    its spec in another file.

    An unqualified name is looked up in the caller's own package, then among
    standalone routines. `a.b` is a member of package `a` or a routine declared
    in schema `a`; `a.b.c` is a member of package `a.b`. A name with no routine,
    or with several, gets no edge.
    """
    by_id: dict[str, _Routine] = {}
    members: dict[tuple[str, str], list[_Routine]] = defaultdict(list)
    standalone: dict[str, list[_Routine]] = defaultdict(list)
    specs: dict[str, list[_Routine]] = defaultdict(list)
    for node in all_nodes:
        metadata = _plsql_metadata(node)
        nid = node.get("id")
        if not metadata or not nid or nid in by_id:
            continue
        kind = metadata.get("kind")
        parts = _parts(str(node.get("label", "")).removesuffix("()"))
        owner = _parts(str(metadata["module"])) if metadata.get("module") else ()
        qualifier = owner[:-1] if owner else parts[:-1]
        routine = _Routine(
            nid, parts[-1], owner[-1] if owner else None, qualifier[-1] if qualifier else None,
            kind == "definition", str(node.get("source_file") or ""),
        )
        by_id[nid] = routine
        if kind == "package":
            specs[routine.name].append(routine)
        elif kind in ("definition", "declaration"):
            if routine.package:
                members[routine.package, routine.name].append(routine)
            else:
                standalone[routine.name].append(routine)

    def find(parts: tuple[str, ...], caller: _Routine) -> _Routine | None:
        if len(parts) == 1:
            own = members.get((caller.package, parts[0]), []) if caller.package else []
            own = [r for r in own if not (r.schema and caller.schema and r.schema != caller.schema)]
            return _only(own or standalone.get(parts[0], []), caller)
        if len(parts) == 2:
            found = list(members.get((parts[0], parts[1]), []))
            # Only a routine declared in schema `a`: one whose DDL names no schema
            # may live anywhere, and its bare name alone is weak evidence.
            found += [r for r in standalone.get(parts[1], []) if r.schema == parts[0]]
            return _only(found, caller)
        if len(parts) == 3:
            return _only(_of_schema(members.get((parts[1], parts[2]), []), parts[0]), caller)
        return None

    seen = {
        (e.get("source"), e.get("target"), e.get("source_file"), e.get("source_location"))
        for e in all_edges if e.get("relation") == "calls"
    }
    for result in per_file:
        for raw in result.get("raw_calls") or []:
            if raw.get("language") != "plsql":
                continue
            caller = by_id.get(raw.get("caller_nid", ""))
            if caller is None:
                continue
            parts = _parts(raw["callee"])
            if raw.get("plsql_package_body"):
                found = specs.get(parts[-1], [])
                target = _only(_of_schema(found, parts[-2]) if len(parts) > 1 else found, caller)
                relation, context = "implements", "package_body"
            else:
                target = find(parts, caller)
                relation, context = "calls", "call"
            if target is None or target.nid == caller.nid:
                continue
            site = (caller.nid, target.nid, raw.get("source_file"), raw.get("source_location"))
            if relation == "calls":
                if site in seen:
                    continue
                seen.add(site)
            all_edges.append({
                "_plsql_resolved": True,
                "source": caller.nid, "target": target.nid, "relation": relation,
                "confidence": "EXTRACTED" if target.source_file == caller.source_file else "INFERRED",
                "context": context, "source_file": raw.get("source_file"),
                "source_location": raw.get("source_location"), "weight": 1.0,
            })
