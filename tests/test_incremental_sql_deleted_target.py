"""Deleting the SQL file that defines a referenced table must match a full build.

SQL names a table another file defines only through a sourceless stub
(``users``), which the build binds to the definition (``schema_users_users``).
After the defining file is deleted, a full build extracts the referrer again
and keeps the stub with its ``references`` / ``reads_from`` / ``writes_to`` /
``triggers`` / ``indexes`` edge. An incremental run did not re-extract the
unchanged referrer, so its bound edge was pruned with the deleted table and the
stub never came back.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from graphify.watch import _invalidated_import_partners

# These exercise SQL cross-file references, which need the SQL grammar. Skip
# (rather than hard-fail) where tree_sitter_sql is absent (local/dev); CI pins
# tree-sitter-sql 0.3.11, where the fixtures below parse and the tests run.
pytest.importorskip("tree_sitter_sql")

_COMMANDS = {
    "update": ["update", "."],
    "extract": ["extract", ".", "--code-only", "--no-cluster"],
}


def _run(project: Path, command: str) -> None:
    # No ambient GRAPHIFY_* setting (GRAPHIFY_FORCE would turn the incremental
    # run into a full build) and no LLM credentials.
    env = {
        k: v for k, v in os.environ.items()
        if not k.startswith("GRAPHIFY_") and not k.endswith("_API_KEY")
    }
    env["GRAPHIFY_BACKEND"] = "none"
    result = subprocess.run(
        [sys.executable, "-m", "graphify", *_COMMANDS[command]],
        cwd=project, capture_output=True, text=True, env=env,
    )
    assert result.returncode == 0, result.stderr


def _graph(project: Path) -> dict:
    return json.loads((project / "graphify-out" / "graph.json").read_text(encoding="utf-8"))


def _shape(project: Path, command: str) -> tuple[set[str], set[tuple[str, str, str, str]]]:
    graph = _graph(project)
    edges = {
        (e["source"], e["target"], e["relation"], e.get("confidence", ""))
        for e in graph.get("links", graph.get("edges", []))
    }
    nodes = {n["id"] for n in graph["nodes"]}
    if command == "extract":
        # A repeated `graphify extract` keeps a sourceless stub nothing references
        # any more (#5726); that is not what these tests are about.
        linked = {end for s, t, _, _ in edges for end in (s, t)}
        nodes -= {
            n["id"] for n in graph["nodes"]
            if not n.get("source_file") and n["id"] not in linked
        }
    return nodes, edges


def _write(root: Path, files: "dict[str, str]") -> None:
    for rel, text in files.items():
        path = root.joinpath(*rel.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


_USERS = "CREATE TABLE users (id INT PRIMARY KEY);\n"
_ORDERS = "CREATE TABLE orders (id INT PRIMARY KEY, user_id INT REFERENCES users(id));\n"
_T = "CREATE TABLE t (id INT);\n"

# case -> (files, file to delete, its definition node, referrer node,
#          stub the referrer must keep, relation)
_CASES = {
    "fk-references": (
        {"schema/users.sql": _USERS, "schema/orders.sql": _ORDERS},
        "schema/users.sql", "schema_users_users", "schema_orders_orders", "users", "references",
    ),
    "view-reads-from": (
        {"t.sql": _T, "v.sql": "CREATE VIEW v AS SELECT id FROM t;\n"},
        "t.sql", "t_t", "v_v", "t", "reads_from",
    ),
    "procedure-writes-to": (
        {"t.sql": _T,
         "p.sql": "CREATE PROCEDURE p() LANGUAGE sql AS $$ INSERT INTO t (id) VALUES (1); $$;\n"},
        "t.sql", "t_t", "p_p", "t", "writes_to",
    ),
    "trigger-on-table": (
        {"t.sql": _T,
         "g.sql": "CREATE TRIGGER tg AFTER INSERT ON t FOR EACH ROW EXECUTE FUNCTION f();\n"},
        "t.sql", "t_t", "g_tg", "t", "triggers",
    ),
    "index-on-table": (
        {"t.sql": _T, "g.sql": "CREATE INDEX ix ON t (id);\n"},
        "t.sql", "t_t", "g_ix", "t", "indexes",
    ),
    "referrer-keeps-live-table": (
        {"schema/users.sql": _USERS,
         "schema/items.sql": "CREATE TABLE items (id INT PRIMARY KEY);\n",
         "schema/orders.sql": (
             "CREATE TABLE orders (id INT PRIMARY KEY, user_id INT REFERENCES users(id),"
             " item_id INT REFERENCES items(id));\n"
         )},
        "schema/users.sql", "schema_users_users", "schema_orders_orders", "users", "references",
    ),
}


@pytest.mark.parametrize("command", sorted(_COMMANDS))
@pytest.mark.parametrize("case", sorted(_CASES))
def test_deleting_a_referenced_sql_definition_matches_a_full_build(
    tmp_path: Path, case: str, command: str,
) -> None:
    files, gone, definition, referrer, stub, relation = _CASES[case]

    incremental = tmp_path / "incremental"
    _write(incremental, files)
    _run(incremental, command)
    # The fixtures parse, and the referrer is bound to the real definition.
    _, bound = _shape(incremental, command)
    assert (referrer, definition, relation, "EXTRACTED") in bound
    incremental.joinpath(*gone.split("/")).unlink()
    _run(incremental, command)

    full = tmp_path / "full"
    _write(full, {k: v for k, v in files.items() if k != gone})
    _run(full, command)

    full_nodes, full_edges = _shape(full, command)
    assert stub in full_nodes
    assert (referrer, stub, relation, "EXTRACTED") in full_edges
    assert _shape(incremental, command) == (full_nodes, full_edges)


def _stored(edges: "list[tuple[str, str, str, str]]", nodes: "dict[str, str]") -> tuple[list[dict], list[dict]]:
    return (
        [{"id": nid, "source_file": sf} for nid, sf in nodes.items()],
        [{"source": s, "target": t, "relation": r, "source_file": sf} for s, t, r, sf in edges],
    )


def test_sql_referrer_of_a_deleted_file_is_a_partner(tmp_path: Path) -> None:
    for name in ("orders.sql", "audit.sql", "notes.sql"):
        (tmp_path / name).write_text("-- x\n", encoding="utf-8")
    nodes, edges = _stored(
        [
            ("orders_orders", "users_users", "references", "orders.sql"),
            # A file that only references the referrer is not affected: the
            # referrer's own nodes survive, so the widening does not chain.
            ("audit_audit", "orders_orders", "references", "audit.sql"),
            ("notes", "notes_n", "contains", "notes.sql"),
        ],
        {
            "users_users": "users.sql", "orders_orders": "orders.sql",
            "audit_audit": "audit.sql", "notes": "notes.sql", "notes_n": "notes.sql",
        },
    )

    def identity(sf: str) -> "str | None":
        return Path(os.path.abspath(tmp_path / sf)).as_posix() if sf else None

    code = [tmp_path / n for n in ("orders.sql", "audit.sql", "notes.sql")]
    partners = _invalidated_import_partners(
        [], {identity("users.sql")}, code, nodes, edges, identity, set(),
    )
    assert partners == [Path(os.path.abspath(tmp_path / "orders.sql"))]


def test_non_sql_edge_into_a_deleted_file_is_not_widened(tmp_path: Path) -> None:
    (tmp_path / "use.py").write_text("x = 1\n", encoding="utf-8")
    nodes, edges = _stored(
        [("use_run", "lib_f", "calls", "use.py")],
        {"lib_f": "lib.py", "use_run": "use.py"},
    )

    def identity(sf: str) -> "str | None":
        return Path(os.path.abspath(tmp_path / sf)).as_posix() if sf else None

    assert _invalidated_import_partners(
        [], {identity("lib.py")}, [tmp_path / "use.py"], nodes, edges, identity, set(),
    ) == []
