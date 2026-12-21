"""Python calls that execute outside a function body (#6246).

``walk_calls`` starts at function bodies. A call in a default, a decorator,
a class base, a class body, or the module itself was never walked, so the
callee looked uncalled. Java field initializers and static blocks already
credit those calls to the class (#6132). These sites are the Python
equivalent: the call runs when the function, class, or module is defined.

A nested function's default is outside that function's body too, and the
enclosing body walk stops at the nested ``function_definition``, so the
default is credited to the nested function. A decorator on a function that
already sits inside another function is left to that enclosing body walk:
queueing it again would credit one call to both functions.
"""
from __future__ import annotations

from graphify.extract import extract


def _extract(tmp_path, source: str):
    path = tmp_path / "sample.py"
    path.write_text(source, encoding="utf-8")
    result = extract([path], cache_root=tmp_path / "graphify-out", parallel=False)
    nodes = {n["id"]: n for n in result["nodes"]}
    return nodes, result["edges"]


def _calls(nodes, edges):
    rows = [
        (nodes[e["source"]]["label"], nodes[e["target"]]["label"], e["source_location"])
        for e in edges
        if e["relation"] == "calls"
    ]
    return sorted(rows, key=lambda row: (row[0], row[1], int(row[2][1:])))


def test_default_argument_call_belongs_to_the_function(tmp_path):
    nodes, edges = _extract(tmp_path, (
        "def leaf(v):\n    return v\n\n"
        "def other():\n    return 1\n\n"
        "def run(value=leaf(other())):\n    return value\n\n"
        "def kw(*, value=leaf(1)):\n    return value\n\n"
        "async def async_run(value=leaf(1)):\n    return value\n\n"
        "def nested_host():\n"
        "    def inner(value=leaf(1)):\n        return value\n"
        "    return inner\n"
    ))
    assert _calls(nodes, edges) == [
        ("async_run()", "leaf()", "L13"),
        ("inner()", "leaf()", "L17"),
        ("kw()", "leaf()", "L10"),
        ("run()", "leaf()", "L7"),
        ("run()", "other()", "L7"),
    ]
    assert all(e["confidence"] == "EXTRACTED" for e in edges if e["relation"] == "calls")


def test_a_default_that_is_not_a_call_adds_no_calls_edge(tmp_path):
    nodes, edges = _extract(tmp_path, (
        "def leaf(v):\n    return v\n\n"
        "def run(value=leaf):\n    return value\n"
    ))
    assert _calls(nodes, edges) == []


def test_a_body_call_stays_a_single_edge(tmp_path):
    nodes, edges = _extract(tmp_path, (
        "def leaf(v):\n    return v\n\n"
        "def run(v):\n    return leaf(v)\n\n"
        "class Box:\n    def method(self, v):\n        return leaf(v)\n"
    ))
    assert _calls(nodes, edges) == [
        (".method()", "leaf()", "L9"),
        ("run()", "leaf()", "L5"),
    ]


def test_decorator_call_belongs_to_the_decorated_function(tmp_path):
    nodes, edges = _extract(tmp_path, (
        "def leaf(v):\n    return v\n\n"
        "def deco(fn):\n    return fn\n\n"
        "@deco(leaf(1))\n"
        "def run(v):\n    return v\n\n"
        "@deco\n"
        "def plain(v):\n    return v\n"
    ))
    assert _calls(nodes, edges) == [
        ("run()", "deco()", "L7"),
        ("run()", "leaf()", "L7"),
    ]
    refs = [
        (nodes[e["source"]]["label"], nodes[e["target"]]["label"], e.get("context"))
        for e in edges if e["relation"] == "references"
    ]
    assert ("run()", "deco()", "decorator") in refs
    assert ("plain()", "deco()", "decorator") in refs


def test_method_and_class_decorator_calls(tmp_path):
    nodes, edges = _extract(tmp_path, (
        "def deco(fn):\n    return fn\n\n"
        "def leaf():\n    return 1\n\n"
        "class Box:\n"
        "    @deco(leaf())\n"
        "    def run(self):\n        return 1\n\n"
        "@deco(leaf())\n"
        "class Wrapped:\n    pass\n"
    ))
    assert _calls(nodes, edges) == [
        (".run()", "deco()", "L8"),
        (".run()", "leaf()", "L8"),
        ("Wrapped", "deco()", "L12"),
        ("Wrapped", "leaf()", "L12"),
    ]


def test_class_base_and_class_body_calls_belong_to_the_class(tmp_path):
    nodes, edges = _extract(tmp_path, (
        "def leaf():\n    return object\n\n"
        "def make():\n    return 1\n\n"
        "class Box(leaf()):\n"
        "    value = make()\n"
        "    class Inner:\n"
        "        nested = leaf()\n"
    ))
    assert _calls(nodes, edges) == [
        ("Box", "leaf()", "L7"),
        ("Box", "make()", "L8"),
        ("Inner", "leaf()", "L10"),
    ]
    assert [e for e in edges if e["relation"] == "inherits"] == []


def test_module_scope_call_belongs_to_the_file(tmp_path):
    nodes, edges = _extract(tmp_path, (
        "def leaf(v):\n    return v\n\n"
        "value = leaf(1)\n\n"
        "flag = True\n"
        "if flag:\n"
        "    other = leaf(2)\n\n"
        "def run(v):\n    return leaf(v)\n\n"
        "if __name__ == '__main__':\n"
        "    leaf(3)\n"
    ))
    assert _calls(nodes, edges) == [
        ("run()", "leaf()", "L11"),
        ("sample.py", "leaf()", "L4"),
        ("sample.py", "leaf()", "L8"),
        ("sample.py", "leaf()", "L14"),
    ]


def test_repeated_annotation_stays_one_reference(tmp_path):
    """Walking parameter lists must not bring back the #3251 duplicate."""
    nodes, edges = _extract(tmp_path, (
        "class Path:\n    pass\n\n"
        "def two(a: Path, b: Path):\n    return a\n"
    ))
    refs = [e for e in edges if e["relation"] == "references"]
    assert len(refs) == 1
    assert nodes[refs[0]["source"]]["label"] == "two()"
    assert nodes[refs[0]["target"]]["label"] == "Path"
    assert refs[0]["source_location"] == "L4"
    assert _calls(nodes, edges) == []


def test_a_lambda_body_is_not_an_eager_call(tmp_path):
    """A lambda runs later. Its body is not a call of the file, class, or default."""
    nodes, edges = _extract(tmp_path, (
        "def run():\n    return 1\n\n"
        "def leaf(v):\n    return v\n\n"
        "handler = lambda: run()\n\n"
        "class Box:\n"
        "    method = lambda: leaf(1)\n\n"
        "def take(cb=lambda v: leaf(v)):\n    return cb\n\n"
        "called = leaf(lambda: run())\n"
    ))
    assert _calls(nodes, edges) == [("sample.py", "leaf()", "L15")]


def test_an_invoked_lambda_keeps_its_call(tmp_path):
    """``sorted`` / ``min`` call ``key``, and ``(lambda: ...)()`` runs immediately.

    The same ``sorted`` call inside a function is already kept. A lambda that
    is only stored (``leaf(lambda: run())``) stays deferred.
    """
    nodes, edges = _extract(tmp_path, (
        "def helper(x):\n    return x\n\n"
        "data = [1]\n"
        "items = sorted(data, key=lambda x: helper(x))\n"
        "picked = (lambda: helper(1))()\n"
        "low = min(data, key=lambda x: helper(x))\n\n"
        "class Box:\n"
        "    values = sorted(data, key=lambda x: helper(x))\n\n"
        "def run(values):\n"
        "    return sorted(values, key=lambda x: helper(x))\n"
    ))
    assert _calls(nodes, edges) == [
        ("Box", "helper()", "L10"),
        ("run()", "helper()", "L13"),
        ("sample.py", "helper()", "L5"),
        ("sample.py", "helper()", "L6"),
        ("sample.py", "helper()", "L7"),
    ]


def test_a_parenthesized_key_lambda_keeps_its_call(tmp_path):
    nodes, edges = _extract(tmp_path, (
        "def helper(x):\n    return x\n\n"
        "data = [1]\n"
        "items = sorted(data, key=(lambda x: helper(x)))\n"
        "class Box:\n"
        "    values = max(data, key=(lambda x: helper(x)))\n"
    ))
    assert _calls(nodes, edges) == [
        ("Box", "helper()", "L7"),
        ("sample.py", "helper()", "L5"),
    ]


def test_a_shadowed_builtin_does_not_run_the_key(tmp_path):
    nodes, edges = _extract(tmp_path, (
        "def helper(x):\n    return x\n\n"
        "def sorted(items, key=None):\n    return items\n\n"
        "items = sorted([1], key=lambda x: helper(x))\n\n"
        "def min(items, key=None):\n    return items\n\n"
        "low = min([1], key=(lambda x: helper(x)))\n\n"
        "kept = max([1], key=lambda x: helper(x))\n\n"
        "class Box:\n"
        "    def sorted(items, key=None):\n        return items\n"
        "    values = sorted([1], key=lambda x: helper(x))\n"
    ))
    assert _calls(nodes, edges) == [("sample.py", "helper()", "L14")]


def test_an_earlier_sorted_stays_the_builtin(tmp_path):
    """A function defined later does not hide a call that already ran."""
    nodes, edges = _extract(tmp_path, (
        "def helper(x):\n    return x\n\n"
        "items = sorted([1], key=(lambda x: helper(x)))\n\n"
        "def sorted(items, key=None):\n    return items\n\n"
        "def wrap(values=sorted([1], key=lambda x: helper(x))):\n    return values\n"
    ))
    assert _calls(nodes, edges) == [("sample.py", "helper()", "L4")]


def test_an_imported_sorted_is_not_the_builtin(tmp_path):
    nodes, edges = _extract(tmp_path, (
        "from helpers import sorted\n\n"
        "def helper(x):\n    return x\n\n"
        "items = sorted([1], key=lambda x: helper(x))\n"
    ))
    assert _calls(nodes, edges) == []


def test_a_lambda_inside_a_function_stays_on_that_function(tmp_path):
    nodes, edges = _extract(tmp_path, (
        "def leaf(v):\n    return v\n\n"
        "def run():\n    return (lambda v: leaf(v))\n"
    ))
    assert _calls(nodes, edges) == [("run()", "leaf()", "L5")]


def test_a_class_inside_a_function_keeps_one_call_on_the_function(tmp_path):
    """The class is not extracted, so the body call is not also credited to it."""
    nodes, edges = _extract(tmp_path, (
        "def leaf():\n    return 1\n\n"
        "def outer():\n"
        "    class Box:\n"
        "        value = leaf()\n"
        "    return Box\n"
    ))
    assert _calls(nodes, edges) == [("outer()", "leaf()", "L6")]
    assert [n["label"] for n in nodes.values() if n["label"] == "Box"] == []
