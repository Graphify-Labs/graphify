"""Builtin/stdlib noise labels must stay out of every report surface (#6507).

``_BUILTIN_NOISE_LABELS`` was only checked in ``god_nodes()``, so a small
Python corpus reported ``main() --calls--> json`` / ``argparse`` /
``subprocess`` as its Surprising Connections and could name a community
after ``json``. Each test below fails on the pre-fix code.
"""
import networkx as nx

from graphify.analyze import god_nodes, surprising_connections
from graphify.cluster import label_communities_by_hub


def _cross_file_graph():
    G = nx.Graph()
    G.add_node("main", label="main()", source_file="scripts/tool.py", file_type="code")
    for nid in ["json", "argparse", "subprocess", "re"]:
        G.add_node(nid, label=nid, source_file=f"scripts/{nid}_stub.py", file_type="code")
        G.add_edge("main", nid, relation="calls", confidence="EXTRACTED",
                   source_file="scripts/tool.py")
    G.add_node("helper", label="helper()", source_file="scripts/other.py", file_type="code")
    G.add_edge("main", "helper", relation="calls", confidence="EXTRACTED",
               source_file="scripts/tool.py")
    return G


def test_surprising_connections_skip_stdlib_modules():
    surprises = surprising_connections(_cross_file_graph(), {}, top_n=10)
    labels = {s["source"] for s in surprises} | {s["target"] for s in surprises}
    assert labels == {"main()", "helper()"}


def test_god_nodes_skip_argparse_and_subprocess():
    labels = [g["label"] for g in god_nodes(_cross_file_graph(), top_n=10)]
    assert "argparse" not in labels
    assert "subprocess" not in labels
    assert "main()" in labels


def test_community_bridge_prefers_real_edge_over_stdlib():
    # Single source file -> cross-community path. The AMBIGUOUS edge to
    # ``json`` sorts first and used to win the one-per-community-pair slot.
    G = nx.Graph()
    for nid, label in [("a", "Alpha"), ("b", "Beta"), ("j", "json")]:
        G.add_node(nid, label=label, source_file="single.py", file_type="code")
    G.add_edge("a", "j", relation="calls", confidence="AMBIGUOUS",
               source_file="single.py")
    G.add_edge("a", "b", relation="calls", confidence="EXTRACTED",
               source_file="single.py")
    surprises = surprising_connections(G, {0: ["a"], 1: ["b", "j"]}, top_n=5)
    labels = {s["source"] for s in surprises} | {s["target"] for s in surprises}
    assert labels == {"Alpha", "Beta"}


def test_betweenness_fallback_skips_stdlib_hub():
    # No communities -> edge-betweenness fallback; ``json`` is the hub.
    G = nx.Graph()
    for nid, label in [("j", "json"), ("a", "Alpha"), ("b", "Beta"),
                       ("c", "Gamma"), ("d", "Delta"), ("e", "Epsilon")]:
        G.add_node(nid, label=label, source_file="single.py", file_type="code")
    G.add_edges_from([("j", "a"), ("j", "b"), ("j", "c"), ("j", "d"), ("a", "e")])
    surprises = surprising_connections(G, None, top_n=5)
    labels = {s["source"] for s in surprises} | {s["target"] for s in surprises}
    assert surprises
    assert "json" not in labels


def test_community_hub_label_skips_stdlib_hub():
    G = nx.Graph()
    for nid, label in [("j", "json"), ("h", "handler()"), ("x", "x()"), ("y", "y()")]:
        G.add_node(nid, label=label)
    G.add_edges_from([("j", "h"), ("j", "x"), ("j", "y"), ("h", "x")])
    # json has the highest degree but must not name the community.
    assert label_communities_by_hub(G, {0: ["j", "h", "x", "y"]})[0] == "handler"


def test_all_noise_community_keeps_hub_name():
    G = nx.Graph()
    G.add_node("j", label="json")
    G.add_node("r", label="re")
    G.add_edge("j", "r")
    assert label_communities_by_hub(G, {0: ["j", "r"]})[0] == "json"
