"""`mod.Cls.m()` resolves to the method `m` of the class `Cls` in module `mod`.

`Cls.m()` with `from pkg.mod import Cls` gets a `calls` edge (#1446 class arm),
and so does `mod.func()` with `from pkg import mod` (#1883 module arm). The
same class-method call written through the module, `mod.Cls.m()`, got none:
the extractor kept only a plain-name receiver, so `mod.Cls` was dropped and
neither arm saw the call. The module must be imported into the caller's file
(by its name or its `as` alias), the class must be that module's own, and the
method the class's own; anything else still gets no edge.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from graphify.extract import extract

_MOD = (
    "class Cls:\n"
    "    @staticmethod\n"
    "    def static():\n        return 2\n\n"
    "    @classmethod\n"
    "    def build(cls):\n        return cls()\n\n\n"
    "def func():\n    return 1\n"
)

_OTHER = "class Cls:\n    @staticmethod\n    def static():\n        return 3\n"


def _calls(tmp_path: Path, caller_body: str) -> list[tuple[str, str, str]]:
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "mod.py").write_text(_MOD, encoding="utf-8")
    (pkg / "other.py").write_text(_OTHER, encoding="utf-8")
    (tmp_path / "caller.py").write_text(caller_body, encoding="utf-8")
    files = [tmp_path / "caller.py", pkg / "__init__.py", pkg / "mod.py", pkg / "other.py"]
    result = extract(files, root=tmp_path, cache_root=tmp_path / "graphify-out", parallel=False)
    label = {n["id"]: (n["label"], Path(n.get("source_file") or "").name) for n in result["nodes"]}
    return sorted(
        (label[e["source"]][0], "{}@{}".format(*label[e["target"]]), e["confidence"])
        for e in result["edges"]
        if e["relation"] == "calls" and label.get(e["source"], ("",))[0] == "run()"
    )


@pytest.mark.parametrize("imports, receiver", [
    ("from pkg import mod", "mod"),
    ("from pkg import mod as m", "m"),
    ("import pkg.mod as m", "m"),
])
def test_a_class_method_through_an_imported_module_is_a_call(tmp_path: Path, imports: str, receiver: str):
    calls = _calls(tmp_path, f"{imports}\n\n\ndef run():\n    {receiver}.Cls.static()\n    {receiver}.Cls.build()\n")
    assert calls == [
        ("run()", ".build()@mod.py", "EXTRACTED"),
        ("run()", ".static()@mod.py", "EXTRACTED"),
    ]


def test_the_module_decides_between_same_named_classes(tmp_path: Path):
    # pkg.other also defines Cls.static(); the receiver's module picks mod's.
    calls = _calls(tmp_path, "from pkg import mod\n\n\ndef run():\n    return mod.Cls.static()\n")
    assert calls == [("run()", ".static()@mod.py", "EXTRACTED")]


@pytest.mark.parametrize("body", [
    # `mod` is not an imported module here.
    "def run(mod):\n    return mod.Cls.static()\n",
    # The module has no class by that name.
    "from pkg import mod\n\n\ndef run():\n    return mod.Missing.static()\n",
    # The class has no such method.
    "from pkg import mod\n\n\ndef run():\n    return mod.Cls.missing()\n",
])
def test_an_unproven_module_class_or_method_gets_no_edge(tmp_path: Path, body: str):
    assert _calls(tmp_path, body) == []


@pytest.mark.parametrize("body", [
    "def run(mod):\n    return mod.Cls.static()\n",
    "def run(mod=None):\n    return mod.Cls.static()\n",
    "def run():\n    mod = object()\n    return mod.Cls.static()\n",
    "def run():\n    try:\n        pass\n    except Exception as mod:\n        return mod.Cls.static()\n",
    "def run():\n    return [mod.Cls.static() for mod in ()]\n",
    "def run():\n    return lambda mod: mod.Cls.static()\n",
    "def run():\n    def mod():\n        pass\n    return mod.Cls.static()\n",
    "mod = None\n\n\ndef run():\n    return mod.Cls.static()\n",
])
def test_a_local_that_shadows_the_imported_module_gets_no_edge(tmp_path: Path, body: str):
    # The file does import `mod`, but at the call `mod` names something else.
    assert _calls(tmp_path, f"from pkg import mod\n\n\n{body}") == []
