"""#5170: a PL/SQL routine body yields `calls` edges to the routines it invokes."""
from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("tree_sitter_sql")

from graphify.extractors.sql import extract_sql  # noqa: E402

SRC = (
    "CREATE OR REPLACE PACKAGE BODY pkg_demo IS\n"
    "  FUNCTION f(x NUMBER) RETURN NUMBER IS\n"
    "  BEGIN\n"
    "    RETURN x + 1;\n"
    "  END f;\n"
    "  PROCEDURE helper IS BEGIN NULL; END helper;\n"
    "  PROCEDURE p IS\n"
    "    v NUMBER;\n"
    "  BEGIN\n"
    "    v := f(1);\n"
    "    helper;\n"
    "    v := hr.g@remote_db(2);\n"
    "    v := other_pkg.h(3);\n"
    "    dbms_output.put_line('x');\n"
    "    v := NVL(v, 0);\n"
    "    INSERT INTO hr.emp_copy(a) SELECT a FROM hr.emp;\n"
    "    EXECUTE IMMEDIATE 'select 1';\n"
    "    EXEC audit_pkg.log_it;\n"
    "  END p;\n"
    "END pkg_demo;\n/\n"
    "CREATE OR REPLACE PROCEDURE top_p IS\n"
    "BEGIN\n"
    "  pkg_demo.p;\n"
    "  top_p(1);\n"
    "END;\n/\n"
)


def _calls(tmp_path: Path, src: str = SRC) -> set[tuple[str, str]]:
    path = tmp_path / "calls.sql"
    path.write_text(src, encoding="utf-8")
    result = extract_sql(path)
    label = {n["id"]: n["label"] for n in result["nodes"]}
    calls = [e for e in result["edges"] if e["relation"] == "calls"]
    assert all(e["confidence"] == "INFERRED" for e in calls)  # name-based, never extracted fact
    return {(label[e["source"]], label[e["target"]]) for e in calls}


def test_calls_edges(tmp_path: Path) -> None:
    assert _calls(tmp_path) == {
        ("pkg_demo.p()", "pkg_demo.f()"),          # a sibling by bare name
        ("pkg_demo.p()", "pkg_demo.helper()"),     # a bare `name;` statement
        ("pkg_demo.p()", "hr.g@remote_db()"),      # a remote call stays remote
        ("pkg_demo.p()", "other_pkg.h()"),         # qualified, defined elsewhere: stub
        ("pkg_demo.p()", "audit_pkg.log_it()"),    # EXEC name
        ("top_p()", "pkg_demo.p()"),               # standalone routine -> package member
    }


def test_no_false_calls(tmp_path: Path) -> None:
    targets = {t for _s, t in _calls(tmp_path)}
    # built-ins, Oracle-supplied packages, INSERT column lists, EXECUTE IMMEDIATE, recursion
    assert targets.isdisjoint({"NVL()", "dbms_output.put_line()", "hr.emp_copy()", "IMMEDIATE()", "top_p()"})


def test_routine_stub_does_not_collide_with_table(tmp_path: Path) -> None:
    src = (
        "CREATE OR REPLACE PROCEDURE p IS\nBEGIN\n"
        "  INSERT INTO hr.thing SELECT 1 FROM dual;\n"
        "  hr.thing(1);\n"
        "END;\n/\n"
    )
    path = tmp_path / "c.sql"
    path.write_text(src, encoding="utf-8")
    labels = [n["label"] for n in extract_sql(path)["nodes"]]
    assert "hr.thing" in labels and "hr.thing()" in labels


@pytest.mark.parametrize("gap", ["\n" + " " * 24, " /* a comment longer than twenty characters */ "])
def test_insert_target_far_from_into_is_not_a_call(tmp_path: Path, gap: str) -> None:
    src = (
        "CREATE OR REPLACE PROCEDURE p IS\nBEGIN\n"
        f"  INSERT INTO{gap}hr.emp_copy(a) VALUES (1);\n"
        "  other_pkg.h(1);\n"
        "END;\n/\n"
    )
    assert _calls(tmp_path, src) == {("p()", "other_pkg.h()")}


def test_calls_edges_in_a_cleanly_parsed_file(tmp_path: Path) -> None:
    import tree_sitter
    import tree_sitter_sql

    src = (
        # non-ASCII first: tree offsets are bytes, the masked text is indexed by character
        "SELECT 'оплата';\n"
        "CREATE FUNCTION callee() RETURNS int LANGUAGE sql AS $$ SELECT 1 $$;\n"
        "CREATE FUNCTION caller() RETURNS int LANGUAGE sql AS $$ SELECT callee() + billing.fee() $$;\n"
        "CREATE FUNCTION outer_fn() RETURNS int LANGUAGE sql AS $$ SELECT caller() $$;\n"
        "SELECT billing.seed();\n"  # after the last body: belongs to no routine
    )
    parser = tree_sitter.Parser(tree_sitter.Language(tree_sitter_sql.language()))
    assert not parser.parse(src.encode()).root_node.has_error
    assert _calls(tmp_path, src) == {
        ("caller()", "callee()"),
        ("caller()", "billing.fee()"),
        ("outer_fn()", "caller()"),
    }


def _calls_from_body(tmp_path: Path, body: str) -> set[tuple[str, str]]:
    src = (
        "CREATE OR REPLACE PROCEDURE total IS\nBEGIN\n  NULL;\nEND;\n/\n"
        f"CREATE OR REPLACE PROCEDURE p IS\n{body}\nEND;\n/\n"
    )
    return _calls(tmp_path, src)


@pytest.mark.parametrize("body", [
    "BEGIN\n  RETURN total;",
    "BEGIN\n  OPEN total;",
    "BEGIN\n  GOTO total;",
    "BEGIN\n  v := total;",
    "  PROCEDURE" + " " * 30 + "total(x NUMBER);\nBEGIN\n  NULL;",
    "  PROCEDURE\n" + " " * 24 + "total(x NUMBER);\nBEGIN\n  NULL;",
])
def test_routine_name_outside_a_call_is_not_a_call(tmp_path: Path, body: str) -> None:
    assert _calls_from_body(tmp_path, body) == set()


@pytest.mark.parametrize("body", [
    "BEGIN\n  total;",
    "BEGIN\n  NULL; total;",
    "BEGIN\n  IF 1 = 1 THEN total; END IF;",
    "BEGIN\n  IF 1 = 1 THEN NULL; ELSE total; END IF;",
    "BEGIN\n  LOOP total; END LOOP;",
    "BEGIN\n  <<again>> total;",
])
def test_bare_name_at_statement_start_is_a_call(tmp_path: Path, body: str) -> None:
    assert _calls_from_body(tmp_path, body) == {("p()", "total()")}
