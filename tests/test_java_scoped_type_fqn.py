"""Java same-package type references must not depend on file order.

`_resolve_java_type_references` keyed every type-like node by `pkg.Label`
with first-wins `setdefault`. Three kinds of node claimed a package-level name
Java never gives them:

* an anonymous class `new Factory() {…}` (labelled after its base type),
* a nested type `Outer.Adapter` (keyed as `pkg.Adapter`),
* an enum constant `MyEnum.A` (keyed as `pkg.A`).

Whichever file was extracted first won, so `implements Factory` in one order
pointed at the real interface and in the other at an anonymous class inside a
test method — with EXTRACTED confidence. These tests extract the same corpus
in both orders and require one correct answer.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from graphify.extract import extract


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _targets(result: dict, source_suffix: str, relation: str) -> set[str]:
    return {
        e["target"] for e in result["edges"]
        if e["relation"] == relation and e["source"].endswith(source_suffix)
    }


@pytest.mark.parametrize("reverse", [False, True])
def test_anonymous_class_does_not_shadow_same_package_interface(tmp_path: Path, reverse: bool):
    files = [
        _write(tmp_path / "src/main/java/com/acme/Factory.java",
               "package com.acme;\npublic interface Factory { Object create(String n); }\n"),
        _write(tmp_path / "src/main/java/com/acme/Registry.java",
               "package com.acme;\npublic class Registry {\n"
               "  public void register(Factory f) {}\n}\n"),
        _write(tmp_path / "src/main/java/com/acme/UpperFactory.java",
               "package com.acme;\npublic class UpperFactory implements Factory {\n"
               "  public Object create(String n) { return n; }\n}\n"),
        _write(tmp_path / "src/test/java/com/acme/RegistryTest.java",
               "package com.acme;\npublic class RegistryTest {\n"
               "  public void testRegister() {\n"
               "    new Registry().register(new Factory() {\n"
               "      public Object create(String n) { return n; }\n"
               "    });\n  }\n}\n"),
    ]
    if reverse:
        files.reverse()
    result = extract(files, cache_root=tmp_path / ".cache", root=tmp_path, parallel=False)

    real = "src_main_java_com_acme_factory_factory"
    assert _targets(result, "_upperfactory_upperfactory", "implements") == {real}
    assert _targets(result, "_registry_registry_register", "references") == {real}


@pytest.mark.parametrize("reverse", [False, True])
def test_nested_type_resolves_in_its_own_outer_class(tmp_path: Path, reverse: bool):
    files = [
        _write(tmp_path / "p/CollectionFactory.java",
               "package p;\npublic class CollectionFactory {\n"
               "  static final class Adapter {}\n}\n"),
        _write(tmp_path / "p/ReflectiveFactory.java",
               "package p;\npublic class ReflectiveFactory {\n"
               "  abstract static class Adapter {}\n"
               "  static final class RecordAdapter extends Adapter {}\n}\n"),
    ]
    if reverse:
        files.reverse()
    result = extract(files, cache_root=tmp_path / ".cache", root=tmp_path, parallel=False)

    assert _targets(result, "_reflectivefactory_recordadapter", "inherits") == {
        "p_reflectivefactory_reflectivefactory_adapter"
    }


@pytest.mark.parametrize("reverse", [False, True])
def test_enum_constant_does_not_answer_for_a_class(tmp_path: Path, reverse: bool):
    files = [
        _write(tmp_path / "p/CollectionTest.java",
               "package p;\npublic class CollectionTest {\n"
               "  enum MyEnum { A, B }\n}\n"),
        _write(tmp_path / "p/AdapterTest.java",
               "package p;\npublic class AdapterTest {\n"
               "  static class A {}\n"
               "  static final class B extends A {}\n}\n"),
    ]
    if reverse:
        files.reverse()
    result = extract(files, cache_root=tmp_path / ".cache", root=tmp_path, parallel=False)

    assert _targets(result, "_adaptertest_adaptertest_b", "inherits") == {
        "p_adaptertest_adaptertest_a"
    }


@pytest.mark.parametrize("reverse", [False, True])
def test_anonymous_class_body_sees_types_of_enclosing_class(tmp_path: Path, reverse: bool):
    files = [
        _write(tmp_path / "p/Other.java",
               "package p;\npublic class Other {\n  static class Item {}\n}\n"),
        _write(tmp_path / "p/Holder.java",
               "package p;\npublic class Holder {\n"
               "  static class Item {}\n"
               "  void run() {\n"
               "    Runnable r = new Runnable() {\n"
               "      public void run() { Item i = make(); }\n"
               "      Item make() { return null; }\n"
               "    };\n  }\n}\n"),
    ]
    if reverse:
        files.reverse()
    result = extract(files, cache_root=tmp_path / ".cache", root=tmp_path, parallel=False)

    refs = {e["target"] for e in result["edges"]
            if e["relation"] == "references" and "_object_runnable_" in e["source"]}
    assert refs == {"p_holder_holder_item"}
