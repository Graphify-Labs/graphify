"""Exact comparison for incremental update output (#5855)."""
from copy import deepcopy

import pytest

from graphify.watch import _same_graph


@pytest.mark.parametrize("key", ["nodes", "links", "edges", "hyperedges"])
def test_graph_comparison_preserves_multiplicity_and_json_types(key):
    a = {"id": "a", "weight": 1}
    b = {"id": "b", "weight": 2}
    original = {key: [a, a, b], "built_at_commit": "old"}
    before = deepcopy(original)
    assert _same_graph(original, {key: [b, a, dict(reversed(list(a.items())))], "directed": False})
    assert original == before
    assert not _same_graph(original, {key: [a, b, b]})
    for weight in (True, 1.0, "1"):
        assert not _same_graph(original, {key: [a, b, dict(a, weight=weight)]})


def test_graph_comparison_keeps_metadata_and_nested_order():
    assert not _same_graph({"nodes": []}, {})
    assert not _same_graph({"directed": True}, {})
    assert not _same_graph({"labels": [1, 2]}, {"labels": [2, 1]})
    assert not _same_graph({"edges": [{"path": [1, 2]}]}, {"edges": [{"path": [2, 1]}]})


def test_legacy_graph_without_hyperedges_matches_empty_collection():
    legacy = {"nodes": [], "edges": []}
    current = dict(legacy, hyperedges=[])
    assert _same_graph(legacy, current)
    assert _same_graph(current, legacy)
    assert not _same_graph(legacy, dict(legacy, hyperedges=[{"nodes": ["a", "b"]}]))
    assert not _same_graph(legacy, dict(legacy, hyperedges=None))
    assert "hyperedges" not in legacy
