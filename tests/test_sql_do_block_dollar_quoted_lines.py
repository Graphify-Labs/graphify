"""#6036: a DO block with chained `execute $sql$ ... $sql$` blocks must not
smear every routine's source_location onto the block's own start line."""
from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("tree_sitter_sql")

from graphify.extract import extract_sql  # noqa: E402

SRC = (
    "do $do$\n"
    "begin\n"
    "  execute $sql$\n"
    "    create table api.t (\n"
    "      id int\n"
    "    )\n"
    "  $sql$;\n"
    "  execute 'grant select on table api.t to x';\n"
    "  execute $sql$\n"
    "    create or replace function api.f(who uuid) returns boolean\n"
    "    language plpgsql as $f$ begin return true; end $f$\n"
    "  $sql$;\n"
    "end\n"
    "$do$;\n"
    "\n"
    "create or replace function api.g() returns int language sql as $$ select 1 $$;\n"
)


def test_routine_after_do_block_keeps_its_own_line(tmp_path: Path) -> None:
    p = tmp_path / "pg.sql"
    p.write_text(SRC)
    result = extract_sql(p)
    lines = {n["label"]: n["source_location"] for n in result["nodes"]}
    assert lines["api.f()"] == "L10"
    assert lines["api.g()"] == "L16"
