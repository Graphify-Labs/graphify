"""Tests for analyze.py."""
import json
import random
import networkx as nx
import pytest
from pathlib import Path
from graphify.build import build_from_json
from graphify.cluster import cluster
from graphify.analyze import god_nodes, surprising_connections, _is_concept_node, graph_diff, _surprise_score, _file_category, _is_json_key_node, find_import_cycles, suggest_questions
from graphify.extract import _make_id

FIXTURES = Path(__file__).parent / "fixtures"


def make_graph():
    return build_from_json(json.loads((FIXTURES / "extraction.json").read_text()))


def test_god_nodes_returns_list():
    G = make_graph()
    result = god_nodes(G, top_n=3)
    assert isinstance(result, list)
    assert len(result) <= 3


def test_god_nodes_sorted_by_degree():
    G = make_graph()
    result = god_nodes(G, top_n=10)
    degrees = [r["degree"] for r in result]
    assert degrees == sorted(degrees, reverse=True)


def test_god_nodes_have_required_keys():
    G = make_graph()
    result = god_nodes(G, top_n=1)
    assert "id" in result[0]
    assert "label" in result[0]
    assert "degree" in result[0]


def _make_directed_god_graph():
    """A small directed graph shaped like #2488's repro: one node with many
    inbound edges (a widely-depended-on abstraction) and one with many
    outbound edges (a config-shaped node that depends on many things), so
    they rank as neighbors under total degree despite being opposites."""
    G = nx.DiGraph()
    G.add_node("hub", label="hub()", file_type="code", source_file="auth.py")
    G.add_node("config", label="config", file_type="code", source_file="tsconfig.json")
    for i in range(4):
        caller = f"caller{i}"
        G.add_node(caller, label=f"caller{i}()", file_type="code", source_file=f"c{i}.py")
        G.add_edge(caller, "hub")  # 4 inbound edges to hub
    for i in range(4):
        dep = f"dep{i}"
        G.add_node(dep, label=f"dep{i}", file_type="code", source_file="tsconfig.json")
        G.add_edge("config", dep)  # 4 outbound edges from config
    return G


def test_god_nodes_directed_graph_carries_in_out_degree():
    """#2488: a directed graph's results must carry in_degree/out_degree
    alongside total degree, so a caller can tell "many things depend on this"
    from "this depends on many things" without re-deriving it."""
    G = _make_directed_god_graph()
    result = god_nodes(G, top_n=10)
    by_id = {r["id"]: r for r in result}
    assert by_id["hub"]["in_degree"] == 4
    assert by_id["hub"]["out_degree"] == 0
    assert by_id["hub"]["degree"] == 4
    assert by_id["config"]["in_degree"] == 0
    assert by_id["config"]["out_degree"] == 4
    assert by_id["config"]["degree"] == 4


def test_god_nodes_undirected_graph_has_no_in_out_degree():
    """An undirected graph has no in/out distinction, so results must not
    carry in_degree/out_degree keys at all rather than a meaningless value."""
    G = make_graph()
    result = god_nodes(G, top_n=3)
    for r in result:
        assert "in_degree" not in r
        assert "out_degree" not in r


def test_god_nodes_sort_by_in_ranks_by_inbound_only():
    G = _make_directed_god_graph()
    # 8 more callers into hub so its in-degree clearly exceeds config's total.
    for i in range(4, 8):
        caller = f"caller{i}"
        G.add_node(caller, label=f"caller{i}()", file_type="code", source_file=f"c{i}.py")
        G.add_edge(caller, "hub")
    result = god_nodes(G, top_n=1, sort_by="in")
    assert result[0]["id"] == "hub"
    assert result[0]["in_degree"] == 8


def test_god_nodes_sort_by_out_ranks_by_outbound_only():
    G = _make_directed_god_graph()
    for i in range(4, 8):
        dep = f"dep{i}"
        G.add_node(dep, label=f"dep{i}", file_type="code", source_file="tsconfig.json")
        G.add_edge("config", dep)
    result = god_nodes(G, top_n=1, sort_by="out")
    assert result[0]["id"] == "config"
    assert result[0]["out_degree"] == 8


def test_god_nodes_sort_by_unknown_falls_back_to_total():
    """An unrecognized sort_by must not raise -- it degrades to the
    historical total-degree ranking rather than crashing a caller."""
    G = _make_directed_god_graph()
    result = god_nodes(G, top_n=10, sort_by="bogus")
    degrees = [r["degree"] for r in result]
    assert degrees == sorted(degrees, reverse=True)


def test_surprising_connections_cross_source_multi_file():
    """Multi-file graph: should find cross-file edges between real entities."""
    G = make_graph()
    communities = cluster(G)
    surprises = surprising_connections(G, communities)
    assert len(surprises) > 0
    for s in surprises:
        assert s["source_files"][0] != s["source_files"][1]


def test_surprising_connections_excludes_concept_nodes():
    """Concept nodes (empty source_file) must not appear in surprises."""
    G = make_graph()
    # Add a concept node with empty source_file
    G.add_node("concept_x", label="Abstract Concept", file_type="document", source_file="")
    G.add_edge("n_transformer", "concept_x", relation="relates_to",
               confidence="INFERRED", source_file="", weight=0.5)
    communities = cluster(G)
    surprises = surprising_connections(G, communities)
    labels = [s["source"] for s in surprises] + [s["target"] for s in surprises]
    assert "Abstract Concept" not in labels


def test_surprising_connections_single_file_uses_community_bridges():
    """Single-file graph: should return cross-community edges, not empty list."""
    G = nx.Graph()
    # Build a graph with 2 clear communities + 1 bridge edge
    for i in range(5):
        G.add_node(f"a{i}", label=f"A{i}", file_type="code", source_file="single.py",
                   source_location=f"L{i}")
    for i in range(5):
        G.add_node(f"b{i}", label=f"B{i}", file_type="code", source_file="single.py",
                   source_location=f"L{i+10}")
    # Dense intra-community edges
    for i in range(4):
        G.add_edge(f"a{i}", f"a{i+1}", relation="calls", confidence="EXTRACTED",
                   source_file="single.py", weight=1.0)
    for i in range(4):
        G.add_edge(f"b{i}", f"b{i+1}", relation="calls", confidence="EXTRACTED",
                   source_file="single.py", weight=1.0)
    # One cross-community bridge
    G.add_edge("a4", "b0", relation="references", confidence="INFERRED",
               source_file="single.py", weight=0.5)

    communities = cluster(G)
    surprises = surprising_connections(G, communities)
    # Should find at least the bridge edge
    assert len(surprises) > 0


def test_surprising_connections_ambiguous_scores_higher_than_extracted():
    """AMBIGUOUS edge should score higher than an otherwise identical EXTRACTED edge."""
    G = nx.Graph()
    for nid, label, src in [
        ("a", "Alpha", "repo1/model.py"),
        ("b", "Beta", "repo2/train.py"),
        ("c", "Gamma", "repo1/data.py"),
        ("d", "Delta", "repo2/eval.py"),
    ]:
        G.add_node(nid, label=label, source_file=src, file_type="code")
    G.add_edge("a", "b", relation="calls", confidence="AMBIGUOUS", weight=1.0, source_file="repo1/model.py")
    G.add_edge("c", "d", relation="calls", confidence="EXTRACTED", weight=1.0, source_file="repo1/data.py")
    communities = {0: ["a", "c"], 1: ["b", "d"]}
    nc = {"a": 0, "c": 0, "b": 1, "d": 1}
    score_amb, _ = _surprise_score(G, "a", "b", G.edges["a", "b"], nc, "repo1/model.py", "repo2/train.py")
    score_ext, _ = _surprise_score(G, "c", "d", G.edges["c", "d"], nc, "repo1/data.py", "repo2/eval.py")
    assert score_amb > score_ext


def test_surprise_score_accepts_precomputed_degrees():
    G = nx.Graph()
    for nid, label, src in [
        ("hub", "Hub", "repo1/hub.py"),
        ("leaf", "Leaf", "repo2/leaf.py"),
        ("n1", "N1", "repo1/n1.py"),
        ("n2", "N2", "repo1/n2.py"),
        ("n3", "N3", "repo1/n3.py"),
        ("n4", "N4", "repo1/n4.py"),
    ]:
        G.add_node(nid, label=label, source_file=src, file_type="code")
    for node in ("leaf", "n1", "n2", "n3", "n4"):
        G.add_edge("hub", node, relation="calls", confidence="EXTRACTED", weight=1.0)

    nc = {"hub": 0, "leaf": 1}
    edge = G.edges["hub", "leaf"]
    args = (G, "hub", "leaf", edge, nc, "repo1/hub.py", "repo2/leaf.py")

    assert _surprise_score(*args) == _surprise_score(*args, dict(G.degree()))


def test_surprising_connections_cross_type_scores_higher():
    """Code↔paper edge should score higher than code↔code edge."""
    G = nx.Graph()
    for nid, label, src in [
        ("a", "Transformer", "code/model.py"),
        ("b", "FlashAttn", "papers/flash.pdf"),
        ("c", "Trainer", "code/train.py"),
        ("d", "Dataset", "code/data.py"),
    ]:
        G.add_node(nid, label=label, source_file=src, file_type="code")
    G.add_edge("a", "b", relation="references", confidence="EXTRACTED", weight=1.0, source_file="code/model.py")
    G.add_edge("c", "d", relation="calls", confidence="EXTRACTED", weight=1.0, source_file="code/train.py")
    nc = {"a": 0, "b": 1, "c": 0, "d": 0}
    score_cross, reasons_cross = _surprise_score(G, "a", "b", G.edges["a", "b"], nc, "code/model.py", "papers/flash.pdf")
    score_same, _ = _surprise_score(G, "c", "d", G.edges["c", "d"], nc, "code/train.py", "code/data.py")
    assert score_cross > score_same
    assert any("code" in r and "paper" in r for r in reasons_cross)


def _make_cross_lang_graph():
    """Helper: Python node in backend/, TypeScript node in frontend/, different communities."""
    G = nx.Graph()
    G.add_node("py_auth", label="AuthError", source_file="backend/auth.py", file_type="code")
    G.add_node("ts_member", label="Member", source_file="frontend/types.ts", file_type="code")
    G.add_node("py_a", label="ServiceA", source_file="backend/service.py", file_type="code")
    G.add_node("py_b", label="ServiceB", source_file="backend/utils.py", file_type="code")
    return G


def test_cross_language_inferred_calls_suppressed():
    """Cross-language INFERRED calls edge should score lower than same-language EXTRACTED."""
    G = _make_cross_lang_graph()
    G.add_edge("py_auth", "ts_member", relation="calls", confidence="INFERRED",
               weight=0.8, source_file="backend/auth.py")
    G.add_edge("py_a", "py_b", relation="calls", confidence="EXTRACTED",
               weight=1.0, source_file="backend/service.py")
    nc = {"py_auth": 0, "ts_member": 1, "py_a": 0, "py_b": 0}
    score_cross, _ = _surprise_score(G, "py_auth", "ts_member",
                                      G.edges["py_auth", "ts_member"], nc,
                                      "backend/auth.py", "frontend/types.ts")
    score_same, _ = _surprise_score(G, "py_a", "py_b",
                                     G.edges["py_a", "py_b"], nc,
                                     "backend/service.py", "backend/utils.py")
    assert score_cross <= score_same


def test_cross_language_inferred_uses_suppressed():
    """Cross-language INFERRED uses edge (the exact rsl-siege-manager false positive) should be suppressed."""
    G = _make_cross_lang_graph()
    G.add_edge("py_auth", "ts_member", relation="uses", confidence="INFERRED",
               weight=0.8, source_file="backend/auth.py")
    G.add_edge("py_a", "py_b", relation="calls", confidence="EXTRACTED",
               weight=1.0, source_file="backend/service.py")
    nc = {"py_auth": 0, "ts_member": 1, "py_a": 0, "py_b": 0}
    score_cross, _ = _surprise_score(G, "py_auth", "ts_member",
                                      G.edges["py_auth", "ts_member"], nc,
                                      "backend/auth.py", "frontend/types.ts")
    score_same, _ = _surprise_score(G, "py_a", "py_b",
                                     G.edges["py_a", "py_b"], nc,
                                     "backend/service.py", "backend/utils.py")
    assert score_cross <= score_same


def test_cross_language_semantically_similar_not_suppressed():
    """`semantically_similar_to` across languages is a genuine insight — must not be suppressed."""
    G = _make_cross_lang_graph()
    G.add_edge("py_auth", "ts_member", relation="semantically_similar_to",
               confidence="INFERRED", weight=0.85, source_file="backend/auth.py")
    G.add_edge("py_a", "py_b", relation="calls", confidence="EXTRACTED",
               weight=1.0, source_file="backend/service.py")
    nc = {"py_auth": 0, "ts_member": 1, "py_a": 0, "py_b": 0}
    score_sem, _ = _surprise_score(G, "py_auth", "ts_member",
                                    G.edges["py_auth", "ts_member"], nc,
                                    "backend/auth.py", "frontend/types.ts")
    score_same, _ = _surprise_score(G, "py_a", "py_b",
                                     G.edges["py_a", "py_b"], nc,
                                     "backend/service.py", "backend/utils.py")
    assert score_sem > score_same


def test_same_language_inferred_calls_not_suppressed():
    """INFERRED calls within the same language family must not be affected."""
    G = nx.Graph()
    G.add_node("py_a", label="ModuleA", source_file="src/a.py", file_type="code")
    G.add_node("py_b", label="ModuleB", source_file="src/b.py", file_type="code")
    G.add_node("py_c", label="ModuleC", source_file="src/c.py", file_type="code")
    G.add_node("py_d", label="ModuleD", source_file="src/d.py", file_type="code")
    G.add_edge("py_a", "py_b", relation="calls", confidence="INFERRED",
               weight=0.8, source_file="src/a.py")
    G.add_edge("py_c", "py_d", relation="calls", confidence="EXTRACTED",
               weight=1.0, source_file="src/c.py")
    nc = {"py_a": 0, "py_b": 1, "py_c": 0, "py_d": 1}
    score_inf, _ = _surprise_score(G, "py_a", "py_b", G.edges["py_a", "py_b"], nc,
                                    "src/a.py", "src/b.py")
    score_ext, _ = _surprise_score(G, "py_c", "py_d", G.edges["py_c", "py_d"], nc,
                                    "src/c.py", "src/d.py")
    assert score_inf > score_ext


def test_cross_language_extracted_calls_not_suppressed():
    """EXTRACTED cross-language edges are real structural facts — must not be penalised."""
    G = _make_cross_lang_graph()
    G.add_edge("py_auth", "ts_member", relation="calls", confidence="EXTRACTED",
               weight=1.0, source_file="backend/auth.py")
    nc = {"py_auth": 0, "ts_member": 1}
    score, _ = _surprise_score(G, "py_auth", "ts_member",
                                G.edges["py_auth", "ts_member"], nc,
                                "backend/auth.py", "frontend/types.ts")
    assert score >= 1


def test_surprising_connections_have_why_field():
    G = make_graph()
    communities = cluster(G)
    for s in surprising_connections(G, communities):
        assert "why" in s
        assert isinstance(s["why"], str)
        assert len(s["why"]) > 0


def test_file_category():
    assert _file_category("model.py") == "code"
    assert _file_category("flash.pdf") == "paper"
    assert _file_category("diagram.png") == "image"
    assert _file_category("notes.md") == "doc"
    # Languages added in later releases — would misclassify as "doc" without detect.py import
    assert _file_category("app.swift") == "code"
    assert _file_category("plugin.lua") == "code"
    assert _file_category("build.zig") == "code"
    assert _file_category("deploy.ps1") == "code"
    assert _file_category("server.ex") == "code"
    assert _file_category("component.jsx") == "code"
    assert _file_category("analysis.jl") == "code"
    assert _file_category("view.m") == "code"


def test_is_concept_node_empty_source():
    G = nx.Graph()
    G.add_node("c1", source_file="")
    assert _is_concept_node(G, "c1") is True


def test_is_concept_node_real_file():
    G = nx.Graph()
    G.add_node("n1", source_file="model.py")
    assert _is_concept_node(G, "n1") is False


def test_surprising_connections_have_required_keys():
    G = make_graph()
    communities = cluster(G)
    for s in surprising_connections(G, communities):
        assert "source" in s
        assert "target" in s
        assert "source_files" in s
        assert "confidence" in s


# --- graph_diff tests ---

def _make_simple_graph(nodes, edges):
    """Helper: build a small nx.Graph from node/edge specs."""
    G = nx.Graph()
    for node_id, label in nodes:
        G.add_node(node_id, label=label, source_file="test.py")
    for src, tgt, rel, conf in edges:
        G.add_edge(src, tgt, relation=rel, confidence=conf)
    return G


def test_graph_diff_new_nodes():
    G_old = _make_simple_graph([("n1", "Alpha"), ("n2", "Beta")], [])
    G_new = _make_simple_graph([("n1", "Alpha"), ("n2", "Beta"), ("n3", "Gamma")], [])
    diff = graph_diff(G_old, G_new)
    assert len(diff["new_nodes"]) == 1
    assert diff["new_nodes"][0]["id"] == "n3"
    assert diff["new_nodes"][0]["label"] == "Gamma"
    assert diff["removed_nodes"] == []
    assert "1 new node" in diff["summary"]


def test_graph_diff_removed_nodes():
    G_old = _make_simple_graph([("n1", "Alpha"), ("n2", "Beta"), ("n3", "Gamma")], [])
    G_new = _make_simple_graph([("n1", "Alpha"), ("n2", "Beta")], [])
    diff = graph_diff(G_old, G_new)
    assert diff["new_nodes"] == []
    assert len(diff["removed_nodes"]) == 1
    assert diff["removed_nodes"][0]["id"] == "n3"
    assert "removed" in diff["summary"]


def test_graph_diff_new_edges():
    nodes = [("n1", "Alpha"), ("n2", "Beta"), ("n3", "Gamma")]
    G_old = _make_simple_graph(nodes, [("n1", "n2", "calls", "EXTRACTED")])
    G_new = _make_simple_graph(
        nodes,
        [("n1", "n2", "calls", "EXTRACTED"), ("n2", "n3", "uses", "INFERRED")],
    )
    diff = graph_diff(G_old, G_new)
    assert len(diff["new_edges"]) == 1
    new_edge = diff["new_edges"][0]
    assert new_edge["relation"] == "uses"
    assert new_edge["confidence"] == "INFERRED"
    assert diff["removed_edges"] == []
    assert "new edge" in diff["summary"]


def test_graph_diff_empty_diff():
    nodes = [("n1", "Alpha"), ("n2", "Beta")]
    edges = [("n1", "n2", "calls", "EXTRACTED")]
    G_old = _make_simple_graph(nodes, edges)
    G_new = _make_simple_graph(nodes, edges)
    diff = graph_diff(G_old, G_new)
    assert diff["new_nodes"] == []
    assert diff["removed_nodes"] == []
    assert diff["new_edges"] == []
    assert diff["removed_edges"] == []
    assert diff["summary"] == "no changes"


def _make_marked_graph(src, tgt):
    """Helper: undirected graph whose one edge stores its direction in _src/_tgt."""
    G = nx.Graph()
    G.add_node("n1", label="Alpha")
    G.add_node("n2", label="Beta")
    G.add_edge(src, tgt, relation="calls", confidence="EXTRACTED", _src=src, _tgt=tgt)
    return G


def test_graph_diff_reversed_edge_reported():
    # #4067: n1 calls n2 becoming n2 calls n1 must not vanish from the diff.
    diff = graph_diff(_make_marked_graph("n1", "n2"), _make_marked_graph("n2", "n1"))
    assert [(e["source"], e["target"]) for e in diff["new_edges"]] == [("n2", "n1")]
    assert [(e["source"], e["target"]) for e in diff["removed_edges"]] == [("n1", "n2")]
    assert diff["summary"] == "1 new edge, 1 edge removed"


def test_graph_diff_unchanged_direction_no_changes():
    diff = graph_diff(_make_marked_graph("n2", "n1"), _make_marked_graph("n2", "n1"))
    assert diff["new_edges"] == []
    assert diff["removed_edges"] == []
    assert diff["summary"] == "no changes"


def test_graph_diff_reversed_edge_without_markers_unchanged():
    # Without _src/_tgt on both sides the edge is keyed by its endpoints, as before.
    nodes = [("n1", "Alpha"), ("n2", "Beta")]
    G_old = _make_simple_graph(nodes, [("n1", "n2", "calls", "EXTRACTED")])
    G_new = _make_simple_graph(nodes, [("n2", "n1", "calls", "EXTRACTED")])
    assert graph_diff(G_old, G_new)["summary"] == "no changes"
    assert graph_diff(G_old, _make_marked_graph("n2", "n1"))["summary"] == "no changes"


# --- code↔doc INFERRED suppression tests ---

def _make_code_doc_graph():
    G = nx.Graph()
    G.add_node("py_fn", label="ProcessData", source_file="src/processor.py", file_type="code")
    G.add_node("md_doc", label="README Section", source_file="docs/readme.md", file_type="document")
    G.add_node("py_a", label="ServiceA", source_file="src/service.py", file_type="code")
    G.add_node("py_b", label="ServiceB", source_file="src/utils.py", file_type="code")
    return G


def test_code_doc_inferred_calls_suppressed():
    """Code→doc INFERRED calls edge should score lower than same-language EXTRACTED."""
    G = _make_code_doc_graph()
    G.add_edge("py_fn", "md_doc", relation="calls", confidence="INFERRED",
               weight=0.8, source_file="src/processor.py")
    G.add_edge("py_a", "py_b", relation="calls", confidence="EXTRACTED",
               weight=1.0, source_file="src/service.py")
    nc = {"py_fn": 0, "md_doc": 1, "py_a": 0, "py_b": 0}
    score_noise, _ = _surprise_score(G, "py_fn", "md_doc",
                                     G.edges["py_fn", "md_doc"], nc,
                                     "src/processor.py", "docs/readme.md")
    score_real, _ = _surprise_score(G, "py_a", "py_b",
                                    G.edges["py_a", "py_b"], nc,
                                    "src/service.py", "src/utils.py")
    assert score_noise <= score_real


def test_code_doc_inferred_uses_suppressed():
    """Code→doc INFERRED uses edge should score lower than same-language EXTRACTED."""
    G = _make_code_doc_graph()
    G.add_edge("py_fn", "md_doc", relation="uses", confidence="INFERRED",
               weight=0.8, source_file="src/processor.py")
    G.add_edge("py_a", "py_b", relation="calls", confidence="EXTRACTED",
               weight=1.0, source_file="src/service.py")
    nc = {"py_fn": 0, "md_doc": 1, "py_a": 0, "py_b": 0}
    score_noise, _ = _surprise_score(G, "py_fn", "md_doc",
                                     G.edges["py_fn", "md_doc"], nc,
                                     "src/processor.py", "docs/readme.md")
    score_real, _ = _surprise_score(G, "py_a", "py_b",
                                    G.edges["py_a", "py_b"], nc,
                                    "src/service.py", "src/utils.py")
    assert score_noise <= score_real


def test_code_doc_extracted_calls_not_suppressed():
    """EXTRACTED code↔doc edges are real facts — must not be penalised."""
    G = _make_code_doc_graph()
    G.add_edge("py_fn", "md_doc", relation="calls", confidence="EXTRACTED",
               weight=1.0, source_file="src/processor.py")
    nc = {"py_fn": 0, "md_doc": 1}
    score, _ = _surprise_score(G, "py_fn", "md_doc",
                               G.edges["py_fn", "md_doc"], nc,
                               "src/processor.py", "docs/readme.md")
    assert score >= 1


def test_code_doc_inferred_semantically_similar_not_suppressed():
    """`semantically_similar_to` across code↔doc is explicit LLM insight — must not be suppressed."""
    G = _make_code_doc_graph()
    G.add_edge("py_fn", "md_doc", relation="semantically_similar_to",
               confidence="INFERRED", weight=0.85, source_file="src/processor.py")
    G.add_edge("py_a", "py_b", relation="calls", confidence="EXTRACTED",
               weight=1.0, source_file="src/service.py")
    nc = {"py_fn": 0, "md_doc": 1, "py_a": 0, "py_b": 0}
    score_sem, _ = _surprise_score(G, "py_fn", "md_doc",
                                   G.edges["py_fn", "md_doc"], nc,
                                   "src/processor.py", "docs/readme.md")
    score_same, _ = _surprise_score(G, "py_a", "py_b",
                                    G.edges["py_a", "py_b"], nc,
                                    "src/service.py", "src/utils.py")
    assert score_sem > score_same


def test_code_unknown_extension_inferred_calls_suppressed():
    """_file_category falls back to 'doc' for unknown extensions, so INFERRED
    calls/uses to unknown-extension files are suppressed the same as code↔doc."""
    assert _file_category("vendor/random.xyz") == "doc"
    G = nx.Graph()
    G.add_node("py_fn", label="Handler", source_file="src/handler.py", file_type="code")
    G.add_node("unk", label="Handler", source_file="vendor/unknown.xyz", file_type="document")
    G.add_node("py_a", label="A", source_file="src/a.py", file_type="code")
    G.add_node("py_b", label="B", source_file="src/b.py", file_type="code")
    G.add_edge("py_fn", "unk", relation="calls", confidence="INFERRED",
               weight=0.8, source_file="src/handler.py")
    G.add_edge("py_a", "py_b", relation="calls", confidence="EXTRACTED",
               weight=1.0, source_file="src/a.py")
    nc = {"py_fn": 0, "unk": 1, "py_a": 0, "py_b": 0}
    score_unk, _ = _surprise_score(G, "py_fn", "unk",
                                   G.edges["py_fn", "unk"], nc,
                                   "src/handler.py", "vendor/unknown.xyz")
    score_same, _ = _surprise_score(G, "py_a", "py_b",
                                    G.edges["py_a", "py_b"], nc,
                                    "src/a.py", "src/b.py")
    assert score_unk <= score_same


def test_code_paper_inferred_calls_not_suppressed():
    """Code↔paper INFERRED calls should still surface — it is a meaningful link."""
    G = nx.Graph()
    G.add_node("py_model", label="Transformer", source_file="src/model.py", file_type="code")
    G.add_node("pdf_paper", label="Attention Is All You Need", source_file="papers/vaswani.pdf",
               file_type="paper")
    G.add_node("py_a", label="ServiceA", source_file="src/service.py", file_type="code")
    G.add_node("py_b", label="ServiceB", source_file="src/utils.py", file_type="code")
    G.add_edge("py_model", "pdf_paper", relation="calls", confidence="INFERRED",
               weight=0.8, source_file="src/model.py")
    G.add_edge("py_a", "py_b", relation="calls", confidence="EXTRACTED",
               weight=1.0, source_file="src/service.py")
    nc = {"py_model": 0, "pdf_paper": 1, "py_a": 0, "py_b": 1}
    score_cross, _ = _surprise_score(G, "py_model", "pdf_paper",
                                     G.edges["py_model", "pdf_paper"], nc,
                                     "src/model.py", "papers/vaswani.pdf")
    score_same, _ = _surprise_score(G, "py_a", "py_b",
                                    G.edges["py_a", "py_b"], nc,
                                    "src/service.py", "src/utils.py")
    assert score_cross > score_same


# --- JSON key node filtering tests ---

def test_is_json_key_node_noise_label():
    G = nx.Graph()
    G.add_node("j1", label="name", source_file="schema.json")
    assert _is_json_key_node(G, "j1") is True


def test_is_json_key_node_non_json_file():
    G = nx.Graph()
    G.add_node("n1", label="name", source_file="model.py")
    assert _is_json_key_node(G, "n1") is False


# --- npm dep-block key god-node filtering tests ---

@pytest.mark.parametrize("dep_key", [
    "dependencies",
    "devDependencies",
    "peerDependencies",
    "optionalDependencies",
    "bundledDependencies",
])
def test_god_nodes_excludes_npm_dep_block_keys(dep_key: str) -> None:
    """npm package.json dep-block keys must be filtered from god_nodes output.

    Constructs a small graph with one node labelled with an npm dep-block key
    (sourced from a .json file) and one real-domain node that has high degree.
    Asserts that god_nodes() excludes the dep-block node even when it has the
    highest degree, while the real-domain node is included.

    Args:
        dep_key: The npm dependency-block key label to test (parametrized).
    """
    G = nx.Graph()
    # Real-domain node with a realistic source file.
    G.add_node(
        "real_node",
        label="AuthService",
        source_file="src/auth.py",
        file_type="code",
        source_location="L1",
    )
    # npm dep-block key node — sourced from a JSON file so _is_json_key_node fires.
    G.add_node(
        "dep_node",
        label=dep_key,
        source_file="frontend/package.json",
        file_type="code",
        source_location="L1",
    )
    # Wire up enough edges so dep_node has high degree — it would be a god-node
    # without the filter.
    for i in range(20):
        peer = f"pkg_{i}"
        G.add_node(
            peer,
            label=f"package-{i}",
            source_file="frontend/package.json",
            file_type="code",
            source_location=f"L{i + 2}",
        )
        G.add_edge(
            "dep_node",
            peer,
            relation="contains",
            confidence="EXTRACTED",
            source_file="frontend/package.json",
            weight=1.0,
        )
    # Give real_node a couple of edges too.
    G.add_edge(
        "real_node",
        "dep_node",
        relation="imports",
        confidence="EXTRACTED",
        source_file="src/auth.py",
        weight=1.0,
    )

    result = god_nodes(G, top_n=10)
    result_ids = [r["id"] for r in result]

    assert "dep_node" not in result_ids, (
        f"god_nodes() should filter npm dep-block key '{dep_key}' "
        f"but it appeared in the result: {result}"
    )
    assert "real_node" in result_ids, (
        f"god_nodes() should include real-domain node 'AuthService' "
        f"but it was absent: {result}"
    )


def test_is_json_key_node_real_label():
    G = nx.Graph()
    G.add_node("j2", label="UserProfile", source_file="schema.json")
    assert _is_json_key_node(G, "j2") is False


def test_god_nodes_excludes_json_noise():
    """god_nodes must not return generic JSON key nodes like 'name' or 'id'."""
    G = nx.Graph()
    # Add many edges to a real node
    G.add_node("real", label="AuthService", source_file="src/auth.py")
    # Add a noisy JSON key node with high degree
    G.add_node("json_name", label="name", source_file="schema.json")
    for i in range(8):
        n = f"peer{i}"
        G.add_node(n, label=f"Peer{i}", source_file=f"src/peer{i}.py")
        G.add_edge("json_name", n)
        G.add_edge("real", n)
    result = god_nodes(G, top_n=10)
    labels = [r["label"] for r in result]
    assert "name" not in labels
    assert "AuthService" in labels


def test_god_nodes_filter_is_case_insensitive():
    """JSON-key filter must match regardless of label casing."""
    G = nx.Graph()
    G.add_node("real", label="RealAbstraction", source_file="libs/real.py")
    for i in range(3):
        G.add_node(f"peer{i}", label=f"P{i}", source_file=f"src/p{i}.py")
        G.add_edge("real", f"peer{i}")
    for variant in ("Start", "START", "Name", "ID"):
        nid = f"json_{variant.lower()}"
        G.add_node(nid, label=variant, source_file="testhelpers/data.json")
        for i in range(15):
            t = f"{nid}_t{i}"
            G.add_node(t, label=f"X{i}", source_file="testhelpers/data.json")
            G.add_edge(t, nid)
    result = god_nodes(G, top_n=10)
    labels = [r["label"] for r in result]
    for variant in ("Start", "START", "Name", "ID"):
        assert variant not in labels, f"`{variant}` should be filtered as JSON-key noise"


def _question_diversity_graph():
    G = nx.Graph()
    ambiguous = [f"uncertain_{i}" for i in range(10)]
    inferred = ["inferred_a", "inferred_b"]
    disconnected = [f"disconnected_{i}" for i in range(5)]
    for node in ["hub", *ambiguous, *inferred, *disconnected]:
        G.add_node(node, label=node, source_file="src/example.py", file_type="code")
    for node in ambiguous:
        G.add_edge("hub", node, confidence="AMBIGUOUS", relation="uses")
    for node in inferred:
        G.add_edge("hub", node, confidence="INFERRED", relation="uses")
    communities = {0: ["hub"], 1: ambiguous + inferred, 2: disconnected}
    return G, communities


def test_suggest_questions_does_not_starve_later_categories():
    """#3849: ten ambiguous edges must not hide all other question types."""
    G, communities = _question_diversity_graph()
    questions = suggest_questions(G, communities, {})
    assert len(questions) == 7
    assert [q["type"] for q in questions[:5]] == [
        "ambiguous_edge", "bridge_node", "verify_inferred", "isolated_nodes", "low_cohesion",
    ]
    assert questions == suggest_questions(G, communities, {})


@pytest.mark.parametrize("top_n", [1, 3, 7, 100])
def test_suggest_questions_diversity_preserves_limit_and_candidates(top_n):
    G, communities = _question_diversity_graph()
    all_questions = suggest_questions(G, communities, {}, top_n=100)
    limited = suggest_questions(G, communities, {}, top_n=top_n)
    assert limited == all_questions[:top_n]
    assert sum(q["type"] == "ambiguous_edge" for q in all_questions) == 10
    # #4199 allows an optional ``low_confidence`` tag on AMBIGUOUS entries;
    # all other required keys must still be present on every question.
    required = {"type", "question", "why"}
    for q in all_questions:
        assert required <= set(q), f"missing required keys in {set(q)}"
        extra = set(q) - required
        assert extra <= {"low_confidence"}, f"unexpected key(s) in {extra}"


def test_suggest_questions_single_category_uses_available_slots():
    G = nx.complete_graph(5)
    for node in G:
        G.nodes[node].update(label=str(node), source_file="example.py", file_type="code")
    for u, v in G.edges:
        G.edges[u, v].update(confidence="AMBIGUOUS", relation="uses")
    questions = suggest_questions(G, {0: list(G)}, {})
    assert len(questions) == 7
    assert all(q["type"] == "ambiguous_edge" for q in questions)


def test_suggest_questions_empty_graph_keeps_no_signal():
    questions = suggest_questions(nx.Graph(), {}, {})
    assert len(questions) == 1
    assert questions[0]["type"] == "no_signal"
    assert questions[0]["question"] is None


def test_suggest_questions_excludes_rationale_nodes_from_isolated_count():
    G = nx.Graph()
    G.add_node("service", label="Service", file_type="code", source_file="service.py")
    G.add_node("reason", label="Explains service", file_type="rationale", source_file="service.py")

    questions = suggest_questions(G, communities={}, community_labels={}, top_n=10)
    isolated = next(question for question in questions if question["type"] == "isolated_nodes")

    assert isolated["why"].startswith("1 weakly-connected node")
    assert "`Service`" in isolated["question"]
    assert "Explains service" not in isolated["question"]


def test_suggest_questions_bridge_ignores_unclustered_neighbors_and_is_deterministic():
    G = nx.Graph()
    G.add_edges_from([("a", "b"), ("b", "c"), ("c", "d"), ("b", "e"), ("e", "f"), ("b", "u")])
    for n in G.nodes:
        G.nodes[n].update(label=n, source_file="src/example.py", file_type="code")

    communities = {0: ["a", "b"], 2: ["e", "f"], 1: ["c", "d"]}
    labels = {0: "Core", 1: "Leaf", 2: "Auth"}
    questions = suggest_questions(G, communities, labels, top_n=10)
    bridge = next(q for q in questions if q["type"] == "bridge_node" and "`b`" in q["question"])
    assert "Community None" not in bridge["question"]
    assert bridge["question"] == "Why does `b` connect `Core` to `Leaf`, `Auth`?"


# ── find_import_cycles tests ──────────────────────────────────────────────────


def _make_file_node(path: str) -> tuple[str, dict]:
    """Create a graph node resembling real graphify schema."""
    nid = _make_id(path)
    return nid, {"label": Path(path).name, "source_file": path, "file_type": "code"}


def _make_cycle_graph_directed() -> nx.DiGraph:
    G = nx.DiGraph()

    a_id, a = _make_file_node("src/a.ts")
    b_id, b = _make_file_node("src/b.ts")
    c_id, c = _make_file_node("src/c.ts")
    d_id, d = _make_file_node("src/d.ts")
    ext_id = _make_id("react")

    G.add_node(a_id, **a)
    G.add_node(b_id, **b)
    G.add_node(c_id, **c)
    G.add_node(d_id, **d)
    # External-like node (no source_file): must be skipped safely.
    G.add_node(ext_id, label="react", file_type="code")

    # 2-cycle: a <-> b
    G.add_edge(a_id, b_id, relation="imports_from", source_file="src/a.ts", confidence="EXTRACTED")
    G.add_edge(b_id, a_id, relation="imports_from", source_file="src/b.ts", confidence="EXTRACTED")

    # 3-cycle: b -> c -> d -> b
    G.add_edge(b_id, c_id, relation="imports_from", source_file="src/b.ts", confidence="EXTRACTED")
    G.add_edge(c_id, d_id, relation="imports_from", source_file="src/c.ts", confidence="EXTRACTED")
    G.add_edge(d_id, b_id, relation="imports_from", source_file="src/d.ts", confidence="EXTRACTED")

    # Self-loop: c imports itself
    G.add_edge(c_id, c_id, relation="imports_from", source_file="src/c.ts", confidence="EXTRACTED")

    # Mixed edge types: must not bleed into cycle graph
    G.add_edge(a_id, ext_id, relation="calls", source_file="src/a.ts", confidence="INFERRED")
    G.add_edge(a_id, ext_id, relation="contains", source_file="src/a.ts", confidence="EXTRACTED")

    # Edge whose target has no source_file: must be skipped, no garbage label fallback
    G.add_edge(a_id, ext_id, relation="imports_from", source_file="src/a.ts", confidence="EXTRACTED")

    return G


def test_find_import_cycles_returns_structured_records():
    G = _make_cycle_graph_directed()
    cycles = find_import_cycles(G)
    assert isinstance(cycles, list)
    assert cycles
    assert isinstance(cycles[0], dict)
    assert "cycle" in cycles[0]
    assert "length" in cycles[0]
    assert "why" in cycles[0]


def test_find_import_cycles_detects_2_and_3_cycles():
    G = _make_cycle_graph_directed()
    cycles = find_import_cycles(G)
    cycle_sets = [set(c["cycle"]) for c in cycles]
    assert any({"src/a.ts", "src/b.ts"}.issubset(s) for s in cycle_sets)
    assert any({"src/b.ts", "src/c.ts", "src/d.ts"}.issubset(s) for s in cycle_sets)


def test_find_import_cycles_includes_self_loop_cycle():
    G = _make_cycle_graph_directed()
    cycles = find_import_cycles(G)
    assert any(c["cycle"] == ["src/c.ts"] and c["length"] == 1 for c in cycles)


def test_find_import_cycles_respects_max_cycle_length():
    G = _make_cycle_graph_directed()
    cycles = find_import_cycles(G, max_cycle_length=2)
    assert all(c["length"] <= 2 for c in cycles)


def test_find_import_cycles_skips_nodes_without_source_file():
    G = _make_cycle_graph_directed()
    cycles = find_import_cycles(G)
    flat = " ".join(" ".join(c["cycle"]) for c in cycles)
    assert "react" not in flat


def test_find_import_cycles_handles_undirected_graph_input():
    Gd = _make_cycle_graph_directed()
    Gu = nx.Graph()
    Gu.add_nodes_from(Gd.nodes(data=True))
    Gu.add_edges_from(Gd.edges(data=True))
    cycles = find_import_cycles(Gu)
    assert cycles  # should still resolve orientation via edge.source_file


def test_find_import_cycles_ignores_non_import_relations():
    G = nx.DiGraph()
    a_id, a = _make_file_node("src/a.ts")
    b_id, b = _make_file_node("src/b.ts")
    G.add_node(a_id, **a)
    G.add_node(b_id, **b)
    # Bidirectional non-import edges should not be considered a dependency cycle.
    G.add_edge(a_id, b_id, relation="calls", source_file="src/a.ts", confidence="INFERRED")
    G.add_edge(b_id, a_id, relation="contains", source_file="src/b.ts", confidence="EXTRACTED")
    assert find_import_cycles(G) == []


def test_find_import_cycles_empty_graph():
    assert find_import_cycles(nx.DiGraph()) == []


def test_find_import_cycles_no_cycles():
    G = nx.DiGraph()
    x_id, x = _make_file_node("x.ts")
    y_id, y = _make_file_node("y.ts")
    G.add_node(x_id, **x)
    G.add_node(y_id, **y)
    G.add_edge(x_id, y_id, relation="imports_from", source_file="x.ts", confidence="EXTRACTED")
    assert find_import_cycles(G) == []


def test_surprise_score_flat_directory_is_not_cross_directory():
    """Two files in the same (flat) scan root share a directory.

    _top_level_dir() used to return the whole filename when the path had no
    "/", so every pair of root-level files looked like it crossed repos and
    got +2 with the reason "connects across different repos/directories".
    """
    G = nx.Graph()
    G.add_node("a", label="handle", source_file="service.py", file_type="code")
    G.add_node("b", label="Store", source_file="store.py", file_type="code")
    G.add_edge("a", "b", relation="calls", confidence="EXTRACTED", weight=1.0, source_file="service.py")
    nc = {"a": 0, "b": 0}
    score_flat, reasons_flat = _surprise_score(G, "a", "b", G.edges["a", "b"], nc, "service.py", "store.py")
    score_nested, reasons_nested = _surprise_score(G, "a", "b", G.edges["a", "b"], nc, "pkg/service.py", "pkg/store.py")
    assert "connects across different repos/directories" not in reasons_flat
    assert score_flat == score_nested


def test_surprise_score_root_file_vs_subdirectory_still_crosses():
    """A root-level file and a file under a subdirectory are in different top-level dirs."""
    G = nx.Graph()
    G.add_node("a", label="main", source_file="main.py", file_type="code")
    G.add_node("b", label="Store", source_file="pkg/store.py", file_type="code")
    G.add_edge("a", "b", relation="calls", confidence="EXTRACTED", weight=1.0, source_file="main.py")
    nc = {"a": 0, "b": 0}
    _, reasons = _surprise_score(G, "a", "b", G.edges["a", "b"], nc, "main.py", "pkg/store.py")
    assert "connects across different repos/directories" in reasons


def test_surprise_score_root_file_vs_out_of_root_absolute_path_still_crosses():
    """_norm_source_file leaves a path outside the scan root absolute; its
    first component is "". A root-level file must not collapse onto it."""
    G = nx.Graph()
    G.add_node("a", label="main", source_file="main.py", file_type="code")
    G.add_node("b", label="Ext", source_file="/opt/vendor/ext.py", file_type="code")
    G.add_edge("a", "b", relation="calls", confidence="EXTRACTED", weight=1.0, source_file="main.py")
    nc = {"a": 0, "b": 0}
    _, reasons = _surprise_score(G, "a", "b", G.edges["a", "b"], nc, "main.py", "/opt/vendor/ext.py")
    assert "connects across different repos/directories" in reasons


def _cross_reasons(src_u, src_v, repo_u=None, repo_v=None):
    G = nx.Graph()
    G.add_node("a", label="A", source_file=src_u, file_type="code", **({"repo": repo_u} if repo_u else {}))
    G.add_node("b", label="B", source_file=src_v, file_type="code", **({"repo": repo_v} if repo_v else {}))
    G.add_edge("a", "b", relation="calls", confidence="EXTRACTED", weight=1.0, source_file=src_u)
    _, reasons = _surprise_score(G, "a", "b", G.edges["a", "b"], {"a": 0, "b": 0}, src_u, src_v)
    return "connects across different repos/directories" in reasons


def test_surprise_score_merged_graph_counts_different_repos_as_crossing():
    """merge-graphs / global add keep source_file repo-relative and tag each
    node with `repo`, so two repos can share top-level directory names."""
    assert _cross_reasons("server.py", "client.py", "svcA", "svcB")
    assert _cross_reasons("src/x.py", "src/y.py", "svcA", "svcB")
    assert not _cross_reasons("src/x.py", "src/y.py", "svcA", "svcA")


def test_surprise_score_normalizes_backslash_paths():
    assert _cross_reasons("pkg\\a.py", "lib\\b.py")
    assert not _cross_reasons("pkg\\a.py", "pkg\\b.py")


def test_surprise_score_ignores_leading_dot_slash():
    assert _cross_reasons("./pkg/a.py", "b.py")
    assert not _cross_reasons("./a.py", "b.py")


def _betweenness_case(n: int, m: int, *, directed: bool = False, extras: bool = False) -> nx.Graph:
    """A random graph keyed by string ids, optionally with self-loops and isolated nodes."""
    G = nx.gnm_random_graph(n, m, seed=n + m, directed=directed)
    G = nx.relabel_nodes(G, {i: f"n{i:04d}" for i in G})
    if extras:
        G.add_edges_from([("n0003", "n0003"), ("n0010", "n0010")])
        G.add_nodes_from(["lone_a", "lone_b"])
    return G


@pytest.mark.parametrize(
    ("G", "k"),
    [
        (nx.Graph(), None),
        (nx.path_graph(["a"]), None),
        (nx.path_graph(["a", "b"]), None),
        (nx.path_graph(["a", "b", "c", "d"]), None),
        (nx.star_graph(6), None),
        (nx.cycle_graph(9), None),
        (nx.complete_graph(5), None),
        (_betweenness_case(60, 70, extras=True), None),
        (_betweenness_case(60, 140, directed=True, extras=True), None),
        (_betweenness_case(300, 420, extras=True), 40),
        (_betweenness_case(200, 500, directed=True), 30),
        # suggest_questions samples 100 sources once a graph has more than 1000 nodes.
        (_betweenness_case(1500, 1900, extras=True), 100),
    ],
)
@pytest.mark.parametrize("by_level", [False, True], ids=["auto", "by_level"])
def test_betweenness_matches_networkx_bit_for_bit(G, k, by_level, monkeypatch):
    from graphify import analyze

    if by_level:
        # Run every level through numpy, however narrow.
        monkeypatch.setattr(analyze, "_MIN_ENTRIES_PER_LEVEL", 0)
    expected = nx.betweenness_centrality(G, k=k, seed=42)
    assert list(analyze._betweenness_centrality(G, k, seed=42).items()) == list(expected.items())


def _layered_case(width: int, depth: int, p: float, *, seed: int, directed: bool = False) -> nx.Graph:
    """Layers of nodes with random links between neighboring layers, nodes and edges
    added in shuffled order. Most nodes have several shortest-path predecessors and
    the path counts pass 2**53, so a sum taken in another order than networkx's
    changes the last bits of the scores."""
    rng = random.Random(seed)
    layers = [[f"l{d:02d}_{i:02d}" for i in range(width)] for d in range(depth)]
    edges = [(u, v) for a, b in zip(layers, layers[1:]) for u in a for v in b if rng.random() < p]
    if directed:
        # Some links back up the layers, so the reverse search differs.
        edges += [(v, u) for u, v in edges if rng.random() < 0.2]
    nodes = [v for layer in layers for v in layer]
    rng.shuffle(nodes)
    rng.shuffle(edges)
    G = nx.DiGraph() if directed else nx.Graph()
    G.add_nodes_from(nodes)
    G.add_edges_from(edges)
    return G


def _multi_case(directed: bool) -> nx.Graph:
    """A multigraph with parallel edges, self-loops, isolated nodes and two components."""
    G = nx.MultiDiGraph() if directed else nx.MultiGraph()
    G.add_edges_from(_betweenness_case(150, 400, directed=directed, extras=True).edges())
    G.add_edges_from(list(G.edges())[::7])
    G.add_edges_from(_layered_case(8, 12, 0.5, seed=3, directed=directed).edges())
    return G


@pytest.mark.parametrize(
    ("G", "k"),
    [
        (_layered_case(12, 25, 0.5, seed=1), None),
        (_layered_case(30, 30, 0.25, seed=2), 40),
        (_layered_case(12, 25, 0.5, seed=4, directed=True), None),
        (_layered_case(30, 30, 0.25, seed=5, directed=True), 40),
        (_multi_case(directed=False), None),
        (_multi_case(directed=False), 50),
        (_multi_case(directed=True), None),
        (_multi_case(directed=True), 50),
    ],
)
@pytest.mark.parametrize("by_level", [False, True], ids=["auto", "by_level"])
def test_betweenness_sums_in_networkx_order(G, k, by_level, monkeypatch):
    """Exact equality on graphs where the order of every sum shows in the result."""
    from graphify import analyze

    if by_level:
        monkeypatch.setattr(analyze, "_MIN_ENTRIES_PER_LEVEL", 0)
    expected = nx.betweenness_centrality(G, k=k, seed=42)
    assert list(analyze._betweenness_centrality(G, k, seed=42).items()) == list(expected.items())


def test_betweenness_hands_narrow_searches_to_the_scalar_loop(monkeypatch):
    """Wide sources run by level; once a long chain drags the levels below the
    threshold, the remaining sources go node by node into the same scores."""
    from graphify import analyze

    G = _layered_case(30, 8, 0.3, seed=6)
    nx.add_path(G, [f"chain{i:03d}" for i in range(400)])
    handed_off = []
    by_node = analyze._accumulate_by_node

    def spy(neighbors, sources, scores):
        handed_off.append(len(sources))
        by_node(neighbors, sources, scores)

    monkeypatch.setattr(analyze, "_accumulate_by_node", spy)
    expected = nx.betweenness_centrality(G, seed=42)
    assert list(analyze._betweenness_centrality(G, None, seed=42).items()) == list(expected.items())
    assert len(handed_off) == 1 and 0 < handed_off[0] < G.number_of_nodes()


@pytest.mark.parametrize("size", [1, 300, 1 << 16, (1 << 16) + 1, 200_000])
def test_descending_order_is_a_stable_descending_sort(size):
    import numpy as np
    from graphify.analyze import _descending_order

    key = np.random.default_rng(size).integers(0, size, 3 * size + 5).astype(np.intp)
    assert np.array_equal(_descending_order(key, size), np.argsort(-key, kind="stable"))


def test_god_nodes_and_surprises_return_empty_when_top_n_non_positive():
    from graphify.analyze import god_nodes, surprising_connections, _is_concept_node

    G = nx.Graph()
    G.add_node("hub", label="Auth", source_file="auth.py")
    G.add_node("caller", label="login", source_file="routes.py")
    G.add_node("non_str", label="weird", source_file=123)
    G.add_edge("caller", "hub", relation="calls", confidence="INFERRED")
    G.add_edge("non_str", "hub", relation="calls", confidence="AMBIGUOUS")

    assert god_nodes(G, top_n=0) == []
    assert god_nodes(G, top_n=-1) == []
    assert surprising_connections(G, communities={0: ["hub"], 1: ["caller"]}, top_n=0) == []
    assert surprising_connections(G, communities={0: ["hub"], 1: ["caller"]}, top_n=-1) == []
    assert surprising_connections(G, communities=None, top_n=0) == []
    assert _is_concept_node(G, "non_str") is True


def test_file_and_json_key_node_checks_handle_non_string_attrs():
    from graphify.analyze import _is_file_node, _is_json_key_node, god_nodes

    G = nx.Graph()
    G.add_node("n1", label=123, source_file="a.py")
    G.add_node("n2", label="name", source_file=456)
    G.add_node("n3", label=789, source_file="config.json")
    G.add_edge("n1", "n2", relation="calls")
    G.add_edge("n1", "n3", relation="calls")

    assert _is_file_node(G, "n1") is False
    assert _is_file_node(G, "n2") is False
    assert _is_json_key_node(G, "n2") is False
    assert _is_json_key_node(G, "n3") is False
    assert [g["id"] for g in god_nodes(G, top_n=5)] == ["n1", "n3"]


def test_graph_diff_handles_mixed_int_and_str_node_ids():
    """Undirected graph_diff must not raise TypeError when node IDs mix int and str."""
    G_old = nx.Graph()
    G_old.add_node(1, label="One")
    G_old.add_node("1", label="StrOne")
    G_old.add_node("target", label="Target")
    G_old.add_edge(1, "target", relation="calls", confidence="EXTRACTED")

    G_new = G_old.copy()
    G_new.add_edge("1", "target", relation="uses", confidence="INFERRED")

    diff = graph_diff(G_old, G_new)
    assert diff["removed_edges"] == []
    assert len(diff["new_edges"]) == 1
    assert diff["new_edges"][0]["relation"] == "uses"
    assert diff["summary"] == "1 new edge"


def test_graph_diff_preserves_multigraph_parallel_edges_same_relation():
    """Parallel edges sharing (u, v, relation) on a MultiGraph must all appear in diff."""
    G_old = nx.MultiGraph()
    G_old.add_node("a", label="A")
    G_old.add_node("b", label="B")

    G_new = G_old.copy()
    G_new.add_edge("a", "b", relation="calls", confidence="EXTRACTED")
    G_new.add_edge("a", "b", relation="calls", confidence="INFERRED")

    diff = graph_diff(G_old, G_new)
    assert len(diff["new_edges"]) == 2
    assert {e["confidence"] for e in diff["new_edges"]} == {"EXTRACTED", "INFERRED"}
def test_find_import_cycles_zero_top_n_returns_empty():
    from graphify.analyze import find_import_cycles

    G = nx.DiGraph()
    G.add_node("a", source_file="a.py")
    G.add_node("b", source_file="b.py")
    G.add_edge("a", "b", relation="imports_from", source_file="a.py")
    G.add_edge("b", "a", relation="imports_from", source_file="b.py")
    assert find_import_cycles(G, top_n=0) == []
    assert find_import_cycles(G, top_n=-1) == []
    assert find_import_cycles(G, max_cycle_length=0) == []


def test_graph_diff_ignores_null_or_empty_src_tgt_and_preserves_zero():
    from graphify.analyze import graph_diff

    G_old = nx.Graph()
    G_old.add_node(0, label="zero")
    G_old.add_node("b", label="beta")
    G_old.add_edge(0, "b", relation="calls", confidence="EXTRACTED", _src=None, _tgt=None)

    G_new = nx.Graph()
    G_new.add_node(0, label="zero")
    G_new.add_node("b", label="beta")
    G_new.add_edge(0, "b", relation="calls", confidence="EXTRACTED", _src=0, _tgt="b")

    # Null markers in G_old must not falsely trigger a reversed-edge diff against G_new.
    diff_same = graph_diff(G_old, G_new)
    assert diff_same["new_edges"] == []
    assert diff_same["removed_edges"] == []

    # Added edge with null _src/_tgt falls back to (u, v); _src=0 is preserved.
    G_added = nx.Graph()
    G_added.add_edge("a", "b", relation="calls", confidence="EXTRACTED", _src=None, _tgt="")
    G_added.add_edge("b", 0, relation="imports", confidence="EXTRACTED", _src=0, _tgt="b")
    diff_added = graph_diff(nx.Graph(), G_added)
    pairs = {(e["source"], e["target"]) for e in diff_added["new_edges"]}
    assert pairs == {("a", "b"), (0, "b")}
