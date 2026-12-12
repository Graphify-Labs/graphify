"""Exclusion prune must scrub hyperedges as well as nodes and edges.

`_prune_graph_json_sources` rewrites graph.json in place when a file leaves the
scan through an ignore rule. graph.json carries hyperedges in two slots, the
top-level `hyperedges` key and the nested `graph.hyperedges` that the loaders
read, so both have to be filtered, and a surviving hyperedge must not keep
naming a node the prune just removed.
"""
from __future__ import annotations

import json
from pathlib import Path

import networkx as nx

from graphify.cli import _prune_graph_json_sources
from graphify.export import to_json
from graphify.paths import load_node_link_graph


def _write_graph(path: Path, hyperedges: list[dict]) -> None:
    """Two docs, three nodes, written by to_json so both slots are real."""
    G = nx.Graph()
    G.add_node("a1", label="A1", source_file="a.md", file_type="document")
    G.add_node("b1", label="B1", source_file="b.md", file_type="document")
    G.add_node("b2", label="B2", source_file="b.md", file_type="document")
    G.add_edge("a1", "b1", relation="references", source_file="a.md",
               confidence="EXTRACTED")
    G.graph["hyperedges"] = hyperedges
    assert to_json(G, {}, str(path), force=True)
    data = json.loads(path.read_text(encoding="utf-8"))
    # Guard the premise: to_json persists both slots.
    assert "hyperedges" in data and "hyperedges" in data["graph"]


def _slots(path: Path) -> tuple[dict, dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    top = {h["id"]: h for h in data["hyperedges"]}
    nested = {h["id"]: h for h in data["graph"]["hyperedges"]}
    return top, nested


def test_stale_owned_hyperedge_removed_from_both_slots(tmp_path):
    graph = tmp_path / "graph.json"
    _write_graph(graph, [
        {"id": "from_a", "nodes": ["b1", "b2"], "source_file": "a.md"},
        {"id": "from_b", "nodes": ["b1", "b2"], "source_file": "b.md"},
    ])

    assert _prune_graph_json_sources(graph, ["a.md"]) == 1

    top, nested = _slots(graph)
    assert set(top) == {"from_b"}
    assert set(nested) == {"from_b"}
    loaded = load_node_link_graph(graph)
    assert [h["id"] for h in loaded.graph["hyperedges"]] == ["from_b"]


def test_removed_member_trimmed_from_surviving_hyperedge(tmp_path):
    graph = tmp_path / "graph.json"
    _write_graph(graph, [
        {"id": "mixed", "nodes": ["a1", "b1", "b2"], "source_file": "b.md"},
    ])

    assert _prune_graph_json_sources(graph, ["a.md"]) == 1

    top, nested = _slots(graph)
    assert top["mixed"]["nodes"] == ["b1", "b2"]
    assert nested["mixed"]["nodes"] == ["b1", "b2"]


def test_hyperedge_with_no_surviving_member_dropped(tmp_path):
    graph = tmp_path / "graph.json"
    _write_graph(graph, [
        {"id": "only_a", "nodes": ["a1"], "source_file": "b.md"},
        {"id": "from_b", "nodes": ["b1", "b2"], "source_file": "b.md"},
    ])

    assert _prune_graph_json_sources(graph, ["a.md"]) == 1

    top, nested = _slots(graph)
    assert set(top) == {"from_b"}
    assert set(nested) == {"from_b"}


def test_nested_only_change_is_written(tmp_path):
    """No node goes and there is no top-level key: the write must still happen."""
    graph = tmp_path / "graph.json"
    graph.write_text(json.dumps({
        "nodes": [{"id": "b1", "source_file": "b.md"}],
        "links": [],
        "graph": {"hyperedges": [
            {"id": "from_a", "nodes": ["b1"], "source_file": "a.md"},
        ]},
    }), encoding="utf-8")

    assert _prune_graph_json_sources(graph, ["a.md"]) == 0

    data = json.loads(graph.read_text(encoding="utf-8"))
    assert data["graph"]["hyperedges"] == []
    assert "hyperedges" not in data


def test_unrelated_hyperedges_kept_and_no_rewrite_when_nothing_stale(tmp_path):
    graph = tmp_path / "graph.json"
    _write_graph(graph, [
        {"id": "from_b", "nodes": ["b1", "b2"], "source_file": "b.md"},
        {"id": "single", "nodes": ["b1"], "source_file": "b.md"},
        {"id": "no_members", "nodes": [], "source_file": "b.md"},
    ])
    before = graph.read_bytes()

    assert _prune_graph_json_sources(graph, ["gone.md"]) == 0
    assert graph.read_bytes() == before

    assert _prune_graph_json_sources(graph, ["a.md"]) == 1
    top, nested = _slots(graph)
    assert set(top) == {"from_b", "single", "no_members"}
    assert set(nested) == {"from_b", "single", "no_members"}
    assert top["from_b"]["nodes"] == ["b1", "b2"]
    assert top["no_members"]["nodes"] == []
