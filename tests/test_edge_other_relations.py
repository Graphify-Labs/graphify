"""A different-relation collision must not erase the losing edge's call sites (#6281).

`build_from_json` keeps one edge per node pair. When the two edges carry the
same relation, the loser's provenance is folded into `also_seen` (#4881). When
they carry different specific relations, one relation survives by design
(test_relation_collapse_precedence pins the choice) — but the loser used to
vanish with no trace: the surviving edge's `also_seen` stayed empty and every
call site of the losing relation left graph.json. The winner now records the
loser under `other_relations`, a separate field, because `also_seen` means
"the same relation was seen here too" and mixing relations into it makes a
full build and `graphify update` disagree (#5490).
"""
from __future__ import annotations

from networkx.readwrite import json_graph

from graphify.build import build_from_json, edge_data


def _node(nid):
    return {"id": nid, "label": f"{nid}()", "file_type": "code",
            "source_file": "m.py", "source_location": "L1", "_origin": "ast"}


def _edge(relation, line):
    return {"source": "a", "target": "b", "relation": relation,
            "confidence": "EXTRACTED", "source_file": "m.py",
            "source_location": f"L{line}", "weight": 1.0, "_origin": "ast"}


def _extraction(lines=(10,), relation="calls"):
    return {
        "nodes": [_node("a"), _node("b")],
        "edges": [_edge(relation, line) for line in lines],
        "hyperedges": [],
    }


def _pair(G):
    return edge_data(G, "a", "b")


def test_indirect_call_collision_keeps_the_call_sites():
    """57 direct calls and one indirect call on one pair: the surviving
    indirect_call edge keeps every direct call site (#6281's real case)."""
    ext = _extraction(lines=(10, 20), relation="calls")
    ext["edges"].append(_edge("indirect_call", 30))
    d = _pair(build_from_json(ext))
    assert d["relation"] == "indirect_call"
    assert d["source_location"] == "L30"
    assert d["other_relations"] == [
        {"relation": "calls", "confidence": "EXTRACTED",
         "source_file": "m.py", "source_location": "L10"},
        {"relation": "calls", "confidence": "EXTRACTED",
         "source_file": "m.py", "source_location": "L20"},
    ]
    # also_seen keeps its meaning: the same relation seen here too (#5490).
    assert "also_seen" not in d


def test_contains_collision_keeps_the_call_site():
    """A nested function's `calls` edge loses to its owner's `contains` edge;
    the call site survives on the surviving edge."""
    ext = _extraction(lines=(10,), relation="calls")
    ext["edges"].append(_edge("contains", 20))
    d = _pair(build_from_json(ext))
    assert d["relation"] == "contains"
    assert d["other_relations"] == [
        {"relation": "calls", "confidence": "EXTRACTED",
         "source_file": "m.py", "source_location": "L10"},
    ]


def test_three_relations_on_one_pair_all_keep_their_sites():
    """A third relation replacing the winner must not drop the sites the
    previous collision already recorded."""
    ext = _extraction(lines=(10,), relation="calls")
    ext["edges"].append(_edge("contains", 20))
    ext["edges"].append(_edge("indirect_call", 30))
    d = _pair(build_from_json(ext))
    assert d["relation"] == "indirect_call"
    assert [(e["relation"], e["source_location"]) for e in d["other_relations"]] == [
        ("calls", "L10"), ("contains", "L20"),
    ]


def test_winner_keeps_only_its_own_top_level_evidence():
    """The winner's own confidence / line stay untouched; the loser's live
    only under other_relations."""
    loser = _edge("calls", 10)
    loser["confidence_score"] = 0.4
    ext = _extraction()
    ext["edges"] = [loser, _edge("contains", 20)]
    d = _pair(build_from_json(ext))
    assert d["relation"] == "contains"
    assert "confidence_score" not in d
    assert d["source_location"] == "L20"
    assert d["other_relations"][0]["confidence_score"] == 0.4


def test_rebuild_from_written_graph_is_idempotent():
    """Re-feeding a written graph next to fresh edges neither duplicates nor
    loses the recorded relations."""
    ext = _extraction(lines=(10, 20), relation="calls")
    ext["edges"].append(_edge("indirect_call", 30))
    G = build_from_json(ext)
    data = json_graph.node_link_data(G, edges="links")
    for link in data["links"]:
        link.pop("_src", None)
        link.pop("_tgt", None)
    again = {"nodes": data["nodes"],
             "edges": data["links"] + [_edge("calls", 10), _edge("calls", 20)],
             "hyperedges": []}
    d = _pair(build_from_json(again))
    assert d["relation"] == "indirect_call"
    assert [(e["relation"], e["source_location"]) for e in d["other_relations"]] == [
        ("calls", "L10"), ("calls", "L20"),
    ]


def test_malformed_other_relations_on_disk_are_sanitized():
    edge = _edge("indirect_call", 30)
    edge["other_relations"] = ["junk", None, {"relation": []}, {"relation": "calls"}]
    ext = _extraction(lines=(10,), relation="calls")
    ext["edges"].append(edge)
    d = _pair(build_from_json(ext))
    assert d["other_relations"] == [
        {"relation": "calls", "confidence": "EXTRACTED",
         "source_file": "m.py", "source_location": "L10"},
    ]


def test_same_relation_collision_still_folds_into_also_seen():
    """#4881 behaviour is unchanged: same-relation evidence never lands in
    other_relations."""
    d = _pair(build_from_json(_extraction(lines=(10, 20))))
    assert d["relation"] == "calls"
    assert d["source_location"] == "L20"
    assert [e["source_location"] for e in d["also_seen"]] == ["L10"]
    assert "other_relations" not in d


def test_malformed_list_relation_provenance_does_not_crash():
    """A saved other_relations entry whose relation is a non-empty list (not a
    string) used to blow up the dedupe key with ``TypeError: unhashable``; it
    is sanitized away like the other malformed shapes (#6285)."""
    edge = _edge("indirect_call", 30)
    edge["other_relations"] = [
        {"relation": ["calls"], "confidence": "EXTRACTED",
         "source_file": "m.py", "source_location": "L10"},
        {"relation": "contains", "confidence": "EXTRACTED",
         "source_file": "m.py", "source_location": "L20"},
    ]
    ext = _extraction(lines=(10,), relation="calls")
    ext["edges"].append(edge)
    d = _pair(build_from_json(ext))
    assert sorted((e["relation"], e["source_location"]) for e in d["other_relations"]) == [
        ("calls", "L10"),
        ("contains", "L20"),
    ]
