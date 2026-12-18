"""Native Leiden reads each (sub)graph's edges straight off the base adjacency.

cluster() partitions the connected nodes, then re-partitions oversized and
low-cohesion communities. Every one of those calls hands graspologic_native the
same canonical edge list the stable partition graph would produce: lexical
(u, v) order with u <= v, self-loops kept, AMBIGUOUS weights scaled. These tests
pin that list against the stable graph path and check that no subgraph view is
iterated to build it.
"""
from __future__ import annotations

import random
from decimal import Decimal

import networkx as nx
import pytest

import graphify.cluster as cl
from graphify.build import build_from_json

gn = pytest.importorskip("graspologic_native")

_SIZES = [60, 40, 30, 20, 10]


def _extraction() -> dict:
    """Five modules of uneven size; the 60-node one exceeds the 25% cap."""
    rng = random.Random(7)
    nodes, edges = [], []
    members: list[list[str]] = []
    for m, size in enumerate(_SIZES):
        ids = [f"mod{m}_fn{i:02d}" for i in range(size)]
        members.append(ids)
        for nid in ids:
            nodes.append({"id": nid, "label": nid, "file_type": "code",
                          "source_file": f"mod{m}.py"})
    for m, ids in enumerate(members):
        for i, u in enumerate(ids):
            for v in ids[i + 1:]:
                if rng.random() < 0.25:
                    src, tgt = (u, v) if rng.random() < 0.5 else (v, u)
                    edges.append({"source": src, "target": tgt,
                                  "relation": "calls", "confidence": "EXTRACTED",
                                  "weight": rng.choice([1.0, 2, "0.5"]),
                                  "source_file": f"mod{m}.py"})
    flat = [n for ids in members for n in ids]
    for _ in range(120):
        u, v = rng.sample(flat, 2)
        edges.append({"source": u, "target": v, "relation": "references",
                      "confidence": rng.choice(["AMBIGUOUS", "INFERRED"]),
                      "weight": 1.0, "source_file": u.split("_")[0] + ".py"})
    edges.append({"source": "mod0_fn00", "target": "mod0_fn00",
                  "relation": "calls", "confidence": "EXTRACTED",
                  "source_file": "mod0.py"})
    for nid in ("lonely_a", "lonely_b"):
        nodes.append({"id": nid, "label": nid, "file_type": "code",
                      "source_file": "lonely.py"})
    return {"nodes": nodes, "edges": edges}


def _recording_leiden(monkeypatch) -> list:
    calls: list = []
    real = gn.leiden

    def leiden(*, edges, **kwargs):
        calls.append(list(edges))
        return real(edges=edges, **kwargs)

    monkeypatch.setattr(gn, "leiden", leiden)
    return calls


def _cluster_both_ways(monkeypatch, G, **kwargs):
    """cluster() on the direct path, then with the stable graph supplying the edges."""
    direct_calls = _recording_leiden(monkeypatch)
    direct = cl.cluster(G, **kwargs)
    monkeypatch.undo()

    stable_calls = _recording_leiden(monkeypatch)
    monkeypatch.setattr(cl, "_sorted_native_edges", lambda *a, **k: None)
    via_stable = cl.cluster(G, **kwargs)
    monkeypatch.undo()
    return direct, direct_calls, via_stable, stable_calls


@pytest.mark.parametrize(
    "directed, kwargs",
    [(False, {}), (True, {}), (False, {"exclude_hubs_percentile": 95})],
)
def test_native_edges_match_stable_graph_on_every_split(monkeypatch, directed, kwargs):
    G = build_from_json(_extraction(), directed=directed)
    direct, direct_calls, via_stable, stable_calls = _cluster_both_ways(
        monkeypatch, G, **kwargs
    )

    assert direct == via_stable
    assert len(direct_calls) > 1, "expected the oversized module to be re-partitioned"
    # Splits run in the native result's community order, which is not stable
    # across calls; the final communities are sorted, so compare as multisets.
    assert sorted(direct_calls) == sorted(stable_calls)
    for edges in direct_calls:
        assert edges == sorted(edges)
        assert all(u <= v for u, v, _w in edges)
        assert len({(u, v) for u, v, _w in edges}) == len(edges)
    if not kwargs:
        assert ("mod0_fn00", "mod0_fn00", 1.0) in direct_calls[0]
        assert any(w == 0.5 and u[:4] != v[:4] for u, v, w in direct_calls[0])


def test_odd_edge_outside_a_split_keeps_the_direct_path(monkeypatch):
    """Unusual attrs route only the (sub)graph that contains them to the stable graph."""
    G = build_from_json(_extraction())
    G.add_edge("lonely_a", "lonely_b", weight=Decimal("1.5"))
    direct, direct_calls, via_stable, stable_calls = _cluster_both_ways(monkeypatch, G)
    assert direct == via_stable
    assert sorted(direct_calls) == sorted(stable_calls)

    stable_builds = []
    real_stable = cl._stable_partition_graph

    def spy(*args, **kw):
        stable_builds.append(1)
        return real_stable(*args, **kw)

    monkeypatch.setattr(cl, "_stable_partition_graph", spy)
    cl.cluster(G)
    # The top-level partition contains the odd edge; the splits do not.
    assert len(stable_builds) == 1


def test_integer_node_ids_still_cluster(monkeypatch):
    G = nx.convert_node_labels_to_integers(build_from_json(_extraction()), ordering="sorted")
    direct, _direct_calls, via_stable, _stable_calls = _cluster_both_ways(monkeypatch, G)
    assert direct == via_stable


def test_cluster_does_not_iterate_subgraph_views(monkeypatch):
    """Native inputs come from G's adjacency, not a filtered SubGraphView."""
    G = build_from_json(_extraction())
    filter_calls = 0
    real_call = nx.classes.filters.show_nodes.__call__

    def counting_call(self, n):
        nonlocal filter_calls
        filter_calls += 1
        return real_call(self, n)

    monkeypatch.setattr(nx.classes.filters.show_nodes, "__call__", counting_call)
    calls = _recording_leiden(monkeypatch)
    cl.cluster(G)
    assert len(calls) > 1
    assert filter_calls == 0
