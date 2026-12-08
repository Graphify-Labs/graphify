"""`--graph=PATH` on query / path / explain.

These three commands parsed only the space-separated `--graph PATH` form. The
`=` form fell through their flag loops untouched, so the explicitly selected
graph was ignored and the command read the default graphify-out/graph.json
with no warning. `affected`, `god-nodes` and `cycles` already accept both.
"""
from __future__ import annotations

import json

import networkx as nx
import pytest
from networkx.readwrite import json_graph

import graphify.__main__ as mainmod


def _write_graph(tmp_path):
    """A graph outside the default location. The cwd has no
    graphify-out/graph.json, so these labels can only appear in output if the
    explicitly selected graph was the one loaded."""
    graph = nx.DiGraph()
    graph.add_node("alpha", label="AlphaFn", source_file="alpha.py", source_location="L1")
    graph.add_node("beta", label="BetaFn", source_file="beta.py", source_location="L2")
    graph.add_edge("alpha", "beta", relation="calls", context="call", confidence="EXTRACTED")
    graph_path = tmp_path / "somewhere" / "graph.json"
    graph_path.parent.mkdir()
    graph_path.write_text(
        json.dumps(json_graph.node_link_data(graph, edges="links")), encoding="utf-8"
    )
    return graph_path


_COMMANDS = {
    "query": ["query", "AlphaFn"],
    "path": ["path", "AlphaFn", "BetaFn"],
    "explain": ["explain", "AlphaFn"],
}


def _run(monkeypatch, tmp_path, argv):
    monkeypatch.chdir(tmp_path)  # no default graphify-out/graph.json here
    monkeypatch.delenv("GRAPHIFY_OUT", raising=False)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(mainmod.sys, "argv", ["graphify", *argv])
    mainmod.main()


@pytest.mark.parametrize("command", sorted(_COMMANDS))
def test_graph_equals_form_selects_the_graph(command, monkeypatch, tmp_path, capsys):
    graph_path = _write_graph(tmp_path)
    _run(monkeypatch, tmp_path, [*_COMMANDS[command], f"--graph={graph_path}"])
    assert "AlphaFn" in capsys.readouterr().out


@pytest.mark.parametrize("command", sorted(_COMMANDS))
def test_graph_space_form_still_selects_the_graph(command, monkeypatch, tmp_path, capsys):
    graph_path = _write_graph(tmp_path)
    _run(monkeypatch, tmp_path, [*_COMMANDS[command], "--graph", str(graph_path)])
    assert "AlphaFn" in capsys.readouterr().out


def test_graph_equals_form_on_section_diagnose_tree_export_cluster_only(monkeypatch, tmp_path, capsys):
    graph = nx.DiGraph()
    (tmp_path / "somewhere").mkdir()
    (tmp_path / "somewhere" / "doc.md").write_text("# Intro\nHello AlphaFn\n", encoding="utf-8")
    graph.add_node("alpha", label="AlphaFn", source_file="alpha.py", source_location="L1")
    graph.add_node("beta", label="BetaFn", source_file="beta.py", source_location="L2")
    graph.add_node("intro", label="Intro", file_type="document", node_kind="page", source_file="doc.md", source_location="L1")
    graph.add_edge("alpha", "beta", relation="calls", context="call", confidence="EXTRACTED")
    graph_path = tmp_path / "somewhere" / "graph.json"
    graph_path.write_text(
        json.dumps(json_graph.node_link_data(graph, edges="links")), encoding="utf-8"
    )

    def _run_ok(argv):
        try:
            _run(monkeypatch, tmp_path, argv)
        except SystemExit as exc:
            assert exc.code == 0

    _run_ok(["section", "Intro", f"--graph={graph_path}"])
    assert "Hello AlphaFn" in capsys.readouterr().out

    _run_ok(["diagnose", "multigraph", f"--graph={graph_path}", "--json"])
    diag = json.loads(capsys.readouterr().out)
    assert isinstance(diag, dict) and diag

    tree_out = tmp_path / "tree.html"
    _run_ok(["tree", f"--graph={graph_path}", "--output", str(tree_out)])
    assert tree_out.exists() and "AlphaFn" in tree_out.read_text(encoding="utf-8")

    _run_ok(["export", "graphml", f"--graph={graph_path}"])
    export_out = graph_path.parent / "graph.graphml"
    assert export_out.exists() and "AlphaFn" in export_out.read_text(encoding="utf-8")

    _run_ok(["cluster-only", f"--graph={graph_path}", "--no-viz"])
    assert "Graph: 3 nodes, 1 edges" in capsys.readouterr().out
