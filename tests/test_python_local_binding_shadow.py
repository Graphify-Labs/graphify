"""A name a Python function binds itself is a local value, not a reference to a
same-named function (#6159).

The indirect-call guard collected parameters, assignment, `for`, walrus and
comprehension targets, but its `with ... as` branch read an `alias` field off
`with_item`, where tree-sitter-python never puts it (the target sits on a
nested `as_pattern`), and `except ... as`, `match` captures and function-local
imports were not collected at all. Returning or passing such a name fabricated
an `indirect_call` to the module-level function it happened to share a name
with. A nested `def` of that name resolved to the module-level function
instead of the nested one, because the indirect path only consulted the
lexical scope map for JS/TS.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from graphify.extract import extract


CONTROL = "\n\ndef control():\n    return target\n"


def _extract(tmp_path: Path, body: str) -> tuple[set[tuple[str, str]], set[str]]:
    path = tmp_path / "m.py"
    path.write_text("def target():\n    return 1\n\n\n" + body, encoding="utf-8")
    result = extract([path], root=tmp_path)
    edges = {
        (e["source"], e["target"])
        for e in result["edges"]
        if e["relation"] == "indirect_call"
    }
    return edges, {n["id"] for n in result["nodes"]}


def _indirect(tmp_path: Path, body: str) -> set[tuple[str, str]]:
    return _extract(tmp_path, body)[0]


def _parses_cleanly(source: str) -> bool:
    import tree_sitter_python
    from tree_sitter import Language, Parser

    tree = Parser(Language(tree_sitter_python.language())).parse(source.encode("utf-8"))
    return not tree.root_node.has_error


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            "def user(path):\n"
            "    with open(path) as target:\n"
            "        return target\n",
            id="with-as",
        ),
        pytest.param(
            "def user(a, b):\n"
            "    with a as x, b as (target, y):\n"
            "        return target\n",
            id="with-as-tuple-second-item",
        ),
        pytest.param(
            "def user():\n"
            "    try:\n"
            "        pass\n"
            "    except ValueError as target:\n"
            "        return target\n",
            id="except-as",
        ),
        pytest.param(
            "def user():\n"
            "    try:\n"
            "        pass\n"
            "    except* ValueError as target:\n"
            "        return target\n",
            id="except-star-as",
        ),
        pytest.param(
            "def user(v):\n"
            "    match v:\n"
            "        case {'k': target}:\n"
            "            return target\n",
            id="match-mapping-value",
        ),
        pytest.param(
            "def user(v):\n"
            "    match v:\n"
            "        case {**target}:\n"
            "            return target\n",
            id="match-mapping-rest",
        ),
        pytest.param(
            "def user(v):\n"
            "    match v:\n"
            "        case [first, *target]:\n"
            "            return target\n",
            id="match-sequence-star",
        ),
        pytest.param(
            "def user(v):\n"
            "    match v:\n"
            "        case Point(x=target):\n"
            "            return target\n",
            id="match-class-keyword",
        ),
        pytest.param(
            "def user(v):\n"
            "    match v:\n"
            "        case Point(target):\n"
            "            return target\n",
            id="match-class-positional",
        ),
        pytest.param(
            "def user(v):\n"
            "    match v:\n"
            "        case [*_] as target:\n"
            "            return target\n",
            id="match-as",
        ),
        pytest.param(
            "def user(v):\n"
            "    match v:\n"
            "        case target:\n"
            "            return target\n",
            id="match-bare-capture",
        ),
        pytest.param(
            "def user():\n"
            "    import os as target\n"
            "    return target\n",
            id="local-import-as",
        ),
        pytest.param(
            "def user(items):\n"
            "    from functools import reduce as target\n"
            "    return sorted(items, key=target)\n",
            id="local-from-import-as-argument",
        ),
    ],
)
def test_locally_bound_name_is_not_an_indirect_call_6159(tmp_path: Path, body: str):
    # The absence below only means something if the snippet parsed, `user` was
    # extracted, and an unshadowed reference in the same file still links.
    assert _parses_cleanly(body), "the pinned grammar must accept the snippet"
    edges, node_ids = _extract(tmp_path, body + CONTROL)
    assert "m_user" in node_ids
    assert ("m_control", "m_target") in edges, "positive control: unshadowed `target` links"
    assert ("m_user", "m_target") not in edges


def test_nested_def_resolves_to_the_nested_function_6159(tmp_path: Path):
    edges = _indirect(
        tmp_path,
        "def user():\n"
        "    def target():\n"
        "        return 2\n"
        "    return target\n",
    )
    assert ("m_user", "m_user_target") in edges
    assert ("m_user", "m_target") not in edges


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            "def user(v):\n"
            "    match v:\n"
            "        case Color.RED:\n"
            "            return target\n",
            id="match-value-pattern-binds-nothing",
        ),
        pytest.param(
            "def user(v):\n"
            "    match v:\n"
            "        case target():\n"
            "            return target\n",
            id="match-class-name-binds-nothing",
        ),
        pytest.param(
            "def user(v):\n"
            "    match v:\n"
            "        case Point(target=y):\n"
            "            return target\n",
            id="match-keyword-name-binds-nothing",
        ),
        pytest.param(
            "def user(path):\n"
            "    with open(path):\n"
            "        return target\n",
            id="with-without-as",
        ),
        pytest.param(
            "def user():\n"
            "    global target\n"
            "    return target\n",
            id="global",
        ),
    ],
)
def test_unbound_name_still_resolves_to_the_module_function_6159(tmp_path: Path, body: str):
    # The guard must not over-collect: none of these binds `target` locally.
    assert ("m_user", "m_target") in _indirect(tmp_path, body)
