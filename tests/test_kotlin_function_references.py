"""A Kotlin function reference (`xs.filter(::isOk)`) is an `indirect_call`.

`::isOk` parses as `callable_reference`, which nothing read, so a function used
only that way had no caller. It links like a callback passed by name in Python or
JS. `::name` is a method of the caller's class or a function in scope; a method of
some other class is never what it names.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from graphify.extract import extract


def _links(tmp_path: Path, files: dict[str, str]) -> list[tuple[str, str, str, dict]]:
    """``(caller, relation, target)`` labels and the edge, for call-like edges."""
    paths = []
    for name, body in files.items():
        path = tmp_path / name
        path.write_text(body, encoding="utf-8")
        paths.append(path)
    result = extract(paths, cache_root=tmp_path / "graphify-out")
    label = {n["id"]: n["label"] for n in result["nodes"]}
    owner = {
        e["target"]: label[e["source"]] for e in result["edges"] if e["relation"] == "method"
    }
    return [
        (label[e["source"]], e["relation"], owner.get(e["target"], "") + label[e["target"]], e)
        for e in result["edges"] if e["relation"] in ("calls", "indirect_call")
    ]


_IS_OK = "fun isOk(x: Int): Boolean = x > 0\n"


@pytest.mark.parametrize("body", [
    "fun go(xs: List<Int>): List<Int> { return xs.filter(::isOk) }",
    "fun go(xs: List<Int>) = xs.filter(::isOk)",
    "fun go() { val f = ::isOk }",
    "fun go() { val f = listOf(::isOk) }",
    "fun go(xs: List<Int>) { run { xs.filter(::isOk) } }",
])
def test_a_reference_to_a_function_in_the_file(tmp_path: Path, body: str):
    [(caller, relation, target, edge)] = _links(tmp_path, {"A.kt": _IS_OK + body + "\n"})
    assert (caller, relation, target) == ("go()", "indirect_call", "isOk()")
    assert edge["confidence"] == "INFERRED" and edge["confidence_score"] == 0.85
    assert edge["context"] == "function_reference"


def test_a_reference_to_an_imported_function(tmp_path: Path):
    links = _links(tmp_path, {
        "A.kt": "package a\n" + _IS_OK,
        "B.kt": "package b\nimport a.isOk\nfun go(xs: List<Int>): List<Int> {\n  return xs.filter(::isOk)\n}\n",
    })
    assert [link[:3] for link in links] == [("go()", "indirect_call", "isOk()")]


def test_the_callers_own_method_wins(tmp_path: Path):
    links = _links(tmp_path, {"A.kt": (
        "fun run() {}\n"
        "class Other { fun run() {} }\n"
        "class C {\n  fun run() {}\n  fun go() { exec(::run) }\n}\n"
        "fun top() { exec(::run) }\n"
    )})
    assert {link[:3] for link in links} == {
        (".go()", "indirect_call", "C.run()"),
        ("top()", "indirect_call", "run()"),
    }


def test_another_classs_method_does_not_hide_an_imported_function(tmp_path: Path):
    links = _links(tmp_path, {
        "A.kt": "package a\n" + _IS_OK,
        "B.kt": (
            "package b\nimport a.isOk\n"
            "class D { fun isOk(x: Int) = false }\n"
            "fun go(xs: List<Int>): List<Int> {\n  return xs.filter(::isOk)\n}\n"
        ),
    })
    assert [link[:3] for link in links] == [("go()", "indirect_call", "isOk()")]


_OPEN_BASE = "open class Base {\n  fun ping() {}\n}\n"
_CHILD = "class C : Base() {\n  fun go() { exec(::ping) }\n}\n"


@pytest.mark.parametrize("files, owner", [
    ({"A.kt": _OPEN_BASE + _CHILD}, "Base"),
    # The base is declared below, in another file, or further up.
    ({"A.kt": _CHILD + _OPEN_BASE}, "Base"),
    ({"A.kt": "package a\n" + _OPEN_BASE, "B.kt": "package b\nimport a.Base\n" + _CHILD}, "Base"),
    ({"A.kt": "open class Root {\n  fun ping() {}\n}\nopen class Base : Root() {\n  fun x() {}\n}\n" + _CHILD}, "Root"),
    # An interface's default method.
    ({"A.kt": "interface Base {\n  fun ping() {}\n}\n" + _CHILD.replace("Base()", "Base")}, "Base"),
    # A member comes before a top-level function, and another class's is not in scope.
    ({"A.kt": "fun ping() {}\nclass D { fun ping() {} }\n" + _OPEN_BASE + _CHILD}, "Base"),
])
def test_a_reference_to_an_inherited_method(tmp_path: Path, files: dict[str, str], owner: str):
    links = [link for link in _links(tmp_path, files) if link[1] == "indirect_call"]
    assert [link[:3] for link in links] == [(".go()", "indirect_call", f"{owner}.ping()")]
    assert links[0][3]["context"] == "function_reference"


def test_a_class_with_a_base_still_reaches_a_top_level_function(tmp_path: Path):
    links = _links(tmp_path, {
        "A.kt": _IS_OK + "open class Base\nclass C : Base() {\n  fun go() { exec(::isOk) }\n}\n",
        "B.kt": _IS_OK,
    })
    [(caller, relation, target, edge)] = [link for link in links if link[1] == "indirect_call"]
    assert (caller, target) == (".go()", "isOk()") and edge["target"].endswith("a_isok")


@pytest.mark.parametrize("source", [
    # Another class's method is not in scope under its bare name.
    "class D { fun ping() {} }\nfun go() { exec(::ping) }\n",
    # A constructor, a class literal and an unknown name are not functions here.
    "class D\nfun go() { exec(::D); exec(D::class); exec(::missing) }\n",
    # Its own name is not a call to another function.
    "fun go() { exec(::go) }\n",
])
def test_what_is_not_a_function_in_scope_gets_no_edge(tmp_path: Path, source: str):
    assert [link for link in _links(tmp_path, {"A.kt": source}) if link[1] == "indirect_call"] == []


def test_a_direct_call_comes_first(tmp_path: Path):
    links = _links(tmp_path, {"A.kt": _IS_OK + "fun go() {\n  isOk(1)\n  exec(::isOk)\n}\n"})
    assert [link[:3] for link in links] == [("go()", "calls", "isOk()")]
