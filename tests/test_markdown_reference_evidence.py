"""Markdown references keep path-qualified evidence regardless of mention order."""

from pathlib import Path

import pytest

from graphify.build import build_from_json, edge_lines
from graphify.extract import extract


@pytest.mark.parametrize("explicit_first", [False, True])
def test_markdown_reference_evidence(tmp_path: Path, explicit_first: bool):
    source = tmp_path / "core.py"
    source.write_text("def run_job():\n    pass\n", encoding="utf-8")
    guide = tmp_path / "guide.md"
    lines = ["Try `run_job()`.", "Then `core.py::run_job`."]
    if explicit_first:
        lines.reverse()
    guide.write_text("# Use\n" + "\n".join(lines) + "\n", encoding="utf-8")

    raw = extract([guide, source], root=tmp_path, cache_root=tmp_path / "out", parallel=False)
    graph = build_from_json(raw, root=tmp_path, directed=True)
    refs = [
        e for u, v, e in graph.edges(data=True)
        if graph.nodes[u]["label"] == "Use" and graph.nodes[v]["label"] == "run_job()"
    ]
    assert len(refs) == 1
    assert refs[0]["relation"] == "references"
    assert refs[0]["confidence"] == "EXTRACTED"
    assert refs[0]["source_location"] == ("L2" if explicit_first else "L3")
    assert edge_lines(refs[0]) == [2, 3]
