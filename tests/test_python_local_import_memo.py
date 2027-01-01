"""The #5421 local-import guard memoizes a scope's own imports per file.

`_python_local_import_names` is asked for the enclosing scope's import bindings
once per bare call site, so without a memo a function with N call sites walked
its whole body N times. The memo is keyed by byte range, which is unique only
WITHIN one file, so `_extract_generic` must clear it per file — these tests pin
both halves: the memoized answer equals the uncached walk for every scope, and
two files whose `caller` scopes occupy the same byte range still resolve
independently.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from graphify.extract import extract
from graphify.extractors.engine import (
    _get_parser,
    _python_local_import_cache_clear,
    _python_local_import_names,
    _python_local_import_names_uncached,
)

# Line 2 of the two modules below. Same byte length, so both files give their
# `caller` function_definition the identical (start_byte, end_byte) key.
_IMPORT_LINE = "    from absent_mod import x\n"
_FILLER_LINE = "    q = 1" + " " * (len(_IMPORT_LINE) - len("    q = 1\n")) + "\n"

_MODULE = "def x():\n    pass\n\n\ndef caller():\n{}    x()\n"
_WITH_IMPORT = _MODULE.format(_IMPORT_LINE)
_WITHOUT_IMPORT = _MODULE.format(_FILLER_LINE)

_MANY_SCOPES = """\
import os


def plain():
    return os.getcwd()


def with_local_import():
    import json
    from collections import OrderedDict
    return json, OrderedDict


def nested_owner():
    from pathlib import Path as P

    def inner():
        from shutil import copy
        return copy

    return P, inner


class Holder:
    from functools import wraps

    def method(self):
        from itertools import chain
        return chain


def lambda_owner():
    from re import compile as c
    return lambda: c
"""


@pytest.fixture
def python_parser():
    parser, error = _get_parser("tree_sitter_python", "language")
    if parser is None:
        pytest.skip(f"tree-sitter-python unavailable: {error}")
    return parser


def _scopes(node):
    """Every function/class definition in the tree, outermost first."""
    found = []
    pending = [node]
    while pending:
        current = pending.pop()
        if current.type in ("function_definition", "class_definition"):
            found.append(current)
        pending.extend(current.named_children)
    return found


def _caller_scope(parser, text: str):
    root = parser.parse(text.encode()).root_node
    return next(s for s in _scopes(root) if s.type == "function_definition"
                and s.child_by_field_name("name").text == b"caller")


def test_memoized_matches_the_uncached_walk_for_every_scope(python_parser):
    source = _MANY_SCOPES.encode()
    root = python_parser.parse(source).root_node
    scopes = _scopes(root)
    assert len(scopes) >= 6

    _python_local_import_cache_clear()
    for scope in scopes:
        expected = _python_local_import_names_uncached(scope, source)
        # Twice: the first call fills the memo, the second must serve it.
        assert _python_local_import_names(scope, source) == expected
        assert _python_local_import_names(scope, source) == expected


def test_byte_range_key_collides_across_files(python_parser):
    """The precondition the per-file clear exists for."""
    with_import = _caller_scope(python_parser, _WITH_IMPORT)
    without_import = _caller_scope(python_parser, _WITHOUT_IMPORT)
    assert (with_import.start_byte, with_import.end_byte) == (
        without_import.start_byte, without_import.end_byte
    )

    _python_local_import_cache_clear()
    assert _python_local_import_names(with_import, _WITH_IMPORT.encode()) == frozenset({"x"})
    _python_local_import_cache_clear()
    assert _python_local_import_names(without_import, _WITHOUT_IMPORT.encode()) == frozenset()


def test_extract_resolves_colliding_scopes_independently(tmp_path: Path):
    """End to end: one file's local import must not suppress the other file's
    identically-positioned bare call."""
    shadowed = tmp_path / "shadowed.py"
    shadowed.write_text(_WITH_IMPORT, encoding="utf-8")
    plain = tmp_path / "plain.py"
    plain.write_text(_WITHOUT_IMPORT, encoding="utf-8")

    result = extract([shadowed, plain], cache_root=tmp_path / ".cache", root=tmp_path)
    nodes = {n["id"]: n for n in result["nodes"]}
    callers = {
        Path(node["source_file"]).name: node["id"]
        for node in result["nodes"]
        if node.get("label") == "caller()"
    }
    assert len(callers) == 2

    def calls_of(source_file: str) -> list[str]:
        caller_id = callers[source_file]
        return [
            nodes[e["target"]]["label"]
            for e in result["edges"]
            if e["relation"] == "calls" and e["source"] == caller_id
        ]

    assert calls_of("shadowed.py") == []
    assert calls_of("plain.py") == ["x()"]
