"""graphify._louvain must return exactly what networkx's Louvain returns.

Same communities, same members, same order, for every graph, seed, resolution,
threshold and max_level graphify can pass. The port replaces
nx.community.louvain_communities in cluster._partition, so any difference here
would change graph.json.
"""
from __future__ import annotations

import random

import networkx as nx
import pytest

from graphify import _louvain


def _random_graph(rng: random.Random, n: int, *, weighted: str, loops: bool, parts: int) -> nx.Graph:
    G = nx.Graph()
    labels = [f"n{rng.randrange(10**9)}_{i}" for i in range(n)]
    order = labels[:]
    rng.shuffle(order)
    G.add_nodes_from(order)
    if n < 2:
        if loops and n:
            G.add_edge(labels[0], labels[0], weight=1.0)
        return G
    groups = [labels[i::parts] for i in range(parts)]
    for group in groups:
        if len(group) < 2:
            continue
        # Dense-ish clusters inside each part, plus a sparse random sprinkle.
        k = max(1, len(group) // 8)
        blocks = [group[i::k] for i in range(k)]
        for block in blocks:
            for _ in range(len(block) * 3):
                u, v = rng.choice(block), rng.choice(block)
                if u != v or loops:
                    _add(G, rng, u, v, weighted)
        for _ in range(len(group)):
            u, v = rng.choice(group), rng.choice(group)
            if u != v or loops:
                _add(G, rng, u, v, weighted)
    return G


def _add(G: nx.Graph, rng: random.Random, u: str, v: str, weighted: str) -> None:
    if weighted == "none":
        G.add_edge(u, v)
    elif weighted == "int":
        G.add_edge(u, v, weight=rng.choice([1, 2, 3]))
    elif weighted == "float":
        G.add_edge(u, v, weight=rng.choice([1.0, 0.5, 0.25, 0.1, 0.3333, 0.0]))
    else:  # mixed: some edges without a weight attribute at all
        if rng.random() < 0.5:
            G.add_edge(u, v)
        else:
            G.add_edge(u, v, weight=rng.random())


def _same(G: nx.Graph, **kw) -> None:
    want = nx.community.louvain_communities(G, weight="weight", **kw)
    got = _louvain.louvain_communities(G, **kw)
    assert [set(c) for c in got] == [set(c) for c in want]


CASES = []
_r = random.Random(1234)
for _case in range(120):
    CASES.append(
        dict(
            gseed=_r.randrange(10**6),
            n=_r.choice([1, 2, 3, 5, 8, 20, 50, 120, 300, 700]),
            weighted=_r.choice(["none", "int", "float", "mixed"]),
            loops=_r.random() < 0.4,
            parts=_r.choice([1, 1, 2, 4]),
            seed=_r.choice([0, 1, 42, 7, 2024]),
            resolution=_r.choice([1.0, 1, 0.5, 2.0, 1.3]),
            threshold=_r.choice([1e-4, 1e-7, 0.0, 0.01]),
            max_level=_r.choice([None, 10, 1, 2]),
        )
    )


@pytest.mark.parametrize("case", CASES, ids=[str(i) for i in range(len(CASES))])
def test_matches_networkx_on_random_graphs(case):
    rng = random.Random(case["gseed"])
    G = _random_graph(rng, case["n"], weighted=case["weighted"], loops=case["loops"], parts=case["parts"])
    _same(G, seed=case["seed"], resolution=case["resolution"],
          threshold=case["threshold"], max_level=case["max_level"])


@pytest.mark.parametrize("n", [1000, 2000])
def test_matches_networkx_on_larger_graphs(n):
    G = _random_graph(random.Random(n), n, weighted="float", loops=True, parts=3)
    _same(G, seed=42, resolution=1.0, threshold=1e-4, max_level=10)


def test_classic_graphs():
    for G in (nx.karate_club_graph(), nx.les_miserables_graph(), nx.davis_southern_women_graph(),
              nx.florentine_families_graph(), nx.path_graph(30), nx.complete_graph(12),
              nx.barbell_graph(10, 3), nx.empty_graph(5)):
        for seed in (0, 42):
            _same(G, seed=seed, resolution=1.0, threshold=1e-4, max_level=10)


def test_self_loops_only():
    G = nx.Graph()
    G.add_edge("a", "a", weight=2.0)
    G.add_edge("b", "b")
    G.add_node("c")
    _same(G, seed=42, resolution=1.0, threshold=1e-4, max_level=10)


def test_other_graph_kinds_go_to_networkx():
    D = nx.DiGraph([("a", "b"), ("b", "c"), ("c", "a"), ("c", "d")])
    assert _louvain.louvain_communities(D, seed=42) == nx.community.louvain_communities(D, seed=42)
    M = nx.MultiGraph([("a", "b"), ("a", "b"), ("b", "c")])
    assert _louvain.louvain_communities(M, seed=42) == nx.community.louvain_communities(M, seed=42)


def test_bad_max_level():
    with pytest.raises(ValueError):
        _louvain.louvain_communities(nx.path_graph(3), seed=1, max_level=0)
