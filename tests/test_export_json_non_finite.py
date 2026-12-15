"""Regression tests for sanitizing non-finite floats in export.to_json."""

from __future__ import annotations

import json
from pathlib import Path

import networkx as nx
import pytest

from graphify.export import to_json


def _reject_constant(value: str) -> None:
    raise ValueError(f"Non-standard JSON constant emitted: {value}")


def test_to_json_sanitizes_non_finite_floats_to_null(tmp_path: Path) -> None:
    G = nx.Graph()
    G.add_node(
        "n1",
        label="Alpha",
        source_file="src/a.py",
        score=float("-inf"),
        meta={"weights": [1.5, float("nan")], "ok": True},
    )
    G.add_node("n2", label="Beta", source_file="src/b.py", finite=3.25, count=7)
    G.add_edge(
        "n1",
        "n2",
        relation="calls",
        confidence="INFERRED",
        confidence_score=float("nan"),
        weight=float("inf"),
    )
    G.graph["custom_stats"] = {"ratio": float("inf"), "count": 2}

    out = tmp_path / "graph.json"
    wrote = to_json(G, {0: ["n1", "n2"]}, str(out))

    assert wrote is True
    raw = out.read_text(encoding="utf-8")
    assert "NaN" not in raw
    assert "Infinity" not in raw

    parsed = json.loads(raw, parse_constant=_reject_constant)
    nodes_by_id = {n["id"]: n for n in parsed["nodes"]}
    assert nodes_by_id["n1"]["score"] is None
    assert nodes_by_id["n1"]["meta"] == {"weights": [1.5, None], "ok": True}
    assert nodes_by_id["n2"]["finite"] == pytest.approx(3.25)
    assert nodes_by_id["n2"]["count"] == 7

    link = parsed["links"][0]
    assert link["confidence_score"] is None
    assert link["weight"] is None
    assert parsed["graph"]["custom_stats"] == {"ratio": None, "count": 2}
