"""#6389: calls between Oracle packages, procedures, functions and triggers."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("tree_sitter_sql")

from graphify.build import build_from_json  # noqa: E402
from graphify.detect import FileType, classify_file  # noqa: E402
from graphify.extract import _get_extractor, extract  # noqa: E402
from graphify.extractors.plsql import PLSQL_SUFFIXES  # noqa: E402
from graphify.extractors.sql import extract_sql  # noqa: E402
from graphify.rcfile import set_language_overrides  # noqa: E402

LOG_SPEC = "CREATE OR REPLACE PACKAGE log_util AS\n  PROCEDURE info(m VARCHAR2);\n  FUNCTION lvl RETURN NUMBER;\nEND;\n/\n"
LOG_BODY = (
    "CREATE OR REPLACE PACKAGE BODY log_util AS\n"
    "  PROCEDURE info(m VARCHAR2) IS BEGIN INSERT INTO logs (m) VALUES (m); END;\n"
    "  FUNCTION lvl RETURN NUMBER IS BEGIN RETURN 1; END;\n"
    "END;\n/\n"
)
AUDIT = "CREATE OR REPLACE PROCEDURE audit_run(p NUMBER) IS\nBEGIN\n  Log_Util.INFO('x');\nEND;\n/\n"


@pytest.fixture(autouse=True)
def _no_leftover_language_overrides():
    """extract() leaves a project's .graphifyrc mapping active for the process."""
    yield
    set_language_overrides(None)


def _write(root: Path, files: dict[str, str]) -> list[Path]:
    paths = []
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        paths.append(path)
    return paths


def _edges(result: dict, *relations: str) -> list[tuple[str, str, str, str]]:
    node = {n["id"]: n for n in result["nodes"]}
    return sorted(
        (node[e["source"]]["label"], node[e["target"]]["label"],
         node[e["target"]]["source_file"], e["source_location"])
        for e in result["edges"] if e["relation"] in relations
    )


def _calls(tmp_path: Path, files: dict[str, str]) -> list[tuple[str, str, str, str]]:
    return _edges(extract(_write(tmp_path, files), root=tmp_path, cache_root=tmp_path), "calls")


def _member(body: str, *, declare: str = "", level: str = "") -> str:
    """A package whose `go` procedure holds ``body`` (on line 4 with no level text)."""
    return (f"CREATE PACKAGE BODY app AS {level}\n  PROCEDURE go(p_id NUMBER) IS {declare}\n"
            f"  BEGIN\n    {body}\n  END go;\nEND app;\n/\n")


def test_calls_follow_the_flow_across_files(tmp_path):
    files = {
        "log_util.pks": LOG_SPEC,
        "log_util.pkb": LOG_BODY,
        "audit_run.prc": AUDIT,
        "app.sql": _member("audit_run(p_id); helper;", level="PROCEDURE helper IS BEGIN NULL; END;"),
        "trg.trg": (
            "CREATE OR REPLACE TRIGGER trg_pay BEFORE INSERT ON pay FOR EACH ROW\nBEGIN\n"
            "  audit_run(:new.id);\n  INSERT INTO pay_hist (id) VALUES (:new.id);\nEND;\n/\n"
            "BEGIN\n  log_util.info('not the trigger');\nEND;\n/\n"
        ),
    }
    paths = _write(tmp_path, files)
    result = extract(paths, root=tmp_path, cache_root=tmp_path)
    expected = [
        ("app.go()", "app.helper()", "app.sql", "L4"),
        ("app.go()", "audit_run()", "audit_run.prc", "L4"),
        # The body's definition, not the spec's declaration.
        ("audit_run()", "log_util.info()", "log_util.pkb", "L3"),
        ("trg_pay", "audit_run()", "audit_run.prc", "L3"),
    ]
    assert _edges(result, "calls") == expected
    assert {e["confidence"] for e in result["edges"] if e["relation"] == "calls"} == {"EXTRACTED", "INFERRED"}
    assert _edges(result, "implements") == [("log_util", "log_util", "log_util.pks", "L1")]
    assert ("trg_pay", "pay_hist", "", "L4") in _edges(result, "writes_to")
    assert _edges(extract(paths[::-1], root=tmp_path, cache_root=tmp_path), "calls") == expected

    graph = build_from_json(result)
    assert sum(d["relation"] == "calls" for _, _, d in graph.edges(data=True)) == len(expected)


@pytest.mark.parametrize("body", [
    "log_util.info('x');",
    "IF p_id = 1 THEN log_util.info(p_id); END IF;",
    'IF p_id = 1 THEN NULL; ELSE "LOG_UTIL" . info; END IF;',
    "p_id := 1 + log_util.lvl;",
    "SELECT log_util.lvl() INTO p_id FROM dual;",
    "INSERT INTO t (id) VALUES (log_util.lvl);",
    "p_id := nvl(p_id, log_util.lvl);",
    "FOR r IN (SELECT 1 FROM a x, b y) LOOP log_util.info(r.id); END LOOP;",
    "app_owner.log_util.info('x');",
    # A keyword before `log_util` does not make it a table alias.
    "SELECT p_id, CASE log_util.lvl(1) WHEN 1 THEN 2 END INTO p_id FROM dual;",
    "EXECUTE IMMEDIATE p_sql USING IN log_util.lvl;",
])
def test_call_forms(tmp_path, body):
    calls = _calls(tmp_path, {"app.sql": _member(body), "log.pkb": LOG_BODY})
    assert [c[1:] for c in calls] == [
        ("log_util.lvl()" if ".lvl" in body else "log_util.info()", "log.pkb", "L4")]


@pytest.mark.parametrize("kwargs", [
    {"body": "x := audit_run(1);", "declare": "audit_run t_tab;"},
    {"body": "x := audit_run(1);", "level": "audit_run t_tab;"},
    {"body": "FOR audit_run IN 1..2 LOOP x := audit_run(1); END LOOP;"},
    {"body": "audit_run(1);", "declare": "PROCEDURE audit_run(n NUMBER) IS BEGIN NULL; END;"},
    {"body": "OPEN audit_run(1);", "declare": "CURSOR audit_run(n NUMBER) IS SELECT 1 FROM dual;"},
    {"body": "INSERT INTO audit_run (id) VALUES (1);"},
    {"body": "x := audit_run;"},
    {"body": "audit_run@remote_db(1);"},
    {"body": "x := y.audit_run(1);"},
    {"body": "x := log_util.lvl;", "declare": "log_util t_rec;"},
    {"body": "SELECT log_util.lvl INTO x FROM levels log_util;"},
    {"body": "LOOP NULL; END LOOP audit_run;"},
    {"body": "x := 'audit_run(1)'; -- audit_run(1);"},
    {"body": "EXECUTE IMMEDIATE q'[begin don't(1); audit_run(1); end;]';"},
    {"body": "EXECUTE IMMEDIATE 'BEGIN\n  p(''x'');\n  audit_run(1);\nEND;';"},
], ids=["local", "package-variable", "loop-variable", "nested-routine", "cursor", "table", "bare-name",
        "dblink", "unknown-qualifier", "record", "table-alias", "loop-label", "string-and-comment", "q-quote",
        "multi-line-string"])
def test_a_name_that_is_not_the_routine_makes_no_call(tmp_path, kwargs):
    files = {"app.sql": _member(**kwargs), "audit.prc": AUDIT, "log.pkb": LOG_BODY}
    assert [c for c in _calls(tmp_path, files) if c[0] == "app.go()"] == []


@pytest.mark.parametrize("comment", [
    "-- Recalculate the totals for every open invoice before the accounting period is closed",
    "/* Recalculate the totals for every open invoice\n       before the accounting period is closed,\n"
    "       then report them. */",
], ids=["line", "block"])
def test_a_long_comment_does_not_hide_what_precedes_it(tmp_path, comment):
    files = {"app.sql": _member(f"p_id := 1;\n    {comment}\n    helper;",
                                level="PROCEDURE helper IS BEGIN NULL; END;")}
    assert [c[:2] for c in _calls(tmp_path, files)] == [("app.go()", "app.helper()")]
    # The word before the comment still marks a name that is not called.
    files = {"app.sql": _member(f"OPEN\n    {comment}\n    audit_run(1);"), "audit.prc": AUDIT}
    assert _calls(tmp_path, files) == []


# Without the `/` line only the IS says that p.sql is PL/SQL.
@pytest.mark.parametrize("end", ["", "/\n"], ids=["is-only", "slash"])
def test_multi_line_dynamic_sql_does_not_end_the_body(tmp_path, end):
    calls = _calls(tmp_path, {"log.pkb": LOG_BODY, "p.sql": (
        "CREATE PROCEDURE p IS\nBEGIN\n  EXECUTE IMMEDIATE 'BEGIN\n    log_util.info(1);\n  END;\n  END;';\n"
        f"  log_util.info(2);\nEND;\n{end}")})
    assert calls == [("p()", "log_util.info()", "log.pkb", "L7")]


@pytest.mark.parametrize("line", [
    "prompt || 'BEGIN", "rem = 'BEGIN", "pro VARCHAR2(99) := 'BEGIN", "remark , 'BEGIN", "prompt := 'BEGIN"])
def test_a_variable_named_like_a_sqlplus_command_can_precede_a_multi_line_string(tmp_path, line):
    calls = _calls(tmp_path, {"log.pkb": LOG_BODY, "app.sql": _member(
        f"x := y ||\n    {line}\n    log_util.info(1);\n  END;';\n    log_util.info(2);")})
    assert calls == [("app.go()", "log_util.info()", "log.pkb", "L8")]


@pytest.mark.parametrize("before", [
    "PROMPT Creating Bob's package\n", "PROMPT *** Bob's package ***\n", "REM - Bob's package\n",
    "BEGIN x := 'oops; END;\n/\n",
], ids=["prompt", "prompt-banner", "rem-dash", "unclosed"])
def test_a_stray_quote_does_not_swallow_the_code_below(tmp_path, before):
    calls = _calls(tmp_path, {"log.pkb": LOG_BODY, "app.sql": before + _member("log_util.info('x');")})
    assert [c[:3] for c in calls] == [("app.go()", "log_util.info()", "log.pkb")]


@pytest.mark.parametrize("line", [
    "PROMPT a || 'b", "PROMPT Loading, 'app", "REM x = 'y", "remark (' a", "PROMPT begin => 'x"])
@pytest.mark.parametrize("before", [
    "", "CREATE TABLE t (id NUMBER);\n", "BEGIN NULL; END;\n/\n"], ids=["first", "after-sql", "after-block"])
def test_an_operator_before_a_quote_in_sqlplus_text_opens_no_string(tmp_path, before, line):
    calls = _calls(tmp_path, {"log.pkb": LOG_BODY, "app.sql": f"{before}{line}\n" + _member("log_util.info('x');")})
    assert [c[:3] for c in calls] == [("app.go()", "log_util.info()", "log.pkb")]


def test_a_column_named_like_a_sqlplus_command_can_take_a_multi_line_string(tmp_path):
    calls = _calls(tmp_path, {"log.pkb": LOG_BODY, "app.sql": (
        "UPDATE t SET\n  rem = 'one\ntwo';\n" + _member("log_util.info('x');"))})
    assert [c[:3] for c in calls] == [("app.go()", "log_util.info()", "log.pkb")]


@pytest.mark.parametrize("name", ["emp.plsql", "emp.PLS", "emp.tab"])
def test_a_table_in_an_oracle_file_binds_reads_from_other_files(tmp_path, name):
    _write(tmp_path, {".graphifyrc": "language.tab=plsql\n"})
    result = extract(_write(tmp_path, {
        name: "CREATE TABLE hr.emp (id NUMBER);\n",
        "v.sql": "CREATE VIEW hr.v AS SELECT id FROM hr.emp;\n",
    }), root=tmp_path, cache_root=tmp_path)
    assert _edges(result, "reads_from") == [("hr.v", "hr.emp", name, "L1")]


def test_text_after_a_q_quote_is_still_read(tmp_path):
    path, = _write(tmp_path, {"app.sql": _member("run(q'{it's}'); DELETE FROM t_after;")})
    assert ("app.go()", "t_after", "", "L4") in _edges(extract_sql(path), "writes_to")


def test_ambiguous_names_stay_unbound_unless_scope_decides(tmp_path):
    def proc(schema: str, body: str = "NULL;") -> str:
        return f"CREATE PROCEDURE {schema}notify IS\nBEGIN\n  {body}\nEND;\n/\n"

    calls = _calls(tmp_path, {
        "hr.prc": proc("hr."),
        "fin.prc": proc("fin."),
        "none.prc": "CREATE PROCEDURE c_none IS\nBEGIN\n  notify;\nEND;\n/\n",
        "same.prc": "CREATE PROCEDURE hr.c_same IS\nBEGIN\n  notify;\nEND;\n/\n",
        "named.prc": "CREATE PROCEDURE hr.c_named IS\nBEGIN\n  fin.notify;\nEND;\n/\n",
        # A package member hides the standalone routines of the same name.
        "own.pkb": _member("notify;", level="PROCEDURE notify IS BEGIN NULL; END;"),
        # `dbms_x` is no known schema, so this is not a call to `solo`.
        "solo.prc": "CREATE PROCEDURE solo IS\nBEGIN\n  NULL;\nEND;\n/\n",
        "sys.prc": "CREATE PROCEDURE c_sys IS\nBEGIN\n  dbms_x.solo(1);\nEND;\n/\n",
    })
    assert [c[:3] for c in calls] == [
        ("app.go()", "app.notify()", "own.pkb"),
        ("hr.c_named()", "fin.notify()", "fin.prc"),
        ("hr.c_same()", "hr.notify()", "hr.prc"),
    ]


def test_a_schema_qualified_call_needs_a_routine_declared_in_that_schema(tmp_path):
    files = {
        "other.prc": "CREATE PROCEDURE hr.other IS\nBEGIN\n  NULL;\nEND;\n/\n",
        "fn.prc": "CREATE PROCEDURE fn IS\nBEGIN\n  NULL;\nEND;\n/\n",
        "c.prc": "CREATE PROCEDURE c IS\nBEGIN\n  hr.fn;\nEND;\n/\n",
    }
    assert _calls(tmp_path, files) == []
    files["hr_fn.prc"] = "CREATE PROCEDURE hr.fn IS\nBEGIN\n  NULL;\nEND;\n/\n"
    assert _calls(tmp_path, files) == [("c()", "hr.fn()", "hr_fn.prc", "L3")]


def test_a_dot_inside_a_quoted_schema_is_part_of_its_name(tmp_path):
    files = _write(tmp_path, {
        "a.pks": 'CREATE PACKAGE "hr.eu".a AS\n  PROCEDURE f(n NUMBER);\nEND;\n/\n',
        "a.pkb": 'CREATE PACKAGE BODY "hr.eu".a AS\n  PROCEDURE f(n NUMBER) IS BEGIN NULL; END;\nEND;\n/\n',
        "s.prc": 'CREATE PROCEDURE "hr.eu".s IS\nBEGIN\n  NULL;\nEND;\n/\n',
        "c.prc": 'CREATE PROCEDURE c IS\nBEGIN\n  "hr.eu".a.f(1);\n  "HR.EU" . s;\nEND;\n/\n',
    })
    result = extract(files, root=tmp_path, cache_root=tmp_path)
    assert [(c[2], c[3]) for c in _edges(result, "calls")] == [("a.pkb", "L3"), ("s.prc", "L4")]
    assert [e[2] for e in _edges(result, "implements")] == ["a.pks"]


def test_a_keyword_after_a_comma_does_not_hide_later_calls(tmp_path):
    body = "ok := both(p_id, NOT log_util.lvl(1));\n    log_util.info('x');"
    calls = _calls(tmp_path, {"app.sql": _member(body), "log.pkb": LOG_BODY})
    assert [(c[1], c[3]) for c in calls] == [("log_util.info()", "L5"), ("log_util.lvl()", "L4")]


@pytest.mark.parametrize("schema, expected", [
    ("hr.", [("hr.c()", "hr.a.f()", "hr.pks")]), ("ops.", []), ("", [])])
def test_a_body_in_another_schema_does_not_replace_a_spec(tmp_path, schema, expected):
    calls = _calls(tmp_path, {
        "hr.pks": "CREATE PACKAGE hr.a AS\n  PROCEDURE f(n NUMBER);\nEND;\n/\n",
        "fin.pkb": "CREATE PACKAGE BODY fin.a AS\n  PROCEDURE f(n NUMBER) IS BEGIN NULL; END;\nEND;\n/\n",
        "c.prc": f"CREATE PROCEDURE {schema}c IS\nBEGIN\n  a.f(1);\nEND;\n/\n",
    })
    assert [c[:3] for c in calls] == expected


def test_the_callers_schema_wins_over_its_file(tmp_path):
    calls = _calls(tmp_path, {
        "hr.prc": "CREATE PROCEDURE hr.notify IS\nBEGIN\n  NULL;\nEND;\n/\n",
        "both.sql": ("CREATE PROCEDURE fin.notify IS\nBEGIN\n  NULL;\nEND;\n/\n"
                     "CREATE PROCEDURE hr.c IS\nBEGIN\n  notify;\nEND;\n/\n"),
    })
    assert [c[:3] for c in calls] == [("hr.c()", "hr.notify()", "hr.prc")]


def test_an_oracle_trigger_is_recognised_without_a_slash_line(tmp_path):
    files = {"audit.prc": AUDIT, "trg.sql": (
        "CREATE OR REPLACE TRIGGER trg_pay AFTER INSERT ON pay FOR EACH ROW\nDECLARE\n"
        "  PROCEDURE note IS BEGIN NULL; END;\nBEGIN\n  EXECUTE IMMEDIATE 'BEGIN\n    NULL;\n  END;';\n"
        "  audit_run(:new.id);\n  INSERT INTO pay_hist (id) VALUES (:new.id);\nEND;\n"
        "INSERT INTO after_trigger (id) VALUES (1);\n")}
    result = extract(_write(tmp_path, files), root=tmp_path, cache_root=tmp_path)
    assert [c for c in _edges(result, "calls") if c[0] == "trg_pay"] == [
        ("trg_pay", "audit_run()", "audit.prc", "L8")]
    assert [w[1:] for w in _edges(result, "writes_to") if w[0] == "trg_pay"] == [("pay_hist", "", "L9")]


def test_compound_trigger(tmp_path):
    def trigger(first: str) -> str:
        return (f"CREATE OR REPLACE TRIGGER trg_pay FOR INSERT ON pay COMPOUND TRIGGER\n  {first} t_tab;\n"
                "  x NUMBER;\n  BEFORE STATEMENT IS\n  BEGIN\n    x := 0;\n  END BEFORE STATEMENT;\n"
                "  AFTER EACH ROW IS\n  BEGIN\n    x := audit_run(1);\n  END AFTER EACH ROW;\nEND trg_pay;\n")

    files = {"audit.prc": AUDIT, "trg.sql": trigger("ids")}
    assert _calls(tmp_path, files) == [("trg_pay", "audit_run()", "audit.prc", "L10")]
    # As the first variable, `audit_run(1)` indexes a collection.
    files["trg.sql"] = trigger("audit_run")
    assert _calls(tmp_path, files) == []


def test_graphifyrc_makes_an_as_routine_in_a_sql_file_plsql(tmp_path):
    paths = _write(tmp_path, {"log.pkb": LOG_BODY, "p.sql": (
        "CREATE OR REPLACE PROCEDURE p AS\n  v NUMBER;\nBEGIN\n  SELECT id INTO v FROM emp;\n"
        "  log_util.info(v);\nEND;\n")})
    # T-SQL opens a body with AS too, so the file alone does not say PL/SQL.
    assert _edges(extract(paths, root=tmp_path, cache_root=tmp_path), "calls") == []
    _write(tmp_path, {".graphifyrc": "language.sql=plsql\n"})
    result = extract(paths, root=tmp_path, cache_root=tmp_path)
    assert _edges(result, "calls") == [("p()", "log_util.info()", "log.pkb", "L5")]
    assert [w for w in _edges(result, "writes_to") if w[0] == "p()"] == []


def test_select_into_in_a_standalone_routine_is_not_a_write(tmp_path):
    path, = _write(tmp_path, {
        "p.sql": "CREATE PROCEDURE p IS\n  n NUMBER;\nBEGIN\n  SELECT COUNT(*) INTO n FROM emp;\nEND;\n/\n"})
    result = extract_sql(path)
    assert _edges(result, "writes_to") == []
    assert _edges(result, "reads_from") == [("p()", "emp", "", "L4")]


def test_other_sql_dialects_record_no_plsql_calls(tmp_path):
    tsql, trigger, mysql = _write(tmp_path, {
        "t.sql": "CREATE PROCEDURE dbo.a AS\nBEGIN\n  SELECT dbo.f(1) INTO dbo.copy FROM dbo.t;\nEND\nGO\n",
        "g.sql": "CREATE TRIGGER g AFTER INSERT ON t FOR EACH ROW\nBEGIN\n  CALL b(NEW.id);\nEND;\n",
        "m.sql": "CREATE PROCEDURE a(x INT)\nBEGIN\n  IF x IS NULL THEN CALL b(1); END IF;\nEND;\n",
    })
    assert [extract_sql(path)["raw_calls"] for path in (tsql, trigger, mysql)] == [[], [], []]
    assert _edges(extract_sql(tsql), "writes_to") == [("dbo.a()", "dbo.copy", "", "L3")]


@pytest.mark.parametrize("suffix", sorted(PLSQL_SUFFIXES))
def test_oracle_extensions_are_sql(suffix):
    for name in (f"x{suffix}", f"X{suffix.upper()}"):
        assert classify_file(Path(name)) == FileType.CODE
        assert _get_extractor(Path(name)) is extract_sql


def _update(project: Path) -> set[tuple[str, str, str]]:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("GRAPHIFY_") and not k.endswith("_API_KEY")}
    done = subprocess.run([sys.executable, "-m", "graphify", "update", "."],
                          cwd=project, capture_output=True, text=True, env=env)
    assert done.returncode == 0, done.stderr
    graph = json.loads((project / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    return {(e["source"], e["target"], e["relation"]) for e in graph.get("links", graph.get("edges", []))}


def test_incremental_update_matches_a_full_build(tmp_path):
    # `.bdy` is an extension only this project's .graphifyrc makes PL/SQL.
    files = {".graphifyrc": "language.bdy=plsql\n",
             "db/log_util.pks": LOG_SPEC, "db/log_util.pkb": LOG_BODY, "db/audit_run.prc": AUDIT,
             "db/app.bdy": _member("NULL;")}
    work = tmp_path / "work"
    _write(work, files)
    _update(work)

    def full(name: str) -> set[tuple[str, str, str]]:
        _write(tmp_path / name, files)
        return _update(tmp_path / name)

    # A changed caller binds to unchanged callees.
    files["db/app.bdy"] = _member("audit_run(1); log_util.info('x');")
    _write(work, files)
    edited = _update(work)
    assert sum(relation == "calls" for _, _, relation in edited) == 3
    assert edited == full("edited")

    # With the body gone, unchanged callers fall back to the spec's declaration.
    (work / "db/log_util.pkb").unlink()
    del files["db/log_util.pkb"]
    deleted = _update(work)
    assert sum(relation == "calls" for _, _, relation in deleted) == 3
    assert deleted == full("deleted")
