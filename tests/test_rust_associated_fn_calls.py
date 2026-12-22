"""Regression coverage for Rust associated function calls (`Type::fn()`, `crate::mod::Type::fn()`)."""

from __future__ import annotations

from pathlib import Path

from graphify.extract import extract


def test_rust_associated_fn_calls_resolve_qualified_and_imported(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    lib_rs = src / "lib.rs"
    lib_rs.write_text(
        "pub mod util;\n"
        "use crate::util::Boxed;\n"
        "pub fn call_qual() { crate::util::Boxed::make(); }\n"
        "pub fn call_bare() { Boxed::make(); }\n"
        "pub fn call_std() { std::vec::Vec::new(); }\n",
        encoding="utf-8",
    )
    util_rs = src / "util.rs"
    util_rs.write_text(
        "pub struct Boxed;\n"
        "impl Boxed {\n"
        "    pub fn make() -> Self { Boxed }\n"
        "}\n",
        encoding="utf-8",
    )

    result = extract([lib_rs, util_rs], root=tmp_path, cache_root=tmp_path, parallel=False)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    calls = {
        (labels.get(e["source"]), labels.get(e["target"]))
        for e in result["edges"]
        if e.get("relation") == "calls"
    }
    assert ("call_qual()", ".make()") in calls
    assert ("call_bare()", ".make()") in calls


def test_rust_associated_fn_calls_disambiguate_and_fail_closed(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    a_rs = src / "a.rs"
    a_rs.write_text(
        "pub struct Item;\n"
        "impl Item { pub fn build_a() -> Self { Item } pub fn shared() {} }\n",
        encoding="utf-8",
    )
    b_rs = src / "b.rs"
    b_rs.write_text(
        "pub struct Item;\n"
        "impl Item { pub fn shared() {} }\n",
        encoding="utf-8",
    )
    lib_rs = src / "lib.rs"
    lib_rs.write_text(
        "pub mod a;\n"
        "pub mod b;\n"
        "pub fn qual_a() { crate::a::Item::build_a(); }\n"
        "pub fn ambig_bare() { Item::shared(); }\n"
        "pub fn missing_mod() { crate::missing::Item::build_a(); }\n",
        encoding="utf-8",
    )

    result = extract([a_rs, b_rs, lib_rs], root=tmp_path, cache_root=tmp_path, parallel=False)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    calls = {
        (labels.get(e["source"]), labels.get(e["target"]))
        for e in result["edges"]
        if e.get("relation") == "calls"
    }
    assert ("qual_a()", ".build_a()") in calls
    assert ("ambig_bare()", ".shared()") not in calls
    assert ("missing_mod()", ".build_a()") not in calls
