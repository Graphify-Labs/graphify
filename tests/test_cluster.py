import json
import sys
import networkx as nx
import pytest
from pathlib import Path
from types import SimpleNamespace
from graphify.build import build_from_json
from graphify.cluster import cluster, cohesion_score, remap_communities_to_previous, score_all

FIXTURES = Path(__file__).parent / "fixtures"

def make_graph():
    return build_from_json(json.loads((FIXTURES / "extraction.json").read_text()))

def test_cluster_returns_dict():
    G = make_graph()
    communities = cluster(G)
    assert isinstance(communities, dict)

def test_cluster_covers_all_nodes():
    G = make_graph()
    communities = cluster(G)
    all_nodes = {n for nodes in communities.values() for n in nodes}
    assert all_nodes == set(G.nodes)

def test_cohesion_score_complete_graph():
    G = nx.complete_graph(4)
    G = nx.relabel_nodes(G, {i: str(i) for i in G.nodes})
    score = cohesion_score(G, list(G.nodes))
    assert score == 1.0

def test_cohesion_score_single_node():
    G = nx.Graph()
    G.add_node("a")
    score = cohesion_score(G, ["a"])
    assert score == 1.0

def test_cohesion_score_disconnected():
    G = nx.Graph()
    G.add_nodes_from(["a", "b", "c"])
    score = cohesion_score(G, ["a", "b", "c"])
    assert score == 0.0

def test_cohesion_score_range():
    G = make_graph()
    communities = cluster(G)
    for cid, nodes in communities.items():
        score = cohesion_score(G, nodes)
        assert 0.0 <= score <= 1.0

def test_cohesion_score_ignores_self_loops():
    # #3558: a recursive calls self-loop must not inflate the ratio. Two nodes
    # with one real edge plus a self-loop is still fully cohesive (1.0), not 2.0.
    G = nx.Graph()
    G.add_edge("a", "b")
    G.add_edge("a", "a")  # recursion self-loop
    score = cohesion_score(G, ["a", "b"])
    assert score == 1.0

def test_cohesion_score_self_loops_only_is_zero():
    # Self-loops alone are not inter-node connectivity.
    G = nx.Graph()
    G.add_nodes_from(["a", "b", "c"])
    for n in ("a", "b", "c"):
        G.add_edge(n, n)
    score = cohesion_score(G, ["a", "b", "c"])
    assert score == 0.0

def test_cohesion_score_range_with_self_loops():
    # The 0..1 bound holds even when every node carries a self-loop.
    G = nx.complete_graph(4)
    G = nx.relabel_nodes(G, {i: str(i) for i in G.nodes})
    for n in list(G.nodes):
        G.add_edge(n, n)
    score = cohesion_score(G, list(G.nodes))
    assert 0.0 <= score <= 1.0
    assert score == 1.0


def test_cohesion_score_multigraph_parallel_edges_bounded():
    # MultiGraph with parallel edges between same endpoints must not exceed 1.0.
    MG = nx.MultiGraph()
    MG.add_edge("A", "B", relation="imports")
    MG.add_edge("A", "B", relation="calls")
    MG.add_edge("A", "B", relation="references")
    MG.add_edge("A", "A", relation="calls")  # self loop
    score = cohesion_score(MG, ["A", "B"])
    assert 0.0 <= score <= 1.0
    assert score == 1.0

    # With a third unconnected node, exactly 1 out of 3 possible pairs is connected
    MG.add_node("C")
    score_3 = cohesion_score(MG, ["A", "B", "C"])
    assert abs(score_3 - (1.0 / 3.0)) < 1e-9


def test_cohesion_score_digraph_mutual_edges_bounded():
    # DiGraph with reciprocal edges (A->B and B->A) represents one connected pair
    DG = nx.DiGraph()
    DG.add_edge("A", "B")
    DG.add_edge("B", "A")
    DG.add_edge("A", "A")
    score = cohesion_score(DG, ["A", "B"])
    assert 0.0 <= score <= 1.0
    assert score == 1.0

def test_score_all_keys_match_communities():
    G = make_graph()
    communities = cluster(G)
    scores = score_all(G, communities)
    assert set(scores.keys()) == set(communities.keys())


def test_cluster_does_not_write_to_stdout(capsys):
    """Clustering should not emit ANSI escape codes or other output.

    graspologic's leiden() can emit ANSI escape sequences that break
    PowerShell 5.1's scroll buffer on Windows (issue #19). The output
    suppression in _partition() should prevent any output from leaking.
    """
    G = make_graph()
    cluster(G)
    captured = capsys.readouterr()
    assert captured.out == "", f"cluster() wrote to stdout: {captured.out!r}"


def test_cluster_does_not_write_to_stderr(capsys):
    """Same as above but for stderr — ANSI codes can go to either stream."""
    G = make_graph()
    cluster(G)
    captured = capsys.readouterr()
    # Allow logging output (starts with [graphify]) but no raw ANSI codes
    for line in captured.err.splitlines():
        assert "\x1b" not in line, f"cluster() wrote ANSI to stderr: {line!r}"


def test_remap_communities_to_previous_reuses_old_ids():
    communities = {
        10: ["a", "b", "c"],
        11: ["d", "e"],
    }
    previous = {"a": 5, "b": 5, "c": 5, "d": 1, "e": 1}
    remapped = remap_communities_to_previous(communities, previous)
    assert set(remapped.keys()) == {1, 5}
    assert remapped[5] == ["a", "b", "c"]
    assert remapped[1] == ["d", "e"]


def test_remap_communities_to_previous_assigns_deterministic_new_ids():
    communities = {
        7: ["x", "y", "z"],
        8: ["m"],
    }
    previous = {"a": 3}
    remapped = remap_communities_to_previous(communities, previous)
    assert list(remapped.keys()) == [0, 1]
    assert remapped[0] == ["x", "y", "z"]
    assert remapped[1] == ["m"]


def test_remap_community_overlap_ties_prefer_lower_ids():
    # All four overlaps are equal. Old ID 5 and new ID 11 win even though
    # both ID 9 and ID 12 occur first in the inputs.
    communities = {12: ["d", "a"], 11: ["c", "b"], 13: ["new"]}
    previous = {"d": 9, "c": 9, "a": 5, "b": 5, "removed": 9}

    assert remap_communities_to_previous(communities, previous) == {
        0: ["new"],
        5: ["b", "c"],
        9: ["a", "d"],
    }


def test_remap_community_overlap_counts_distinct_members_and_preserves_membership():
    # A repeated member contributes one vote for ID 9, leaving the tie to
    # ID 5. Remapping changes the ID and preserves the sorted member list.
    communities = {12: ["a", "b", "a"]}
    previous = {"a": 9, "b": 5}

    assert remap_communities_to_previous(communities, previous) == {5: ["a", "a", "b"]}


def _grouping(partition):
    """Canonicalize {node: community_id} into a set of frozenset node-groups,
    so two partitions compare equal regardless of the community-id labels."""
    from collections import defaultdict
    groups = defaultdict(set)
    for node, cid in partition.items():
        groups[cid].add(node)
    return {frozenset(s) for s in groups.values()}


def test_native_leiden_matches_graspologic_wrapper(monkeypatch):
    """#3104: the direct graspologic_native path must produce the SAME partition
    as the graspologic wrapper it replaces. Run _partition with the native path
    active, then with _native_leiden forced to fall through to the wrapper, and
    assert identical node groupings. Skips unless both are installed."""
    import importlib.util
    import pytest
    if not (importlib.util.find_spec("graspologic_native")
            and importlib.util.find_spec("graspologic")):
        pytest.skip("graspologic / graspologic_native not installed")
    import graphify.cluster as cl

    # Two triangles joined by a single edge: an unambiguous 2-community split.
    G = nx.Graph()
    for a, b in [("a1", "a2"), ("a1", "a3"), ("a2", "a3"),
                 ("b1", "b2"), ("b1", "b3"), ("b2", "b3"), ("a1", "b1")]:
        G.add_edge(a, b)

    native = cl._partition(G, 1.0)
    monkeypatch.setattr(cl, "_native_leiden", lambda *a, **k: None)
    wrapper = cl._partition(G, 1.0)

    assert _grouping(native) == _grouping(wrapper), (
        f"native path diverged from the wrapper: {native} vs {wrapper}"
    )


def test_native_leiden_returns_complete_partition():
    """The native-only dependency path used on Python 3.13+ must run Leiden,
    not silently fall through to NetworkX Louvain."""
    import pytest
    if sys.version_info < (3, 13):
        pytest.skip("graspologic-native is required directly on Python 3.13+")
    pytest.importorskip("graspologic_native")
    import graphify.cluster as cl

    G = nx.Graph()
    G.add_node("isolated")
    for a, b in [("a1", "a2"), ("a1", "a3"), ("a2", "a3"),
                 ("b1", "b2"), ("b1", "b3"), ("b2", "b3"), ("a1", "b1")]:
        G.add_edge(a, b)

    partition = cl._native_leiden(G, 1.0)

    assert partition is not None
    assert set(partition) == set(G)
    assert _grouping(partition) == {
        frozenset({"a1", "a2", "a3"}),
        frozenset({"b1", "b2", "b3"}),
        frozenset({"isolated"}),
    }


def test_native_leiden_returns_none_when_binding_absent(monkeypatch):
    """When graspologic_native cannot be imported, _native_leiden must return
    None so _partition falls through to the wrapper / Louvain, not crash."""
    import graphify.cluster as cl
    monkeypatch.setitem(sys.modules, "graspologic_native", None)  # import → ImportError
    stable = nx.Graph()
    stable.add_edge("x", "y")
    assert cl._native_leiden(stable, 1.0) is None


def test_partition_passes_canonical_weighted_edges_to_native_leiden(monkeypatch):
    from types import SimpleNamespace
    import graphify.cluster as cl

    # Record the call and check it below: _native_leiden treats any exception
    # from the binding as "unavailable", so an assert in here could not fail.
    calls = []

    def leiden(*, edges, seed, resolution, **kwargs):
        calls.append((edges, seed, resolution))
        return 0.0, {"b": 5, "é": 5, "a": 1}

    monkeypatch.setitem(sys.modules, "graspologic_native", SimpleNamespace(leiden=leiden))
    G = nx.Graph()
    G.add_nodes_from(["z", "é", "b", "a", "isolated"])
    G.add_edge("é", "a", weight="0.25", confidence="AMBIGUOUS")
    G.add_edge("b", "a")
    G.add_edge("a", "a", weight=2)
    G.add_edge("é", "b", weight=3.0)
    G.add_edge("a", "é", source_file="sample.py")

    def rebuild_unexpected(*args, **kwargs):
        raise AssertionError("native Leiden should consume the canonical edges directly")

    monkeypatch.setattr(cl, "_stable_partition_graph", rebuild_unexpected)
    assert list(cl._partition(G.subgraph(G), resolution=1.2).items()) == [
        ("b", 5), ("é", 5), ("a", 1), ("isolated", 6), ("z", 7),
    ]
    assert calls == [(
        [("a", "a", 2.0), ("a", "b", 1.0), ("a", "é", 0.25), ("b", "é", 3.0)],
        42,
        1.2,
    )]


def test_native_partition_error_preserves_wrapper_input(monkeypatch):
    from types import SimpleNamespace
    import graphify.cluster as cl

    native_calls = []
    wrapper_edges = []

    def native_leiden(*, edges, **kwargs):
        native_calls.append(edges)
        raise RuntimeError("native binding failed")

    def wrapper_leiden(stable, *, resolution, random_seed):
        assert resolution == 1.2
        assert random_seed == 42
        wrapper_edges.extend(stable.edges(data=True))
        return {"a": 0, "b": 0}

    monkeypatch.setitem(sys.modules, "graspologic_native", SimpleNamespace(leiden=native_leiden))
    monkeypatch.setitem(sys.modules, "graspologic.partition", SimpleNamespace(leiden=wrapper_leiden))
    G = nx.Graph()
    G.add_edge("b", "a", weight="0.25", confidence="AMBIGUOUS")

    assert cl._partition(G, resolution=1.2) == {"a": 0, "b": 0}
    assert native_calls == [[("a", "b", 0.25)]]
    assert wrapper_edges == [("a", "b", {"weight": "0.25", "confidence": "AMBIGUOUS"})]


def test_partition_is_invariant_to_edge_endpoint_orientation():
    """#3146: for an undirected graph, (a,b) and (b,a) are the same edge, but the
    orientation networkx yields can vary across builds/machines. _partition must
    canonicalise endpoints so the ordering fed to the clusterer — and thus the
    resulting communities — is identical regardless of how edges were inserted."""
    import random
    edges = [
        ("a1", "a2"), ("a1", "a3"), ("a2", "a3"), ("a3", "a4"),
        ("b1", "b2"), ("b1", "b3"), ("b2", "b3"), ("b3", "b4"),
        ("a1", "b1"),
    ]

    def build(order, flip):
        G = nx.Graph()
        for n in order:
            G.add_node(n)
        for (u, v) in edges:
            G.add_edge(v, u) if flip else G.add_edge(u, v)
        return G

    nodes = sorted({n for e in edges for n in e})
    forward = build(nodes, flip=False)
    shuffled = list(nodes)
    random.Random(0).shuffle(shuffled)
    flipped = build(shuffled, flip=True)

    from graphify.cluster import _partition
    assert _grouping(_partition(forward, 1.0)) == _grouping(_partition(flipped, 1.0)), (
        "partition drifted with edge-endpoint orientation / insertion order"
    )


# --- partition cache (topology-keyed) ---------------------------------------

def test_cache_hit_matches_fresh_recompute(tmp_path):
    """A warm cache must return byte-identical community assignment to a fresh
    (uncached) recompute on the same graph."""
    G = make_graph()
    fresh = cluster(G)
    cluster(G, cache_dir=tmp_path)  # warm the cache
    cache_file = tmp_path / ".graphify_partition_cache.json"
    assert cache_file.exists()
    cached = cluster(G, cache_dir=tmp_path)  # hit
    assert cached == fresh


def test_cache_miss_on_topology_change_recomputes(tmp_path, monkeypatch):
    """When the graph topology changes, the stale cache must be ignored and the
    fresh partition recomputed and re-persisted."""
    G = make_graph()
    cluster(G, cache_dir=tmp_path)
    old_hash = json.loads(
        (tmp_path / ".graphify_partition_cache.json").read_text()
    )["topology_hash"]

    # Add a node+edge: topology changes -> different hash -> recompute.
    H = G.copy()
    victim = sorted(H.nodes(), key=str)[0]
    H.add_node("brand_new_node")
    H.add_edge(victim, "brand_new_node")

    recompute_sentinel = {"called": False}
    import graphify.cluster as _cm
    real_partition = _cm._partition

    def _spy(*a, **kw):
        recompute_sentinel["called"] = True
        return real_partition(*a, **kw)

    monkeypatch.setattr(_cm, "_partition", _spy)
    out = cluster(H, cache_dir=tmp_path)
    assert recompute_sentinel["called"], "topology change must force a recompute"
    assert "brand_new_node" in {n for nodes in out.values() for n in nodes}
    new_hash = json.loads(
        (tmp_path / ".graphify_partition_cache.json").read_text()
    )["topology_hash"]
    assert new_hash != old_hash


def test_cache_fails_open_on_corrupt_sidecar(tmp_path):
    """A corrupt cache file must not raise: cluster() falls back to recompute."""
    G = make_graph()
    fresh = cluster(G)
    (tmp_path / ".graphify_partition_cache.json").write_text("{not valid json")
    out = cluster(G, cache_dir=tmp_path)
    assert out == fresh  # recomputed, and valid cache rewritten
    # the corrupt file was replaced by a valid one
    json.loads((tmp_path / ".graphify_partition_cache.json").read_text())


def test_score_all_single_pass_parity_and_no_subgraph_allocations(monkeypatch):
    """score_all must match per-community cohesion_score across Graph/DiGraph/MultiGraph
    without calling G.subgraph() for partitioned communities."""
    import pytest

    def _build(cls):
        G = cls()
        G.add_edges_from([("a", "b"), ("b", "c"), ("a", "a"), ("c", "d")])
        G.add_node("solo")
        return G

    for cls in (nx.Graph, nx.DiGraph, nx.MultiGraph):
        G = _build(cls)
        if cls is nx.DiGraph:
            G.add_edge("b", "a")  # reciprocal edge
        elif cls is nx.MultiGraph:
            G.add_edge("a", "b")  # parallel edge
        communities = {0: ["a", "b", "c"], 1: ["d"], 2: ["solo"]}
        expected = {cid: cohesion_score(G, nodes) for cid, nodes in communities.items()}

        def _forbid_subgraph(_nodes):
            raise AssertionError("score_all must not allocate SubGraphView for partitions")

        monkeypatch.setattr(G, "subgraph", _forbid_subgraph)
        got = score_all(G, communities)
        for cid in communities:
            assert got[cid] == pytest.approx(expected[cid])

    # Overlapping communities fall back to per-community cohesion_score cleanly.
    G = _build(nx.Graph)
    overlapping = {0: ["a", "b", "c"], 1: ["b", "c", "d"]}
    assert score_all(G, overlapping) == {
        cid: cohesion_score(G, nodes) for cid, nodes in overlapping.items()
    }
    assert score_all(G, {}) == {}


def test_cohesion_score_avoids_subgraph_allocation_across_graph_types(monkeypatch):
    import pytest

    for cls in (nx.Graph, nx.DiGraph, nx.MultiGraph):
        G = cls()
        G.add_edge("a", "b")
        G.add_edge("a", "a")  # self-loop must be excluded
        G.add_edge("b", "c")
        G.add_edge("c", "external")
        if cls is nx.DiGraph:
            G.add_edge("b", "a")  # reciprocal edge
        elif cls is nx.MultiGraph:
            G.add_edge("a", "b")  # parallel edge

        def _forbid_subgraph(_nodes):
            raise AssertionError("cohesion_score must not allocate SubGraphView")

        monkeypatch.setattr(G, "subgraph", _forbid_subgraph)
        # 2 unique pairs ({a,b}, {b,c}) out of 3 possible in {a, b, c}
        assert cohesion_score(G, ["a", "b", "c"]) == pytest.approx(2 / 3)
        assert cohesion_score(G, ["a", "b", "missing"]) == pytest.approx(1 / 3)
def test_ambiguous_scale_does_not_mutate_graph_and_subgraph_uses_native_fast_path():
    from graphify.cluster import _native_leiden, _sorted_native_edges, _stable_partition_graph

    G = nx.Graph()
    G.add_edge("a", "b", weight=2.0, confidence="AMBIGUOUS")
    G.add_edge("b", "c", weight=2.0, confidence="EXTRACTED")

    edges = _sorted_native_edges(G, ambiguous_scale=0.25)
    assert edges == [("a", "b", 0.5), ("b", "c", 2.0)]
    assert G["a"]["b"]["weight"] == 2.0

    stable = _stable_partition_graph(G, ambiguous_scale=0.25)
    assert stable["a"]["b"]["weight"] == 0.5
    assert stable["b"]["c"]["weight"] == 2.0
    assert G["a"]["b"]["weight"] == 2.0

    sub = G.subgraph(["a", "b", "c"])

    def _forbid_stable():
        raise AssertionError("undirected SubGraphView should use _sorted_native_edges fast path")

    res = _native_leiden(sub, 1.0, stable_graph=_forbid_stable, ambiguous_scale=0.25)
    assert res is None or set(res) == {"a", "b", "c"}


def test_cluster_digraph_uses_undirected_view_without_deepcopy(monkeypatch):
    import copy

    G = nx.DiGraph()
    G.add_edge("a", "b", weight=1.0, confidence="EXTRACTED")
    G.add_edge("b", "c", weight=1.0, confidence="AMBIGUOUS")
    G.add_edge("c", "a", weight=1.0, confidence="EXTRACTED")
    original_edges = [(u, v, dict(d)) for u, v, d in G.edges(data=True)]

    expected = cluster(G.to_undirected())

    def _forbid_deepcopy(*_args, **_kwargs):
        raise AssertionError("cluster(DiGraph) must not deepcopy via to_undirected(as_view=False)")

    monkeypatch.setattr(copy, "deepcopy", _forbid_deepcopy)
    monkeypatch.setattr(nx.classes.digraph, "deepcopy", _forbid_deepcopy)
    assert cluster(G) == expected
    assert [(u, v, dict(d)) for u, v, d in G.edges(data=True)] == original_edges


def test_cluster_digraph_conflicting_reciprocal_edges_match_copy():
    G = nx.DiGraph()
    G.add_edge("a", "b", weight=10.0, confidence="EXTRACTED")
    G.add_edge("b", "a", weight=0.1, confidence="AMBIGUOUS")
    G.add_edge("b", "c", weight=10.0, confidence="EXTRACTED")
    G.add_edge("c", "d", weight=10.0, confidence="EXTRACTED")
    G.add_edge("d", "c", weight=10.0, confidence="EXTRACTED")
    assert cluster(G) == cluster(G.to_undirected())


def test_cluster_digraph_reciprocal_edges_with_array_like_metadata():
    class _ArrayLike:
        def __ne__(self, other):
            raise ValueError("The truth value of an array is ambiguous")

    G = nx.DiGraph()
    G.add_edge("a", "b", weight=1.0, embedding=_ArrayLike())
    G.add_edge("b", "a", weight=1.0, embedding=_ArrayLike())
    G.add_edge("b", "c", weight=1.0)
    assert cluster(G) == cluster(G.to_undirected())


def test_cluster_string_weight_survives_louvain_fallback(monkeypatch):
    """A numeric-STRING weight ("2.5") must not crash the networkx-Louvain
    fallback. graspologic/native Leiden coerce their own edge list, so the bug
    is invisible wherever they are installed (including CI) — this test forces
    the fallback so the regression is actually exercised. See _stable_partition_graph.
    """
    import sys
    import graphify.cluster as cluster_mod

    monkeypatch.setattr(cluster_mod, "_native_leiden", lambda *a, **k: None)
    monkeypatch.setitem(sys.modules, "graspologic", None)
    monkeypatch.setitem(sys.modules, "graspologic.partition", None)

    G = nx.Graph()
    for n in "abcdef":
        G.add_node(n, label=n)
    G.add_edge("a", "b", weight="2.5", confidence="EXTRACTED")
    G.add_edge("b", "c", weight=3.0, confidence="EXTRACTED")
    G.add_edge("c", "d", weight=None, confidence="EXTRACTED")
    G.add_edge("d", "e", weight="bad", confidence="EXTRACTED")
    G.add_edge("e", "f", weight=float("nan"), confidence="EXTRACTED")
    G.add_edge("a", "f", weight=2, confidence="AMBIGUOUS")

    # Must not raise TypeError: int + str in networkx modularity().
    part = cluster_mod._partition(G, resolution=1.0, ambiguous_scale=0.5)
    assert set(part) == set(G.nodes)


# --- Regression tests for cluster fixes ----------------------------------------

def test_topology_hash_no_xor_self_cancellation():
    """Reciprocal edges in a DiGraph must not cancel out (XOR self-cancellation).
    Previously, XOR with identical edge hashes would cancel to 0, producing
    false cache collisions. Now modular addition is used, so H + H != 0."""
    from graphify.cluster import _topology_hash

    # Edgeless graph with nodes a, b
    G_empty = nx.DiGraph()
    G_empty.add_nodes_from(["a", "b"])
    h_empty = _topology_hash(G_empty, resolution=1.0, exclude_hubs_percentile=None, ambiguous_scale=0.5)

    # DiGraph with reciprocal edges a->b and b->a (same weight, confidence)
    G_recip = nx.DiGraph()
    G_recip.add_nodes_from(["a", "b"])
    G_recip.add_edge("a", "b", weight=1.0, confidence="EXTRACTED")
    G_recip.add_edge("b", "a", weight=1.0, confidence="EXTRACTED")
    h_recip = _topology_hash(G_recip, resolution=1.0, exclude_hubs_percentile=None, ambiguous_scale=0.5)

    # Hash must differ from edgeless graph (no XOR self-cancellation)
    assert h_recip != h_empty, "Reciprocal edges must not cancel out in DiGraph"


def test_topology_hash_multigraph_parallel_edges_no_cancellation():
    """Parallel edges in a MultiGraph must not cancel out (XOR self-cancellation)."""
    from graphify.cluster import _topology_hash

    G_empty = nx.MultiGraph()
    G_empty.add_nodes_from(["a", "b"])
    h_empty = _topology_hash(G_empty, resolution=1.0, exclude_hubs_percentile=None, ambiguous_scale=0.5)

    # MultiGraph with two identical parallel edges
    G_parallel = nx.MultiGraph()
    G_parallel.add_nodes_from(["a", "b"])
    G_parallel.add_edge("a", "b", weight=1.0, confidence="EXTRACTED")
    G_parallel.add_edge("a", "b", weight=1.0, confidence="EXTRACTED")
    h_parallel = _topology_hash(G_parallel, resolution=1.0, exclude_hubs_percentile=None, ambiguous_scale=0.5)

    assert h_parallel != h_empty, "Parallel edges must not cancel out in MultiGraph"


def test_topology_hash_negative_zero_normalized():
    """-0.0 and 0.0 edge weights must produce the same topology hash."""
    from graphify.cluster import _topology_hash

    G_pos = nx.Graph()
    G_pos.add_edge("a", "b", weight=0.0, confidence="EXTRACTED")
    h_pos = _topology_hash(G_pos, resolution=1.0, exclude_hubs_percentile=None, ambiguous_scale=0.5)

    G_neg = nx.Graph()
    G_neg.add_edge("a", "b", weight=-0.0, confidence="EXTRACTED")
    h_neg = _topology_hash(G_neg, resolution=1.0, exclude_hubs_percentile=None, ambiguous_scale=0.5)

    assert h_pos == h_neg, "-0.0 and 0.0 must hash identically"


def test_topology_hash_undirected_insertion_order_invariant():
    """Undirected edge insertion order must not affect topology hash."""
    from graphify.cluster import _topology_hash

    G1 = nx.Graph()
    G1.add_nodes_from(["a", "b", "c"])
    G1.add_edge("a", "b", weight=1.0, confidence="EXTRACTED")
    G1.add_edge("b", "c", weight=1.0, confidence="EXTRACTED")

    G2 = nx.Graph()
    G2.add_nodes_from(["a", "b", "c"])
    G2.add_edge("b", "c", weight=1.0, confidence="EXTRACTED")
    G2.add_edge("a", "b", weight=1.0, confidence="EXTRACTED")

    h1 = _topology_hash(G1, resolution=1.0, exclude_hubs_percentile=None, ambiguous_scale=0.5)
    h2 = _topology_hash(G2, resolution=1.0, exclude_hubs_percentile=None, ambiguous_scale=0.5)

    assert h1 == h2, "Undirected insertion order must not affect hash"


def test_native_leiden_fallback_applies_ambiguous_scale(monkeypatch):
    """_native_leiden fallback path must apply ambiguous_scale to AMBIGUOUS edges."""
    import graphify.cluster as cl

    # Force fallback by making _sorted_native_edges return None
    G = nx.Graph()
    G.add_nodes_from(["a", "b", "c"])
    G.add_edge("a", "b", weight=1.0, confidence="AMBIGUOUS")
    G.add_edge("b", "c", weight=1.0, confidence="EXTRACTED")

    # Monkeypatch graspologic_native to not be available
    monkeypatch.setitem(sys.modules, "graspologic_native", None)
    monkeypatch.setitem(sys.modules, "graspologic.partition", None)

    # Force the fallback path by making _sorted_native_edges return None
    monkeypatch.setattr(cl, "_sorted_native_edges", lambda *a, **kw: None)

    # Call _native_leiden with ambiguous_scale=0.25
    # The fallback path should use _effective_weight which applies ambiguous_scale
    # We capture the edges passed to the native binding by mocking the binding
    calls = []

    def mock_leiden(*, edges, **kwargs):
        calls.append(edges)
        return 0.0, {"a": 1, "b": 1, "c": 1}

    monkeypatch.setitem(sys.modules, "graspologic_native", SimpleNamespace(leiden=mock_leiden))

    # Call _native_leiden with the fallback path
    cl._native_leiden(G, 1.0, ambiguous_scale=0.25)

    # Verify the fallback path uses _effective_weight (which applies ambiguous_scale)
    # AMBIGUOUS edge weight should be scaled: 1.0 * 0.25 = 0.25
    assert calls == [[("a", "b", 0.25), ("b", "c", 1.0)]], f"Expected scaled weights, got {calls}"


def test_native_leiden_fallback_does_not_double_scale_a_prescaled_stable_graph(monkeypatch):
    """When a stable_graph is supplied it is already ambiguous-scaled by
    _stable_partition_graph; the fallback path must take its weights as-is and
    NOT apply ambiguous_scale a second time (the production call always passes
    stable_graph)."""
    import graphify.cluster as cl

    raw = nx.Graph()
    raw.add_nodes_from(["a", "b", "c"])
    raw.add_edge("a", "b", weight=1.0, confidence="AMBIGUOUS")
    raw.add_edge("b", "c", weight=1.0, confidence="EXTRACTED")

    # The stable graph as _stable_partition_graph hands it over: the AMBIGUOUS
    # edge already multiplied by ambiguous_scale (1.0 * 0.25 = 0.25), confidence kept.
    stable = nx.Graph()
    stable.add_nodes_from(["a", "b", "c"])
    stable.add_edge("a", "b", weight=0.25, confidence="AMBIGUOUS")
    stable.add_edge("b", "c", weight=1.0, confidence="EXTRACTED")

    monkeypatch.setattr(cl, "_sorted_native_edges", lambda *a, **kw: None)
    calls = []

    def mock_leiden(*, edges, **kwargs):
        calls.append(edges)
        return 0.0, {"a": 1, "b": 1, "c": 1}

    monkeypatch.setitem(sys.modules, "graspologic_native", SimpleNamespace(leiden=mock_leiden))

    cl._native_leiden(raw, 1.0, stable_graph=lambda: stable, ambiguous_scale=0.25)

    # Single scaling: the pre-scaled 0.25 is used as-is, not 0.25 * 0.25 = 0.0625.
    assert calls == [[("a", "b", 0.25), ("b", "c", 1.0)]], f"double-scaled: {calls}"


def test_ambiguous_scale_env_validation(monkeypatch):
    """GRAPHIFY_AMBIGUOUS_SCALE must reject NaN, inf, and negative values."""
    from graphify.cluster import cluster

    G = nx.Graph()
    G.add_edge("a", "b", weight=1.0, confidence="AMBIGUOUS")
    G.add_edge("b", "c", weight=1.0, confidence="EXTRACTED")

    # Test NaN
    monkeypatch.setenv("GRAPHIFY_AMBIGUOUS_SCALE", "nan")
    communities = cluster(G, ambiguous_scale=0.5)
    # Should fall back to default 0.5, not crash
    assert sum(len(v) for v in communities.values()) == G.number_of_nodes()

    # Test inf
    monkeypatch.setenv("GRAPHIFY_AMBIGUOUS_SCALE", "inf")
    communities = cluster(G, ambiguous_scale=0.5)
    assert sum(len(v) for v in communities.values()) == G.number_of_nodes()

    # Test negative
    monkeypatch.setenv("GRAPHIFY_AMBIGUOUS_SCALE", "-1.0")
    communities = cluster(G, ambiguous_scale=0.5)
    assert sum(len(v) for v in communities.values()) == G.number_of_nodes()

    # Valid value should work
    monkeypatch.setenv("GRAPHIFY_AMBIGUOUS_SCALE", "0.25")
    communities = cluster(G, ambiguous_scale=0.5)
    assert sum(len(v) for v in communities.values()) == G.number_of_nodes()


def test_exclude_hubs_percentile_out_of_range_is_rejected():
    """exclude_hubs_percentile outside [0, 100] fails closed with a clear error
    (never an IndexError), while a valid percentile still works."""
    from graphify.cluster import cluster

    G = nx.Graph()
    for i in range(5):
        G.add_node(f"n{i}")
    for i in range(4):
        G.add_edge(f"n{i}", f"n{i+1}")

    for bad in (105, -5):
        with pytest.raises(ValueError, match="between 0 and 100"):
            cluster(G, exclude_hubs_percentile=bad)

    # Valid percentile should work
    communities = cluster(G, exclude_hubs_percentile=90)
    assert sum(len(v) for v in communities.values()) == G.number_of_nodes()


def test_load_cached_partition_rejects_string_nodes():
    """_load_cached_partition must reject string nodes (not list) to avoid corruption."""
    import tempfile
    from pathlib import Path
    from graphify.cluster import _load_cached_partition, _store_cached_partition, _topology_hash

    G = nx.Graph()
    G.add_edge("a", "b")
    G.add_edge("b", "c")

    with tempfile.TemporaryDirectory() as tmp:
        cache_path = Path(tmp) / ".graphify_partition_cache.json"

        # Compute a valid hash
        topo_hash = _topology_hash(G, resolution=1.0, exclude_hubs_percentile=None, ambiguous_scale=0.5)

        # Write a corrupted cache entry where nodes is a string "abc"
        # instead of a list ["a", "b", "c"]
        import json
        corrupted = {
            "version": 1,
            "topology_hash": topo_hash,
            "communities": {
                "0": "abc"  # String instead of list - would become ["a", "b", "c"] if accepted
            }
        }
        cache_path = Path(tmp) / "corrupt_cache.json"
        cache_path.write_text(json.dumps(corrupted))

        # Must return None (fail open) instead of silently corrupting
        result = _load_cached_partition(cache_path, topo_hash)
        assert result is None, "Corrupted cache with string nodes must be rejected"

        # Valid list should still work
        valid = {
            "version": 1,
            "topology_hash": topo_hash,
            "communities": {
                "0": ["a", "b", "c"]
            }
        }
        cache_path.write_text(json.dumps(valid))
        result = _load_cached_partition(cache_path, topo_hash)
        assert result == {0: ["a", "b", "c"]}


def test_induced_rows_native_leiden_matches_subgraph(monkeypatch):
    """_sorted_native_edges and _partition with induced rows match G.subgraph(nodes)
    without constructing a NetworkX SubGraph view."""
    from graphify.cluster import _induced_rows, _partition, _sorted_native_edges

    G = nx.Graph()
    G.add_edge("a", "b", confidence="EXTRACTED", weight=1.0)
    G.add_edge("b", "c", confidence="AMBIGUOUS", weight=2.0)
    G.add_edge("a", "c", confidence="INFERRED")
    G.add_edge("a", "a", confidence="EXTRACTED", weight=0.5)
    # External edges and disconnected nodes that must be excluded
    G.add_edge("c", "ext1", confidence="EXTRACTED", weight=5.0)
    G.add_edge("ext1", "ext2", confidence="EXTRACTED", weight=1.0)
    G.add_node("isolated_in")

    subset = ["isolated_in", "c", "a", "b"]
    induced = _induced_rows(G, subset)

    expected_edges = _sorted_native_edges(G.subgraph(subset), ambiguous_scale=0.35)
    actual_edges = _sorted_native_edges(G, ambiguous_scale=0.35, induced=induced)
    assert actual_edges == expected_edges

    expected_partition = _partition(G.subgraph(subset).copy(), resolution=1.0, ambiguous_scale=0.35)

    def _forbid_subgraph(*args, **kwargs):
        raise AssertionError("G.subgraph should not be called when induced rows are used")

    monkeypatch.setattr(G, "subgraph", _forbid_subgraph)
    actual_partition = _partition(G, resolution=1.0, ambiguous_scale=0.35, nodes=subset)
    assert actual_partition == expected_partition
