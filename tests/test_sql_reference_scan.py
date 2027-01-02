"""Regression coverage for the global REFERENCES scan."""
from pathlib import Path

import pytest

from graphify.extractors.sql import extract_sql


def test_reference_scan_does_not_copy_schema_per_table():
    pytest.importorskip("tree_sitter_sql")
    copied = 0

    class Text(str):
        def __getitem__(self, key):
            nonlocal copied
            value = super().__getitem__(key)
            if isinstance(key, slice):
                copied += len(value)
            return value

    class Source(bytes):
        def decode(self, *args, **kwargs):
            return Text(super().decode(*args, **kwargs))

    text = "".join(f"CREATE TABLE t{i} (id INT);\n" for i in range(100))
    text += "\nCREATE TABLE child (id INT REFERENCES t0(id));\n"
    result = extract_sql(Path("demo.sql"), Source(text, "utf8"))
    refs = [edge for edge in result["edges"] if edge["relation"] == "references"]
    assert [(e["source"], e["target"], e["source_location"]) for e in refs] == [
        ("demo_child", "demo_t0", "L102"),
    ]
    assert copied <= 2 * len(text)
