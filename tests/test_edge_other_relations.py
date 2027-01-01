"""A different-relation collision must not erase the replaced relation's sites (#6281).

`build_from_json` keeps one edge per node pair. When two specific relations meet
on one pair (`calls` and `contains`, `calls` and `indirect_call`), which one
survives is deliberately unranked (test_relation_collapse_precedence). The
loser's provenance used to vanish with it: a function that defines a nested
function and calls it kept only the `contains` edge, and every call site was
gone from graph.json.

The winner now records the replaced relation's sites in `other_relations`, each
tagged with its relation. `also_seen` keeps meaning "this same relation was seen
here too" and never takes another relation's sites (#5490).
"""
from __future__ import annotations

import pytest
from networkx.readwrite import json_graph

from graphify.build import build_from_json, edge_data


def _node(nid):
    return {"id": nid, "label": f"{nid}()", "file_type": "code",
            "source_file": "m.py", "source_location": "L1", "_origin": "ast"}


def _edge(relation, line, src="a", tgt="b", **kw):
    return {"source": src, "target": tgt, "relation": relation,
            "confidence": "EXTRACTED", "source_file": "m.py",
            "source_location": f"L{line}", "weight": 1.0, "_origin": "ast", **kw}


def _site(relation, line):
    return {"relation": relation, "confidence": "EXTRACTED",
            "source_file": "m.py", "source_location": f"L{line}"}


def _build(edges, **kw):
    return build_from_json({"nodes": [_node("a"), _node("b")], "edges": edges,
                            "hyperedges": []}, **kw)


def _rebuild(G, extra_edges=()):
    """Re-feed a written graph.json through the build, as `graphify update` does."""
    data = json_graph.node_link_data(G, edges="links")
    for link in data["links"]:
        link.pop("_src", None)
        link.pop("_tgt", None)
    return build_from_json({"nodes": data["nodes"], "edges": data["links"] + list(extra_edges),
                            "hyperedges": []})


def _ab(G):
    return edge_data(G, "a", "b")


# ---------------------------------------------------------------------------
# The reported cases
# ---------------------------------------------------------------------------

def test_calls_replaced_by_indirect_call_keeps_every_call_site():
    d = _ab(_build([_edge("calls", 10), _edge("calls", 20), _edge("indirect_call", 30)]))
    assert d["relation"] == "indirect_call"
    assert d["source_location"] == "L30"
    assert "also_seen" not in d
    assert d["other_relations"] == [_site("calls", 10), _site("calls", 20)]


def test_calls_replaced_by_contains_keeps_the_call_site():
    d = _ab(_build([_edge("calls", 10), _edge("contains", 20)]))
    assert d["relation"] == "contains"
    assert d["other_relations"] == [_site("calls", 10)]


def test_same_relation_collision_is_unchanged():
    d = _ab(_build([_edge("calls", 10), _edge("calls", 20)]))
    assert d["relation"] == "calls"
    assert d["also_seen"] == [{"confidence": "EXTRACTED", "source_file": "m.py", "source_location": "L10"}]
    assert "other_relations" not in d


@pytest.mark.parametrize("directed", [False, True])
def test_result_does_not_depend_on_input_order(directed):
    edges = [_edge("calls", 10), _edge("calls", 20), _edge("indirect_call", 30)]
    forward = _ab(_build(edges, directed=directed))
    backward = _ab(_build(list(reversed(edges)), directed=directed))
    assert forward["other_relations"] == backward["other_relations"]
    assert forward["other_relations"] == [_site("calls", 10), _site("calls", 20)]


def test_three_relations_keep_both_losers():
    d = _ab(_build([_edge("calls", 10), _edge("contains", 2), _edge("indirect_call", 30)]))
    assert d["relation"] == "indirect_call"
    assert d["other_relations"] == [_site("calls", 10), _site("contains", 2)]


# ---------------------------------------------------------------------------
# What must not change
# ---------------------------------------------------------------------------

def test_winner_keeps_only_its_own_also_seen():
    """The replaced relation's sites must not leak into also_seen (#5490)."""
    d = _ab(_build([_edge("calls", 10), _edge("calls", 20),
                    _edge("indirect_call", 30), _edge("indirect_call", 40)]))
    assert d["also_seen"] == [{"confidence": "EXTRACTED", "source_file": "m.py", "source_location": "L30"}]
    assert {e["relation"] for e in d["other_relations"]} == {"calls"}


def test_generic_loser_is_not_recorded():
    """A generic relation still loses silently to a specific one; out of scope here."""
    for edges in ([_edge("references", 5), _edge("calls", 10)],
                  [_edge("calls", 10), _edge("references", 5)]):
        d = _ab(_build(edges))
        assert d["relation"] == "calls"
        assert "other_relations" not in d


def test_opposite_direction_loser_on_undirected_pair_is_not_recorded():
    """On an undirected pair an entry could not say which way it ran."""
    d = _ab(_build([_edge("calls", 10, src="b", tgt="a"), _edge("inherits", 3)]))
    assert "other_relations" not in d


def test_directed_graph_keeps_both_arcs_and_records_nothing():
    G = _build([_edge("calls", 10, src="b", tgt="a"), _edge("inherits", 3)], directed=True)
    assert G.number_of_edges() == 2
    assert "other_relations" not in edge_data(G, "a", "b")
    assert "other_relations" not in edge_data(G, "b", "a")


def test_edge_count_is_unchanged():
    G = _build([_edge("calls", 10), _edge("contains", 20)])
    assert G.number_of_edges() == 1


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------

def test_rebuild_from_written_graph_is_idempotent():
    edges = [_edge("calls", 10), _edge("calls", 20), _edge("indirect_call", 30)]
    first = _ab(_build(edges))
    again = _ab(_rebuild(_build(edges)))
    assert again["other_relations"] == first["other_relations"]


def test_rebuild_with_fresh_copies_of_the_same_edges_is_idempotent():
    edges = [_edge("calls", 10), _edge("calls", 20), _edge("indirect_call", 30)]
    G = _build(edges)
    again = _ab(_rebuild(G, extra_edges=[dict(e) for e in edges]))
    assert again["relation"] == "indirect_call"
    assert again["other_relations"] == [_site("calls", 10), _site("calls", 20)]
    assert "also_seen" not in again


def test_entries_survive_a_same_relation_collision():
    """A stored edge with other_relations meeting a fresh copy of its relation
    keeps the entries, whichever copy wins."""
    stored = _edge("indirect_call", 30, other_relations=[_site("calls", 10)])
    for edges in ([stored, _edge("indirect_call", 30)], [_edge("indirect_call", 30), stored]):
        d = _ab(_build([dict(e) for e in edges]))
        assert d["other_relations"] == [_site("calls", 10)]


def test_malformed_other_relations_on_disk_is_sanitized():
    bad = _edge("contains", 20, other_relations=[
        "junk", None, {"source_location": "L1"}, {"relation": ""},
        {"relation": "calls", "confidence": "EXTRACTED", "source_location": ["L9"],
         "confidence_score": "nan", "extra": "dropped"},
        {"relation": "calls", "confidence": "EXTRACTED", "source_location": ["L9"]},
    ])
    d = _ab(_build([bad]))
    assert d["other_relations"] == [{"relation": "calls", "confidence": "EXTRACTED"}]


def test_entry_naming_the_winners_relation_folds_into_also_seen():
    stored = _edge("contains", 20, other_relations=[_site("contains", 7), _site("calls", 10)])
    d = _ab(_build([stored]))
    assert d["other_relations"] == [_site("calls", 10)]
    assert d["also_seen"] == [{"confidence": "EXTRACTED", "source_file": "m.py", "source_location": "L7"}]


# ---------------------------------------------------------------------------
# End to end
# ---------------------------------------------------------------------------

def test_python_nested_function_keeps_its_call_sites(tmp_path):
    """`outer` defines `inner` and calls it twice: the pair keeps `contains`,
    and both calls are still in the graph."""
    from graphify.extract import extract

    src = tmp_path / "m.py"
    src.write_text(
        "def outer():\n"
        "    def inner():\n"
        "        return 1\n"
        "    inner()\n"
        "    return inner()\n"
    )
    ext = extract([src], cache_root=tmp_path)
    G = build_from_json(ext, root=tmp_path)
    d = edge_data(G, "m_outer", "m_outer_inner")
    assert d["relation"] == "contains"
    assert [(e["relation"], e["source_location"]) for e in d["other_relations"]] == [
        ("calls", "L4"), ("calls", "L5"),
    ]
