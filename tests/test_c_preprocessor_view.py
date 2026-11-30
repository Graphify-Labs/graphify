"""tree-sitter-c parses preprocessor lines inline (#5648)."""
from pathlib import Path

import pytest

from graphify.extract import extract_c

ISSUE_CASES = {
    "bitfields": "struct Bits {\n    unsigned value : 1;\n    unsigned : 1;\n    unsigned int : 0;\n};\nint after(void) { return 1; }\n",
    "define_in_enum": "enum Mode {\n    A = 0,\n#define FLAG 1\n    B = 128\n};\nint after(void) { return 1; }\n",
    "enum_leading_comma": "enum M {\n    OFF = 0\n#ifdef FEATURE\n    , ON = 1\n#endif\n};\nint after(void) { return 1; }\n",
    "initializers": "int a[] = {1\n#ifdef FEATURE\n    , 2\n#endif\n};\nint b[] = {1,\n#ifdef FEATURE\n    2,\n#endif\n    3};\nint after(void) { return 1; }\n",
    "else_if": "void g(int x) {\n    if (x == 0) {}\n#ifdef FEATURE\n    else if (x == 1) {}\n#endif\n    else { after(); }\n}\nint after(void) { return 1; }\n",
    "if_header": "void h(int x) {\n#ifdef FEATURE\n    if (x)\n#endif\n    { after(); }\n}\nint after(void) { return 1; }\n",
}


@pytest.mark.parametrize("name", sorted(ISSUE_CASES))
def test_issue_patterns_parse_without_errors(tmp_path: Path, name: str) -> None:
    p = tmp_path / f"{name}.c"
    p.write_text(ISSUE_CASES[name])
    result = extract_c(p)
    assert not result.get("parse_errors")
    assert "after()" in {n["label"] for n in result["nodes"]}


def test_conditional_parameter_list_keeps_function_and_call(tmp_path: Path) -> None:
    p = tmp_path / "params.c"
    p.write_text(
        "void f(\n#ifdef FEATURE\n    int x\n#else\n    void\n#endif\n) { helper(); }\n"
        "int helper(void) { return 1; }\n"
    )
    result = extract_c(p)
    by_label = {n["label"]: n for n in result["nodes"]}
    assert "f()" in by_label
    assert by_label["f()"]["source_location"] == "L1"
    assert any(
        e["relation"] == "calls"
        and e["source"] == by_label["f()"]["id"]
        and e["target"] == by_label["helper()"]["id"]
        for e in result["edges"]
    )


def test_view_never_drops_a_symbol_from_a_later_branch(tmp_path: Path) -> None:
    p = tmp_path / "else_only.c"
    p.write_text(
        "void f(\n#ifdef A\n int x\n#else\n void\n#endif\n) {}\n"
        "#ifdef B\nint only_if(void) { return 1; }\n#else\n"
        "int only_else(void) { return 2; }\n#endif\n"
    )
    labels = {n["label"] for n in extract_c(p)["nodes"]}
    assert "only_else()" in labels


def test_includes_and_clean_files_untouched(tmp_path: Path) -> None:
    p = tmp_path / "clean.c"
    p.write_text('#include "dep.h"\n#ifdef X\nint a(void) { return 1; }\n#endif\n')
    result = extract_c(p)
    assert not result.get("parse_errors")
    assert any(e["relation"] in ("imports", "imports_from") for e in result["edges"])
    assert "a()" in {n["label"] for n in result["nodes"]}
