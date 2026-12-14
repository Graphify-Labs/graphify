"""A name a nested Python function captures from an enclosing function is a
variable, not a reference to a same-named function elsewhere (#5658).

The indirect-call guard only knew the caller's own parameters and locals, so
`source` (bytes bound in `extract_file`) passed on by its nested `walk` bound to
an unrelated `source()` nested in another module: on graphify itself that one
helper collected 124 fabricated `indirect_call` edges.
"""
from __future__ import annotations

from pathlib import Path

from graphify.extract import extract


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _indirect(result) -> set[tuple[str, str]]:
    return {
        (e["source"], e["target"])
        for e in result["edges"]
        if e["relation"] == "indirect_call"
    }


def _nid(result, label: str, file_name: str) -> str:
    return next(
        n["id"] for n in result["nodes"]
        if n.get("label") == label and Path(n.get("source_file") or "").name == file_name
    )


def test_captured_variable_does_not_bind_to_a_nested_function_elsewhere_5658(tmp_path: Path):
    # The issue's reproduction.
    cli = _write(
        tmp_path / "pkg/cli.py",
        "def placeholder(graph):\n"
        "    def source(record):\n"
        "        return record.get('source_file', '')\n"
        "    return [n for n in graph if source(n)]\n",
    )
    walker = _write(
        tmp_path / "pkg/walker.py",
        "def read_text(node, source):\n"
        "    return source[node.start:node.end]\n"
        "\n"
        "\n"
        "def extract_file(path):\n"
        "    source = path.read_bytes()\n"
        "\n"
        "    def walk(node):\n"
        "        return read_text(node, source)\n"
        "\n"
        "    return walk\n",
    )

    result = extract([cli, walker], cache_root=tmp_path)

    walk = _nid(result, "walk()", "walker.py")
    nested_source = _nid(result, "source()", "cli.py")
    assert (walk, nested_source) not in _indirect(result)
    # The real edges stay: walk calls read_text, extract_file returns walk.
    calls = {(e["source"], e["target"]) for e in result["edges"] if e["relation"] == "calls"}
    assert (walk, _nid(result, "read_text()", "walker.py")) in calls
    assert (_nid(result, "extract_file()", "walker.py"), walk) in _indirect(result)


def test_enclosing_parameter_and_local_shadow_module_functions_elsewhere_5658(tmp_path: Path):
    other = _write(
        tmp_path / "pkg/other.py",
        "def source(x):\n    return x\n\n"
        "def handler(x):\n    return x\n",
    )
    main = _write(
        tmp_path / "pkg/main.py",
        "def run(fn):\n"
        "    return fn\n"
        "\n"
        "def outer(path, source):\n"
        "    handler = path.open\n"
        "\n"
        "    def inner(node):\n"
        "        run(handler)\n"
        "        return [source]\n"
        "\n"
        "    return inner\n",
    )

    result = extract([other, main], cache_root=tmp_path)

    inner = _nid(result, "inner()", "main.py")
    indirect = _indirect(result)
    # `handler` is outer's local (an argument), `source` its parameter (a list element).
    assert (inner, _nid(result, "handler()", "other.py")) not in indirect
    assert (inner, _nid(result, "source()", "other.py")) not in indirect


def test_free_name_in_a_nested_function_still_resolves_5658(tmp_path: Path):
    # Guard: a callback the enclosing function does not bind is still a reference.
    other = _write(
        tmp_path / "pkg/other.py",
        "def handler(x):\n    return x\n",
    )
    main = _write(
        tmp_path / "pkg/main.py",
        "from pkg.other import handler\n"
        "\n"
        "def run(fn):\n"
        "    return fn\n"
        "\n"
        "def outer(path):\n"
        "    data = path.read_bytes()\n"
        "\n"
        "    def inner():\n"
        "        return run(handler), data\n"
        "\n"
        "    return inner\n",
    )

    result = extract([other, main], cache_root=tmp_path)

    inner = _nid(result, "inner()", "main.py")
    assert (inner, _nid(result, "handler()", "other.py")) in _indirect(result)


def test_sibling_nested_def_passed_by_name_still_resolves_5658(tmp_path: Path):
    # Guard: a def in the enclosing scope is not a variable binding, so passing
    # it from a nested function still links to it.
    main = _write(
        tmp_path / "pkg/main.py",
        "def run(fn):\n"
        "    return fn\n"
        "\n"
        "def outer():\n"
        "    def helper():\n"
        "        return 1\n"
        "\n"
        "    def inner():\n"
        "        return run(helper)\n"
        "\n"
        "    return inner\n",
    )

    result = extract([main], cache_root=tmp_path)

    inner = _nid(result, "inner()", "main.py")
    helper = _nid(result, "helper()", "main.py")
    assert (inner, helper) in _indirect(result)


def test_class_body_names_do_not_shadow_in_methods_5658(tmp_path: Path):
    # Guard: Python skips class scope when resolving names in a method, so a
    # class attribute does not hide the module function of the same name.
    main = _write(
        tmp_path / "pkg/main.py",
        "def run(fn):\n"
        "    return fn\n"
        "\n"
        "def handler(x):\n"
        "    return x\n"
        "\n"
        "class C:\n"
        "    handler = 1\n"
        "\n"
        "    def m(self):\n"
        "        return run(handler)\n",
    )

    result = extract([main], cache_root=tmp_path)

    m = _nid(result, ".m()", "main.py")
    assert (m, _nid(result, "handler()", "main.py")) in _indirect(result)


def test_nearer_import_wins_over_an_enclosing_parameter_5658(tmp_path: Path):
    # Guard: the nested function's own import rebinds the name, so the callback
    # it passes is the imported function, not the enclosing parameter.
    other = _write(
        tmp_path / "pkg/other.py",
        "def handler(x):\n    return x\n",
    )
    main = _write(
        tmp_path / "pkg/main.py",
        "def run(fn):\n"
        "    return fn\n"
        "\n"
        "def outer(handler):\n"
        "    def inner():\n"
        "        from pkg.other import handler\n"
        "        return run(handler)\n"
        "\n"
        "    return inner\n",
    )

    result = extract([other, main], cache_root=tmp_path)

    inner = _nid(result, "inner()", "main.py")
    assert (inner, _nid(result, "handler()", "other.py")) in _indirect(result)


def test_nearer_def_wins_over_a_farther_variable_5658(tmp_path: Path):
    # Guard: `helper` is a variable in `outer` but a def in `middle`; from
    # `inner` the nearer def is what the name means.
    main = _write(
        tmp_path / "pkg/main.py",
        "def run(fn):\n"
        "    return fn\n"
        "\n"
        "def outer():\n"
        "    helper = 1\n"
        "\n"
        "    def middle():\n"
        "        def helper():\n"
        "            return 2\n"
        "\n"
        "        def inner():\n"
        "            return run(helper)\n"
        "\n"
        "        return inner\n"
        "\n"
        "    return middle, helper\n",
    )

    result = extract([main], cache_root=tmp_path)

    inner = _nid(result, "inner()", "main.py")
    helper = _nid(result, "helper()", "main.py")
    assert (inner, helper) in _indirect(result)


def test_global_declaration_in_the_nested_function_reaches_the_module_5658(tmp_path: Path):
    # `global handler` in `inner` names the module binding (lib's handler),
    # so `outer`'s local of the same name must not hide it.
    lib = _write(tmp_path / "pkg/lib.py", "def handler():\n    return 1\n")
    main = _write(
        tmp_path / "pkg/main.py",
        "from lib import handler\n"
        "\n"
        "def run(fn):\n"
        "    return fn()\n"
        "\n"
        "def outer():\n"
        "    handler = 1\n"
        "\n"
        "    def inner():\n"
        "        global handler\n"
        "        return run(handler)\n"
        "\n"
        "    return inner, handler\n",
    )

    result = extract([main, lib], cache_root=tmp_path)

    inner = _nid(result, "inner()", "main.py")
    assert (inner, _nid(result, "handler()", "lib.py")) in _indirect(result)


def test_global_declaration_in_a_middle_function_hides_an_outer_local_5658(tmp_path: Path):
    # `middle` declares `handler` global, so from `inner` the free name skips
    # `outer`'s local and means the module binding, as CPython resolves it.
    lib = _write(tmp_path / "pkg/lib.py", "def handler():\n    return 1\n")
    main = _write(
        tmp_path / "pkg/main.py",
        "from lib import handler\n"
        "\n"
        "def run(fn):\n"
        "    return fn()\n"
        "\n"
        "def outer():\n"
        "    handler = 1\n"
        "\n"
        "    def middle():\n"
        "        global handler\n"
        "\n"
        "        def inner():\n"
        "            return run(handler)\n"
        "\n"
        "        return inner\n"
        "\n"
        "    return middle, handler\n",
    )

    result = extract([main, lib], cache_root=tmp_path)

    inner = _nid(result, "inner()", "main.py")
    assert (inner, _nid(result, "handler()", "lib.py")) in _indirect(result)


def test_comprehension_target_does_not_shadow_in_a_nested_function_5658(tmp_path: Path):
    # A comprehension binds its target in its own scope; `inner` cannot see
    # it, so `handler` there is still lib's function.
    lib = _write(tmp_path / "pkg/lib.py", "def handler():\n    return 1\n")
    main = _write(
        tmp_path / "pkg/main.py",
        "from lib import handler\n"
        "\n"
        "def run(fn):\n"
        "    return fn()\n"
        "\n"
        "def outer(items):\n"
        "    names = [handler for handler in items]\n"
        "\n"
        "    def inner():\n"
        "        return run(handler)\n"
        "\n"
        "    return inner, names\n",
    )

    result = extract([main, lib], cache_root=tmp_path)

    inner = _nid(result, "inner()", "main.py")
    assert (inner, _nid(result, "handler()", "lib.py")) in _indirect(result)
