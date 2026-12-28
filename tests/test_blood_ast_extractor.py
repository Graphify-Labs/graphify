"""Tests for the tree-sitter Blood extractor and its dispatch.

``graphify.extractors.blood_ts.extract_blood`` prefers the tree-sitter grammar
(optional ``graphifyy[blood]`` dependency) and falls back to the regex extractor
in ``graphify.extractors.blood`` when the wheel is absent. The dispatch-fallback
tests run everywhere (they monkeypatch); the AST-path tests need the wheel and
skip without it. Regex-fallback behaviour is pinned in test_blood_extractor.py.
"""
from __future__ import annotations

import importlib.util as _ilu
from pathlib import Path

import pytest

from graphify.extractors import blood_ts
from graphify.extractors.blood_ts import extract_blood, extract_blood_ast

_needs_blood = pytest.mark.skipif(
    _ilu.find_spec("tree_sitter_blood") is None,
    reason="tree-sitter-blood not installed (AST path needs the grammar wheel)",
)


def _write(tmp_path: Path, src: str) -> Path:
    f = tmp_path / "x.blood"
    f.write_text(src)
    return f


def _edges(result: dict, relation: str) -> set[tuple[str, str]]:
    by_id = {n["id"]: n["label"] for n in result["nodes"]}
    return {
        (by_id.get(e["source"], e["source"]), by_id.get(e["target"], e["target"]))
        for e in result["edges"]
        if e["relation"] == relation
    }


# --- Dispatch and fallback (run everywhere) -----------------------------------

def test_dispatch_falls_back_when_ast_unavailable(tmp_path, monkeypatch):
    """Grammar wheel absent (extract_blood_ast returns None) -> regex output."""
    monkeypatch.setattr(blood_ts, "extract_blood_ast", lambda p: None)
    f = _write(tmp_path, "namespace a;\nfn g() -> u64 { 0 }\n")
    assert extract_blood(f) == blood_ts._extract_blood_regex(f)


def test_dispatch_falls_back_when_ast_raises(tmp_path, monkeypatch):
    """Any AST-path exception falls back to the regex extractor, not an error."""
    def boom(_p):
        raise RuntimeError("parser blew up")

    monkeypatch.setattr(blood_ts, "extract_blood_ast", boom)
    f = _write(tmp_path, "namespace a;\nfn g() -> u64 { 0 }\n")
    assert extract_blood(f) == blood_ts._extract_blood_regex(f)


def test_extract_blood_ast_returns_none_without_grammar(tmp_path, monkeypatch):
    """When the grammar cannot load, the AST extractor signals None (not {})."""
    monkeypatch.setattr(blood_ts, "_load_language", lambda: None)
    f = _write(tmp_path, "namespace a;\nfn g() -> u64 { 0 }\n")
    assert extract_blood_ast(f) is None


# --- AST path (needs the grammar wheel) ---------------------------------------

@_needs_blood
def test_ast_service_method_not_free_function(tmp_path):
    """A `fn` inside a `service` body is a method of that type, and its body
    calls resolve -- the case the regex extractor mis-handles when an effect
    clause sits before the body."""
    f = _write(tmp_path, (
        "namespace app;\n"
        "service Clock { fn now(self) -> u64 fails { Err } { tick() } }\n"
        "fn tick() -> u64 { 0 }\n"
    ))
    r = extract_blood_ast(f)
    assert ("Clock", ".now()") in _edges(r, "method")
    assert ("Clock", "now()") not in _edges(r, "contains")  # not a free function
    assert (".now()", "tick()") in _edges(r, "calls")


@_needs_blood
def test_ast_resolves_calls_inside_string_interpolation(tmp_path):
    """A call inside `"${...}"` is a real dependency the AST sees and the regex
    extractor cannot (it blanks string literals before scanning)."""
    f = _write(tmp_path, (
        "namespace app;\n"
        'fn fmt() -> str { "" }\n'
        'fn label() -> str { "${fmt()}" }\n'
    ))
    ast = extract_blood_ast(f)
    rx = blood_ts._extract_blood_regex(f)
    assert ("label()", "fmt()") in _edges(ast, "calls")
    assert ("label()", "fmt()") not in _edges(rx, "calls")


@_needs_blood
def test_ast_recovers_body_absorbed_by_requires_clause(tmp_path):
    """A `requires EXPR { body }` whose EXPR ends in a call makes the grammar
    attach the body to that call (body field unset); the extractor recovers the
    body so its calls are still found."""
    f = _write(tmp_path, (
        "namespace app;\n"
        "fn helper() -> u64 { 0 }\n"
        "fn f(a: [u8]) -> u64 requires precheck(a) { helper() }\n"
    ))
    r = extract_blood_ast(f)
    assert ("f()", "helper()") in _edges(r, "calls")


@_needs_blood
def test_ast_enum_variants_and_payload_references(tmp_path):
    f = _write(tmp_path, (
        "namespace app;\n"
        "struct Radius { r: u64 }\n"
        "enum Shape { Circle(Radius), Square }\n"
    ))
    r = extract_blood_ast(f)
    assert ("Shape", "Circle") in _edges(r, "case_of")
    assert ("Shape", "Square") in _edges(r, "case_of")
    assert ("Shape", "Radius") in _edges(r, "references")


@_needs_blood
def test_ast_delegates_manifest_to_regex(tmp_path):
    f = _write(tmp_path, 'Package {\n  name: "mylib"\n  deps: [ { name: "std" } ]\n}\n')
    r = extract_blood_ast(f)
    labels = {n["label"] for n in r["nodes"]}
    assert "mylib" in labels  # the manifest node, labelled by package name


@_needs_blood
def test_ast_free_function_call_resolves(tmp_path):
    f = _write(tmp_path, (
        "namespace app;\n"
        "fn a() -> u64 { b() }\n"
        "fn b() -> u64 { 0 }\n"
    ))
    r = extract_blood_ast(f)
    assert ("a()", "b()") in _edges(r, "calls")


# --- Qualified-call dispatch (Cart.new / std.num.by_key) -----------------------
# These exercise the blood_dispatch resolver, which runs in the full extract()
# pipeline rather than the single-file AST pass.


@_needs_blood
def test_dispatch_binds_function_on_type_and_namespace_path(tmp_path):
    from graphify.extract import extract

    f = _write(tmp_path, (
        "namespace shop\n"
        "struct Cart { total: u64 }\n"
        "fn Cart.new(n: u64) -> Cart { Cart { total: n } }\n"
        "fn by_key(x: u64) -> u64 { x }\n"
        "fn run(c: Cart) -> u64 {\n"
        "  let a = Cart.new(2)\n"
        "  let b = shop.by_key(5)\n"
        "  let t = c.total()\n"
        "  t\n"
        "}\n"
    ))
    r = extract([f], cache_root=tmp_path / "out", parallel=False)
    calls = _edges(r, "calls")
    # function on a type: Cart.new -> the type's .new() method.
    assert ("run()", ".new()") in calls
    # free function by namespace path: shop.by_key -> the by_key function.
    assert ("run()", "by_key()") in calls
    # a method on a value (c.total()) is left for a future pass, not misbound.
    assert not any(s == "run()" and t == ".total()" for s, t in calls)


@_needs_blood
def test_generic_calls_are_seen_and_dispatched(tmp_path):
    from graphify.extract import extract

    # `f<T>(x)` parses as a `generic_call_expr`, not `call_expr`; the extractor
    # must treat it as a call, and the dotted forms must still reach dispatch.
    f = _write(tmp_path, (
        "namespace app\n"
        "struct Box { v: u64 }\n"
        "fn Box.make<T>(n: u64) -> Box { Box { v: n } }\n"
        "fn same<T>(x: u64) -> u64 { x }\n"
        "fn by_key<T>(x: u64) -> u64 { x }\n"
        "fn run() -> u64 {\n"
        "  let a = same<u64>(1)\n"
        "  let b = app.by_key<u64>(2)\n"
        "  let c = Box.make<u64>(3)\n"
        "  a\n"
        "}\n"
    ))
    r = extract([f], cache_root=tmp_path / "out", parallel=False)
    calls = _edges(r, "calls")
    assert ("run()", "same()") in calls          # bare generic call
    assert ("run()", "by_key()") in calls         # namespace-path generic, via dispatch
    assert ("run()", ".make()") in calls          # function-on-type generic, via dispatch


@_needs_blood
def test_dispatch_leaves_ambiguous_targets_unbound(tmp_path):
    from graphify.extract import extract

    # Two namespaces each declare `pick`; a bare receiver that names neither must
    # not bind (a wrong edge is worse than a missing one).
    f = _write(tmp_path, (
        "namespace one\n"
        "fn pick() -> u64 { 0 }\n"
        "namespace two\n"
        "fn pick() -> u64 { 1 }\n"
        "fn run(v: Thing) -> u64 { v.pick() }\n"
    ))
    r = extract([f], cache_root=tmp_path / "out", parallel=False)
    assert not any(s == "run()" and t == "pick()" for s, t in _edges(r, "calls"))
