"""Kotlin explicit backing fields must not cost a file its symbols.

The bundled tree-sitter-kotlin grammar (1.1.0) predates explicit backing
fields (Kotlin 2.2, KEEP-278). A property written as

    val state: StateFlow<S>
        field = MutableStateFlow(S())

collapsed into an ERROR region that swallowed the rest of the file — a
real 1482-line ViewModel contributed 11 symbols, and every lookup after
the fact presented the truncated result as the whole file.

`_normalize_kotlin_explicit_backing_fields` blanks the `field` keyword
(spaces, so positions survive) on lines inside ERROR regions only, and
keeps the rewrite solely when the whole file then parses cleanly — the
fail-closed contract of the Swift rewrite (#3376). The `field`
assignments inside custom accessors parse fine under the old grammar and
are never touched.
"""
from graphify.extract import _normalize_kotlin_explicit_backing_fields, extract

BACKING_FIELD = b"""\
package demo

class Counter {
    val count: Int
        field = 0

    fun bump(): Int = 1
}
"""

SETTER_FIELD = b"""\
package demo

class Box {
    var value: Int = 0
        set(v) {
            field = v
        }

    fun read(): Int = value
}
"""

BROKEN = b"""\
package demo

class Broken {
    fun oops( {
}
"""


def test_backing_field_file_parses_clean_after_rewrite():
    prepared = _normalize_kotlin_explicit_backing_fields(BACKING_FIELD)
    assert prepared is not None
    source, tree = prepared
    assert source != BACKING_FIELD
    assert not tree.root_node.has_error
    # Positions survive: same line count, and `field` is blanked in place.
    assert source.count(b"\n") == BACKING_FIELD.count(b"\n")
    assert b"field" not in source.split(b"\n")[4]


def test_setter_field_is_left_untouched():
    """`field = v` inside a custom setter is classic Kotlin the grammar
    knows; the file parses clean, so nothing is rewritten."""
    prepared = _normalize_kotlin_explicit_backing_fields(SETTER_FIELD)
    assert prepared is not None
    source, tree = prepared
    assert source == SETTER_FIELD
    assert not tree.root_node.has_error


def test_broken_file_without_backing_fields_is_left_untouched():
    prepared = _normalize_kotlin_explicit_backing_fields(BROKEN)
    assert prepared is not None
    source, tree = prepared
    assert source == BROKEN
    assert tree.root_node.has_error


def test_extraction_recovers_symbols_after_a_backing_field(tmp_path):
    f = tmp_path / "Counter.kt"
    f.write_bytes(BACKING_FIELD)
    result = extract([f], root=tmp_path)
    labels = {n.get("label") for n in result["nodes"]}
    # Method labels carry the leading dot + parens (`.bump()`).
    assert ".bump()" in labels, f"symbols after the backing field were lost: {labels}"
    file_node = next(n for n in result["nodes"] if n.get("label") == "Counter.kt")
    assert "partial_extraction" not in file_node
