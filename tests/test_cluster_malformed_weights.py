"""Regression tests for `cluster.cluster()` handling malformed/non-finite edge weights."""

from __future__ import annotations

from pathlib import Path

import networkx as nx

from graphify.cluster import cluster


def test_cluster_handles_null_bool_string_negative_and_non_finite_weights(
    tmp_path: Path,
) -> None:
    G = nx.Graph()
    nodes = ["a", "b", "c", "d", "e", "f", "g", "h"]
    for nid in nodes:
        G.add_node(nid, label=nid)
    G.add_edge("a", "b", weight=None, confidence="EXTRACTED")
    G.add_edge("b", "c", weight="nan_str", confidence="AMBIGUOUS")
    G.add_edge("c", "d", weight=True, confidence="EXTRACTED")
    G.add_edge("d", "e", weight=float("nan"), confidence="INFERRED")
    G.add_edge("e", "f", weight=float("inf"), confidence="AMBIGUOUS")
    G.add_edge("f", "g", weight=-2.5, confidence="EXTRACTED")
    G.add_edge("g", "h", weight=10**400, confidence="AMBIGUOUS")
    G.add_edge("a", "h", weight="2.5", confidence="EXTRACTED")

    comms = cluster(G, cache_dir=tmp_path)
    assert sorted(n for members in comms.values() for n in members) == sorted(nodes)
    # Second run exercises the partition cache hit with _topology_hash().
    comms_cached = cluster(G, cache_dir=tmp_path)
    assert comms_cached == comms
    # Caller's edge attributes remain unmutated.
    assert G["a"]["b"]["weight"] is None
    assert G["b"]["c"]["weight"] == "nan_str"


def test_cluster_multigraph_and_digraph_survive_malformed_weights() -> None:
    DG = nx.DiGraph()
    DG.add_edge("x", "y", weight=None, confidence="EXTRACTED")
    DG.add_edge("y", "x", weight="bad", confidence="AMBIGUOUS")
    DG.add_edge("y", "z", weight=float("nan"), confidence="EXTRACTED")
    comms_dg = cluster(DG)
    assert {n for members in comms_dg.values() for n in members} == {"x", "y", "z"}

    MG = nx.MultiGraph()
    MG.add_edge("p", "q", weight="bad")
    MG.add_edge("p", "q", weight=float("inf"))
    comms_mg = cluster(MG)
    assert {n for members in comms_mg.values() for n in members} == {"p", "q"}
