"""A Java parameter hides a field of its name, whatever the parameter's type.

`_java_method_receiver_types` starts from the class's fields and lets a typed
parameter replace one. A parameter whose type is not a project type (`String`,
`int`, a type variable) was skipped, so the field's type stayed and a call on the
parameter was linked to the field's class.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from graphify.extract import extract

_NAME = """class Name {
  Name(String s) { }
  String trim() { return null; }
}
"""


def _targets(tmp_path: Path, members: str, caller: str) -> set[str]:
    paths = []
    for name, body in {
        "Name.java": _NAME,
        "Order.java": "class Order {\n  private Name name;\n" + members + "\n}\n",
    }.items():
        path = tmp_path / name
        path.write_text(body, encoding="utf-8")
        paths.append(path)
    result = extract(paths, cache_root=tmp_path / "graphify-out")
    label = {n["id"]: n["label"] for n in result["nodes"]}
    assert caller in label.values()
    return {
        label[e["target"]] for e in result["edges"]
        if e["relation"] == "calls" and label[e["source"]] == caller
    }


@pytest.mark.parametrize("params", [
    "String name",
    "final String name",
    "java.lang.String name",
    "int name",
    "String[] name",
    "String... name",
    "Name... name",
    "int other, String name",
])
def test_a_parameter_hides_the_field(tmp_path: Path, params: str):
    assert ".trim()" not in _targets(tmp_path, f"  void go({params}) {{ name.trim(); }}", ".go()")


def test_a_type_variable_parameter_hides_the_field(tmp_path: Path):
    assert ".trim()" not in _targets(tmp_path, "  <T> void go(T name) { name.trim(); }", ".go()")


def test_a_constructor_parameter_hides_the_field(tmp_path: Path):
    members = "  Order(String name) { this.name = new Name(name.trim()); }"
    assert ".trim()" not in _targets(tmp_path, members, ".Order()")


@pytest.mark.parametrize("members", [
    "  void go() { name.trim(); }",
    "  void go(String other) { name.trim(); }",
    "  void go(Name name) { name.trim(); }",
    # `this.` names the field even where a parameter hides it.
    "  void go(String name) { this.name.trim(); }",
    # Another method's parameter hides nothing here.
    "  void set(String name) { }\n  void go() { name.trim(); }",
])
def test_the_field_is_still_the_receiver_where_nothing_hides_it(tmp_path: Path, members: str):
    assert ".trim()" in _targets(tmp_path, members, ".go()")
