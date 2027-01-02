"""Recovery should check quoted ranges without walking every identifier."""
from pathlib import Path

import pytest

from graphify.extractors import sql


def test_quoted_schema_recovery_limits_range_visits(monkeypatch):
    pytest.importorskip("tree_sitter_sql")
    original = sql._scan_sql
    visits = 0

    class Spans(list):
        def __iter__(self):
            for index in range(len(self)):
                yield self[index]

        def __getitem__(self, index):
            nonlocal visits
            visits += 1
            return super().__getitem__(index)

    def counted(text):
        masked, spans = original(text)
        return masked, Spans(spans)

    monkeypatch.setattr(sql, "_scan_sql", counted)
    text = "".join(f'CREATE TABLE "t{i}" ("id" INT);\n' for i in range(100))
    text += 'SELECT 1 AS "CREATE TABLE phantom (id INT)";\nCREATE TABLE pending ('
    result = sql.extract_sql(Path("demo.sql"), text)
    labels = {node["label"].strip('"') for node in result["nodes"]}
    assert {"t0", "t99"} <= labels
    assert "phantom" not in labels
    assert 0 < visits < 5000
