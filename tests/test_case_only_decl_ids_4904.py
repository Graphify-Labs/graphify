"""Declarations of different kinds whose names differ only in case keep their own nodes (#4904)."""
import pytest

from graphify.extract import extract
from graphify.ids import DeclIdRegistry

CASES = {
    "a.js": "class Foo {\n  run() { return 1 }\n}\n\nfunction foo() {\n  return new Foo().run()\n}\n",
    "a.ts": "class Foo {\n  run(): number { return 1 }\n}\n\nfunction foo(): number {\n  return new Foo().run()\n}\n",
    "a.kt": "class Foo { fun run(): Int = 1 }\n\nfun foo(): Int = Foo().run()\n",
    "a.cpp": "class Foo { public: int run() { return 1; } };\n\nint foo() { Foo f; return f.run(); }\n",
    "a.php": "<?php\nclass Foo { function run() { return 1; } }\n\nfunction foo() { return (new Foo())->run(); }\n",
    "a.rb": "class Foo\n  def run; 1; end\nend\n\ndef foo; Foo.new.run; end\n",
    "a.swift": "struct Foo { func run() -> Int { 1 } }\n\nfunc foo() -> Int { Foo().run() }\n",
}


def _extract(tmp_path, name, source):
    path = tmp_path / name
    path.write_text(source, encoding="utf-8")
    return extract([path], cache_root=tmp_path, root=tmp_path)


@pytest.mark.parametrize("name", sorted(CASES))
def test_type_and_function_differing_in_case_are_two_nodes(tmp_path, name):
    result = _extract(tmp_path, name, CASES[name])

    labels = {n["label"] for n in result["nodes"]}
    assert {"Foo", "foo()"} <= labels
    by_label = {n["label"]: n["id"] for n in result["nodes"]}
    assert by_label["Foo"] != by_label["foo()"]


def test_the_call_belongs_to_the_function_not_the_class(tmp_path):
    result = _extract(tmp_path, "a.js", CASES["a.js"])

    by_label = {n["label"]: n["id"] for n in result["nodes"]}
    assert not [e for e in result["edges"] if e["relation"] == "calls" and e["source"] == e["target"]]
    assert by_label["foo()"] in {e["source"] for e in result["edges"] if e["relation"] == "calls"}


def test_same_spelling_across_kinds_stays_one_declaration(tmp_path):
    result = _extract(
        tmp_path,
        "a.ts",
        "export class Foo { x = 1 }\nexport namespace Foo { export const y = 2 }\n",
    )

    assert sum(1 for n in result["nodes"] if n["label"] == "Foo") == 1


def test_registry_reuses_only_same_kind_or_same_spelling():
    taken = set()
    registry = DeclIdRegistry()
    assert registry.resolve("a_foo", "Foo", "type", taken) == "a_foo"
    taken.add("a_foo")

    assert registry.resolve("a_foo", "FOO", "type", taken) == "a_foo"
    assert registry.resolve("a_foo", "Foo", "ns", taken) == "a_foo"
    salted = registry.resolve("a_foo", "foo", "fn", taken)
    assert salted != "a_foo"
    assert registry.resolve("a_foo", "foo", "fn", taken) == salted


NESTED_CASES = {
    "a.swift": (
        "enum Store {\n"
        "    struct Record { let id: Int }\n"
        "    static func record(id: Int) -> Record? { helper() }\n"
        "    static func helper() -> Record? { nil }\n"
        "}\n"
    ),
    "a.py": (
        "class Store:\n"
        "    class Record: pass\n"
        "    def record(self): return self.helper()\n"
        "    def helper(self): return None\n"
    ),
    "b.py": (
        "class Store:\n"
        "    def record(self): return self.helper()\n"
        "    class Record: pass\n"
        "    def helper(self): return None\n"
    ),
}


@pytest.mark.parametrize("name", sorted(NESTED_CASES))
def test_nested_type_and_method_differing_in_case_are_two_nodes(tmp_path, name):
    result = _extract(tmp_path, name, NESTED_CASES[name])

    by_label = {n["label"]: n["id"] for n in result["nodes"]}
    assert {"Store", "Record", ".record()", ".helper()"} <= set(by_label)
    assert by_label["Record"] != by_label[".record()"]

    calls = {(e["source"], e["target"]) for e in result["edges"] if e["relation"] == "calls"}
    assert (by_label[".record()"], by_label[".helper()"]) in calls
    assert not any(src == by_label["Record"] for src, _ in calls)


@pytest.mark.parametrize("body", [
    "void change(bool);\n    void change(int, int) {}",
    "void change(int, int) {}\n    void change(bool);",
])
def test_cpp_prototype_and_inline_overload_share_one_method(tmp_path, body):
    result = _extract(tmp_path, "a.hpp", f"class Store {{\npublic:\n    {body}\n}};\n")

    assert [n["id"] for n in result["nodes"] if n["label"] == ".change()"] == ["a_store_change"]


def test_registry_register_lookup_false_does_not_pollute_file_lookup():
    taken = set()
    registry = DeclIdRegistry()
    assert registry.resolve("a_store_record", "Record", "type", taken) == "a_store_record"
    taken.add("a_store_record")

    salted = registry.resolve(
        "a_store_record", "record", "fn", taken, register_lookup=False
    )
    assert salted != "a_store_record"
    assert registry.lookup("record", kinds=("fn",)) is None

    # Reusing a same-spelling or _respelled-memoized id with register_lookup=True
    # indexes it even if the first declaration used register_lookup=False.
    taken2 = set()
    reg2 = DeclIdRegistry()
    assert reg2.resolve("a_save", "_save", "fn", taken2, register_lookup=False) == "a_save"
    taken2.add("a_save")
    assert reg2.lookup("_save", kinds=("fn",)) is None
    assert reg2.resolve("a_save", "_save", "fn", taken2, register_lookup=True) == "a_save"
    assert reg2.lookup("_save", kinds=("fn",)) == "a_save"

    reg3 = DeclIdRegistry()
    taken3 = set()
    assert reg3.resolve("a_save", "_save", "fn", taken3, register_lookup=False) == "a_save"
    taken3.add("a_save")
    save_salted = reg3.resolve("a_save", "save", "fn", taken3, register_lookup=False)
    taken3.add(save_salted)
    assert reg3.lookup("save", kinds=("fn",)) is None
    assert reg3.resolve("a_save", "save", "fn", taken3, register_lookup=True) == save_salted
    assert reg3.lookup("save", kinds=("fn",)) == save_salted


