"""Path selection must consider every shortest route, even past the display limit."""
import json
from itertools import pairwise, product

import networkx as nx
import pytest

import graphify.__main__ as mainmod
from graphify.serve import (
    _path_confidence_key,
    _path_hop_datas,
    _path_search_graph,
    _shortest_path_text,
    _weakest_shortest_path,
)


def _layered_graph(depth=4, extra=True):
    """4**depth shortest paths, optionally followed by one late, weaker path."""
    graph = nx.DiGraph()
    layers = [[f"m{i}_{j}" for j in range(4)] for i in range(depth)]
    for left, right in pairwise([["start"], *layers, ["finish"]]):
        graph.add_edges_from(product(left, right), relation="calls", confidence="EXTRACTED")
    if extra:
        branch = [f"z{i}" for i in range(depth)]
        nx.add_path(graph, ["start", *branch, "finish"], relation="calls", confidence="EXTRACTED")
        graph[branch[-1]]["finish"].update(confidence="AMBIGUOUS", confidence_score=0.3)
    for node in graph:
        graph.nodes[node].update(label=node, source_file="example.py", file_type="code")
    return graph


def _render(graph, surface, monkeypatch, tmp_path, capsys):
    if surface == "cli":
        path = tmp_path / "graph.json"
        path.write_text(json.dumps(nx.node_link_data(graph, edges="links")), encoding="utf-8")
        monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
        monkeypatch.setattr(mainmod.sys, "argv", [
            "graphify", "path", "start", "finish", "--graph", str(path),
        ])
        mainmod.main()
        return capsys.readouterr().out
    return _shortest_path_text(graph, {"source": "start", "target": "finish"})


@pytest.mark.parametrize("surface", ["cli", "mcp"])
@pytest.mark.parametrize("extra", [False, True], ids=["256", "257"])
def test_confidence_includes_every_route(surface, extra, monkeypatch, tmp_path, capsys):
    out = _render(_layered_graph(extra=extra), surface, monkeypatch, tmp_path, capsys)
    if extra:
        assert "z3" in out
        assert "AMBIGUOUS (weakest hop 5: calls, score 0.3) (weakest of 256+ equal-length routes)" in out
    else:
        assert "EXTRACTED (weakest hop 1: calls) (weakest of 256 equal-length routes)" in out


@pytest.mark.parametrize("surface", ["cli", "mcp"])
def test_count_includes_routes_excluded_by_hub_preference(surface, monkeypatch, tmp_path, capsys):
    graph = nx.DiGraph()
    for mid in ("a", "b", "hub"):
        nx.add_path(graph, ["start", mid, "join", "finish"], relation="calls", confidence="EXTRACTED")
    for node in graph:
        graph.nodes[node].update(label=node, source_file="example.py", file_type="code")
    graph.nodes["hub"]["source_file"] = ""
    graph["start"]["hub"].update(confidence="AMBIGUOUS", confidence_score=0.3)
    out = _render(graph, surface, monkeypatch, tmp_path, capsys)
    assert "Path confidence: EXTRACTED" in out
    assert "(3 equal-length routes, weakest of 2 with the fewest hubs)" in out


def test_late_hub_free_route_beats_256_routes_through_hubs():
    graph = _layered_graph()
    for j in range(4):
        graph.nodes[f"m0_{j}"]["source_file"] = ""
    graph["z3"]["finish"].update(confidence="EXTRACTED")
    graph["start"]["m0_0"].update(confidence="AMBIGUOUS")
    out = _shortest_path_text(graph, {"source": "start", "target": "finish", "undirected": True})
    assert "z3" in out
    assert "Path confidence: EXTRACTED" in out
    assert "(256+ equal-length routes, only 1 with the fewest hubs)" in out
    # A weaker route was excluded by the hub rule. Do not claim that EXTRACTED
    # was the weakest confidence across all 257 routes.
    assert "weakest of" not in out


@pytest.mark.parametrize("depth, eligible", [(4, "256"), (5, "256+")])
def test_hub_preference_is_visible_even_when_both_counts_reach_the_limit(depth, eligible):
    graph = _layered_graph(depth)
    graph.nodes["z0"]["source_file"] = ""
    out = _shortest_path_text(graph, {"source": "start", "target": "finish"})
    assert "Path confidence: EXTRACTED" in out
    assert f"(256+ equal-length routes, weakest of {eligible} with the fewest hubs)" in out


def test_tied_prefixes_match_exhaustive_selection():
    # When a shared suffix is weaker than either prefix, the earlier prefix
    # wins even if the second one was weaker at the point where they joined.
    graph = nx.DiGraph()
    for mid in ("b", "a"):
        nx.add_path(graph, ["start", mid, "join", "finish"], confidence="EXTRACTED")
    search = _path_search_graph(graph, False)
    paths = list(nx.all_shortest_paths(search, "start", "finish"))
    for a, b, tail in product(("EXTRACTED", "INFERRED", "AMBIGUOUS", None), repeat=3):
        graph["start"]["a"]["confidence"] = a
        graph["b"]["join"]["confidence"] = b
        graph["join"]["finish"]["confidence"] = tail
        for hubs in ((), ("a",), ("b",), ("a", "b")):
            for mid in ("a", "b"):
                graph.nodes[mid]["source_file"] = "" if mid in hubs else "example.py"
            fewest = min(sum(n in hubs for n in path) for path in paths)
            tied = [path for path in paths if sum(n in hubs for n in path) == fewest]
            chosen = min(tied, key=lambda path: _path_confidence_key(_path_hop_datas(graph, path)))
            assert _weakest_shortest_path(search, graph, "start", "finish") == (
                chosen, len(tied), len(paths) - len(tied),
            )


def test_trillion_routes_do_not_require_enumeration(monkeypatch):
    graph = _layered_graph(depth=20)
    monkeypatch.setattr(nx, "all_shortest_paths", lambda *a, **kw: pytest.fail("enumerated routes"))
    chosen, eligible, excluded = _weakest_shortest_path(
        _path_search_graph(graph, False), graph, "start", "finish"
    )
    assert chosen[-2] == "z19"
    assert (eligible, excluded) == (257, 0)
