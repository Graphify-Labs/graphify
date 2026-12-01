"""Regression tests for malformed metadata and graph attributes in graphify.report."""

from __future__ import annotations

import networkx as nx

from graphify.report import generate


def _sample_graph() -> nx.Graph:
    G = nx.Graph()
    G.add_node("n0", label=None, source_file="src/a.py", file_type="code")
    G.add_node("n1", label=123, source_file="src/a.py", file_type="code")
    G.add_node("n2", label="worker", source_file="src/b.py", file_type="code")
    G.add_node("n3", label=None, source_file="src/c.py", file_type="code")
    G.add_edge("n0", "n1", relation="calls", confidence="AMBIGUOUS")
    G.add_edge("n1", "n2", relation="calls", confidence="EXTRACTED")
    return G


def test_generate_handles_malformed_hyperedges_labels_and_missing_members() -> None:
    G = _sample_graph()
    G.graph["hyperedges"] = [
        "not-a-dict",
        None,
        {"id": None, "label": None, "nodes": None, "confidence": None},
        {"id": "he_nums", "label": 456, "nodes": [123, None, "n1"], "confidence": "INFERRED", "confidence_score": float("nan")},
    ]
    communities = {
        0: ["n0", "n1", "n2", "ghost_missing_node"],
        1: ["n3"],
    }
    cohesion_scores = {0: None, 1: "bad"}  # type: ignore[dict-item]
    community_labels = {"0": None, "1": 42, "bad-key": "ignored"}  # type: ignore[dict-item]
    god_node_list = [
        "bad-god-entry",
        {"label": "worker", "edges": 5},
        {"id": "n0"},
    ]
    surprise_list = [
        "bad-surprise",
        {"source": None, "target": "n2", "source_files": None, "relation": None},
        {"source": "n1", "target": "n2", "source_files": ["src/a.py"]},
    ]
    detection_result = {
        "total_files": 3,
        "total_words": "not-a-number",
        "unclassified": ["notes.bin", None, 99],
    }
    token_cost = {"input": "bad", "output": None}
    suggested_questions = [
        "bad-question",
        {"question": "Why does worker exist?"},
        {"type": "no_signal"},
    ]

    md = generate(
        G,
        communities,
        cohesion_scores,
        community_labels,  # type: ignore[arg-type]
        god_node_list,  # type: ignore[arg-type]
        surprise_list,  # type: ignore[arg-type]
        detection_result,
        token_cost,
        root="/tmp/demo",
        suggested_questions=suggested_questions,  # type: ignore[arg-type]
        min_community_size=1,
        obsidian=True,
    )

    assert "# Graph Report - demo" in md
    assert "### Community 0 - \"Community 0\"" in md
    assert "Cohesion: 0.00" in md
    assert "[[_COMMUNITY_42|42]]" in md
    assert "456" in md
    assert "123, n1" in md
    assert "Why does worker exist?" in md
    assert "`n0`" in md


def test_generate_handles_non_list_hyperedges_and_inf_cohesion() -> None:
    G = _sample_graph()
    G.graph["hyperedges"] = "not-a-list"
    communities = {0: ["n0", "n1", "n2"]}
    cohesion_scores = {0: float("nan")}
    community_labels = {0: "   "}

    md = generate(
        G,
        communities,
        cohesion_scores,
        community_labels,  # type: ignore[arg-type]
        [],
        [],
        {"total_files": 1, "total_words": 50},
        {"input": float("inf"), "output": 10},  # type: ignore[dict-item]
        root=".",
        min_community_size=1,
    )

    assert "Community 0" in md
    assert "Cohesion: 0.00" in md
    assert "0 input · 10 output" in md
