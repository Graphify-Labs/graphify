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


def test_rust_multi_hop_and_self_chained_receivers_bind_exact_owner(tmp_path: Path) -> None:
    # `Builder::new().build().run()`, `self.helper().ping()`, and
    # `Builder {}.build().run()` all have a `field_expression` as the outer
    # call_expression's function. Without recursive return-type resolution,
    # qualifier_type stays None and the bare-name fallback binds to the last
    # same-named method in the file (Other::run / Noise::ping) as EXTRACTED.
    lib_rs = tmp_path / "lib.rs"
    lib_rs.write_text(
        "pub struct Builder;\n"
        "pub struct Step;\n"
        "pub struct Product;\n"
        "pub struct Other;\n"
        "pub struct Svc;\n"
        "pub struct Helper;\n"
        "pub struct Noise;\n"
        "impl Builder {\n"
        "    pub fn new() -> Self { Builder }\n"
        "    pub fn step(self) -> Step { Step }\n"
        "    pub fn build(self) -> Product { Product }\n"
        "}\n"
        "impl Step {\n"
        "    pub fn build(self) -> Product { Product }\n"
        "}\n"
        "impl Product {\n"
        "    pub fn run(&self) {}\n"
        "}\n"
        "impl Other {\n"
        "    pub fn run(&self) {}\n"
        "}\n"
        "impl Svc {\n"
        "    pub fn helper(&self) -> Helper { Helper }\n"
        "    pub fn go(&self) { self.helper().ping(); }\n"
        "}\n"
        "impl Helper { pub fn ping(&self) {} }\n"
        "impl Noise { pub fn ping(&self) {} }\n"
        "pub fn two_hop() { Builder::new().build().run(); }\n"
        "pub fn three_hop() { Builder::new().step().build().run(); }\n"
        "pub fn lit_chain() { Builder {}.build().run(); }\n"
        "pub fn paren_ref_chain() { (&Builder::new().build()).run(); }\n",
        encoding="utf-8",
    )

    result = extract([lib_rs], root=tmp_path, cache_root=tmp_path, parallel=False)
    ids = {n["label"]: n["id"] for n in result["nodes"] if n["label"] not in (".run()", ".ping()", ".build()")}
    run_targets = {
        e["source"]: e["target"]
        for e in result["edges"]
        if e.get("relation") == "calls" and "run" in e["target"]
    }
    product_run = next(n["id"] for n in result["nodes"] if n["label"] == ".run()" and "product" in n["id"])
    other_run = next(n["id"] for n in result["nodes"] if n["label"] == ".run()" and "other" in n["id"])
    helper_ping = next(n["id"] for n in result["nodes"] if n["label"] == ".ping()" and "helper" in n["id"])
    noise_ping = next(n["id"] for n in result["nodes"] if n["label"] == ".ping()" and "noise" in n["id"])

    for fn_label in ("two_hop()", "three_hop()", "lit_chain()", "paren_ref_chain()"):
        assert run_targets.get(ids[fn_label]) == product_run, f"{fn_label} did not bind to Product::run"
        assert run_targets.get(ids[fn_label]) != other_run

    go_ping_targets = [
        e["target"]
        for e in result["edges"]
        if e.get("relation") == "calls"
        and e.get("source") == ids[".go()"]
        and e["target"] in (helper_ping, noise_ping)
    ]
    assert go_ping_targets == [helper_ping]


def test_rust_unresolved_chained_field_receiver_fails_closed(tmp_path: Path) -> None:
    # When an intermediate chained call's return type is unknown (e.g.
    # `Result::unwrap()`), the outer method call must NOT fall back to the
    # bare-name method index and bind to an unrelated struct's same-named method.
    lib_rs = tmp_path / "lib.rs"
    lib_rs.write_text(
        "pub struct Conn;\n"
        "pub struct Noise;\n"
        "impl Conn {\n"
        "    pub fn open() -> Result<Self, ()> { Ok(Conn) }\n"
        "    pub fn query(&self) {}\n"
        "}\n"
        "impl Noise {\n"
        "    pub fn query(&self) {}\n"
        "}\n"
        "pub fn caller() {\n"
        "    Conn::open().unwrap().query();\n"
        "}\n",
        encoding="utf-8",
    )

    result = extract([lib_rs], root=tmp_path, cache_root=tmp_path, parallel=False)
    caller_id = next(n["id"] for n in result["nodes"] if n["label"] == "caller()")
    query_ids = {n["id"] for n in result["nodes"] if n["label"] == ".query()"}
    bad_edges = [
        e for e in result["edges"]
        if e.get("relation") == "calls"
        and e.get("source") == caller_id
        and e.get("target") in query_ids
    ]
    assert bad_edges == []


def test_rust_unresolved_chained_field_receiver_does_not_bind_free_function(
    tmp_path: Path,
) -> None:
    # `x.f()` can only name a method, never a free `fn f`. An unresolved
    # chained-field receiver must fail closed, not fall through to the
    # bare-name free-function index and fabricate `caller -> query`.
    lib_rs = tmp_path / "lib.rs"
    lib_rs.write_text(
        "pub struct Conn;\n"
        "impl Conn {\n"
        "    pub fn open() -> Result<Self, ()> { Ok(Conn) }\n"
        "}\n"
        "pub fn query() {}\n"
        "pub fn caller() {\n"
        "    Conn::open().unwrap().query();\n"
        "}\n",
        encoding="utf-8",
    )

    result = extract([lib_rs], root=tmp_path, cache_root=tmp_path, parallel=False)
    caller_id = next(n["id"] for n in result["nodes"] if n["label"] == "caller()")
    free_query = next(n["id"] for n in result["nodes"] if n["label"] == "query()")
    bad_edges = [
        e for e in result["edges"]
        if e.get("relation") == "calls"
        and e.get("source") == caller_id
        and e.get("target") == free_query
    ]
    assert bad_edges == []
