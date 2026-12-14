"""Regression for #5006: tree-sitter-swift misreads a modifier-named local
in a switch case body (``return prefix + "a"``) as a declaration modifier,
so the file is only partially extracted.

The cases below fail on unmodified v8 (0.9.123 / schema 59) and pass with
the extract_swift rewrite.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from graphify.extract import extract_swift, _swift_switch_modifier_ranges

# Contextual modifiers that tree-sitter-swift 0.7.4 misreads after `return`
# in a switch case when the next token is an operator or a member access.
# `static` / `class` / `inout` also trip the grammar, but they are reserved
# keywords in this position; `await` / `try` / `each` are different
# constructs and must not be wrapped.
_MODIFIER_IDENTS = (
    "prefix",
    "postfix",
    "infix",
    "open",
    "final",
    "required",
    "convenience",
    "weak",
    "unowned",
    "mutating",
    "nonmutating",
    "public",
    "private",
    "internal",
    "fileprivate",
    "distributed",
    "override",
    "optional",
    "dynamic",
    "nonisolated",
)


def _extract_one(tmp_path: Path, source: str, name: str = "code.swift") -> dict:
    path = tmp_path / name
    path.write_text(source, encoding="utf-8")
    return extract_swift(path)


def _labels(result: dict) -> list[str]:
    return [n.get("label") for n in result.get("nodes", [])]


def _raw_callees(result: dict) -> set[str]:
    return {c.get("callee") for c in result.get("raw_calls", []) if c.get("callee")}


def _switch_source(ident: str, case_body: str) -> str:
    return (
        f'let {ident} = "x"\n'
        "func f(kind: Int) -> String {\n"
        "    switch kind {\n"
        "    case 0:\n"
        f"        {case_body}\n"
        "    default:\n"
        '        return "z"\n'
        "    }\n"
        "}\n"
        "func later() -> Int { return 2 }\n"
    )


@pytest.mark.parametrize("ident", _MODIFIER_IDENTS)
def test_return_modifier_plus_string_has_no_parse_error(tmp_path: Path, ident: str) -> None:
    result = _extract_one(tmp_path, _switch_source(ident, f'return {ident} + "a"'))
    assert result.get("parse_errors") is None, result.get("parse_errors")
    labels = _labels(result)
    assert "f()" in labels
    assert "later()" in labels
    # The broken parse treats `switch kind { ... }` as a call to `kind`.
    assert "kind" not in _raw_callees(result)


@pytest.mark.parametrize("ident", _MODIFIER_IDENTS)
def test_return_modifier_member_access_has_no_parse_error(tmp_path: Path, ident: str) -> None:
    result = _extract_one(tmp_path, _switch_source(ident, f'return {ident}.count > 0 ? "a" : "b"'))
    assert result.get("parse_errors") is None, result.get("parse_errors")
    labels = _labels(result)
    assert "f()" in labels
    assert "later()" in labels
    assert "kind" not in _raw_callees(result)


def test_bare_return_prefix_already_parses(tmp_path: Path) -> None:
    # Control: `return prefix` (no operator / member) already parses; the
    # rewrite must not fire and must not change output.
    result = _extract_one(tmp_path, _switch_source("prefix", "return prefix"))
    assert result.get("parse_errors") is None
    assert "f()" in _labels(result)
    assert "kind" not in _raw_callees(result)


def test_if_body_already_parses(tmp_path: Path) -> None:
    source = """let prefix = "x"
func f(kind: Int) -> String {
    if kind == 0 {
        return prefix + "a"
    }
    return "z"
}
"""
    result = _extract_one(tmp_path, source)
    assert result.get("parse_errors") is None
    assert "f()" in _labels(result)


def test_real_prefix_operator_declaration_is_untouched(tmp_path: Path) -> None:
    source = """
prefix func %% (x: Int) -> Int { x }
open class Base {}
final class Item: Base {
    public func plus(_ x: Int) -> Int { x }
    override func plus(_ x: Int, _ y: Int) -> Int { x + y }
}
func f(kind: Int) -> Int {
    switch kind {
    case 0:
        return %%(1)
    default:
        return 0
    }
}
"""
    result = _extract_one(tmp_path, source)
    assert result.get("parse_errors") is None
    labels = _labels(result)
    # Real declaration modifiers must keep parsing so types and methods
    # survive. (prefix operator symbols themselves are not emitted as
    # nodes; that is unchanged pre-existing behaviour.)
    assert "Base" in labels
    assert "Item" in labels
    assert ".plus()" in labels
    assert "f()" in labels


def test_rewrite_is_refused_when_another_syntax_error_remains(tmp_path: Path) -> None:
    # Issue #5006 exception: a file that still cannot parse after the wrap
    # keeps today's behaviour (parse_errors stay, no guessed tree).
    source = """let prefix = "x"
func f(kind: Int) -> String {
    switch kind {
    case 0:
        return prefix + "a"
    default:
        return "z"
    }
    this is not valid swift @@@
}
"""
    result = _extract_one(tmp_path, source)
    assert result.get("parse_errors") is not None


def test_clean_swift_file_is_parsed_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A file that already parses must not pay a second tree-sitter parse
    # just to decide that the normalizer has nothing to do.
    from tree_sitter import Parser

    calls = {"n": 0}
    original = Parser.parse

    def wrapped(self, *args, **kwargs):
        calls["n"] += 1
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Parser, "parse", wrapped)
    source = """let prefix = "x"
func f() -> String {
    return prefix + "a"
}
"""
    result = _extract_one(tmp_path, source)
    assert result.get("parse_errors") is None
    assert "f()" in _labels(result)
    assert calls["n"] == 1


def test_rewritten_switch_file_is_not_parsed_a_third_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tree_sitter import Parser

    calls = {"n": 0}
    original = Parser.parse

    def wrapped(self, *args, **kwargs):
        calls["n"] += 1
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Parser, "parse", wrapped)
    result = _extract_one(tmp_path, _switch_source("prefix", 'return prefix + "a"'))
    assert result.get("parse_errors") is None
    # One parse of the original (errors), one parse of the rewrite (clean);
    # the clean tree is reused by the extractor.
    assert calls["n"] == 2


def test_non_switch_parse_error_with_modifier_ident_is_not_rewritten(tmp_path: Path) -> None:
    # `prefix` under an ERROR node outside any switch must not be wrapped,
    # even when wrapping would make this particular file parse cleanly.
    source = """let prefix = "x"
func f() {
    foo(
        return prefix + "a"
    )
}
"""
    result = _extract_one(tmp_path, source)
    assert result.get("parse_errors") is not None


def test_ranges_ignore_modifier_outside_switch_when_file_also_has_switch() -> None:
    from tree_sitter import Language, Parser
    import tree_sitter_swift as ts_swift

    source = """let prefix = "x"
func f(kind: Int) -> String {
    switch kind {
    case 0:
        return prefix + "a"
    default:
        return "z"
    }
}
func g() {
    foo(
        return prefix + "a"
    )
}
"""
    raw = source.encode("utf-8")
    tree = Parser(Language(ts_swift.language())).parse(raw)
    spans = _swift_switch_modifier_ranges(tree.root_node, raw)
    texts = [raw[s:e].decode("utf-8") for s, e in spans]
    assert texts == ["prefix"]
    needle = 'return prefix + "a"'
    switch_prefix = source.find(needle)
    non_switch_prefix = source.find(needle, switch_prefix + 1)
    assert len(spans) == 1
    assert spans[0][0] == switch_prefix + len("return ")
    assert non_switch_prefix != -1
    assert not (spans[0][0] <= non_switch_prefix < spans[0][1])
