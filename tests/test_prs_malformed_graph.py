"""Regression tests for malformed graph attributes in graphify.prs."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import networkx as nx
import pytest

from graphify import prs


def test_compute_pr_impact_skips_invalid_communities_and_non_str_paths() -> None:
    G = nx.Graph()
    G.add_node("bad_comm", label="x", source_file="src/app.py", community="not-an-int")
    G.add_node("bool_comm", label="b", source_file="src/app.py", community=True)
    G.add_node("int_src", label="i", source_file=123, community=9)
    G.add_node("none_src", label="n", source_file=None, community=8)
    G.add_node("good", label="run", source_file="src/app.py", community=2)
    G.add_node("other", label="db", source_file="src/db.py", community=5)

    comms, node_count = prs.compute_pr_impact(["src/app.py"], G)

    assert comms == [2]
    assert node_count == 3


def test_build_community_labels_handles_malformed_data_and_non_string_labels() -> None:
    assert prs.build_community_labels(["not-a-dict"]) == {}  # type: ignore[arg-type]
    assert prs.build_community_labels({"nodes": "not-a-list"}) == {}

    data = {
        "nodes": [
            "bad-node-str",
            None,
            {"id": "skip_comm", "label": "ignored", "community": "bad"},
            {"id": "skip_bool", "label": "bool_c", "community": True},
            {"id": "fallback_id", "label": None, "community": 1},
            {"id": "num_lbl", "label": 404, "community": 1},
            {"id": "good", "label": "CoreService", "community": "2"},
        ]
    }

    labels = prs.build_community_labels(data)

    assert labels == {1: ["fallback_id", "404"], 2: ["CoreService"]}


def test_attach_graph_impact_handles_malformed_graph_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph_path = tmp_path / "graph.json"
    graph_path.write_text(
        json.dumps(
            {
                "nodes": [
                    "bad-entry",
                    None,
                    {"id": "n1", "source_file": 123, "community": "bad"},
                    {"id": "n2", "source_file": "src/app.py", "community": "bad"},
                    {"id": "n3", "source_file": "src/app.py", "community": True},
                    {"id": "n4", "source_file": "src/app.py", "community": 3, "label": "AppMain"},
                ]
            }
        ),
        encoding="utf-8",
    )

    pr = prs.PRInfo(
        number=42,
        title="Fix app",
        branch="fix/app",
        base_branch="v8",
        author="alice",
        is_draft=False,
        review_decision="",
        ci_status="PASS",
        updated_at=datetime.now(timezone.utc),
        expected_base="v8",
    )
    monkeypatch.setattr(prs, "fetch_pr_files", lambda number, repo=None: ["src/app.py"])

    labels = prs.attach_graph_impact([pr], graph_path)

    assert pr.communities_touched == [3]
    assert pr.nodes_affected == 3
    assert labels == {3: ["AppMain"]}
