"""Sql extractor. Moved verbatim from graphify/extract.py."""
from __future__ import annotations

import re

from bisect import bisect_left
from pathlib import Path
from graphify.extractors.base import _file_stem, _make_id, _read_source_bytes
from graphify.extractors.plsql import declared_names, is_plsql_source, plsql_body_calls
from graphify.rcfile import effective_suffix

# Recovers CREATE FUNCTION/PROCEDURE statements the grammar could not parse
# structurally. Used by BOTH recovery sites — the walk-time ERROR-node scan and
# the whole-file has_error fallback (#2180). They MUST share one pattern: when
# they disagreed, the same statement produced two nodes with different names
# (the ERROR scan captured `dbo.[usp_Mixed]`, the fallback stopped at `dbo`,
# and _add_node's id-dedupe never fired because the ids differed).
#
# Each name part is a bare identifier, a double-quoted (delimited) one, or a
# T-SQL bracket-delimited one, so CREATE OR REPLACE FUNCTION "public"."fn"(...)
# and CREATE PROCEDURE [dbo].[usp_Load] ... are both recovered. A bare [\w$.]+
# stops dead at the leading delimiter, which silently dropped every quoted
# PL/pgSQL routine (#2180) and every bracket-named T-SQL procedure. T-SQL's
# AS BEGIN...END body idiom lands in recovery (from tree-sitter-sql 0.3.12 it
# may also partially parse; see #5236 below) — and T-SQL spells re-creation CREATE OR ALTER
# (it has no OR REPLACE), so accept that form too, mirroring fb_proc_or_trigger.
# Inside a bracket-delimited part, a literal ] is escaped by doubling
# ([a]]b] names the identifier a]b), so consume ]] before treating a
# lone ] as the closing delimiter — stopping at the first ] truncated
# the name and minted a phantom that could collide with a real [a].
# PROC is T-SQL's official shorthand for PROCEDURE and equally common in the
# wild; the optional (?:EDURE)? still requires trailing whitespace, so a word
# that merely starts with PROC cannot match.
# \bCREATE: without the boundary, CREATE matched inside a bare word, so
# 'SELECT AUTOCREATE PROCEDURE x FROM t;' in an error-bearing file minted a
# phantom routine x() (delimited identifiers are span-skipped at the scan
# site, but a bare word has no span).
# Oracle's default DDL export (DBMS_METADATA.GET_DDL, most IDEs) writes
# CREATE OR REPLACE [NON]EDITIONABLE PROCEDURE|FUNCTION|TRIGGER, so the
# optional edition keyword is accepted here and in _TRIGGER_RECOVERY_RX;
# without it such files recovered no routine at all (#5167).
_ROUTINE_RECOVERY_RX = re.compile(
    r"\bCREATE\s+(?:OR\s+(?:REPLACE|ALTER)\s+)?(?:(?:NON)?EDITIONABLE\s+)?"
    r"(?:FUNCTION|PROC(?:EDURE)?)\s+"
    r"(?:IF\s+NOT\s+EXISTS\s+)?"
    r"((?:\"(?:[^\"\n]|\"\")+\"|\[(?:[^\]\n]|\]\])+\]|[\w$]+)"
    r"(?:\s*\.\s*(?:\"(?:[^\"\n]|\"\")+\"|\[(?:[^\]\n]|\]\])+\]|[\w$]+))*)",
    re.IGNORECASE,
)

# A trigger with a procedural body (`... FOR EACH ROW BEGIN ... END`) has no
# grammar production, so the whole statement lands in an ERROR node and the
# trigger — plus the table it fires on — was dropped entirely. TRIGGER is
# deliberately kept OUT of _ROUTINE_RECOVERY_RX (that path labels its matches
# `name()`, but a trigger is not callable); it is recovered here instead, with
# the subject table taken from the first ON after the name (the timing clause,
# `BEFORE INSERT`, carries none). Same delimited-identifier atom as above.
_TRIGGER_IDENT = (
    r"(?:\"(?:[^\"\n]|\"\")+\"|\[(?:[^\]\n]|\]\])+\]|[\w$]+)"
    r"(?:\s*\.\s*(?:\"(?:[^\"\n]|\"\")+\"|\[(?:[^\]\n]|\]\])+\]|[\w$]+))*"
)
_TRIGGER_RECOVERY_RX = re.compile(
    r"\bCREATE\s+(?:OR\s+(?:REPLACE|ALTER)\s+)?(?:(?:NON)?EDITIONABLE\s+)?TRIGGER\s+"
    r"(?:IF\s+NOT\s+EXISTS\s+)?"
    r"(" + _TRIGGER_IDENT + r")"
    r".*?\bON\s+(" + _TRIGGER_IDENT + r")",
    re.IGNORECASE | re.DOTALL,
)

# CREATE TABLE recovery, sibling to the routine/trigger patterns above. A
# column default the grammar cannot model — MySQL/MariaDB
# `DEFAULT current_timestamp()` / `ON UPDATE current_timestamp()`, whose
# parentheses tree-sitter-sql rejects (upstream DerekStride/tree-sitter-sql)
# — puts the whole statement in an ERROR node, so walk() never dispatches on
# it and the table vanished, leaving only the sourceless stub that other
# tables' REFERENCES minted for it (#4613). The name atom is _TRIGGER_IDENT
# (the same delimited-identifier shape); the label is the bare name, with no
# `()` suffix — a table is not callable either.
_TABLE_RECOVERY_RX = re.compile(
    r"\bCREATE\s+(?:OR\s+(?:REPLACE|ALTER)\s+)?TABLE\s+"
    r"(?:IF\s+NOT\s+EXISTS\s+)?"
    r"(" + _TRIGGER_IDENT + r")",
    re.IGNORECASE,
)

# _mask_sql_comments is a linear character scanner, not a regex: the four
# span kinds interact in ways a single pattern cannot express safely —
# comment-opener parity inside strings, nested block comments, and
# end-of-line abandonment of unclosed literals. Span handling:
#
# - single-quoted strings are BLANKED like comments: routine names never
#   live in single quotes, and dynamic SQL (EXEC(N'CREATE PROC [dbo].[Fake]
#   ...')) would otherwise fabricate a routine node whenever an unrelated
#   parse error arms the whole-file scan. (Dialects where other quoting
#   carries strings — MySQL double quotes, PostgreSQL dollar-quoting — are
#   NOT modelled; DDL inside those still reaches the scan.)
# - Oracle q'[...]' literals are BLANKED through their own closer. The quotes
#   inside need no escaping, so read as an ordinary string one ends too early
#   and the rest of the dynamic SQL is scanned as code.
# - double-quoted and bracket-delimited identifiers are PRESERVED verbatim —
#   they are exactly the delimited names the recovery regex must see ("" and
#   ]] escapes consumed, mirroring _ROUTINE_RECOVERY_RX).
# - line comments blank to end-of-line; block comments blank to their
#   matching */ with NESTING tracked (SQL Server and PostgreSQL both nest
#   /* */, and a lazy first-*/ match let commented-out DDL inside a nested
#   comment fabricate nodes). MySQL and Oracle do NOT nest — there the
#   depth tracking over-blanks, losing (never fabricating) a routine after
#   an inner */; the primary T-SQL/PostgreSQL targets win that trade. An
#   UNCLOSED block comment blanks to end-of-file, matching SQL semantics.
#
# Literals are deliberately line-scoped: this mask only runs on files that
# already failed to parse, where an unclosed delimiter is likely, and a
# multi-line literal span would let one unclosed quote swallow real DDL
# below it. The cost is asymmetric by kind. A single-quoted string that
# continues past its line is blanked only up to the newline, so a comment
# opener inside it cannot fire on that line — but its CONTINUATION lines are
# scanned as code, and DDL there fabricates: multi-line dynamic SQL
# (SET @sql = N\'\n CREATE PROC ...\') is a KNOWN HOLE, alongside the
# unmodelled quoting dialects above; only same-line dynamic SQL is blanked.
# Closing it would need a real string heuristic (e.g. an end-of-line opening
# quote), judged not worth the swallow risk in a recovery-only path.
#
# PL/SQL is the exception, because calls are read from its masked bodies: there a
# closed literal is blanked across lines (see _plsql_string_end).


_Q_QUOTE_PREFIX_RX = re.compile(r"(?<![\w$#])N?Q$", re.IGNORECASE)
_Q_QUOTE_CLOSERS = {"[": "]", "(": ")", "{": "}", "<": ">"}


def _q_quote_end(text: str, i: int) -> int:
    """End offset of the Oracle `q'[...]'` literal whose quote is text[i], or 0."""
    if not _Q_QUOTE_PREFIX_RX.search(text[max(0, i - 3):i]) or i + 1 >= len(text):
        return 0
    delimiter = text[i + 1]
    if delimiter.isspace() or delimiter == "'":
        return 0
    closer = text.find(_Q_QUOTE_CLOSERS.get(delimiter, delimiter) + "'", i + 2)
    return closer + 2 if closer != -1 else 0


_STRING_RX = re.compile(r"'(?:[^']|'')*+'")
# SQL*Plus lines of free text, where an apostrophe opens no string.
_SQLPLUS_TEXT_RX = re.compile(r"[ \t]*(?:REM(?:ARK)?|PRO(?:M(?:PT?)?)?)[ \t]++(?!:=)", re.IGNORECASE)
# A PL/SQL unit, which runs to its `/` line, or a SQL statement with no `;` yet.
# Within one, SQL*Plus reads no commands, so `prompt` and `rem` are ordinary names.
_OPEN_STATEMENT_RX = re.compile(
    r"^[ \t]*(?:(?:DECLARE|BEGIN|CREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:NON)?EDITIONABLE\s+)?"
    r"(?:PROCEDURE|FUNCTION|PACKAGE|TRIGGER|TYPE))\b"
    r"|(?:CREATE|SELECT|WITH|INSERT|UPDATE|DELETE|MERGE)\b[^;]*\Z)",
    re.IGNORECASE | re.MULTILINE,
)


def _in_open_statement(masked: str) -> bool:
    """Whether the masked text ends inside a statement SQL*Plus is still reading."""
    start = max((m.end() for m in _SLASH_LINE_RX.finditer(masked)), default=0)
    return _OPEN_STATEMENT_RX.search(masked, start) is not None


def _plsql_string_end(text: str, i: int, masked: list[str]) -> int:
    """End offset of the PL/SQL string opening at text[i], which may span lines,
    or 0 when it has no believable end: it is unclosed, crosses the `/` line that
    ends a SQL*Plus statement, or is an apostrophe in a PROMPT or REM line.
    ``masked`` holds the pieces of the masked text before i."""
    m = _STRING_RX.match(text, i)
    if m is None or _SLASH_LINE_RX.search(text, i, m.end()):
        return 0
    before = text[text.rfind("\n", 0, i) + 1:i]
    if _SQLPLUS_TEXT_RX.match(before):
        # `prompt || '...` is a variable of that name, but only inside a statement:
        # anywhere else the line is prose, whatever precedes the quote.
        operator = before.rstrip().endswith(("||", "=", ">", "(", ","))
        if not operator or not _in_open_statement("".join(masked)):
            return 0
    return m.end()


def _scan_sql(text: str, *, plsql: bool = False) -> tuple[str, list[tuple[int, int]]]:
    """Blank comment and string-literal spans, preserving every offset.

    One output character per input character: non-newline characters inside
    a blanked span become spaces and newlines are kept, so positions and
    line numbers computed against the masked text are valid against the
    original. Double-quoted and bracket-delimited identifiers are preserved
    verbatim (they carry recoverable routine names); single-quoted strings,
    line comments, and (nesting-aware) block comments are blanked. Used by
    the routine-recovery scan so CREATE PROCEDURE/FUNCTION DDL reachable
    only through a comment or a single-quoted string cannot fabricate a
    routine node when an unrelated parse error arms recovery.

    Returns (masked_text, ident_spans) where ident_spans holds the [start,
    end) of every PRESERVED delimited identifier: preserved spans keep their
    text verbatim, so DDL keywords inside one are still visible in the
    masked text, and the recovery scan must skip a match that starts there
    (identifier data, not DDL — 'SELECT 1 AS [CREATE PROCEDURE x pending]'
    must not mint a routine).

    With ``plsql`` a closed single-quoted string is blanked across lines.
    """
    ident_spans: list[tuple[int, int]] = []
    out: list[str] = []
    i, n = 0, len(text)

    def _blank(upto: int) -> int:
        """Blank [i, upto), keeping newlines; return upto."""
        for c in text[i:upto]:
            out.append("\n" if c == "\n" else " ")
        return upto

    def _blank_tail_and_carry(start: int) -> int:
        """Blank from start to end-of-line, carrying comment state forward.

        The union-of-readings blank for an ambiguous stretch: the rest of the
        line is blanked outright; if the raw text of that stretch leaves a /*
        unclosed on its own line (the maximum comment depth any reading could
        be left holding), blanking continues, nesting-aware, to the closing
        */ or EOF. Where a carry closes MID-line the same rule applies to the
        remainder of that line — under the reading where the carry never
        opened, that whole line may be a comment or a string, so emitting the
        post-*/ text verbatim exposed it (found by differential fuzzing).
        Repeats until a line ends with no carry pending. Appends one output
        character per input character; returns the resume index.
        """
        k = start
        while True:
            eol = text.find("\n", k)
            eol = n if eol == -1 else eol
            depth = 0
            m2 = k
            while m2 < eol:
                if text.startswith("/*", m2):
                    depth += 1
                    m2 += 2
                elif text.startswith("*/", m2):
                    if depth:
                        depth -= 1
                    m2 += 2
                else:
                    m2 += 1
            for ch in text[k:eol]:
                out.append("\n" if ch == "\n" else " ")
            k = eol
            if not depth:
                return k
            j2 = k
            while j2 < n and depth:
                if text.startswith("/*", j2):
                    depth += 1
                    j2 += 2
                elif text.startswith("*/", j2):
                    depth -= 1
                    j2 += 2
                else:
                    j2 += 1
            for ch in text[k:j2]:
                out.append("\n" if ch == "\n" else " ")
            k = j2
            if k >= n:
                return k
            # the carry closed mid-line: the remainder of THIS line is the
            # same ambiguous stretch — loop and blank it too

    while i < n:
        c = text[i]
        if c == "'":
            # Single-quoted string: blank it. '' is an escaped quote; a
            # newline abandons the literal (see the comment above).
            string_end = _q_quote_end(text, i) or (plsql and _plsql_string_end(text, i, out))
            if string_end:
                i = _blank(string_end)
                continue
            j = i + 1
            while j < n and text[j] != "\n":
                if text[j] == "'":
                    if j + 1 < n and text[j + 1] == "'":
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            i = _blank(j)
        elif c == '"' or c == "[":
            # Delimited identifier: preserve verbatim. Doubled closers are
            # escapes. A span is DISTRUSTED when it is unterminated (no
            # closer before the newline) or would swallow a comment opener
            # on its way to the closer ('SELECT [Col FROM t -- CREATE PROC
            # [dbo]' closes on [dbo]'s bracket) — a stray delimiter is
            # ordinary in exactly the broken files this mask runs on.
            #
            # A distrusted span is irreducibly ambiguous (identifier data vs
            # stray delimiter before real comments/strings), and any attempt
            # to pick one reading exposed text the other reading blanks —
            # re-emitting the delimiter and rescanning even re-paired later
            # single quotes and uncovered dynamic SQL. So blank the UNION of
            # every reading: the rest of the line is blanked outright, and
            # any raw /* on it with no later */ on the same line carries
            # forward as (nesting-aware) comment state, since some reading
            # may have left it open — and where that carry closes mid-line,
            # the remainder of THAT line gets the same treatment, repeated
            # until a line ends carry-free (under the no-carry reading the
            # close line may itself be all comment or string, so emitting its
            # post-*/ tail verbatim was an exposure). Over-blanking loses at
            # most routines on lines already entangled with the broken one (a
            # conservative false negative; a routine named like [a--b] is
            # inside that loss); under-blanking is what fabricates, and every
            # reading's blank set stays a subset of this one — except where a
            # */ + * versus * + /* token split makes two readings consume the
            # same /, an irreducible divergence whose only closure would be
            # blanking to EOF on every */* sequence (accepted, documented
            # limitation; the token sequence appears in no dialect's idiom).
            closer = '"' if c == '"' else "]"
            j = i + 1
            closed = False
            while j < n and text[j] != "\n":
                if text[j] == closer:
                    if j + 1 < n and text[j + 1] == closer:
                        j += 2
                        continue
                    j += 1
                    closed = True
                    break
                j += 1
            span = text[i:j]
            if closed and "--" not in span and "/*" not in span:
                ident_spans.append((i, j))
                out.append(span)
                i = j
            else:
                i = _blank_tail_and_carry(i)
        elif c == "-" and i + 1 < n and text[i + 1] == "-":
            j = i
            while j < n and text[j] != "\n":
                j += 1
            i = _blank(j)
        elif c == "/" and i + 1 < n and text[i + 1] == "*":
            depth, j = 1, i + 2
            while j < n and depth:
                if text[j] == "/" and j + 1 < n and text[j + 1] == "*":
                    depth += 1
                    j += 2
                elif text[j] == "*" and j + 1 < n and text[j + 1] == "/":
                    depth -= 1
                    j += 2
                else:
                    j += 1
            i = _blank(j)  # unclosed comment: j == n, blanks to end-of-file
        else:
            out.append(c)
            i += 1
    return "".join(out), ident_spans


# A procedure body is read as TEXT, not from the tree: tree-sitter-sql has no
# procedure production, and without `;` it merges the body's statements into
# one malformed expression. The body of a recovered routine runs from the end
# of its name to the next CREATE/ALTER at the start of a line (`CREATE TABLE
# #tmp` / `@tbl` inside a body does not end it), a line holding only `GO [n]`,
# or EOF. Run over the comment- and string-masked text from _scan_sql.
_BODY_END_RX = re.compile(
    r"^[ \t]*(?:GO(?:[ \t]+\d+)?[ \t\r]*;?[ \t\r]*$|(?:CREATE|ALTER)\b(?!\s+TABLE\s+[#@]))",
    re.IGNORECASE | re.MULTILINE,
)
# `(?![\w$@]|\s*\.)` stops the identifier atom from backtracking to a prefix of
# a longer name (`tempdb..#x`, `dbo.fn(`, `tbl@link`) and matching that instead.
_BODY_TAIL = r"(?![\w$@]|\s*\.)"
_DBLINK_SUFFIX = r"(?:@(?:\"(?:[^\"\n]|\"\")+\"|\[(?:[^\]\n]|\]\])+\]|[\w$.]+))"
_BODY_TABLE_IDENT = _TRIGGER_IDENT + r"(?:" + _DBLINK_SUFFIX + r")?"
_BODY_READ_RX = re.compile(r"\b(?:FROM|JOIN)\s+(" + _BODY_TABLE_IDENT + r")" + _BODY_TAIL, re.IGNORECASE)
_BODY_WRITE_RX = re.compile(
    r"\b(INSERT(?:\s+INTO)?|UPDATE(?:\s+TOP\s*\([^)]*\))?|DELETE(?:\s+TOP\s*\([^)]*\))?(?:\s+FROM)?"
    r"|MERGE(?:\s+INTO)?|INTO)\s+(" + _BODY_TABLE_IDENT + r")" + _BODY_TAIL,
    re.IGNORECASE,
)
_BODY_COMMA_TABLE_RX = re.compile(r"\s*,\s*(" + _BODY_TABLE_IDENT + r")" + _BODY_TAIL, re.IGNORECASE)
_BODY_ALIAS_RX = re.compile(r"\s+(?:AS\s+)?([A-Za-z_][\w$]*)", re.IGNORECASE)
_BODY_CTE_RX = re.compile(r"(?:\bWITH\s+(?:RECURSIVE\s+)?|,\s*)([\w$]+)\s*(?:\([^()]*\))?\s+AS\s*\(", re.IGNORECASE)
# `ON DELETE`, `FOR UPDATE`, `AFTER INSERT, UPDATE`: an event or lock clause, not a statement.
_BODY_EVENT_RX = re.compile(r"(?:\b(?:ON|FOR|AFTER|BEFORE|OF)|,)\s*$", re.IGNORECASE)
# `EXTRACT(year FROM d)`, `TRIM(x FROM y)` and `FETCH NEXT FROM cur`: a FROM that names no table.
_BODY_FROM_NOT_TABLE_RX = re.compile(
    r"(?:\b(?:EXTRACT|TRIM|SUBSTRING|OVERLAY|POSITION)\s*\([^()]*|\bDISTINCT\s+"
    r"|\bFETCH\s+(?:NEXT|PRIOR|FIRST|LAST|(?:ABSOLUTE|RELATIVE)\s+\S+)\s+)$",
    re.IGNORECASE,
)
# Words that can follow FROM/JOIN/INTO/UPDATE/... without naming a table, and
# words that cannot be an alias.
_BODY_NON_TABLES = frozenset({
    "select", "where", "set", "dual", "null", "true", "false", "first", "skip",
    "rows", "next", "only", "lateral", "values", "when", "then", "output", "default",
    "cascade", "with", "top", "statistics", "into", "as", "on", "using", "not",
    "exists", "inserted", "deleted", "openquery", "openrowset", "opendatasource",
    "inner", "left", "right", "full", "cross", "outer", "join", "group", "order",
    "having", "union", "except", "intersect", "option", "for", "from", "where",
    "pivot", "unpivot", "tablesample", "natural", "apply",
})


def _routine_body_refs(masked: str, *, plsql: bool = False) -> list[tuple[str, str, int]]:
    """(relation, table name as written, offset) for each table a masked
    routine body reads (`FROM`/`JOIN`) or writes (`INSERT`/`UPDATE`/`DELETE`/
    `MERGE`/`SELECT ... INTO`), in source order. Temp tables and variables never
    match the identifier atom; CTE names and keywords are dropped; the target of
    `UPDATE o ... FROM dbo.Orders o` is resolved through the alias.

    With ``plsql`` a bare `INTO` is not a write: PL/SQL's `SELECT`/`FETCH`/
    `RETURNING ... INTO` name a variable, not the table T-SQL's creates."""
    non_tables = set(_BODY_NON_TABLES)
    for cm in _BODY_CTE_RX.finditer(masked):
        non_tables.add(_norm_ident(cm.group(1)))

    def _usable(name: str) -> bool:
        return _norm_ident(name) not in non_tables

    writes: list[tuple[int, int, str, str]] = []  # (start, end, relation, name)
    for m in _BODY_WRITE_RX.finditer(masked):
        if plsql and m.group(1).upper() == "INTO":
            continue
        if m.group(1).upper() != "INTO" and _BODY_EVENT_RX.search(masked[max(0, m.start() - 30):m.start()]):
            continue
        if _usable(m.group(2)):
            writes.append((m.start(), m.end(), "writes_to", m.group(2)))

    reads: list[tuple[int, str]] = []
    aliases: dict[str, str] = {}
    for m in _BODY_READ_RX.finditer(masked):
        if any(s <= m.start() < e for s, e, _r, _n in writes):
            continue  # the FROM directly after DELETE names the write target
        if _BODY_FROM_NOT_TABLE_RX.search(masked[max(0, m.start() - 200):m.start()]):
            continue
        # `FROM dbo.fn_split(@x)` calls a table-valued function: not a table.
        if not _usable(m.group(1)) or masked[m.end():].lstrip().startswith("("):
            continue
        reads.append((m.start(), m.group(1)))
        curr_pos = m.end()
        am = _BODY_ALIAS_RX.match(masked, curr_pos)
        if am and am.group(1).lower() not in non_tables:
            aliases.setdefault(am.group(1).lower(), m.group(1))
            curr_pos = am.end()
        if m.group(0).lstrip()[:4].upper() == "FROM":
            while True:
                cm = _BODY_COMMA_TABLE_RX.match(masked, curr_pos)
                if not cm:
                    break
                c_tbl = cm.group(1)
                if not _usable(c_tbl) or masked[cm.end():].lstrip().startswith("("):
                    break
                reads.append((cm.start(1), c_tbl))
                curr_pos = cm.end()
                cam = _BODY_ALIAS_RX.match(masked, curr_pos)
                if cam and cam.group(1).lower() not in non_tables:
                    aliases.setdefault(cam.group(1).lower(), c_tbl)
                    curr_pos = cam.end()

    refs = [(pos, "reads_from", name) for pos, name in reads]
    for pos, _end, relation, name in writes:
        if "." not in name:
            name = aliases.get(name.lower(), name)
        refs.append((pos, relation, name))
    return [(relation, name, pos) for pos, relation, name in sorted(refs)]


# `CREATE PACKAGE body IS` names a package called body.
_PACKAGE_RECOVERY_RX = re.compile(
    r"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:NON)?EDITIONABLE\s+)?PACKAGE\s+"
    r"(BODY\s+(?!(?:IS|AS)\b))?(?:IF\s+NOT\s+EXISTS\s+)?(" + _TRIGGER_IDENT + r")",
    re.IGNORECASE,
)
# `END IF` / `END LOOP` close openers that are not tracked; `END CASE` is
# consumed whole so its CASE is not an opener. The lookarounds exclude `$END`,
# `rec.end`, `:new.end` and a quoted `"END"`.
_PLSQL_BLOCK_RX = re.compile(
    r"(?<![\w$#.:\"])(?:(?:PROCEDURE|FUNCTION)\s+(\"(?:[^\"\n]|\"\")+\"|[\w$#]+)"
    r"|(BEGIN|CASE)|END(?:\s+(IF|LOOP)|\s+CASE)?)(?![\w$#\"])",
    re.IGNORECASE,
)
_PLSQL_HEAD_END_RX = re.compile(r";|(?<![\w$#.])(?:IS|AS)(?![\w$#])", re.IGNORECASE)
# `PROCEDURE p AS LANGUAGE JAVA NAME ...;` is a definition with no block.
_PLSQL_CALL_SPEC_RX = re.compile(r"\s*(?:LANGUAGE|EXTERNAL)\b", re.IGNORECASE)


def _package_members(masked: str, start: int, limit: int) -> list[tuple[str, int, tuple[int, int] | None, bool]]:
    """(name, offset, body span or None, is_definition) for each subprogram
    declared at package level between masked[start] (the end of the package
    name) and masked[limit]. A member whose END is not found gets no span."""
    pkg_head = _PLSQL_HEAD_END_RX.search(masked, start, limit)
    if pkg_head is None or pkg_head.group() == ";":
        return []
    return _subprograms(masked, pkg_head.end(), limit)


def _subprograms(masked: str, start: int, limit: int) -> list[tuple[str, int, tuple[int, int] | None, bool]]:
    """The subprograms of a declarative part starting at masked[start], in the
    form _package_members returns."""
    members: list[tuple[str, int, tuple[int, int] | None, bool]] = []
    stack: list[bool] = []  # per open block: True while in a declarative part
    open_member: tuple[int, int] | None = None
    in_init = False
    for tok in _PLSQL_BLOCK_RX.finditer(masked, start, limit):
        if tok.group(1):
            if stack and not stack[-1]:
                continue
            head = _PLSQL_HEAD_END_RX.search(masked, tok.end(), limit)
            is_def = head is not None and head.group() != ";"
            if not stack:
                members.append((tok.group(1), tok.start(), None, is_def))
            if head is not None and is_def and not _PLSQL_CALL_SPEC_RX.match(masked, head.end(), limit):
                if not stack:
                    open_member = (len(members) - 1, head.end())
                stack.append(True)
        elif tok.group(2):
            if tok.group(2).upper() == "BEGIN" and stack and stack[-1]:
                stack[-1] = False
            else:
                in_init = in_init or (not stack and tok.group(2).upper() == "BEGIN")
                stack.append(False)
        elif not tok.group(3):
            if not stack:
                break
            stack.pop()
            if not stack and in_init:
                break
            if not stack and open_member is not None:
                idx, body_start = open_member
                name, pos, _span, is_def = members[idx]
                members[idx] = (name, pos, (body_start, tok.start()), is_def)
                open_member = None
    return members


# `x IS NULL`: a condition, not the IS that opens a body.
_IS_PREDICATE_RX = re.compile(r"\s+(?:NOT|NULL|TRUE|FALSE|UNKNOWN|DISTINCT)\b", re.IGNORECASE)
_ROUTINE_KEYWORD_RX = re.compile(r"\b(?:PROCEDURE|FUNCTION)\b", re.IGNORECASE)
_TRIGGER_BODY_RX = re.compile(r"\b(?:DECLARE|BEGIN|CALL|COMPOUND\s+TRIGGER)\b", re.IGNORECASE)
_SLASH_LINE_RX = re.compile(r"^[ \t]*/[ \t\r]*$", re.MULTILINE)
# What only an Oracle trigger has; other dialects write `NEW.id` with no colon.
_ORACLE_TRIGGER_RX = re.compile(r"(?<![\w:]):(?:NEW|OLD|PARENT)\s*\.|\bCOMPOUND\s+TRIGGER\b", re.IGNORECASE)


def _opens_with_is(masked: str, start: int, limit: int) -> bool:
    """Whether the routine whose name ends at masked[start] opens its body with
    IS. Of the dialects read here only PL/SQL does."""
    head = _PLSQL_HEAD_END_RX.search(masked, start, limit)
    return (head is not None and head.group().upper() == "IS"
            and not _IS_PREDICATE_RX.match(masked, head.end()))


def _trigger_limit(masked: str, start: int) -> int:
    """Where the trigger whose header ends at masked[start] ends at the latest."""
    end = _BODY_END_RX.search(masked, start)
    limit = end.start() if end else len(masked)
    slash = _SLASH_LINE_RX.search(masked, start, limit)
    return slash.start() if slash else limit


def _is_oracle_trigger(masked: str, start: int) -> bool:
    return _ORACLE_TRIGGER_RX.search(masked, start, _trigger_limit(masked, start)) is not None


def _trigger_body(masked: str, start: int) -> tuple[int, int] | None:
    """The body span of the trigger whose header ends at masked[start]. It stops at
    the END of the trigger's own block, or at the limit when that is not found."""
    limit = _trigger_limit(masked, start)
    body = _TRIGGER_BODY_RX.search(masked, start, limit)
    if body is None:
        return None
    # COMPOUND TRIGGER opens a block that has no BEGIN of its own. Each routine
    # nested in a DECLARE part brings one more block before the trigger's.
    depth = 1 if body.group().upper().startswith("COMPOUND") else 0
    blocks = 1
    for tok in _PLSQL_BLOCK_RX.finditer(masked, body.start(), limit):
        if tok.group(1):
            head = _PLSQL_HEAD_END_RX.search(masked, tok.end(), limit)
            if (depth == 0 and head is not None and head.group() != ";"
                    and not _PLSQL_CALL_SPEC_RX.match(masked, head.end(), limit)):
                blocks += 1
        elif tok.group(2):
            depth += 1
        elif not tok.group(3):
            depth -= 1
            if depth <= 0:
                depth, blocks = 0, blocks - 1
                if blocks == 0:
                    return body.start(), tok.start()
    return body.start(), limit


def _scan_source(text: str, suffix: str) -> tuple[str, list[tuple[int, int]], bool]:
    """_scan_sql's result for a whole file, and whether the file is PL/SQL.

    The dialect is read from the line-scoped mask. A PL/SQL file, or one with a
    PL/SQL routine or trigger, is then scanned again with strings that may span
    lines."""
    masked, ident_spans = _scan_sql(text)
    is_plsql = is_plsql_source(masked, suffix)
    if (is_plsql
            or any(_opens_with_is(masked, m.end(), len(masked)) for m in _ROUTINE_RECOVERY_RX.finditer(masked))
            or any(_is_oracle_trigger(masked, m.end()) for m in _TRIGGER_RECOVERY_RX.finditer(masked))):
        masked, ident_spans = _scan_sql(text, plsql=True)
    return masked, ident_spans, is_plsql


def _standalone_plsql_span(masked: str, start: int, limit: int) -> tuple[int, int, int] | None:
    """(header start, body start, body end) of the `CREATE ... PROCEDURE|FUNCTION`
    at masked[start], or None when its END is not found."""
    keyword = _ROUTINE_KEYWORD_RX.search(masked, start, limit)
    if keyword is None:
        return None
    for _name, pos, span, _is_def in _subprograms(masked, keyword.start(), limit)[:1]:
        if span is not None and pos == keyword.start():
            return keyword.end(), span[0], span[1]
    return None


# A `GO` batch separator is a client-tool command, not SQL: tree-sitter-sql reads it as an
# identifier, so without a `;` before it the next statement is swallowed into an ERROR node.
# Found on the masked text (comments and strings blanked), alone on its line, optionally
# followed by a repeat count.
_GO_LINE_RX = re.compile(r"^[ \t]*(GO(?:[ \t]+\d+)?)[ \t\r]*;?[ \t\r]*$", re.IGNORECASE | re.MULTILINE)


def _go_separators(source: bytes) -> list[tuple[int, int]]:
    """Byte spans of the `GO [n]` batch-separator lines in a T-SQL script.

    A bare `go` on its own line is a column or alias, not a separator, only when the last
    non-blank character before it is a comma or the first one after it is a comma or `)`.
    Any keyword may precede a real separator (`SET NOCOUNT ON` / `GO`), so none is consulted.
    """
    try:
        text = source.decode("utf-8")
    except UnicodeDecodeError:
        return []
    masked = _scan_sql(text)[0]
    spans: list[tuple[int, int]] = []
    size = len(masked)
    char_pos = byte_pos = 0  # a character offset and its byte offset, advanced as matches are met
    for m in _GO_LINE_RX.finditer(masked):
        before, after = m.start() - 1, m.end()
        while before >= 0 and masked[before].isspace():
            before -= 1
        while after < size and masked[after].isspace():
            after += 1
        start, end = m.start(1), m.end(1)
        byte_start = byte_pos + len(text[char_pos:start].encode("utf-8"))
        byte_end = byte_start + len(text[start:end].encode("utf-8"))
        char_pos, byte_pos = end, byte_end
        if (before >= 0 and masked[before] == ",") or (after < size and masked[after] in ",)"):
            continue
        spans.append((byte_start, byte_end))
    return spans


def _mask_sql_comments(text: str) -> str:
    """Masked text only — see _scan_sql for the span-reporting form."""
    return _scan_sql(text)[0]


def _clean_part(part: str) -> str:
    """One name part without T-SQL brackets. The parser hands over `dbo].[Orders`
    for `[dbo].[Orders]`, so a part may keep only one of its two brackets; `]]`
    inside a bracketed name is an escaped `]`."""
    return part.removeprefix("[").removesuffix("]").replace("]]", "]")


def _clean_ident(name: str) -> str:
    """Display form of an object name: T-SQL brackets removed, schema kept.

    `[dbo].[Orders]` and the parser's `dbo].[Orders` both give `dbo.Orders`.
    Double-quoted parts keep their quotes. Labels only: node ids come from the
    text as written and are not touched.
    """
    if "@" in name:
        tbl, link = name.split("@", 1)
        return f"{_clean_ident(tbl)}@{link}"
    if "[" not in name and "]" not in name:
        return name
    return ".".join(
        p if p.startswith('"') else _clean_part(p) for p in (part.strip() for part in name.split("."))
    )


def _norm_ident(name: str) -> str:
    """Normalize a SQL identifier for name-based reference resolution.

    Splits on `.`, strips one pair of surrounding delimiters from each part
    (double quotes for Postgres/ANSI, backticks for MySQL, brackets for
    T-SQL), lowercases, and rejoins. So `"public"."users"`, `public.users`,
    and `PUBLIC.USERS` all normalize to `public.users`, and `[dbo].[Orders]`,
    the parser's `dbo].[Orders` and `dbo.Orders` to `dbo.orders`. Used ONLY for
    `table_nids` keys and lookups — node ids and display labels keep the
    original text.
    """
    if "@" in name:
        tbl, link = name.split("@", 1)
        return f"{_norm_ident(tbl)}@{_norm_ident(link)}"
    parts = []
    for part in name.split("."):
        p = part.strip()
        if len(p) >= 2 and p[0] == p[-1] and p[0] in ('"', "`"):
            p = p[1:-1]
        else:
            p = _clean_part(p)
        parts.append(p.lower())
    return ".".join(parts)


def extract_sql(path: Path, content: str | bytes | None = None) -> dict:
    """Extract tables, views, functions, and relationships from .sql files via tree-sitter."""
    try:
        import tree_sitter_sql as tssql
        from tree_sitter import Language, Parser
    except ImportError as e:
        import importlib.util
        # An installed-but-broken grammar (e.g. a C extension built for a
        # different Python ABI, #2602) raises ImportError here too. Reporting
        # that as "not installed" sends the user to a no-op `pip install`, so
        # distinguish a genuinely-absent module from one that failed to load
        # and surface the real exception in the latter case.
        if importlib.util.find_spec("tree_sitter_sql") is None:
            return {"nodes": [], "edges": [],
                    "error": "tree_sitter_sql not installed. Run: pip install tree-sitter-sql"}
        return {"nodes": [], "edges": [],
                "error": f"tree_sitter_sql is installed but failed to load: {e}"}

    try:
        language = Language(tssql.language())
        parser = Parser(language)
        source = (
            content.encode("utf-8") if isinstance(content, str)
            else content if content is not None
            else _read_source_bytes(path)
        )
        # `GO` is not SQL; as `;` (same length, so offsets and lines hold) it ends the statement.
        patched = bytearray(source)
        for start, end in _go_separators(source):
            patched[start:end] = b";" + b" " * (end - start - 1)
        tree = parser.parse(bytes(patched))
        root = tree.root_node
    except Exception as e:
        return {"nodes": [], "edges": [], "error": str(e)}


    stem = _file_stem(path)
    str_path = str(path)
    file_nid = _make_id(str_path)
    nodes: list[dict] = [{"id": file_nid, "label": path.name, "file_type": "code",
                           "source_file": str_path, "source_location": None}]
    edges: list[dict] = []
    seen_ids: set[str] = {file_nid}
    table_nids: dict[str, str] = {}  # name → nid for reference resolution
    routine_nids: dict[str, str] = {}  # function/procedure name → nid, for trigger links
    # Structured routine nid → 1-based line. On tree-sitter-sql 0.3.13 a package's
    # first member partially parses as a top-level create_procedure, so the
    # structured walk mints a plain node for it; the package recovery below uses
    # this to drop that duplicate once it owns the package-qualified member.
    structured_routine_lines: dict[str, int] = {}
    error_routines: set[str] = set()  # walk routines whose node holds an ERROR
    raw_calls: list[dict] = []  # PL/SQL calls, bound by resolve_plsql_calls

    def _read(n) -> str:
        return source[n.start_byte:n.end_byte].decode("utf-8", errors="replace")

    def _obj_name(n) -> str | None:
        for c in n.children:
            if c.type == "object_reference":
                return _read(c)
        return None

    def _obj_ref_node(n):
        for c in n.children:
            if c.type == "object_reference":
                return c
        return None

    def _add_node(nid: str, label: str, line: int) -> None:
        if nid not in seen_ids:
            seen_ids.add(nid)
            nodes.append({"id": nid, "label": label, "file_type": "code",
                           "source_file": str_path, "source_location": f"L{line}"})
            edges.append({"source": file_nid, "target": nid, "relation": "contains",
                           "confidence": "EXTRACTED", "source_file": str_path,
                           "source_location": f"L{line}", "weight": 1.0})

    def _add_edge(src: str, tgt: str, relation: str, line: int) -> None:
        if not src or not tgt:
            return  # an empty id is a name the grammar could not read (#5250), never a node
        edges.append({"source": src, "target": tgt, "relation": relation,
                       "confidence": "EXTRACTED", "source_file": str_path,
                       "source_location": f"L{line}", "weight": 1.0})

    def _ref_stub(name: str) -> str:
        """Sourceless bare-name stub for a table referenced but not defined here.

        SQL references are NAME-based, so a table defined in another file (e.g.
        prisma migration m2 referencing a table created in m1) can only resolve
        at the corpus level. Minting `_make_id(stem, name)` under THIS file's
        stem fabricated a node-less compound id — an absolute-path slug when the
        input path was absolute — that could never match the real definition
        (#2324). Instead emit a SOURCELESS stub, mirroring the Go extractor's
        cross-file pattern (#1402): `_rewire_unique_stub_nodes` collapses it
        onto the unique real table definition, and an unresolvable name survives
        as a portable name-only node instead of dangling. No contains edge: a
        sourced/contained stub would get the referencing file's path baked into
        its id by disambiguation, blocking the rewire.
        """
        nid = _make_id(name)
        if not nid:
            return nid  # `_` is all the grammar kept of a non-ASCII name (#5250): no node
        if nid not in seen_ids:
            seen_ids.add(nid)
            nodes.append({"id": nid, "label": _clean_ident(name), "file_type": "code",
                           "source_file": "", "source_location": "",
                           "origin_file": str_path})
        return nid

    def walk(node) -> None:
        t = node.type
        line = node.start_point[0] + 1

        if t == "create_table":
            name = _obj_name(node)
            if name:
                nid = _make_id(stem, name)
                _add_node(nid, _clean_ident(name), line)
                table_nids[_norm_ident(name)] = nid
                # Foreign key REFERENCES
                for col in node.children:
                    if col.type == "column_definitions":
                        has_error = any(cd.type == "ERROR" for cd in col.children)
                        seen_refs: set[str] = set()
                        for cd in col.children:
                            if cd.type == "column_definition":
                                # Inline column-level REFERENCES
                                ref_name: str | None = None
                                found_ref = False
                                for cc in cd.children:
                                    if cc.type == "keyword_references":
                                        found_ref = True
                                    elif found_ref and cc.type == "object_reference":
                                        ref_name = _read(cc)
                                        break
                                if ref_name:
                                    ref_nid = table_nids.get(_norm_ident(ref_name)) or _ref_stub(ref_name)
                                    _add_edge(nid, ref_nid, "references", line)
                                    seen_refs.add(_norm_ident(ref_name))
                            elif cd.type == "constraints":
                                # Table-level FOREIGN KEY ... REFERENCES ... constraints
                                for constraint in cd.children:
                                    if constraint.type != "constraint":
                                        continue
                                    ref_name = None
                                    found_ref = False
                                    for cc in constraint.children:
                                        if cc.type == "keyword_references":
                                            found_ref = True
                                        elif found_ref and cc.type == "object_reference":
                                            ref_name = _read(cc)
                                            break
                                    if ref_name:
                                        ref_nid = table_nids.get(_norm_ident(ref_name)) or _ref_stub(ref_name)
                                        _add_edge(nid, ref_nid, "references", line)
                                        seen_refs.add(_norm_ident(ref_name))
                        if has_error:
                            # Dialect-specific syntax (e.g. Firebird COMPUTED BY) causes ERROR
                            # nodes that make the parser drop the trailing constraints block.
                            # Regex-scan the raw column_definitions text as fallback.
                            col_text = _read(col)
                            for rm in re.finditer(r"\bREFERENCES\s+([\w$]+)", col_text, re.IGNORECASE):
                                ref_name = rm.group(1)
                                if _norm_ident(ref_name) not in seen_refs:
                                    ref_nid = table_nids.get(_norm_ident(ref_name)) or _ref_stub(ref_name)
                                    _add_edge(nid, ref_nid, "references", line)
                                    seen_refs.add(_norm_ident(ref_name))

        elif t == "create_view":
            name = _obj_name(node)
            if name:
                nid = _make_id(stem, name)
                _add_node(nid, _clean_ident(name), line)
                table_nids[_norm_ident(name)] = nid
                # FROM/JOIN table references inside view body
                _walk_from_refs(node, nid, line)

        elif t == "create_function":
            obj_ref = _obj_ref_node(node)
            name = _read(obj_ref) if obj_ref is not None else None
            if name:
                # A DO block executing dollar-quoted dynamic SQL right before a
                # real top-level CREATE FUNCTION can merge both into one
                # create_function node: the grammar keeps the trailing
                # statement's own name/args/body as direct children but anchors
                # the whole node's start at the leading, unrelated junk (#6036).
                # The object_reference child always carries its own real
                # position, so that is this routine's line, not node.start.
                stmt_line = obj_ref.start_point[0] + 1
                nid = _make_id(stem, name)
                _add_node(nid, f"{_clean_ident(name)}()", stmt_line)
                routine_nids[_norm_ident(name)] = nid
                structured_routine_lines[nid] = stmt_line
                _walk_from_refs(node, nid, stmt_line)
                _walk_writes(node, nid)
                if node.has_error:
                    error_routines.add(nid)

        elif t == "create_procedure":
            obj_ref = _obj_ref_node(node)
            name = _read(obj_ref) if obj_ref is not None else None
            if name:
                # See the matching comment in create_function above (#6036).
                stmt_line = obj_ref.start_point[0] + 1
                nid = _make_id(stem, name)
                _add_node(nid, f"{_clean_ident(name)}()", stmt_line)
                routine_nids[_norm_ident(name)] = nid
                structured_routine_lines[nid] = stmt_line
                _walk_from_refs(node, nid, stmt_line)
                _walk_writes(node, nid)
                if node.has_error:
                    error_routines.add(nid)

        elif t == "alter_table":
            name = _obj_name(node)
            if name:
                src_nid = table_nids.get(_norm_ident(name))
                if not src_nid:
                    # Subject table not defined in this file: sourceless stub,
                    # not a sourced wrong-stem node (#2324).
                    src_nid = _ref_stub(name)
                    table_nids[_norm_ident(name)] = src_nid
                for child in node.children:
                    if child.type == "add_constraint":
                        for cc in child.children:
                            if cc.type != "constraint":
                                continue
                            found_ref = False
                            ref_name: str | None = None
                            for ccc in cc.children:
                                if ccc.type == "keyword_references":
                                    found_ref = True
                                elif found_ref and ccc.type == "object_reference":
                                    ref_name = _read(ccc)
                                    break
                            if ref_name:
                                ref_nid = (table_nids.get(_norm_ident(ref_name))
                                           or _ref_stub(ref_name))
                                _add_edge(src_nid, ref_nid, "references", line)

        elif t == "create_trigger":
            trig_name: str | None = None
            tbl_name: str | None = None
            exec_name: str | None = None
            after_trigger = False
            after_on = False
            after_execute = False
            for c in node.children:
                if c.type == "keyword_trigger":
                    after_trigger = True
                elif after_trigger and not trig_name and c.type == "object_reference":
                    trig_name = _read(c)
                # The subject table follows ON (`... AFTER INSERT ON users`), not
                # FOR: `FOR EACH ROW` carries no table, so keying off keyword_for
                # left every trigger without a link to the table it fires on.
                elif c.type == "keyword_on":
                    after_on = True
                elif after_on and not tbl_name and c.type == "object_reference":
                    tbl_name = _read(c)
                # The routine the trigger runs follows EXECUTE
                # FUNCTION/PROCEDURE (`... EXECUTE FUNCTION log_it()`). The ON
                # table is captured before EXECUTE appears, so this reads the
                # routine, not the table.
                elif c.type == "keyword_execute":
                    after_execute = True
                elif after_execute and not exec_name and c.type == "object_reference":
                    exec_name = _read(c)
            if trig_name:
                trig_nid = _make_id(stem, trig_name)
                _add_node(trig_nid, trig_name, line)
                if tbl_name:
                    tbl_nid = table_nids.get(_norm_ident(tbl_name)) or _ref_stub(tbl_name)
                    _add_edge(trig_nid, tbl_nid, "triggers", line)
                # Link the trigger to the function it executes. A trigger exists
                # to run that routine, yet the edge was never emitted. Resolve
                # name-based against routines defined in this file (a trigger's
                # function is declared before it); fail closed when the routine
                # is not in this file rather than guess a cross-file target or
                # mint a bare-name stub that cannot rewire onto a `name()` node.
                if exec_name:
                    routine_nid = routine_nids.get(_norm_ident(exec_name))
                    if routine_nid:
                        _add_edge(trig_nid, routine_nid, "executes", line)

        elif t == "create_index":
            # CREATE [UNIQUE] INDEX [CONCURRENTLY] [IF NOT EXISTS] <name>
            # ON <table> (...). Unlike CREATE POLICY (#3401) the grammar
            # parses this statement fine; the walk simply never dispatched on
            # it, so every index was silently dropped (#3467). The name is the
            # identifier (or a quoted literal) before ON; the table is the
            # object_reference after it. An unnamed index (`CREATE INDEX ON
            # t (c)`) has nothing to name a node after and is skipped.
            index_name: str | None = None
            index_table: str | None = None
            after_on = False
            for c in node.children:
                if c.type == "keyword_on":
                    after_on = True
                elif not after_on and index_name is None and c.type in ("identifier", "literal"):
                    index_name = _read(c).strip('"`')
                elif after_on and index_table is None and c.type == "object_reference":
                    index_table = _read(c)
            if index_name:
                index_nid = _make_id(stem, index_name)
                _add_node(index_nid, index_name, line)
                if index_table:
                    index_tbl_nid = (table_nids.get(_norm_ident(index_table))
                                     or _ref_stub(index_table))
                    _add_edge(index_nid, index_tbl_nid, "indexes", line)

        # NOTE: there is deliberately NO recovery scan on individual ERROR
        # nodes. Any ERROR node anywhere makes root.has_error true, so the
        # whole-file masked scan below this walk already recovers everything
        # a per-node scan could — from the SAME shared _ROUTINE_RECOVERY_RX,
        # with _add_node deduping by id. A per-node scan is not just
        # redundant, it is unsound: _mask_sql_comments needs file-level
        # context, and an ERROR fragment can begin MID-comment (tree-sitter's
        # lexer does not nest /* */, so the text after an inner */ parses as
        # code and lands in an ERROR blob with no comment opener in sight),
        # which let commented-out DDL fabricate routine nodes.

        elif t == "fb_proc_or_trigger":
            text = _read(node)
            m = re.match(
                r"CREATE\s+(?:OR\s+(?:REPLACE|ALTER)\s+)?"
                r"(PROCEDURE|TRIGGER|FUNCTION)\s+([\w$]+)",
                text, re.IGNORECASE,
            )
            if m:
                obj_type = m.group(1).upper()
                obj_name = m.group(2)
                obj_nid = _make_id(stem, obj_name)
                label = obj_name if obj_type == "TRIGGER" else f"{obj_name}()"
                _add_node(obj_nid, label, line)
                if obj_type == "TRIGGER":
                    fm = re.search(r"\bFOR\s+([\w$]+)", text, re.IGNORECASE)
                    if fm:
                        tbl = fm.group(1)
                        tbl_nid = table_nids.get(_norm_ident(tbl)) or _ref_stub(tbl)
                        _add_edge(obj_nid, tbl_nid, "triggers", line)
                _NON_TABLES = {
                    "select", "where", "set", "dual", "null", "true", "false",
                    "first", "skip", "rows", "next", "only", "lateral",
                }
                # Same CTE-blindness as the AST path (#2577): a `WITH <name> AS (`
                # binding is statement-local, not a table, so its name must not
                # become a reads_from stub. The regex has no scope tree, so the
                # skip is body-wide — the right trade for a recovery path.
                for cm in re.finditer(
                    r"(?:\bWITH\s+(?:RECURSIVE\s+)?|,\s*)([\w$]+)\s*(?:\([^()]*\))?\s+AS\s*\(",
                    text, re.IGNORECASE,
                ):
                    _NON_TABLES.add(_norm_ident(cm.group(1)))
                seen_tbls: set[str] = set()
                for rm in re.finditer(r"\b(?:FROM|JOIN|INTO)\s+([\w$]+)", text, re.IGNORECASE):
                    tbl = rm.group(1)
                    if _norm_ident(tbl) not in _NON_TABLES and _norm_ident(tbl) not in seen_tbls:
                        seen_tbls.add(_norm_ident(tbl))
                        tbl_nid = table_nids.get(_norm_ident(tbl)) or _ref_stub(tbl)
                        _add_edge(obj_nid, tbl_nid, "reads_from", line)
                for rm in re.finditer(r"\bUPDATE\s+([\w$]+)", text, re.IGNORECASE):
                    tbl = rm.group(1)
                    if _norm_ident(tbl) not in _NON_TABLES and _norm_ident(tbl) not in seen_tbls:
                        seen_tbls.add(_norm_ident(tbl))
                        tbl_nid = table_nids.get(_norm_ident(tbl)) or _ref_stub(tbl)
                        _add_edge(obj_nid, tbl_nid, "reads_from", line)

        for child in node.children:
            walk(child)

    def _table_of(node) -> tuple[str | None, str | None]:
        """(table as written, alias) of a `relation`, a bare `from`, or a naked
        object_reference — the three places this grammar puts a table name.

        Only `relation` (and the bare `from` of a DELETE) can carry an alias:
        the bare identifier next to the object_reference is one (`dbo.Orders
        o`). The identifiers INSIDE an object_reference are its name parts and
        must not be read as an alias.
        """
        has_siblings = node.type in ("relation", "from")
        obj = node
        if has_siblings:
            obj = next((c for c in node.children if c.type == "object_reference"), None)
            if obj is None:
                # `DELETE p FROM ...`: only the alias is named at this level.
                alias_node = next(
                    (c for c in node.children
                     if c.type == "identifier" and not _read(c).startswith("@")),
                    None,
                )
                return None, (_read(alias_node) if alias_node is not None else None)
        elif node.type != "object_reference":
            return None, None

        name = _read(obj)
        suffix = ""
        alias = None
        if has_siblings:
            for c in node.children:
                if c is obj or c.type != "identifier":
                    continue
                text = _read(c)
                if text.startswith("@"):
                    suffix = text      # dblink suffix, part of the name
                else:
                    alias = text       # `dbo.Orders o`
            if alias is None and not _is_temp(name) and len(node.children) == 1:
                # `UPDATE o SET ... FROM x o`: the relation is nothing but an
                # alias. The DELETE shapes carry more text and stay names.
                # A single-part bare name only: `dbo.Orders` is a table.
                if len(obj.children) == 1 and obj.children[0].type == "identifier":
                    return None, name
        if suffix and name.startswith("@"):
            return name, alias
        return f"{name}{suffix}", alias

    def _is_temp(tbl: str) -> bool:
        """`#t` / `##t` / `@t`: a temp table or a table variable, i.e. session
        state rather than a schema object."""
        return tbl.lstrip("[").startswith(("#", "@"))

    def _write_table(write_node) -> str | None:
        """The table a DELETE/UPDATE/INSERT/MERGE writes, as written.

        A session object (`#t`, `##t`, `@t`) is returned as-is; the caller drops
        it, since `_is_temp` has to answer that for the earlier shapes too.
        """
        if write_node.type == "insert" and not any(
            c.type == "keyword_into" for c in write_node.children
        ):
            return None
        # 0.3.13 splits `INSERT INTO ##shared` into an ERROR `##` followed by
        # an object_reference `shared`; the marker is a sibling, not in the name.
        first = next(
            (c for c in write_node.children if c.type in ("object_reference", "relation")),
            None,
        )
        if first is not None:
            marker = first.prev_sibling
            while marker is not None and marker.type.startswith("keyword_"):
                marker = marker.prev_sibling
            if marker is not None and _read(marker).strip() in ("#", "##", "@"):
                return f"#{_read(first).strip()}"
        target = next(
            (c for c in write_node.children
             if c.type in ("relation", "object_reference", "from")),
            None,
        )
        tbl, alias = _table_of(target) if target is not None else (None, None)
        if tbl is not None:
            return tbl
        if target is None:
            # `DELETE FROM dbo.T ...`: `delete` holds nothing but its keyword;
            # the table is in the sibling FROM.
            stmt = write_node.parent
            for clause in (c for c in (stmt.children if stmt else []) if c.type == "from"):
                for rel in clause.children:
                    if rel.type in ("object_reference", "relation"):
                        return _table_of(rel)[0]
            return None
        # Only an alias was named (`UPDATE o SET ... FROM x o`); the table is
        # the FROM relation that declares it. The FROM lives inside `update`,
        # or beside `delete` when the statement is a DELETE.
        stmt = write_node.parent
        if stmt is None:
            return None
        scopes = [write_node, stmt]
        for scope in scopes:
            for clause in (c for c in scope.children if c.type in ("from", "join")):
                rels = (
                    clause.children if clause.type == "from"
                    else [cc for cc in clause.children if cc.type == "relation"]
                )
                for rel in rels:
                    r_tbl, r_alias = _table_of(rel)
                    if r_tbl and alias and r_alias and r_alias.lower() == alias.lower():
                        return r_tbl
        return None

    def _walk_writes(node, caller_nid: str) -> None:
        """Emit `writes_to` for the writes in a structurally parsed routine.

        tree-sitter-sql 0.3.13 parses T-SQL `CREATE PROCEDURE ... AS BEGIN
        ... END` into `procedure_body`, so its statements stay in the tree
        instead of an ERROR node. The masked-text scan that reads writes only
        runs when the parse failed, and `_walk_from_refs` only looked at
        FROM/JOIN — so a DELETE/UPDATE/INSERT or `SELECT ... INTO` in such a
        procedure silently lost its edge (#5146).

        Deliberately separate from _walk_from_refs, whose CTE and derived-table
        handling this does not need to touch.
        """
        if node.type in ("delete", "update", "insert", "merge"):
            tbl = _write_table(node)
            if tbl and not _is_temp(tbl):
                tbl_nid = table_nids.get(_norm_ident(tbl)) or _ref_stub(tbl)
                _add_edge(caller_nid, tbl_nid, "writes_to", node.start_point[0] + 1)
        elif node.type == "statement":
            # `SELECT ... INTO <table>`: the keyword and the target are
            # siblings of `select`, so this is read at statement level.
            for i, c in enumerate(node.children):
                if c.type != "keyword_into":
                    continue
                target = next(
                    (cc for cc in node.children[i + 1:] if cc.type == "select_expression"),
                    None,
                )
                if target is not None:
                    tbl = _read(target).strip()
                    if tbl and not _is_temp(tbl):
                        tbl_nid = table_nids.get(_norm_ident(tbl)) or _ref_stub(tbl)
                        _add_edge(caller_nid, tbl_nid, "writes_to",
                                  c.start_point[0] + 1)
                break
        for child in node.children:
            _walk_writes(child, caller_nid)

    def _walk_from_refs(node, caller_nid: str, line: int,
                        cte_names: frozenset[str] = frozenset()) -> None:
        """Recursively find FROM/JOIN table references inside a node, skipping CTEs.

        A name bound by `WITH <name> AS (...)` is not a table: emitting it as a
        `reads_from` target minted a bare `_ref_stub`, and because that stub is
        intentionally sourceless (see `_ref_stub`) it carried no schema, file, or
        language namespace, so a CTE named `levels` or `slug` collided with any
        same-named node from another language during the build (#2577).

        Scoping matters: a CTE is visible only inside the query that declares it,
        and a `WITH` inside a subquery is scoped to that subquery alone. So the
        active set is extended PER SUBTREE — each node's directly-owned `cte`
        children (`create_query` for a statement-level WITH, `subquery` for a
        nested one) join the set passed down into that node's recursion only. A
        single statement-wide pre-collect would also suppress an OUTER reference
        to a real table that merely shares a subquery-CTE's name
        (`... FROM t2 JOIN (WITH t2 AS (...) SELECT ...) sub`), dropping the
        real `-> t2` edge.
        """
        own: set[str] = set()
        for c in node.children:
            if c.type != "cte":
                continue
            # First identifier is the CTE's name; later ones are its column
            # list (`WITH levels(a, b) AS (...)`), which must not be skipped.
            for cc in c.children:
                if cc.type in ("identifier", "object_reference"):
                    own.add(_norm_ident(_read(cc)))
                    break
        if own:
            cte_names = frozenset(cte_names | own)
        if node.type in ("from", "join"):
            prev = None
            for c in node.children:
                # A derived table the grammar cannot parse (tree-sitter-sql
                # 0.3.13 fails on `LIMIT <expr> OFFSET <expr>` inside it) comes
                # back as an ERROR node holding `( ... )` followed by a bare
                # `relation` holding only the alias. That alias names the
                # subquery, not a table, so it must not become a reads_from
                # target (#5147).
                after_failed_subquery = (
                    prev is not None and prev.type == "ERROR"
                    and _read(prev).lstrip().startswith("(")
                    and _read(prev).rstrip().endswith(")")
                )
                prev = c
                # `FROM #work` / `FROM @ids`: 0.3.13 splits the `#` (or `@`)
                # into an ERROR node before the relation, so the name arrives
                # without its marker and would be minted as a table. Session
                # temp objects are not schema objects.
                before = c.prev_sibling
                marker = _read(before).strip() if before is not None else ""
                if c.type == "relation" and marker in ("#", "##", "@"):
                    continue
                if c.type == "relation" and not after_failed_subquery:
                    tbl_ref: str | None = None
                    dblink: str | None = None
                    for cc in c.children:
                        if cc.type == "object_reference":
                            tbl_ref = _read(cc)
                        elif cc.type == "identifier" and _read(cc).startswith("@"):
                            dblink = _read(cc)
                    if tbl_ref:
                        tbl = f"{tbl_ref}{dblink}" if dblink else tbl_ref
                        if _is_temp(tbl):
                            continue
                        if _norm_ident(tbl) not in cte_names:
                            tbl_nid = table_nids.get(_norm_ident(tbl)) or _ref_stub(tbl)
                            _add_edge(caller_nid, tbl_nid, "reads_from",
                                      c.start_point[0] + 1)
        for child in node.children:
            _walk_from_refs(child, caller_nid, line, cte_names)

    src_text = source.decode("utf-8", errors="replace")

    # Pre-pass: register every table/view DEFINED in this file before walking,
    # so forward references (a FK to a table created later in the same file)
    # still resolve to the real sourced node instead of falling back to a stub.
    def _collect_defined_names(node) -> None:
        if node.type in ("create_table", "create_view"):
            name = _obj_name(node)
            if name:
                table_nids[_norm_ident(name)] = _make_id(stem, name)
        for child in node.children:
            _collect_defined_names(child)

    _collect_defined_names(root)

    # A CREATE TABLE the grammar failed on (#4613) never reaches the pre-pass
    # — its statement sits inside an ERROR node — so references to it would
    # mint sourceless stubs and the REFERENCES fallback below would skip it.
    # When the parse failed, pre-register the recovered table names from the
    # masked source so resolution sees the real id; the node itself is
    # emitted in the has_error fallback, alongside the recovered routines
    # and triggers.
    scan = _scan_source(src_text, effective_suffix(path)) if root.has_error else None
    if scan is not None:
        _masked, _ident_spans, _ = scan
        for m in _TABLE_RECOVERY_RX.finditer(_masked):
            if any(s <= m.start() < e for s, e in _ident_spans):
                continue
            table_nids.setdefault(
                _norm_ident(m.group(1)), _make_id(stem, m.group(1)))

    # Secondary bare-name aliases: a reference written without a schema
    # (`REFERENCES users`) should resolve to a schema-qualified definition
    # (`public.users`) when that is unambiguous. Never shadow an explicit
    # definition, and skip bare names defined under more than one schema.
    bare_candidates: dict[str, str | None] = {}
    for key, alias_nid in table_nids.items():
        if "." in key:
            bare = key.rsplit(".", 1)[1]
            bare_candidates[bare] = (
                alias_nid if bare_candidates.get(bare, alias_nid) == alias_nid else None
            )
    for bare, alias_nid in bare_candidates.items():
        if alias_nid is not None and bare not in table_nids:
            table_nids[bare] = alias_nid

    for stmt in root.children:
        if stmt.type == "statement":
            for child in stmt.children:
                walk(child)
        elif stmt.type == "transaction":
            # BEGIN; ... COMMIT; wraps DDL in a transaction node whose children
            # are statement nodes, not direct create_table nodes (#2953).
            walk(stmt)
        elif stmt.type == "block":
            # A bare `BEGIN;` followed by a `DO $$ ... END $$;` parses as a
            # block that closes on the DO body's END, so the DDL before it sits
            # under a block node instead of a transaction (#3886).
            walk(stmt)
        elif stmt.type in ("fb_proc_or_trigger", "set_term", "declare_external_function", "ERROR"):
            walk(stmt)

    # Global regex fallback: catch any REFERENCES missed due to ERROR nodes in the parse tree
    # (e.g. Firebird COMPUTED BY columns push constraints out of the tree entirely).
    # Snapshot after tree walk so we don't re-emit edges already captured above.
    emitted = {(e["source"], e["target"]) for e in edges if e["relation"] == "references"}
    for m in re.finditer(r"CREATE\s+TABLE\s+([\w$]+)\s*\(", src_text, re.IGNORECASE):
        tbl_name = m.group(1)
        tbl_nid = table_nids.get(_norm_ident(tbl_name))
        if tbl_nid is None:
            continue
        tbl_line = src_text[: m.start()].count("\n") + 1
        tail = src_text[m.start():]
        end = re.search(r"(?:^|\n)(?:CREATE|SET\s+TERM|ALTER)\s", tail[1:], re.IGNORECASE)
        block = tail[: end.start() + 1] if end else tail
        for rm in re.finditer(r"\bREFERENCES\s+([\w$]+)", block, re.IGNORECASE):
            ref_name = rm.group(1)
            ref_nid = table_nids.get(_norm_ident(ref_name)) or _ref_stub(ref_name)
            if (tbl_nid, ref_nid) not in emitted:
                _add_edge(tbl_nid, ref_nid, "references", tbl_line)
                emitted.add((tbl_nid, ref_nid))

    # Global regex fallback for routines (#2180). PL/pgSQL bodies break the parse
    # in more than one shape, and only the first was recovered before:
    #   1. the whole CREATE lands in one ERROR node          -> handled in walk()
    #   2. the statement is shredded into loose top-level tokens
    #      (keyword_create/keyword_function/object_reference/... ) and the ERROR
    #      node holds only the offending body line, e.g. `PERFORM x();` or
    #      `x := 1;` -- so no CREATE text is inside any ERROR node at all
    #   3. the name is a delimited identifier — quoted ("public"."fn") or
    #      T-SQL-bracketed ([dbo].[usp_Load]) — which a bare [\w$.]+ pattern
    #      cannot match
    # Shapes 2 and 3 silently dropped the routine: no node, no warning, exit 0.
    # Scanning the raw source catches all three, and _add_node dedupes by id so
    # routines already recovered from the tree are not emitted twice.
    #
    # Gate on a failed parse: a cleanly-parsing file must NOT have routines
    # fabricated from MySQL `CREATE FUNCTION IF NOT EXISTS` (which would
    # capture `IF`) or other shapes the mask does not model (double-quoted
    # strings in MySQL's default mode, PostgreSQL dollar-quoted bodies). Every
    # observed drop shape leaves an ERROR node in the tree, so has_error loses
    # nothing while protecting clean corpora (#2180 follow-up).
    if scan is not None:
        # The mask blanks comments (nesting-aware) and single-quoted strings
        # (offset-preserving), so commented-out DDL and single-quoted dynamic
        # SQL cannot fabricate a routine when an unrelated error arms this
        # scan; string shapes the mask does not model rely on the has_error
        # gate alone. Preserved delimited identifiers keep their text
        # verbatim (they carry the recoverable names), so a match whose
        # CREATE keyword STARTS inside one is identifier data, not DDL
        # ('SELECT 1 AS [CREATE PROCEDURE x pending]') and is skipped — the
        # name a genuine statement captures is allowed to be a delimited
        # identifier; its CREATE never is.
        masked_src, ident_spans, is_plsql = scan
        newlines = [nl.start() for nl in re.finditer("\n", masked_src)]

        def _mark_plsql(nid: str, kind: str, package: str | None = None) -> None:
            """Record what resolve_plsql_calls needs to know about a node."""
            node = next((n for n in reversed(nodes) if n["id"] == nid), None)
            if node is not None and "metadata" not in node:
                node["metadata"] = {"language": "plsql", "kind": kind}
                if package:
                    node["metadata"]["module"] = _clean_ident(package)

        def _add_plsql_calls(nid: str, start: int, end: int, hidden: set[str]) -> None:
            seen_calls: set[tuple[str, int]] = set()
            for callee, pos in plsql_body_calls(masked_src, start, end, hidden):
                call_line = bisect_left(newlines, pos) + 1
                if (callee, call_line) in seen_calls:
                    continue
                seen_calls.add((callee, call_line))
                raw_calls.append({"caller_nid": nid, "callee": callee, "language": "plsql",
                                  "is_member_call": False, "source_file": str_path,
                                  "source_location": f"L{call_line}"})

        routine_matches = [
            m for m in _ROUTINE_RECOVERY_RX.finditer(masked_src)
            if not any(s <= m.start() < e for s, e in ident_spans)
        ]
        # Every routine the scan finds, by line. A walk routine on a CREATE's
        # line is a misread only when no match on that line carries its id: two
        # routines can share a line, and the other one is real.
        recovered_on_line: dict[int, set[str]] = {}
        for m in routine_matches:
            recovered_on_line.setdefault(
                src_text[: m.start()].count("\n") + 1, set()
            ).add(_make_id(stem, m.group(1)))
        for m in routine_matches:
            fn_name = m.group(1)
            fn_line = src_text[: m.start()].count("\n") + 1
            fn_nid = _make_id(stem, fn_name)
            # A routine the tree parsed cleanly keeps its tree-based edges and is
            # not scanned. One whose node holds an ERROR (a PL/pgSQL
            # `RETURN QUERY SELECT ... FROM t` puts t inside one, #5349) is
            # scanned too, adding only the edges the walk missed.
            # From tree-sitter-sql 0.3.12 a T-SQL header can partially parse as
            # create_procedure with a misread name: unparenthesised params are
            # absorbed (`p @x INT`) or taken as the name (`INT`), and a ""/]]
            # escape truncates it. The walk then minted a second routine with
            # the wrong id and its own copy of the edges (#5236). A walk routine
            # on this CREATE's line under another id is that misread: drop it
            # and its edges, and let this match own the node and re-derive refs.
            for dup in [nid for nid, ln in structured_routine_lines.items()
                        if ln == fn_line and nid not in recovered_on_line[fn_line]]:
                nodes[:] = [n for n in nodes if n["id"] != dup]
                edges[:] = [e for e in edges if e["source"] != dup and e["target"] != dup]
                structured_routine_lines.pop(dup)
                for key in [k for k, v in routine_nids.items() if v == dup]:
                    del routine_nids[key]
                seen_ids.discard(dup)
            # A routine the tree already produced (a cleanly parsed function)
            # keeps its tree-based reads_from; scanning it too would double them.
            from_tree = fn_nid in seen_ids
            _add_node(fn_nid, f"{_clean_ident(fn_name)}()", fn_line)
            end = _BODY_END_RX.search(masked_src, m.end())
            body_start, body_end = m.end(), end.start() if end else len(masked_src)
            plsql_routine = is_plsql or _opens_with_is(masked_src, m.end(), body_end)
            if plsql_routine:
                _mark_plsql(fn_nid, "definition")
                plsql_span = _standalone_plsql_span(masked_src, m.start(), body_end)
                if plsql_span is not None:
                    header, body_start, body_end = plsql_span
                    _add_plsql_calls(fn_nid, body_start, body_end,
                                     declared_names(masked_src[header:body_end]))
            if from_tree and fn_nid not in error_routines:
                continue
            # A walk routine with an ERROR in it keeps the edges the walk found;
            # the scan adds only what the ERROR hid.
            seen_refs: set[tuple[str, str]] = {
                (e["relation"], e["target"]) for e in edges if e["source"] == fn_nid}
            for relation, tbl, pos in _routine_body_refs(masked_src[body_start:body_end], plsql=plsql_routine):
                tbl_nid = table_nids.get(_norm_ident(tbl)) or _ref_stub(_clean_ident(tbl))
                if (relation, tbl_nid) in seen_refs:
                    continue
                seen_refs.add((relation, tbl_nid))
                _add_edge(fn_nid, tbl_nid, relation, masked_src.count("\n", 0, body_start + pos) + 1)

        # Bodies before specs, so a member's node carries the line of its
        # definition when a spec precedes the body in the same file.
        member_refs: dict[str, set[tuple[str, str]]] = {}
        for m in sorted(_PACKAGE_RECOVERY_RX.finditer(masked_src), key=lambda pm: not pm.group(1)):
            if any(s <= m.start() < e for s, e in ident_spans):
                continue
            pkg_name = m.group(2)
            pkg_nid = _make_id(stem, pkg_name)
            _add_node(pkg_nid, _clean_ident(pkg_name), masked_src.count("\n", 0, m.start()) + 1)
            end = _BODY_END_RX.search(masked_src, m.end())
            limit = end.start() if end else len(masked_src)
            pkg_line = masked_src.count("\n", 0, m.start()) + 1
            limit_line = masked_src.count("\n", 0, limit) + 1
            _mark_plsql(pkg_nid, "package_body" if m.group(1) else "package")
            if m.group(1):
                raw_calls.append({"caller_nid": pkg_nid, "callee": pkg_name,
                                  "language": "plsql", "plsql_package_body": True,
                                  "is_member_call": False, "source_file": str_path,
                                  "source_location": f"L{pkg_line}"})
            package_members = _package_members(masked_src, m.end(), limit)
            package_names: set[str] = set()  # package-level variables, cursors and types
            level_start = m.end()
            for _member, pos, span, _is_def in package_members:
                package_names |= declared_names(masked_src[level_start:pos], subprograms=False)
                semicolon = masked_src.find(";", span[1] if span else pos, limit)
                level_start = max(level_start, semicolon)
            for member, pos, span, is_def in package_members:
                if m.group(1) and not is_def:
                    continue
                member_nid = _make_id(stem, f"{pkg_name}.{member}")
                # On tree-sitter-sql 0.3.13 this member may have partially parsed
                # as a top-level routine, so the structured walk minted a plain
                # `member` node inside this package's span. The recovery owns the
                # correct package-qualified node and re-derives its refs, so drop
                # that duplicate and its edges. A no-op on 0.3.11 (no such node).
                plain_nid = _make_id(stem, member)
                if (plain_nid != member_nid
                        and pkg_line <= structured_routine_lines.get(plain_nid, -1) <= limit_line):
                    nodes[:] = [n for n in nodes if n["id"] != plain_nid]
                    edges[:] = [e for e in edges
                                if e["source"] != plain_nid and e["target"] != plain_nid]
                    structured_routine_lines.pop(plain_nid, None)
                    seen_ids.discard(plain_nid)
                # Overloads share one node.
                if member_nid not in seen_ids:
                    member_line = masked_src.count("\n", 0, pos) + 1
                    seen_ids.add(member_nid)
                    nodes.append({"id": member_nid, "label": f"{_clean_ident(pkg_name)}.{member}()",
                                  "file_type": "code", "source_file": str_path,
                                  "source_location": f"L{member_line}"})
                    _mark_plsql(member_nid, "definition" if is_def else "declaration", pkg_name)
                    _add_edge(pkg_nid, member_nid, "contains", member_line)
                if span is None:
                    continue
                keyword = _ROUTINE_KEYWORD_RX.match(masked_src, pos)
                header = keyword.end() if keyword else pos
                _add_plsql_calls(member_nid, span[0], span[1],
                                 package_names | declared_names(masked_src[header:span[1]]))
                seen_refs = member_refs.setdefault(member_nid, set())
                for relation, tbl, ref_pos in _routine_body_refs(masked_src[span[0]:span[1]], plsql=True):
                    tbl_nid = table_nids.get(_norm_ident(tbl)) or _ref_stub(_clean_ident(tbl))
                    if (relation, tbl_nid) in seen_refs:
                        continue
                    seen_refs.add((relation, tbl_nid))
                    _add_edge(member_nid, tbl_nid, relation, masked_src.count("\n", 0, span[0] + ref_pos) + 1)

        for m in _TRIGGER_RECOVERY_RX.finditer(masked_src):
            if any(s <= m.start() < e for s, e in ident_spans):
                continue
            trig_name = m.group(1)
            trig_nid = _make_id(stem, trig_name)
            # A cleanly-parsed trigger elsewhere already owns this id (with its
            # own ON edge); don't re-add and duplicate the edge.
            if trig_nid in seen_ids:
                continue
            trig_line = src_text[: m.start()].count("\n") + 1
            _add_node(trig_nid, trig_name, trig_line)
            tbl_name = m.group(2)
            tbl_nid = table_nids.get(_norm_ident(tbl_name)) or _ref_stub(tbl_name)
            _add_edge(trig_nid, tbl_nid, "triggers", trig_line)
            if not (is_plsql or _is_oracle_trigger(masked_src, m.end())):
                continue
            body = _trigger_body(masked_src, m.end())
            if body is None:
                continue
            body_start, body_end = body
            _mark_plsql(trig_nid, "trigger")
            _add_plsql_calls(trig_nid, body_start, body_end, declared_names(masked_src[body_start:body_end]))
            seen_refs = set()
            for relation, tbl, pos in _routine_body_refs(masked_src[body_start:body_end], plsql=True):
                tbl_nid = table_nids.get(_norm_ident(tbl)) or _ref_stub(_clean_ident(tbl))
                if (relation, tbl_nid) not in seen_refs:
                    seen_refs.add((relation, tbl_nid))
                    _add_edge(trig_nid, tbl_nid, relation,
                              masked_src.count("\n", 0, body_start + pos) + 1)

        # Tables the grammar dropped into an ERROR node (#4613), pre-registered
        # above so references already resolved to this id. _add_node dedupes,
        # so a table that parsed cleanly keeps its walk-emitted node.
        for m in _TABLE_RECOVERY_RX.finditer(masked_src):
            if any(s <= m.start() < e for s, e in ident_spans):
                continue
            tbl_name = m.group(1)
            tbl_line = src_text[: m.start()].count("\n") + 1
            # Clean the label (brackets/quotes) for display but key the id off the
            # raw name so it matches the pre-pass registration the FK edges resolved to.
            _add_node(_make_id(stem, tbl_name), _clean_ident(tbl_name), tbl_line)

    return {"nodes": nodes, "edges": edges, "raw_calls": raw_calls}
