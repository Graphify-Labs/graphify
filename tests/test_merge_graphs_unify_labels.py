"""Opt-in cross-graph label unification for `merge-graphs` (#5694).

Default `merge-graphs` behavior is unchanged: each input is namespaced and
composed, so identical concepts in separate document graphs stay disconnected.
`--unify-labels` adds a conservative exact-`_norm_label` merge for non-code
nodes across input graphs only.
"""
from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path

import networkx as nx
import pytest

from graphify.build import _norm_label, unify_non_code_labels

PYTHON = sys.executable


def _run(args, cwd):
    return subprocess.run([PYTHON, "-m", "graphify"] + args, cwd=cwd,
                          capture_output=True, text=True, encoding="utf-8")


def _write_graph(path: Path, nodes: list[dict], links: list[dict] | None = None,
                 hyperedges: list[dict] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict = {
        "directed": False, "multigraph": False, "graph": {},
        "nodes": nodes, "links": links or [],
    }
    if hyperedges is not None:
        data["graph"]["hyperedges"] = hyperedges
        data["hyperedges"] = hyperedges
    path.write_text(json.dumps(data), encoding="utf-8")


def _node(nid: str, label: str, file_type: str = "concept", **attrs) -> dict:
    return {"id": nid, "label": label, "file_type": file_type, **attrs}


def _link(src: str, tgt: str, relation: str = "references", **attrs) -> dict:
    return {
        "source": src, "target": tgt, "relation": relation,
        "_src": src, "_tgt": tgt, **attrs,
    }


def _load(path: Path) -> tuple[dict[str, dict], list[dict]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {n["id"]: n for n in data["nodes"]}, data["links"]


def _unify(nodes: list[dict], edges: list[tuple] | list[dict] | None = None,
           graph_cls=nx.Graph, **graph_attrs):
    G = graph_cls()
    for n in nodes:
        G.add_node(n["id"], **{k: v for k, v in n.items() if k != "id"})
    for e in edges or []:
        if isinstance(e, dict):
            d = dict(e)
            u, v = d.pop("source"), d.pop("target")
            G.add_edge(u, v, **d)
        else:
            u, v, d = e
            G.add_edge(u, v, **dict(d))
    G.graph.update(graph_attrs)
    return G, unify_non_code_labels(G)


# ── CLI: default off vs opt-in ───────────────────────────────────────────────

def test_cli_merge_graphs_default_stays_disconnected_and_has_no_flag_effect(tmp_path):
    a = tmp_path / "topic_a" / "graphify-out" / "graph.json"
    b = tmp_path / "topic_b" / "graphify-out" / "graph.json"
    _write_graph(a, [
        _node("kg_a", "Knowledge Graph", source_file="topic_a/a.md"),
        _node("parse_a", "parse", file_type="code", source_file="topic_a/p.py"),
    ])
    _write_graph(b, [
        _node("kg_b", "knowledge-graph", source_file="topic_b/b.md"),
        _node("parse_b", "parse", file_type="code", source_file="topic_b/p.py"),
    ])
    out = tmp_path / "merged.json"

    r = _run(["merge-graphs", str(a), str(b), "--out", str(out)], tmp_path)
    assert r.returncode == 0, r.stderr
    nodes, links = _load(out)
    assert set(nodes) == {"topic_a::kg_a", "topic_a::parse_a",
                          "topic_b::kg_b", "topic_b::parse_b"}
    assert "repos" not in nodes["topic_a::kg_a"]
    assert nodes["topic_a::kg_a"]["repo"] == "topic_a"
    assert "non-code" not in r.stdout
    assert links == []


def test_cli_merge_graphs_unify_labels_merges_cross_graph_noncode(tmp_path):
    a = tmp_path / "topic_a" / "graphify-out" / "graph.json"
    b = tmp_path / "topic_b" / "graphify-out" / "graph.json"
    c = tmp_path / "topic_c" / "graphify-out" / "graph.json"
    _write_graph(a, [
        _node("doc_a", "Guide", file_type="document", source_file="topic_a/guide.md"),
        _node("kg_a", "Knowledge Graph", source_file="topic_a/guide.md"),
        _node("parse_a", "parse", file_type="code", source_file="topic_a/parser.py"),
        _node("blank_a", "   ", source_file="topic_a/guide.md"),
    ], [
        _link("doc_a", "kg_a", source_file="topic_a/guide.md", source_location="L3",
              confidence="EXTRACTED"),
        _link("parse_a", "kg_a", relation="uses", source_file="topic_a/guide.md",
              source_location="L7", confidence="INFERRED"),
    ])
    _write_graph(b, [
        _node("doc_b", "Notes", file_type="document", source_file="topic_b/notes.md"),
        _node("kg_b", "knowledge-graph", source_file="topic_b/notes.md"),
        _node("parse_b", "parse", file_type="code", source_file="topic_b/parser.py"),
        _node("blank_b", "", source_file="topic_b/notes.md"),
    ], [
        _link("doc_b", "kg_b", source_file="topic_b/notes.md", source_location="L4",
              confidence="EXTRACTED"),
        _link("parse_b", "kg_b", relation="uses", source_file="topic_b/notes.md",
              source_location="L8", confidence="INFERRED"),
    ])
    _write_graph(c, [
        _node("doc_c", "Reference", file_type="document", source_file="topic_c/ref.md"),
        _node("kg_c", "  Knowledge   Graph! ", source_file="topic_c/ref.md"),
    ], [
        _link("doc_c", "kg_c", source_file="topic_c/ref.md", source_location="L2",
              confidence="EXTRACTED"),
    ])
    out = tmp_path / "merged.json"

    r = _run(["merge-graphs", str(a), str(b), str(c), "--out", str(out),
              "--unify-labels"], tmp_path)
    assert r.returncode == 0, r.stderr
    assert "unified 2 non-code node(s) across inputs by normalized label" in r.stdout
    assert "Merged 3 graphs -> 8 nodes, 5 edges" in r.stdout
    data = json.loads(out.read_text(encoding="utf-8"))
    nodes = {n["id"]: n for n in data["nodes"]}
    # all three normalized-equal source-backed concepts collapse to min id
    assert "topic_a::kg_a" in nodes
    assert "topic_b::kg_b" not in nodes and "topic_c::kg_c" not in nodes
    assert nodes["topic_a::kg_a"]["repos"] == ["topic_a", "topic_b", "topic_c"]
    # code nodes with identical labels are untouched
    assert {"topic_a::parse_a", "topic_b::parse_b"} <= set(nodes)
    # blank/whitespace labels never unify
    assert {"topic_a::blank_a", "topic_b::blank_b"} <= set(nodes)
    # every edge was rewired to the survivor; no dangling endpoints or self-loops
    node_ids = set(nodes)
    for link in data["links"]:
        assert link["source"] in node_ids and link["target"] in node_ids
        assert link["source"] != link["target"]
        assert "kg_b" not in link["source"] and "kg_c" not in link["source"]
        assert "kg_b" not in link["target"] and "kg_c" not in link["target"]
    # the three topic inputs are connected through the unified concept
    G = nx.Graph()
    G.add_nodes_from(node_ids)
    G.add_edges_from((l["source"], l["target"]) for l in data["links"])
    component = max(nx.connected_components(G), key=len)
    assert {"topic_a::kg_a", "topic_a::doc_a", "topic_a::parse_a",
            "topic_b::doc_b", "topic_b::parse_b",
            "topic_c::doc_c"} <= component


def test_cli_help_advertises_unify_labels(tmp_path):
    r = _run(["--help"], tmp_path)
    assert r.returncode == 0, r.stderr
    block = r.stdout[r.stdout.index("  merge-graphs <g1> <g2>"):r.stdout.index("  add <url>")]
    assert "--unify-labels" in block
    assert "code nodes" in block


def test_cli_unify_labels_reversed_input_order_gives_same_merge(tmp_path):
    a = tmp_path / "alpha" / "graphify-out" / "graph.json"
    b = tmp_path / "beta" / "graphify-out" / "graph.json"
    c = tmp_path / "gamma" / "graphify-out" / "graph.json"
    _write_graph(a, [
        _node("stub", "Topic", source_file=""),
        _node("doc_a", "Doc A", file_type="document", source_file="a.md"),
    ], [_link("doc_a", "stub", source_file="a.md")])
    _write_graph(b, [
        _node("shared", "topic", source_file="b.md"),
        _node("doc_b", "Doc B", file_type="document", source_file="b.md"),
    ], [_link("shared", "doc_b", source_file="b.md")])
    _write_graph(c, [
        _node("shared", "TOPIC!", source_file="c.md"),
        _node("doc_c", "Doc C", file_type="document", source_file="c.md"),
    ], [_link("doc_c", "shared", source_file="c.md")])
    out1 = tmp_path / "m1.json"
    out2 = tmp_path / "m2.json"

    r1 = _run(["merge-graphs", str(a), str(b), str(c), "--out", str(out1),
               "--unify-labels"], tmp_path)
    r2 = _run(["merge-graphs", str(c), str(b), str(a), "--out", str(out2),
               "--unify-labels"], tmp_path)
    assert r1.returncode == 0, r1.stderr
    assert r2.returncode == 0, r2.stderr

    def semantic(path: Path):
        data = json.loads(path.read_text(encoding="utf-8"))
        nodes = {
            n["id"]: {k: v for k, v in n.items() if k != "community"}
            for n in data["nodes"]
        }
        links = sorted(
            (l["source"], l["target"], l["relation"], l.get("_src", l["source"]),
             l.get("_tgt", l["target"]))
            for l in data["links"]
        )
        return nodes, links

    assert semantic(out1) == semantic(out2)
    nodes, links = semantic(out1)
    # source-backed nodes beat alpha's sourceless stub; min id breaks the tie
    assert "beta::shared" in nodes and "gamma::shared" not in nodes
    assert "alpha::stub" not in nodes
    assert nodes["beta::shared"]["repos"] == ["alpha", "beta", "gamma"]
    assert any(s == "gamma::doc_c" and t == "beta::shared" for s, t, *_ in links)


def test_cli_unify_labels_rewires_hyperedges_in_output(tmp_path):
    a = tmp_path / "alpha" / "graphify-out" / "graph.json"
    b = tmp_path / "beta" / "graphify-out" / "graph.json"
    _write_graph(a, [
        _node("kg", "Shared Concept", source_file="a.md"),
        _node("doc", "Doc", file_type="document", source_file="a.md"),
    ], hyperedges=[{"id": "h_a", "nodes": ["doc", "kg"]}])
    _write_graph(b, [
        _node("kg", "shared-concept", source_file="b.md"),
        _node("doc", "Doc B", file_type="document", source_file="b.md"),
    ], hyperedges=[{"id": "h_b", "nodes": ["doc", "kg"]}])
    out = tmp_path / "merged.json"

    r = _run(["merge-graphs", str(a), str(b), "--out", str(out),
              "--unify-labels"], tmp_path)
    assert r.returncode == 0, r.stderr
    data = json.loads(out.read_text(encoding="utf-8"))
    node_ids = {n["id"] for n in data["nodes"]}
    assert "beta::kg" not in node_ids
    assert "alpha::kg" in node_ids
    for slot in (data.get("hyperedges"), data["graph"].get("hyperedges")):
        assert isinstance(slot, list) and len(slot) == 2
        for he in slot:
            members = [m if isinstance(m, str) else m.get("id") for m in he["nodes"]]
            assert len(members) == len(set(members))
            assert set(members) <= node_ids
    h_b = next(h for h in data["hyperedges"] if h["id"] == "beta::h_b")
    assert h_b["nodes"] == ["beta::doc", "alpha::kg"]


def test_cli_unify_labels_skips_list_and_dict_file_type_and_writes_output(tmp_path):
    """#6268 review: non-string file_type must be skipped and output still written."""
    a = tmp_path / "alpha" / "graphify-out" / "graph.json"
    b = tmp_path / "beta" / "graphify-out" / "graph.json"
    _write_graph(a, [
        _node("shared", "Shared Concept", source_file="a.md"),
        {"id": "list_ft", "label": "List Shared", "file_type": ["concept"],
         "source_file": "a.md"},
        {"id": "dict_ft", "label": "Dict Shared", "file_type": {"kind": "concept"},
         "source_file": "a.md"},
    ])
    _write_graph(b, [
        _node("shared", "shared-concept", source_file="b.md"),
        {"id": "list_ft", "label": "list-shared", "file_type": ["concept"],
         "source_file": "b.md"},
        {"id": "dict_ft", "label": "dict-shared", "file_type": {"kind": "concept"},
         "source_file": "b.md"},
    ])
    default_out = tmp_path / "default.json"
    unified_out = tmp_path / "unified.json"

    r_default = _run(["merge-graphs", str(a), str(b), "--out", str(default_out)],
                     tmp_path)
    assert r_default.returncode == 0, r_default.stderr
    default_data = json.loads(default_out.read_text(encoding="utf-8"))
    assert len(default_data["nodes"]) == 6

    r = _run(["merge-graphs", str(a), str(b), "--out", str(unified_out),
              "--unify-labels"], tmp_path)
    assert r.returncode == 0, r.stderr
    assert "unified 1 non-code node(s) across inputs by normalized label" in r.stdout
    data = json.loads(unified_out.read_text(encoding="utf-8"))
    nodes = {n["id"]: n for n in data["nodes"]}
    assert set(nodes) == {
        "alpha::shared", "alpha::list_ft", "alpha::dict_ft",
        "beta::list_ft", "beta::dict_ft",
    }
    assert nodes["alpha::shared"]["repos"] == ["alpha", "beta"]
    assert nodes["alpha::list_ft"]["file_type"] == ["concept"]
    assert nodes["beta::list_ft"]["file_type"] == ["concept"]
    assert nodes["alpha::dict_ft"]["file_type"] == {"kind": "concept"}
    assert nodes["beta::dict_ft"]["file_type"] == {"kind": "concept"}
    for skipped in ("alpha::list_ft", "beta::list_ft",
                    "alpha::dict_ft", "beta::dict_ft"):
        assert "repos" not in nodes[skipped]


def test_cross_repo_dedup_guard_still_refuses_by_default():
    from graphify.dedup import deduplicate_entities

    nodes = [
        _node("a::x", "Shared", repo="a", source_file="a.md"),
        _node("b::x", "Shared", repo="b", source_file="b.md"),
    ]
    with pytest.raises(ValueError, match="multiple repos"):
        deduplicate_entities(nodes, [], communities={})


# ── helper: eligibility and cross-graph semantics ────────────────────────────

def test_unify_rejects_code_unknown_external_and_blank_labels():
    nodes = [
        _node("a::code", "Shared", file_type="code", repo="a", source_file="a.py"),
        _node("b::code", "shared", file_type="code", repo="b", source_file="b.py"),
        _node("a::missing", "Shared", repo="a", source_file="a.md"),
        _node("b::missing", "shared", repo="b", source_file="b.md"),
        _node("a::other", "Shared", file_type="mystery", repo="a", source_file="a.md"),
        _node("b::other", "shared", file_type="mystery", repo="b", source_file="b.md"),
        _node("a::ext", "Shared", repo="a", external=True, type="external"),
        _node("b::ext", "shared", repo="b", external=True, type="external"),
        _node("a::blank", "   ", repo="a", source_file="a.md"),
        _node("b::blank", "!!!", repo="b", source_file="b.md"),
    ]
    # Fix the intentionally malformed entry: no file_type at all.
    del nodes[2]["file_type"]
    del nodes[3]["file_type"]
    G, count = _unify(nodes)
    assert count == 0
    assert set(G.nodes) == {n["id"] for n in nodes}
    for nid in G.nodes:
        assert "repos" not in G.nodes[nid]


@pytest.mark.parametrize(
    "bad_file_type",
    [[], ["concept"], {}, {"kind": "concept"}, 7, None, True],
)
def test_unify_safely_skips_non_string_file_type(bad_file_type):
    """#6268 review: list/dict (and other non-string) file_type must not crash."""
    bad_a = {"id": "a::bad", "label": "Shared", "file_type": bad_file_type,
             "repo": "a", "source_file": "a.md"}
    bad_b = {"id": "b::bad", "label": "shared", "file_type": bad_file_type,
             "repo": "b", "source_file": "b.md"}
    nodes = [
        bad_a,
        bad_b,
        _node("a::good", "Other", repo="a", source_file="a.md"),
        _node("b::good", "other", repo="b", source_file="b.md"),
    ]
    G, count = _unify(nodes)
    assert count == 1
    assert set(G.nodes) == {"a::bad", "b::bad", "a::good"}
    assert G.nodes["a::bad"]["file_type"] == bad_file_type
    assert G.nodes["b::bad"]["file_type"] == bad_file_type
    assert "repos" not in G.nodes["a::bad"]
    assert "repos" not in G.nodes["b::bad"]
    assert G.nodes["a::good"]["repos"] == ["a", "b"]


def test_unify_ignores_same_graph_duplicates_for_the_whole_label():
    nodes = [
        _node("a::one", "Alpha", repo="a", source_file="a1.md"),
        _node("a::two", "alpha", repo="a", source_file="a2.md"),
        _node("b::one", "ALPHA", repo="b", source_file="b1.md"),
        _node("a::beta1", "Beta", repo="a", source_file="a3.md"),
        _node("b::beta1", "beta", repo="b", source_file="b2.md"),
    ]
    G, count = _unify(nodes)
    # "Alpha" is ambiguous inside repo a: none of its three nodes merge.
    assert {"a::one", "a::two", "b::one"} <= set(G.nodes)
    # "Beta" is one-per-input and still unifies.
    assert count == 1
    assert "b::beta1" not in G
    assert G.nodes["a::beta1"]["repos"] == ["a", "b"]


def test_unify_prefers_source_backed_survivor_and_merges_existing_repos():
    nodes = [
        _node("a::aaa_stub", "Concept", repo="a", source_file=""),
        _node("b::zzz_backed", "CONCEPT", repo="b", source_file="b.md",
              repos=["z"]),
        _node("c::mmm_backed", "concept!", repo="c", source_file="c.md",
              repos=["a", "c"]),
    ]
    G, count = _unify(nodes)
    assert count == 2
    # source-backed beats the lexicographically smaller sourceless stub; the
    # tie between two source-backed nodes resolves to the smaller node id.
    assert set(G.nodes) == {"b::zzz_backed"}
    assert G.nodes["b::zzz_backed"]["repos"] == ["a", "b", "c", "z"]


def test_unify_tie_break_is_independent_of_node_and_input_order():
    base = [
        _node("repo_b::zeta", "Topic", repo="repo_b", source_file="b.md"),
        _node("repo_a::alpha", "topic", repo="repo_a", source_file="a.md"),
        _node("repo_c::stub", "topic", repo="repo_c", source_file=""),
    ]
    G1, n1 = _unify(base)
    G2, n2 = _unify(list(reversed(base)))
    assert n1 == n2 == 2
    assert set(G1.nodes) == set(G2.nodes) == {"repo_a::alpha"}
    assert G1.nodes["repo_a::alpha"]["repos"] == ["repo_a", "repo_b", "repo_c"]
    assert G2.nodes["repo_a::alpha"]["repos"] == ["repo_a", "repo_b", "repo_c"]


# ── edge / hyperedge rewiring and graph types ────────────────────────────────

def test_unify_rewires_edges_preserves_direction_and_folds_collisions():
    nodes = [
        _node("a::shared", "Shared", repo="a", source_file="a.md"),
        _node("b::shared", "shared", repo="b", source_file="b.md"),
        _node("a::doc", "Doc A", repo="a", source_file="a.md"),
        _node("x", "X", repo="b", source_file="x.md"),
    ]
    edges = [
        # direction marker loser -> doc must become survivor -> doc
        {"source": "b::shared", "target": "a::doc", "relation": "uses",
         "confidence": "INFERRED", "weight": 1.5, "source_file": "b.md",
         "source_location": "L9", "_src": "b::shared", "_tgt": "a::doc"},
        # collision on (survivor, x): higher-confidence non-generic wins
        {"source": "a::shared", "target": "x", "relation": "references",
         "confidence": "INFERRED", "weight": 1.0, "source_file": "a.md",
         "_src": "a::shared", "_tgt": "x"},
        {"source": "b::shared", "target": "x", "relation": "calls",
         "confidence": "EXTRACTED", "weight": 3.0, "source_file": "b.md",
         "source_location": "L4", "_src": "b::shared", "_tgt": "x"},
        # edge between the loser and the survivor becomes a created self-loop (dropped)
        {"source": "b::shared", "target": "a::shared", "relation": "links",
         "confidence": "EXTRACTED", "weight": 9.0, "source_file": "b.md",
         "_src": "b::shared", "_tgt": "a::shared"},
        # pre-existing self-loop on the loser is preserved on the survivor
        {"source": "b::shared", "target": "b::shared", "relation": "self",
         "confidence": "EXTRACTED", "weight": 7.0, "source_file": "b.md",
         "_src": "b::shared", "_tgt": "b::shared"},
    ]
    G, count = _unify(nodes, edges)
    assert count == 1
    assert "b::shared" not in G
    # pre-existing self-loop follows the survivor
    assert G.has_edge("a::shared", "a::shared")
    assert G["a::shared"]["a::shared"]["relation"] == "self"
    assert G["a::shared"]["a::shared"]["weight"] == 7.0
    assert "links" not in G["a::shared"]["a::shared"].values()
    # rewired direction markers follow the survivor
    assert G.has_edge("a::shared", "a::doc")
    rewired = G["a::shared"]["a::doc"]
    assert rewired["_src"] == "a::shared" and rewired["_tgt"] == "a::doc"
    assert rewired["relation"] == "uses"
    assert rewired["weight"] == 1.5 and rewired["source_location"] == "L9"
    # collision: calls/EXTRACTED/weight 3.0 wins, loser evidence folded
    collided = G["a::shared"]["x"]
    assert collided["relation"] == "calls"
    assert collided["confidence"] == "EXTRACTED"
    assert collided["weight"] == 3.0
    assert collided["_src"] == "a::shared" and collided["_tgt"] == "x"
    assert any(ev.get("source_file") == "a.md"
               for ev in collided.get("also_seen", []))


def test_unify_rewires_hyperedges_without_dangling_ids():
    nodes = [
        _node("a::shared", "Shared", repo="a", source_file="a.md"),
        _node("b::shared", "shared", repo="b", source_file="b.md"),
        _node("a::doc", "Doc", repo="a", source_file="a.md"),
        _node("b::doc", "Doc B", repo="b", source_file="b.md"),
    ]
    hyperedges = [
        {"id": "h1", "nodes": ["a::doc", "b::shared", "b::doc"]},
        {"id": "h2", "nodes": ["b::shared", {"id": "b::shared"}, "a::doc"]},
    ]
    G, count = _unify(nodes, hyperedges=hyperedges)
    assert count == 1
    ids = set(G.nodes)
    for he in G.graph["hyperedges"]:
        assert len(he["nodes"]) == len(set(
            m if isinstance(m, str) else m.get("id") for m in he["nodes"]
        ))
        for member in he["nodes"]:
            mid = member if isinstance(member, str) else member.get("id")
            assert mid in ids
    assert G.graph["hyperedges"][0]["nodes"] == ["a::doc", "a::shared", "b::doc"]
    assert G.graph["hyperedges"][1]["nodes"] == ["a::shared", "a::doc"]


def test_unify_hyperedge_remap_does_not_mutate_shared_input():
    """#6268 review: remapping hyperedges must not rewrite shared input refs."""
    nodes = [
        _node("a::shared", "Shared", repo="a", source_file="a.md"),
        _node("b::shared", "shared", repo="b", source_file="b.md"),
        _node("a::doc", "Doc", repo="a", source_file="a.md"),
        _node("b::doc", "Doc B", repo="b", source_file="b.md"),
    ]
    member_obj = {"id": "b::shared", "role": "topic", "extra": {"keep": True}}
    shared_nodes = ["a::doc", member_obj, "b::doc"]
    he_with_nodes = {"id": "h_shared", "nodes": shared_nodes, "weight": 2}
    he_other = {"id": "h_other", "nodes": ["b::shared", "a::doc"]}
    he_no_list = {"id": "h_no_list", "nodes": "not-a-list"}
    shared_hyperedges = [he_with_nodes, he_other, he_no_list, "non-dict-entry"]

    input_graph = nx.Graph()
    input_graph.graph["hyperedges"] = shared_hyperedges
    G = nx.compose(nx.Graph(), input_graph)
    assert G.graph["hyperedges"] is shared_hyperedges  # the shared-ref setup
    for node in nodes:
        G.add_node(node["id"], **{k: v for k, v in node.items() if k != "id"})

    original_hyperedges = copy.deepcopy(shared_hyperedges)
    original_member = copy.deepcopy(member_obj)
    original_nodes = copy.deepcopy(shared_nodes)

    assert unify_non_code_labels(G) == 1

    # The input graph and every shared list/dict/member object are untouched.
    assert input_graph.graph["hyperedges"] is shared_hyperedges
    assert shared_hyperedges == original_hyperedges
    assert he_with_nodes["nodes"] is shared_nodes
    assert shared_nodes == original_nodes
    assert member_obj == original_member
    assert member_obj["id"] == "b::shared"

    # The unified graph gets fresh containers and correct remapped members.
    out_hyperedges = G.graph["hyperedges"]
    assert out_hyperedges is not shared_hyperedges
    assert out_hyperedges[0] is not he_with_nodes
    assert out_hyperedges[0]["nodes"] is not shared_nodes
    assert out_hyperedges[0]["nodes"][1] is not member_obj
    assert out_hyperedges[0] == {
        "id": "h_shared",
        "nodes": ["a::doc",
                  {"id": "a::shared", "role": "topic", "extra": {"keep": True}},
                  "b::doc"],
        "weight": 2,
    }
    assert out_hyperedges[1] is not he_other
    assert out_hyperedges[1]["nodes"] == ["a::shared", "a::doc"]
    assert out_hyperedges[2] == {"id": "h_no_list", "nodes": "not-a-list"}
    assert out_hyperedges[2] is not he_no_list
    assert out_hyperedges[3] == "non-dict-entry"


@pytest.mark.parametrize("graph_cls", [nx.Graph, nx.DiGraph, nx.MultiGraph, nx.MultiDiGraph])
def test_unify_preserves_graph_type_semantics(graph_cls):
    directed = graph_cls().is_directed()
    multi = graph_cls().is_multigraph()
    nodes = [
        _node("a::shared", "Shared", repo="a", source_file="a.md"),
        _node("b::shared", "shared", repo="b", source_file="b.md"),
        _node("x", "X", repo="b", source_file="x.md"),
        _node("y", "Y", repo="a", source_file="y.md"),
    ]
    G = graph_cls()
    for n in nodes:
        G.add_node(n["id"], **{k: v for k, v in n.items() if k != "id"})
    # loser -> x and x -> loser; when directed these are distinct arcs on a
    # DiGraph but collapse to one pair on an undirected Graph.
    G.add_edge("b::shared", "x", relation="r1", confidence="INFERRED", weight=1.0)
    G.add_edge("x", "b::shared", relation="r2", confidence="INFERRED", weight=2.0)
    G.add_edge("b::shared", "y", relation="r3", confidence="EXTRACTED", weight=3.0)
    if multi:
        G.add_edge("b::shared", "y", relation="r4", confidence="INFERRED", weight=4.0)
    G.add_edge("b::shared", "b::shared", relation="loop", confidence="EXTRACTED")

    count = unify_non_code_labels(G)
    assert count == 1
    assert type(G) is graph_cls
    assert "b::shared" not in G
    assert G.nodes["a::shared"]["repos"] == ["a", "b"]
    assert G.has_edge("a::shared", "a::shared")  # pre-existing self-loop kept
    if directed:
        assert G.has_edge("a::shared", "x") and G.has_edge("x", "a::shared")
    else:
        assert G.has_edge("a::shared", "x")
    if multi:
        assert G.number_of_edges("a::shared", "y") == 2
    else:
        assert G.has_edge("a::shared", "y")
        assert G["a::shared"]["y"]["relation"] == "r3"
        assert G["a::shared"]["y"]["confidence"] == "EXTRACTED"


def test_unify_is_idempotent_and_leaves_non_matching_labels_untouched():
    nodes = [
        _node("a::kg", "Knowledge Graph", repo="a", source_file="a.md"),
        _node("b::kg", "knowledge-graph", repo="b", source_file="b.md"),
        _node("a::solo", "Solo", repo="a", source_file="a.md"),
    ]
    edges = [{"source": "a::solo", "target": "a::kg", "relation": "uses",
              "confidence": "EXTRACTED", "weight": 2.0}]
    G, count = _unify(nodes, edges)
    assert count == 1
    snapshot_nodes = {n: dict(d) for n, d in G.nodes(data=True)}
    snapshot_edges = sorted(
        (u, v, json.dumps(d, sort_keys=True)) for u, v, d in G.edges(data=True)
    )
    assert unify_non_code_labels(G) == 0
    assert {n: dict(d) for n, d in G.nodes(data=True)} == snapshot_nodes
    assert sorted(
        (u, v, json.dumps(d, sort_keys=True)) for u, v, d in G.edges(data=True)
    ) == snapshot_edges


def test_norm_label_is_the_key_used():
    assert _norm_label("Knowledge Graph") == _norm_label("  knowledge-graph! ") == "knowledge graph"
    assert _norm_label("   ") == ""
