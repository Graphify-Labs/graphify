"""Regression coverage for Rust chained factory/associated-fn receiver calls (`Foo::new().bar()`, `make_foo().bar()`)."""

from __future__ import annotations

from pathlib import Path

from graphify.extract import extract


def test_rust_chained_factory_calls_resolve_cross_file(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    util_rs = src / "util.rs"
    util_rs.write_text(
        "pub struct Runner;\n"
        "impl Runner {\n"
        "    pub fn execute(&self) {}\n"
        "}\n"
        "pub struct Boxed;\n"
        "impl Boxed {\n"
        "    pub fn new() -> Self { Boxed }\n"
        "    pub fn to_runner() -> Runner { Runner }\n"
        "    pub fn bar(&self) {}\n"
        "    pub fn ref_call(&self) {}\n"
        "    pub fn paren_call(&self) {}\n"
        "    pub fn self_chain() { Self::new().bar(); }\n"
        "}\n"
        "pub fn make_boxed() -> Boxed { Boxed }\n",
        encoding="utf-8",
    )
    lib_rs = src / "lib.rs"
    lib_rs.write_text(
        "pub mod util;\n"
        "use crate::util::{Boxed, make_boxed};\n"
        "pub fn call_assoc() { Boxed::new().bar(); }\n"
        "pub fn call_qual() { crate::util::Boxed::new().bar(); }\n"
        "pub fn call_ref() { (&Boxed::new()).ref_call(); }\n"
        "pub fn call_paren() { (Boxed::new()).paren_call(); }\n"
        "pub fn call_free_factory() { make_boxed().bar(); }\n"
        "pub fn call_cross_type() { Boxed::to_runner().execute(); }\n",
        encoding="utf-8",
    )

    result = extract([lib_rs, util_rs], root=tmp_path, cache_root=tmp_path, parallel=False)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    calls = {
        (labels.get(e["source"]), labels.get(e["target"]))
        for e in result["edges"]
        if e.get("relation") == "calls"
    }
    assert ("call_assoc()", ".bar()") in calls
    assert ("call_qual()", ".bar()") in calls
    assert ("call_ref()", ".ref_call()") in calls
    assert ("call_paren()", ".paren_call()") in calls
    assert ("call_free_factory()", ".bar()") in calls
    assert ("call_cross_type()", ".execute()") in calls
    assert (".self_chain()", ".bar()") in calls


def test_rust_chained_factory_resolves_a_blocklisted_builder_terminal(tmp_path: Path) -> None:
    # `Foo::new().build()` — the archetypal builder. `build` is in the trait-method
    # blocklist (ambiguous as a bare member call), but a chained-factory call has
    # pinned the exact owner via the factory's single return type, so it must still
    # resolve the terminal.
    src = tmp_path / "src"
    src.mkdir()
    (src / "util.rs").write_text(
        "pub struct Widget;\n"
        "pub struct Builder;\n"
        "impl Builder {\n"
        "    pub fn new() -> Self { Builder }\n"
        "    pub fn build(&self) -> Widget { Widget }\n"
        "    pub fn run(&self) {}\n"
        "}\n",
        encoding="utf-8",
    )
    lib_rs = src / "lib.rs"
    lib_rs.write_text(
        "pub mod util;\n"
        "use crate::util::Builder;\n"
        "pub fn make() { Builder::new().build(); }\n"
        "pub fn go() { Builder::new().run(); }\n",
        encoding="utf-8",
    )
    result = extract([lib_rs, src / "util.rs"], root=tmp_path, cache_root=tmp_path, parallel=False)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    calls = {
        (labels.get(e["source"]), labels.get(e["target"]))
        for e in result["edges"]
        if e.get("relation") == "calls"
    }
    assert ("make()", ".build()") in calls
    assert ("go()", ".run()") in calls


def test_rust_chained_factory_disambiguates_and_fails_closed(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    a_rs = src / "a.rs"
    a_rs.write_text(
        "pub struct Item;\n"
        "impl Item {\n"
        "    pub fn build_a() -> Self { Item }\n"
        "    pub fn only_a(&self) {}\n"
        "    pub fn shared(&self) {}\n"
        "}\n"
        "pub fn make_result() -> Result<Item, ()> { Ok(Item) }\n",
        encoding="utf-8",
    )
    b_rs = src / "b.rs"
    b_rs.write_text(
        "pub struct Item;\n"
        "impl Item {\n"
        "    pub fn make_b() -> Self { Item }\n"
        "    pub fn shared(&self) {}\n"
        "}\n",
        encoding="utf-8",
    )
    lib_rs = src / "lib.rs"
    lib_rs.write_text(
        "pub mod a;\n"
        "pub mod b;\n"
        "use crate::a::make_result;\n"
        "pub struct LocalA;\n"
        "impl LocalA { pub fn make() -> Self { LocalA } pub fn dup(&self) {} }\n"
        "pub struct LocalB;\n"
        "impl LocalB { pub fn dup(&self) {} }\n"
        "pub fn qual_a() { crate::a::Item::build_a().only_a(); }\n"
        "pub fn ambig_bare() { Item::make_b().shared(); }\n"
        "pub fn result_wrapped() { make_result().only_a(); }\n"
        "pub fn local_only() { LocalA::make().dup(); }\n",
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
    assert ("result_wrapped()", ".only_a()") not in calls

    local_only_id = next(iter(node_ids_by_label["local_only()"]))
    dup_targets = [
        e["target"]
        for e in result["edges"]
        if e.get("relation") == "calls"
        and e.get("source") == local_only_id
        and labels.get(e["target"]) == ".dup()"
    ]
    assert dup_targets == [next(nid for nid in node_ids_by_label[".dup()"] if "locala" in nid)]
