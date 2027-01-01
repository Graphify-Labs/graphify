"""Module-level `_x` and `x` in one file keep their own nodes and calls (#2810).

Both normalize to the same id, so before the fix the second declaration reused
the first one's id: one node survived and `x()`'s call to `_x()` became a
fabricated `x -> x` self-call.
"""
import pytest

from graphify.extract import extract
from graphify.ids import DeclIdRegistry

CASES = {
    "a.js": (
        "function _save() { return 1 }\n"
        "function save() { return _save() }\n"
        "function caller() { return save() }\n"
    ),
    "a.ts": (
        "function _save(): number { return 1 }\n"
        "function save(): number { return _save() }\n"
        "function caller(): number { return save() }\n"
    ),
    "arrow.ts": (
        "const _save = (): number => 1\n"
        "const save = (): number => _save()\n"
        "const caller = (): number => save()\n"
    ),
    "a.c": (
        "int _save(void) { return 1; }\n"
        "int save(void) { return _save(); }\n"
        "int caller(void) { return save(); }\n"
    ),
    "a.cpp": (
        "int _save() { return 1; }\n"
        "int save() { return _save(); }\n"
        "int caller() { return save(); }\n"
    ),
    "a.php": (
        "<?php\n"
        "function _save() { return 1; }\n"
        "function save() { return _save(); }\n"
        "function caller() { return save(); }\n"
    ),
    "a.rb": (
        "def _save; 1; end\n"
        "def save; _save; end\n"
        "def caller; save; end\n"
    ),
    "a.kt": (
        "fun _save(): Int = 1\n"
        "fun save(): Int = _save()\n"
        "fun caller(): Int = save()\n"
    ),
    "a.swift": (
        "func _save() -> Int { 1 }\n"
        "func save() -> Int { _save() }\n"
        "func caller() -> Int { save() }\n"
    ),
    "a.lua": (
        "function _save() return 1 end\n"
        "function save() return _save() end\n"
        "function caller() return save() end\n"
    ),
}

GRAMMARS = {
    ".js": "tree_sitter_javascript", ".ts": "tree_sitter_typescript", ".c": "tree_sitter_c",
    ".cpp": "tree_sitter_cpp", ".php": "tree_sitter_php", ".rb": "tree_sitter_ruby",
    ".kt": "tree_sitter_kotlin", ".swift": "tree_sitter_swift", ".lua": "tree_sitter_lua",
}


def _extract(tmp_path, name, source):
    path = tmp_path / name
    path.write_text(source, encoding="utf-8")
    return extract([path], cache_root=tmp_path, root=tmp_path)


@pytest.mark.parametrize("name", sorted(CASES))
def test_underscore_twins_are_two_nodes_with_their_own_calls(tmp_path, name):
    pytest.importorskip(GRAMMARS[name[name.rindex("."):]])
    result = _extract(tmp_path, name, CASES[name])

    by_label = {n["label"]: n["id"] for n in result["nodes"]}
    assert {"_save()", "save()", "caller()"} <= set(by_label)
    assert by_label["_save()"] != by_label["save()"]

    calls = {(e["source"], e["target"]) for e in result["edges"] if e["relation"] == "calls"}
    assert not [c for c in calls if c[0] == c[1]]
    assert (by_label["save()"], by_label["_save()"]) in calls
    assert (by_label["caller()"], by_label["save()"]) in calls


def test_ids_do_not_depend_on_a_rebuild(tmp_path):
    first = _extract(tmp_path, "a.js", CASES["a.js"])
    again = extract([tmp_path / "a.js"], cache_root=tmp_path / "fresh", root=tmp_path)

    assert sorted(n["id"] for n in first["nodes"]) == sorted(n["id"] for n in again["nodes"])


def test_registry_salts_a_same_kind_underscore_respelling():
    taken = set()
    registry = DeclIdRegistry()
    assert registry.resolve("a_save", "_save", "fn", taken) == "a_save"
    taken.add("a_save")

    plain = registry.resolve("a_save", "save", "fn", taken)
    assert plain != "a_save"
    taken.add(plain)
    assert registry.resolve("a_save", "save", "fn", taken) == plain
    assert registry.resolve("a_save", "_save", "fn", taken) == "a_save"
    assert registry.lookup("save") == plain
    assert registry.lookup("_save") == "a_save"


def test_registry_still_reuses_a_same_kind_case_respelling():
    taken = set()
    registry = DeclIdRegistry()
    assert registry.resolve("a_foo", "Foo", "type", taken) == "a_foo"
    taken.add("a_foo")

    assert registry.resolve("a_foo", "FOO", "type", taken) == "a_foo"


# --- #6457: underscore twins when another kind or file owns the base id -----

TYPE_SHADOW_CASES = {
    "a.js": (
        "class Save {}\n"
        "function _save() { return 1 }\n"
        "function save() { return _save() }\n"
        "function caller() { return save() }\n"
    ),
    "a.ts": (
        "class Save {}\n"
        "function _save(): number { return 1 }\n"
        "function save(): number { return _save() }\n"
        "function caller(): number { return save() }\n"
    ),
    "a.php": (
        "<?php\n"
        "class Save {}\n"
        "function _save() { return 1; }\n"
        "function save() { return _save(); }\n"
        "function caller() { return save(); }\n"
    ),
    "a.cpp": (
        "struct Save {};\n"
        "int _save() { return 1; }\n"
        "int save() { return _save(); }\n"
        "int caller() { return save(); }\n"
    ),
    "a.rb": (
        "class Save; end\n"
        "def _save; 1; end\n"
        "def save; _save; end\n"
        "def caller; save; end\n"
    ),
    "a.kt": (
        "class Save\n"
        "fun _save(): Int = 1\n"
        "fun save(): Int = _save()\n"
        "fun caller(): Int = save()\n"
    ),
    "a.swift": (
        "struct Save {}\n"
        "func _save() -> Int { 1 }\n"
        "func save() -> Int { _save() }\n"
        "func caller() -> Int { save() }\n"
    ),
}

TYPE_SHADOW_GRAMMARS = {
    ".js": "tree_sitter_javascript", ".ts": "tree_sitter_typescript",
    ".php": "tree_sitter_php", ".cpp": "tree_sitter_cpp",
    ".rb": "tree_sitter_ruby", ".kt": "tree_sitter_kotlin",
    ".swift": "tree_sitter_swift", ".jl": "tree_sitter_julia",
}


@pytest.mark.parametrize("name", sorted(TYPE_SHADOW_CASES))
def test_underscore_twins_stay_distinct_when_type_owns_base_id(tmp_path, name):
    pytest.importorskip(TYPE_SHADOW_GRAMMARS[name[name.rindex("."):]])
    result = _extract(tmp_path, name, TYPE_SHADOW_CASES[name])

    by_label = {n["label"]: n["id"] for n in result["nodes"]}
    assert {"Save", "_save()", "save()", "caller()"} <= set(by_label)
    assert len({by_label["Save"], by_label["_save()"], by_label["save()"]}) == 3

    calls = {(e["source"], e["target"]) for e in result["edges"] if e["relation"] == "calls"}
    assert not [c for c in calls if c[0] == c[1]]
    assert (by_label["save()"], by_label["_save()"]) in calls
    assert (by_label["caller()"], by_label["save()"]) in calls


def test_underscore_twins_stay_distinct_with_julia_struct(tmp_path):
    pytest.importorskip("tree_sitter_julia")
    source = (
        "struct Save end\n"
        "function _save() 1 end\n"
        "function save() _save() end\n"
        "function caller() save() end\n"
    )
    result = _extract(tmp_path, "a.jl", source)

    by_label = {n["label"]: n["id"] for n in result["nodes"]}
    assert {"Save", "_save()", "save()", "caller()"} <= set(by_label)
    assert len({by_label["Save"], by_label["_save()"], by_label["save()"]}) == 3


def test_underscore_twins_stay_distinct_reversed_order_with_type(tmp_path):
    pytest.importorskip("tree_sitter_typescript")
    source = (
        "class Save {}\n"
        "function save(): number { return 2 }\n"
        "function _save(): number { return save() }\n"
        "function caller(): number { return _save() }\n"
    )
    result = _extract(tmp_path, "rev.ts", source)

    by_label = {n["label"]: n["id"] for n in result["nodes"]}
    assert {"Save", "_save()", "save()", "caller()"} <= set(by_label)
    assert len({by_label["Save"], by_label["_save()"], by_label["save()"]}) == 3

    calls = {(e["source"], e["target"]) for e in result["edges"] if e["relation"] == "calls"}
    assert not [c for c in calls if c[0] == c[1]]
    assert (by_label["_save()"], by_label["save()"]) in calls
    assert (by_label["caller()"], by_label["_save()"]) in calls


def test_registry_salts_underscore_respellings_after_other_kind_or_file_owner():
    taken = {"a"}
    registry = DeclIdRegistry(reserved_ids=("a",))

    cls = registry.resolve("a_save", "Save", "type", taken)
    taken.add(cls)
    priv = registry.resolve("a_save", "_save", "fn", taken)
    taken.add(priv)
    pub = registry.resolve("a_save", "save", "fn", taken)
    taken.add(pub)
    trailing = registry.resolve("a_save", "save_", "fn", taken)
    taken.add(trailing)

    assert len({cls, priv, pub, trailing}) == 4
    # Re-resolving each spelling is stable, and case-only respelling still reuses.
    assert registry.resolve("a_save", "Save", "type", taken) == cls
    assert registry.resolve("a_save", "_save", "fn", taken) == priv
    assert registry.resolve("a_save", "save", "fn", taken) == pub
    assert registry.resolve("a_save", "save_", "fn", taken) == trailing
    assert registry.resolve("a_save", "SAVE", "fn", taken) == priv
    assert registry.lookup("Save") == cls
    assert registry.lookup("_save") == priv
    assert registry.lookup("save") == pub
    assert registry.lookup("save_") == trailing

    # Reserved file id owning the base id triggers the same path.
    file_priv = registry.resolve("a", "_a", "fn", taken)
    taken.add(file_priv)
    file_pub = registry.resolve("a", "a", "fn", taken)
    assert file_priv != file_pub
    assert file_priv != "a" and file_pub != "a"
    assert registry.resolve("a", "a", "fn", taken) == file_pub
    assert registry.resolve("a", "_a", "fn", taken) == file_priv


def test_registry_respell_after_other_kind_respects_register_lookup():
    taken = set()
    registry = DeclIdRegistry()
    cls = registry.resolve("a_save", "Save", "type", taken)
    taken.add(cls)
    priv = registry.resolve("a_save", "_save", "fn", taken, register_lookup=False)
    taken.add(priv)
    pub = registry.resolve("a_save", "save", "fn", taken, register_lookup=False)

    assert priv != pub
    assert registry.lookup("_save", kinds=("fn",)) is None
    assert registry.lookup("save", kinds=("fn",)) is None

    # A later memoized hit with register_lookup=True registers only that spelling.
    assert registry.resolve("a_save", "save", "fn", taken, register_lookup=True) == pub
    assert registry.lookup("save", kinds=("fn",)) == pub
    assert registry._by_name.get(("fn", "save")) == {pub}
