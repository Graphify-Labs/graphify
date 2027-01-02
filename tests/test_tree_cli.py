"""Regression tests for `graphify tree` CLI flag validation."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from graphify.cli import dispatch_command


def _write_minimal_graph(path: Path) -> Path:
    data = {
        "directed": True,
        "multigraph": False,
        "graph": {},
        "nodes": [
            {"id": "a", "label": "alpha", "source_file": "src/a.py", "file_type": "code"},
            {"id": "b", "label": "beta", "source_file": "src/b.py", "file_type": "code"},
        ],
        "links": [
            {"source": "a", "target": "b", "relation": "calls", "confidence": "EXTRACTED"},
        ],
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "flag",
    ["--graph", "--output", "--root", "--max-children", "--top-k-edges", "--label"],
)
def test_tree_rejects_missing_flag_value(monkeypatch, capsys, flag: str):
    for argv in (["graphify", "tree", flag], ["graphify", "tree", f"{flag}="]):
        monkeypatch.setattr(sys, "argv", argv)
        with pytest.raises(SystemExit) as exc_info:
            dispatch_command("tree")
        assert exc_info.value.code == 1
        assert f"error: {flag} requires a value" in capsys.readouterr().err


@pytest.mark.parametrize("flag", ["--max-children", "--top-k-edges"])
def test_tree_rejects_non_integer_numeric_flags(monkeypatch, capsys, flag: str):
    for argv in (["graphify", "tree", flag, "abc"], ["graphify", "tree", f"{flag}=abc"]):
        monkeypatch.setattr(sys, "argv", argv)
        with pytest.raises(SystemExit) as exc_info:
            dispatch_command("tree")
        assert exc_info.value.code == 1
        assert f"error: {flag} must be an integer" in capsys.readouterr().err


@pytest.mark.parametrize("flag", ["--max-children", "--top-k-edges"])
def test_tree_rejects_negative_numeric_flags(monkeypatch, capsys, flag: str):
    monkeypatch.setattr(sys, "argv", ["graphify", "tree", flag, "-1"])
    with pytest.raises(SystemExit) as exc_info:
        dispatch_command("tree")
    assert exc_info.value.code == 1
    assert f"error: {flag} must be nonnegative" in capsys.readouterr().err


def test_tree_accepts_valid_equals_flags_and_writes_html(tmp_path, monkeypatch, capsys):
    gp = _write_minimal_graph(tmp_path / "graph.json")
    out_html = tmp_path / "out.html"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "graphify",
            "tree",
            f"--graph={gp}",
            f"--output={out_html}",
            "--max-children=5",
            "--top-k-edges=2",
            "--label=demo",
        ],
    )
    with pytest.raises(SystemExit) as exc_info:
        dispatch_command("tree")
    assert exc_info.value.code == 0
    assert out_html.is_file()
    assert "wrote " in capsys.readouterr().out
