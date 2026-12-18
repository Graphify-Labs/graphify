"""The cheap changed-graph check may only ever answer "different" (#5744)."""
from __future__ import annotations

import json

from graphify.watch import (
    _canonical_graph_for_compare,
    _surely_different,
    _topology_signature_for_compare,
)


def _graph(*locations: str) -> dict:
    return {
        "nodes": [{"id": f"n{i}", "source_location": loc} for i, loc in enumerate(locations)],
        "links": [{"source": "n0", "target": "n1", "relation": "calls"}],
        "hyperedges": [],
    }


def _exact_equal(a: dict, b: dict) -> bool:
    def dump(fn, g):
        return json.dumps(fn(g), sort_keys=True, ensure_ascii=False, default=str)
    return all(
        dump(fn, a) == dump(fn, b)
        for fn in (_topology_signature_for_compare, _canonical_graph_for_compare)
    )


def test_count_change_is_different():
    a, b = _graph("L1", "L2"), _graph("L1", "L2", "L3")
    assert _surely_different(a, b)
    assert not _exact_equal(a, b)


def test_shifted_location_is_different():
    a, b = _graph("L1", "L2"), _graph("L3", "L4")
    assert _surely_different(a, b)
    assert not _exact_equal(a, b)


def test_equal_or_reordered_graphs_are_undecided():
    a = _graph("L1", "L2")
    b = _graph("L1", "L2")
    b["nodes"].reverse()
    b["nodes"][0]["community"] = 3
    assert not _surely_different(a, b)


def test_uncomparable_shapes_are_undecided():
    a = _graph("L1", "L2")
    for b in (
        {**a, "nodes": a["nodes"] + ["not a dict"]},
        {**a, "nodes": [{"id": ["x"], "source_location": "L1"}, a["nodes"][1]]},
        {**a, "nodes": [{"id": 1, "source_location": "L9"}, a["nodes"][1]]},
        {**a, "nodes": [{"id": "n0", "source_location": [1]}, a["nodes"][1]]},
        {"nodes": a["nodes"], "edges": a["links"] * 2},
        {"nodes": None, "links": a["links"]},
    ):
        assert not _surely_different(a, b)
