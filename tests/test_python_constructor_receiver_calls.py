"""`Cls().m()` resolves to the method `m` of the class `Cls` it constructs.

`obj = Cls(); obj.m()` gets a `calls` edge through the typed-receiver arm
(#4198): the constructor binding types `obj`. The same call written on the fresh
instance, `Cls().m()` or `mod.Cls().m()`, got none, because the extractor kept
no receiver for a call whose object is itself a call. The class goes through the
same gate as the bound local: one class of that name, visible from the caller's
file, owning `m`. A factory or alternate constructor names no class and still
gets no edge.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from graphify.extract import extract

_MOD = (
    "class Cls:\n"
    "    def m(self):\n        return 1\n\n"
    "    @classmethod\n"
    "    def from_url(cls, url):\n        return cls()\n\n\n"
    "def make():\n    return Cls()\n"
)


def _calls(tmp_path: Path, caller_body: str) -> list[tuple[str, str, str]]:
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "mod.py").write_text(_MOD, encoding="utf-8")
    (tmp_path / "caller.py").write_text(caller_body, encoding="utf-8")
    files = [tmp_path / "caller.py", pkg / "__init__.py", pkg / "mod.py"]
    result = extract(files, root=tmp_path, cache_root=tmp_path / "graphify-out", parallel=False)
    label = {n["id"]: n["label"] for n in result["nodes"]}
    return sorted(
        (label[e["source"]], label[e["target"]], e["confidence"])
        for e in result["edges"]
        if e["relation"] == "calls" and label.get(e["source"]) == "run()"
        and label.get(e["target"], "").startswith(".")
    )


@pytest.mark.parametrize("body", [
    "from pkg.mod import Cls\n\n\ndef run():\n    return Cls().m()\n",
    "from pkg import mod\n\n\ndef run():\n    return mod.Cls().m()\n",
    "import pkg.mod as m\n\n\ndef run():\n    return m.Cls().m()\n",
])
def test_a_method_called_on_a_fresh_instance_is_a_call(tmp_path: Path, body: str):
    assert _calls(tmp_path, body) == [("run()", ".m()", "INFERRED")]


def test_a_fresh_instance_of_a_same_file_class(tmp_path: Path):
    body = "class Local:\n    def go(self):\n        return 1\n\n\ndef run():\n    return Local().go()\n"
    assert _calls(tmp_path, body) == [("run()", ".go()", "INFERRED")]


@pytest.mark.parametrize("body", [
    # The class is not visible from the caller's file.
    "def run():\n    return Cls().m()\n",
    # A factory function names no class.
    "from pkg.mod import make\n\n\ndef run():\n    return make().m()\n",
    # An alternate constructor names no class either.
    "from pkg.mod import Cls\n\n\ndef run():\n    return Cls.from_url('x').m()\n",
    # The class has no such method.
    "from pkg.mod import Cls\n\n\ndef run():\n    return Cls().missing()\n",
])
def test_an_unproven_constructor_receiver_gets_no_edge(tmp_path: Path, body: str):
    # `Cls.from_url()` itself is a real call; only the chained method must not bind.
    assert [c for c in _calls(tmp_path, body) if c[1] in (".m()", ".missing()")] == []


@pytest.mark.parametrize("body", [
    "from pkg.mod import Cls\n\n\ndef run(Cls):\n    return Cls().m()\n",
    "from pkg.mod import Cls\n\n\ndef run():\n    Cls = pick()\n    return Cls().m()\n",
    "from pkg.mod import Cls\n\n\ndef run(xs):\n    for Cls in xs:\n        Cls().m()\n",
    "from pkg.mod import Cls\n\n\ndef run(xs):\n    return [Cls().m() for Cls in xs]\n",
    "from pkg.mod import Cls\n\n\ndef run():\n    return lambda Cls: Cls().m()\n",
    "from pkg import mod\n\n\ndef run(mod):\n    return mod.Cls().m()\n",
])
def test_a_shadowed_constructor_name_is_not_the_imported_class(tmp_path: Path, body: str):
    assert _calls(tmp_path, body) == []


@pytest.mark.parametrize("rebind", [
    "Cls = pick()\n",
    "if FLAG:\n    Cls = pick()\n",
    "for Cls in xs:\n    pass\n",
])
def test_a_constructor_name_rebound_by_the_module(tmp_path: Path, rebind: str):
    body = "from pkg.mod import Cls\n" + rebind + "\n\ndef run():\n    return Cls().m()\n"
    assert _calls(tmp_path, body) == []


def test_a_module_comprehension_target_does_not_rebind_the_class(tmp_path: Path):
    body = "from pkg.mod import Cls\nys = [Cls for Cls in xs]\n\n\ndef run():\n    return Cls().m()\n"
    assert _calls(tmp_path, body) == [("run()", ".m()", "INFERRED")]


@pytest.mark.parametrize("local", [
    "from ext import Cls",
    "from ext import Other as Cls",
    "from pkg.mod import make as Cls",
    "import ext as Cls",
])
@pytest.mark.parametrize("nested", [False, True])
def test_a_function_local_import_of_another_class(tmp_path: Path, local: str, nested: bool):
    if nested:
        func = f"def outer():\n    {local}\n    def run():\n        return Cls().m()\n    return run\n"
    else:
        func = f"def run():\n    {local}\n    return Cls().m()\n"
    assert _calls(tmp_path, "from pkg.mod import Cls\n\n\n" + func) == []


def test_a_function_local_import_hides_a_same_file_class(tmp_path: Path):
    body = ("class Local:\n    def go(self):\n        return 1\n\n\n"
            "def run():\n    from ext import Local\n    return Local().go()\n")
    assert _calls(tmp_path, body) == []


def test_a_function_local_import_of_a_module_hides_the_module_import(tmp_path: Path):
    body = "from pkg import mod\n\n\ndef run():\n    import ext as mod\n    return mod.Cls().m()\n"
    assert _calls(tmp_path, body) == []


@pytest.mark.parametrize("module_import", ["", "from pkg.mod import Cls\n\n\n"])
def test_a_function_local_import_of_the_class_itself(tmp_path: Path, module_import: str):
    body = module_import + "def run():\n    from pkg.mod import Cls\n    return Cls().m()\n"
    assert _calls(tmp_path, body) == [("run()", ".m()", "INFERRED")]


@pytest.mark.parametrize("outer", ["def outer(Cls):\n", "def outer():\n    Cls = pick()\n"])
def test_a_constructor_name_captured_from_the_outer_function(tmp_path: Path, outer: str):
    body = "from pkg.mod import Cls\n\n\n" + outer + "    def run():\n        return Cls().m()\n    return run\n"
    assert _calls(tmp_path, body) == []


def test_a_shadow_in_another_function_does_not_matter(tmp_path: Path):
    body = "from pkg.mod import Cls\n\n\ndef other(Cls):\n    return Cls\n\n\ndef run():\n    return Cls().m()\n"
    assert _calls(tmp_path, body) == [("run()", ".m()", "INFERRED")]
