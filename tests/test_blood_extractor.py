"""Tests for the regex Blood extractor (graphify/extractors/blood.py).

Blood is Anomaly's systems language (Rust-like surface, effect clauses, no
imports). ``.blood`` dispatches through ``graphify.extractors.blood_ts``, which
prefers the tree-sitter grammar (optional ``graphifyy[blood]`` dependency) and
falls back to this regex extractor when the wheel is absent. These tests pin the
regex fallback's node/edge/raw_calls behaviour directly; the AST path and the
dispatch are covered in test_blood_ast_extractor.py.
"""
from __future__ import annotations

from pathlib import Path

from graphify.detect import CODE_EXTENSIONS, FileType, classify_file
from graphify.extract import _DISPATCH, extract
from graphify.extractors.blood import extract_blood
from graphify.extractors.blood_ts import extract_blood as extract_blood_dispatch


def _labels(result: dict) -> set[str]:
    return {n["label"] for n in result["nodes"]}


def _edges(result: dict, relation: str) -> set[tuple[str, str]]:
    by_id = {n["id"]: n["label"] for n in result["nodes"]}
    return {
        (by_id.get(e["source"], e["source"]), by_id.get(e["target"], e["target"]))
        for e in result["edges"]
        if e["relation"] == relation
    }


def test_blood_extension_is_registered():
    assert ".blood" in CODE_EXTENSIONS
    assert ".blood" in _DISPATCH
    assert _DISPATCH[".blood"] is extract_blood_dispatch


def test_blood_file_classified_as_code(tmp_path):
    f = tmp_path / "x.blood"
    f.write_text("fn main() -> () { }\n")
    assert classify_file(f) == FileType.CODE


def test_blood_items_and_containment(tmp_path):
    src = (
        "namespace app.db\n"
        "\n"
        "struct User { id: i64, name: str }\n"
        "type Month = u8 where self >= 1 && self <= 12\n"
        "const MAX_ROWS: u64 = 1000\n"
        "\n"
        "trait Store {\n"
        "    fn get(id: i64) -> User\n"
        "}\n"
        "\n"
        "fn build_user(id: i64) -> User {\n"
        "    User { id: id, name: \"x\" }\n"
        "}\n"
    )
    f = tmp_path / "db.blood"
    f.write_text(src)
    r = extract_blood(f)
    assert r.get("error") is None

    labels = _labels(r)
    assert {"app.db", "User", "Month", "MAX_ROWS", "Store",
            "build_user()"} <= labels
    # The trait's signature is a method node on the trait.
    assert ".get()" in labels

    contains = _edges(r, "contains")
    # The namespace is the module container; items hang off it, not the file.
    assert ("db.blood", "app.db") in contains
    assert ("app.db", "User") in contains
    assert ("app.db", "build_user()") in contains
    assert ("Store", ".get()") in _edges(r, "method")


def test_blood_enum_variants_emit_case_of(tmp_path):
    src = (
        "enum Shape {\n"
        "    Circle(f64),\n"
        "    Point,\n"
        "    Rect { w: f64, h: f64 },\n"
        "}\n"
    )
    f = tmp_path / "shape.blood"
    f.write_text(src)
    r = extract_blood(f)
    case_of = {tgt for src_lbl, tgt in _edges(r, "case_of") if src_lbl == "Shape"}
    # Every variant is captured, including the brace-bodied struct variant;
    # the extractor must not descend into Rect's `{ w, h }` field braces.
    assert case_of == {"Circle", "Point", "Rect"}
    assert "w" not in _labels(r) and "h" not in _labels(r)


def test_blood_impl_for_type_emits_implements_and_methods(tmp_path):
    src = (
        "struct User { id: i64 }\n"
        "trait Store {\n"
        "    fn get(id: i64) -> User\n"
        "}\n"
        "impl Store for User {\n"
        "    fn get(id: i64) -> User {\n"
        "        return build_user(id)\n"
        "    }\n"
        "}\n"
        "fn build_user(id: i64) -> User { User { id: id } }\n"
    )
    f = tmp_path / "impl.blood"
    f.write_text(src)
    r = extract_blood(f)
    # `impl Store for User` -> User implements Store.
    assert ("User", "Store") in _edges(r, "implements")
    # The impl's method is a method of User (the implementing type), and it
    # shares User's node with the struct declaration.
    assert ("User", ".get()") in _edges(r, "method")
    user_ids = {n["id"] for n in r["nodes"] if n["label"] == "User"}
    assert len(user_ids) == 1
    # The method body's bare call binds to the same-file free function.
    assert (".get()", "build_user()") in _edges(r, "calls")


def test_blood_inherent_impl_without_trait(tmp_path):
    src = (
        "struct Widget { w: i32 }\n"
        "impl Widget {\n"
        "    fn render() -> () { self.draw() }\n"
        "}\n"
    )
    f = tmp_path / "w.blood"
    f.write_text(src)
    r = extract_blood(f)
    assert _edges(r, "implements") == set()
    assert ("Widget", ".render()") in _edges(r, "method")
    # `self.draw()` is a member call with an unresolved receiver -> raw_calls.
    assert any(rc["callee"] == "draw" and rc["is_member_call"]
               for rc in r["raw_calls"])


def test_blood_effect_clauses_do_not_hide_the_body(tmp_path):
    # The real body is the LAST brace block; the `needs`/`fails`/`provide`
    # clauses before it each carry their own braces and must be stepped over.
    src = (
        "fn write_line(path: str) -> () needs { std.sys.Fs } "
        "fails { std.sys.IoError } provide { std.sys.MemFs } {\n"
        "    helper(path)\n"
        "}\n"
        "fn helper(p: str) -> () { }\n"
    )
    f = tmp_path / "io.blood"
    f.write_text(src)
    r = extract_blood(f)
    assert ("write_line()", "helper()") in _edges(r, "calls")


def test_blood_expression_bodied_function(tmp_path):
    src = (
        "fn square(x: i32) -> i32 = x * x\n"
        "fn caller() -> i32 { square(3) }\n"
    )
    f = tmp_path / "e.blood"
    f.write_text(src)
    r = extract_blood(f)
    assert "square()" in _labels(r)
    assert ("caller()", "square()") in _edges(r, "calls")


def test_blood_member_and_path_calls_go_to_raw_calls(tmp_path):
    src = (
        "fn run() -> () {\n"
        "    std.sys.Fs.open(\"x\")\n"
        "    thing.validate()\n"
        "}\n"
    )
    f = tmp_path / "r.blood"
    f.write_text(src)
    r = extract_blood(f)
    callees = {(rc["callee"], rc["is_member_call"]) for rc in r["raw_calls"]}
    assert ("open", True) in callees
    assert ("validate", True) in callees
    # No same-file call edges: there is no local free function to bind to.
    assert _edges(r, "calls") == set()


def test_blood_comments_and_strings_do_not_break_parsing(tmp_path):
    src = (
        "// a comment with braces { ( ) } and the word fn struct\n"
        "fn f() -> () {\n"
        "    let s = \"a string with ) { and helper( inside\"\n"
        "    /// doc comment helper(\n"
        "    g()\n"
        "}\n"
        "fn g() -> () { }\n"
    )
    f = tmp_path / "c.blood"
    f.write_text(src)
    r = extract_blood(f)
    assert {"f()", "g()"} <= _labels(r)
    assert ("f()", "g()") in _edges(r, "calls")
    # The literal / comment text must not have minted a `helper` call.
    assert not any(rc["callee"] == "helper" for rc in r["raw_calls"])


def test_blood_no_namespace_hangs_items_off_file(tmp_path):
    src = "fn solo() -> () { }\n"
    f = tmp_path / "s.blood"
    f.write_text(src)
    r = extract_blood(f)
    assert ("s.blood", "solo()") in _edges(r, "contains")


def test_blood_recur_is_not_a_call(tmp_path):
    # The preview grammar parses a `recur(...)` loop self-call as an ordinary
    # call; it is loop control, not a function, and must not be reported.
    src = (
        "fn count(n: u64) -> u64 {\n"
        "    loop (i = 0) {\n"
        "        recur(i + 1)\n"
        "    }\n"
        "}\n"
    )
    f = tmp_path / "loop.blood"
    f.write_text(src)
    r = extract_blood(f)
    assert not any(rc["callee"] == "recur" for rc in r["raw_calls"])


def test_blood_qualified_function_names(tmp_path):
    # Real std style: a capitalized last qualifier means a method on that type
    # (`std.Ordering.then` -> method `then` on `Ordering`); a lowercase one
    # means a free function in that module (`std.num.by_key` -> `by_key`).
    src = (
        "namespace std;\n"
        "pub fn std.Ordering.then(o: Ordering, other: Ordering) -> Ordering { o }\n"
        "pub fn std.num.by_key(a: T, b: T) -> Ordering { cmp(a, b) }\n"
    )
    f = tmp_path / "ord.blood"
    f.write_text(src)
    r = extract_blood(f)
    assert ("Ordering", ".then()") in _edges(r, "method")
    assert "by_key()" in _labels(r)
    # by_key is a free function, not a method of any type.
    assert ("Ordering", ".by_key()") not in _edges(r, "method")


def test_blood_qualified_type_declarations(tmp_path):
    src = (
        "namespace std;\n"
        "pub enum std.Option { None, Some(T) }\n"
        "pub struct std.Vec { len: u64 }\n"
        "pub service std.r#test.Asserts { fn check(ok: bool) -> () { } }\n"
    )
    f = tmp_path / "t.blood"
    f.write_text(src)
    r = extract_blood(f)
    labels = _labels(r)
    # The last segment is the type; the namespace prefix is not a separate node.
    assert {"Option", "Vec", "Asserts"} <= labels
    assert "std" in labels  # the namespace node, declared once
    assert len([n for n in r["nodes"] if n["label"] == "std"]) == 1
    assert ("Option", "None") in _edges(r, "case_of")
    assert ("Option", "Some") in _edges(r, "case_of")
    assert ("Asserts", ".check()") in _edges(r, "method")


def test_blood_raw_identifiers(tmp_path):
    # `r#test` escapes the `test` keyword for use as a name; it must not be read
    # as a `test` block, and the `r#` is dropped from the canonical name.
    src = (
        "namespace std;\n"
        "pub fn std.r#test.fail_msg(label: str) -> str { frame(label) }\n"
        "fn frame(s: str) -> str { s }\n"
    )
    f = tmp_path / "a.blood"
    f.write_text(src)
    r = extract_blood(f)
    assert "fail_msg()" in _labels(r)
    # No bogus `test ""` node from the `test` inside `r#test`.
    assert not any(n["label"].startswith('test "') for n in r["nodes"])
    assert ("fail_msg()", "frame()") in _edges(r, "calls")


def test_blood_bare_fails_clause(tmp_path):
    # `fails E` (a bare error type, no braces) between return type and body must
    # not be mistaken for the body the way `fails { E }` is skipped.
    src = (
        "fn parse(s: str) -> i32 fails ParseError { helper(s) }\n"
        "fn helper(s: str) -> i32 { 0 }\n"
    )
    f = tmp_path / "p.blood"
    f.write_text(src)
    r = extract_blood(f)
    assert ("parse()", "helper()") in _edges(r, "calls")


def test_blood_package_manifest_dependencies(tmp_path):
    src = (
        '/// docs\n'
        'Package {\n'
        '    name: "bawk2"\n'
        '    entry: "bawk2.main"\n'
        '    deps: [Dep { name: "regex", caps: [] }, Dep { name: "json" }]\n'
        '    caps: [.Fs, .Env]\n'
        '}\n'
    )
    f = tmp_path / "package.blood"
    f.write_text(src)
    r = extract_blood(f)
    # The manifest node is labelled by the package name.
    assert "bawk2" in _labels(r)
    deps = {tgt for src_lbl, tgt in _edges(r, "imports") if src_lbl == "bawk2"}
    assert deps == {"regex", "json"}


def test_blood_workspace_manifest(tmp_path):
    f = tmp_path / "workspace.blood"
    f.write_text('Workspace {\n    members: ["std", "apps/*"]\n}\n')
    r = extract_blood(f)
    assert "Workspace" in _labels(r)
    assert ("workspace.blood", "Workspace") in _edges(r, "contains")


def test_blood_signature_types_emit_references(tmp_path):
    # A function references the locally-declared types in its signature:
    # parameters and the return type. Primitives (u64) and undeclared external
    # types (Reader) have no local node and must not produce an edge.
    src = (
        "namespace app\n"
        "struct Config { }\n"
        "struct Report { }\n"
        "fn build(cfg: Config, n: u64) -> Report {\n"
        "    Report { }\n"
        "}\n"
    )
    f = tmp_path / "s.blood"
    f.write_text(src)
    r = extract_blood(f)
    refs = _edges(r, "references")
    assert ("build()", "Config") in refs
    assert ("build()", "Report") in refs
    # No reference to a primitive or to a type that is not declared in-file.
    assert not any(tgt == "u64" for _, tgt in refs)
    assert not any(tgt == "Reader" for _, tgt in refs)


def test_blood_field_types_emit_references(tmp_path):
    # A struct references the locally-declared types of its fields.
    src = (
        "namespace app\n"
        "struct Inner { }\n"
        "struct Outer {\n"
        "    inner: Inner,\n"
        "    count: u32,\n"
        "}\n"
    )
    f = tmp_path / "f.blood"
    f.write_text(src)
    r = extract_blood(f)
    refs = _edges(r, "references")
    assert ("Outer", "Inner") in refs
    assert not any(tgt == "u32" for _, tgt in refs)
    # A struct must not reference itself.
    assert ("Outer", "Outer") not in refs


def test_blood_attributes_are_not_calls(tmp_path):
    # ``@derive(...)``/``@inline(...)`` etc. are attributes, not function calls,
    # and must not land in raw_calls or mint call edges.
    src = (
        "namespace app\n"
        "@derive(Debug, Clone)\n"
        "@inline(always)\n"
        "fn helper() -> () {\n"
        "    real()\n"
        "}\n"
        "fn real() -> () { }\n"
    )
    f = tmp_path / "a.blood"
    f.write_text(src)
    r = extract_blood(f)
    # Attributes land in neither raw_calls nor call edges.
    callees = {rc["callee"] for rc in r["raw_calls"]}
    assert "derive" not in callees
    assert "inline" not in callees
    assert not any(tgt in {"derive", "inline"} for _, tgt in _edges(r, "calls"))
    # The genuine call still resolves to the local free function.
    assert ("helper()", "real()") in _edges(r, "calls")


def test_blood_end_to_end_through_extract(tmp_path):
    (tmp_path / "a.blood").write_text(
        "namespace pkg\n"
        "fn alpha() -> () { beta() }\n"
        "fn beta() -> () { }\n"
    )
    res = extract([tmp_path / "a.blood"])
    by_id = {n["id"]: n["label"] for n in res["nodes"]}
    calls = {
        (by_id.get(e["source"]), by_id.get(e["target"]))
        for e in res["edges"] if e["relation"] == "calls"
    }
    assert ("alpha()", "beta()") in calls
