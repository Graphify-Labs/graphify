"""Regression coverage for Rust struct-literal receiver calls (`Foo {}.bar()`, `(&Foo {}).bar()`, `crate::m::Foo {}.bar()`)."""

from __future__ import annotations

from pathlib import Path

from graphify.extract import extract


def test_rust_struct_literal_receivers_resolve_cross_file(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    util_rs = src / "util.rs"
    util_rs.write_text(
        "pub struct Boxed;\n"
        "impl Boxed {\n"
        "    pub fn bar(&self) {}\n"
        "    pub fn ref_call(&self) {}\n"
        "    pub fn paren_call(&self) {}\n"
        "    pub fn self_lit() { Self {}.bar(); }\n"
        "}\n",
        encoding="utf-8",
    )
    lib_rs = src / "lib.rs"
    lib_rs.write_text(
        "pub mod util;\n"
        "use crate::util::Boxed;\n"
        "pub fn call_lit() { Boxed {}.bar(); }\n"
        "pub fn call_ref() { (&Boxed {}).ref_call(); }\n"
        "pub fn call_paren() { (Boxed {}).paren_call(); }\n"
        "pub fn call_qual() { crate::util::Boxed {}.bar(); }\n",
        encoding="utf-8",
    )

    result = extract([lib_rs, util_rs], root=tmp_path, cache_root=tmp_path, parallel=False)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    calls = {
        (labels.get(e["source"]), labels.get(e["target"]))
        for e in result["edges"]
        if e.get("relation") == "calls"
    }
    assert ("call_lit()", ".bar()") in calls
    assert ("call_ref()", ".ref_call()") in calls
    assert ("call_paren()", ".paren_call()") in calls
    assert ("call_qual()", ".bar()") in calls
    assert (".self_lit()", ".bar()") in calls


def test_rust_struct_literal_disambiguates_and_fails_closed(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    a_rs = src / "a.rs"
    a_rs.write_text(
        "pub struct Item;\n"
        "impl Item { pub fn only_a(&self) {} pub fn shared(&self) {} }\n",
        encoding="utf-8",
    )
    b_rs = src / "b.rs"
    b_rs.write_text(
        "pub struct Item;\n"
        "impl Item { pub fn shared(&self) {} }\n"
        "pub struct Unimported;\n"
        "impl Unimported { pub fn ping(&self) {} }\n",
        encoding="utf-8",
    )
    lib_rs = src / "lib.rs"
    lib_rs.write_text(
        "pub mod a;\n"
        "pub mod b;\n"
        "pub struct LocalA;\n"
        "impl LocalA { pub fn dup(&self) {} }\n"
        "pub struct LocalB;\n"
        "impl LocalB { pub fn dup(&self) {} }\n"
        "pub enum Marker { One }\n"
        "pub fn qual_a() { crate::a::Item {}.only_a(); }\n"
        "pub fn ambig_bare() { Item {}.shared(); }\n"
        "pub fn unimported_bare() { Unimported {}.ping(); }\n"
        "pub fn local_only() { LocalA {}.dup(); }\n"
        "pub fn no_type_match() { LocalA {}.Marker(); }\n",
        encoding="utf-8",
    )

    result = extract([a_rs, b_rs, lib_rs], root=tmp_path, cache_root=tmp_path, parallel=False)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    node_ids_by_label: dict[str, set[str]] = {}
    for n in result["nodes"]:
        node_ids_by_label.setdefault(n["label"], set()).add(n["id"])

    calls = {
        (labels.get(e["source"]), labels.get(e["target"]))
        for e in result["edges"]
        if e.get("relation") == "calls"
    }
    assert ("qual_a()", ".only_a()") in calls
    assert ("ambig_bare()", ".shared()") not in calls
    assert ("unimported_bare()", ".ping()") not in calls
    assert ("no_type_match()", "Marker") not in calls

    # local_only() must bind specifically to LocalA's .dup(), not LocalB's
    local_only_id = next(iter(node_ids_by_label["local_only()"]))
    dup_targets = [
        e["target"]
        for e in result["edges"]
        if e.get("relation") == "calls" and e.get("source") == local_only_id
    ]
    assert len(dup_targets) == 1
    assert "locala" in dup_targets[0]
