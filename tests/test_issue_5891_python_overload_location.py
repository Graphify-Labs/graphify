"""Regression tests: Python `@overload` location (#5891).

A `typing.overload`-decorated function or method shared its name's id with
every later `def` of the same name, so `add_node`'s first-write-wins rule kept
the FIRST stub's `source_location` — a body Python discards at runtime —
instead of the implementation's, breaking "go to definition" style lookups.

Fix: when a nid's stored node is tagged as an overload stub, a later def under
the same id (another stub, or the implementation) overwrites the stored
`source_location`, settling on the implementation's line once the chain ends.
An overload with no following implementation (a Protocol member, a
TYPE_CHECKING-only stub) has nothing better to point at and keeps its own
line. Property setters are a separate mechanism and must stay unaffected.
"""
from pathlib import Path

from graphify.extract import _file_stem, _make_id, extract


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _stem(file: str) -> str:
    return _file_stem(Path(file))


def _func_nid(file: str, func: str) -> str:
    return _make_id(_stem(file), func)


def _class_nid(file: str, cls: str) -> str:
    return _make_id(_stem(file), cls)


def _method_nid(file: str, cls: str, method: str) -> str:
    return _make_id(_class_nid(file, cls), method)


def _loc(result: dict, nid: str) -> str | None:
    return next(n["source_location"] for n in result["nodes"] if n["id"] == nid)


def test_module_level_overload_locates_at_implementation(tmp_path):
    f = _write(tmp_path / "f.py",
               "from typing import overload\n"
               "\n"
               "@overload\n"
               "def f(x: int) -> int: ...\n"
               "@overload\n"
               "def f(x: str) -> str: ...\n"
               "def f(x):\n"
               "    return x\n")
    result = extract([f], root=tmp_path)
    assert _loc(result, _func_nid("f.py", "f")) == "L7"


def test_method_overload_locates_at_implementation(tmp_path):
    f = _write(tmp_path / "f.py",
               "from typing import overload\n"
               "\n"
               "class C:\n"
               "    @overload\n"
               "    def g(self, x: int) -> int: ...\n"
               "    @overload\n"
               "    def g(self, x: str) -> str: ...\n"
               "    def g(self, x):\n"
               "        return x\n")
    result = extract([f], root=tmp_path)
    assert _loc(result, _method_nid("f.py", "C", "g")) == "L8"


def test_qualified_overload_alias_also_locates_at_implementation(tmp_path):
    f = _write(tmp_path / "f.py",
               "import typing\n"
               "import typing as t\n"
               "\n"
               "@typing.overload\n"
               "def h(x: int) -> int: ...\n"
               "@t.overload\n"
               "def h(x: str) -> str: ...\n"
               "def h(x):\n"
               "    return x\n")
    result = extract([f], root=tmp_path)
    assert _loc(result, _func_nid("f.py", "h")) == "L8"


def test_overload_with_no_implementation_keeps_its_own_line(tmp_path):
    # A Protocol member (or a TYPE_CHECKING-only stub): no implementation
    # follows, so the lone stub's own line is the best available anchor.
    f = _write(tmp_path / "f.py",
               "from typing import overload, Protocol\n"
               "\n"
               "class P(Protocol):\n"
               "    @overload\n"
               "    def only(self, x: int) -> int: ...\n")
    result = extract([f], root=tmp_path)
    assert _loc(result, _method_nid("f.py", "P", "only")) == "L5"


def test_property_setter_unaffected_by_overload_fix(tmp_path):
    # @x.setter is a different mechanism entirely; it must keep resolving to
    # the getter's line, independent of the overload-location fix above.
    f = _write(tmp_path / "f.py",
               "class C:\n"
               "    @property\n"
               "    def val(self) -> int:\n"
               "        return self._v\n"
               "\n"
               "    @val.setter\n"
               "    def val(self, v: int) -> None:\n"
               "        self._v = v\n")
    result = extract([f], root=tmp_path)
    assert _loc(result, _method_nid("f.py", "C", "val")) == "L3"
