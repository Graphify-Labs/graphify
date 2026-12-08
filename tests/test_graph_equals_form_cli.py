"""`--graph=PATH` across the CLI commands that take a graph.

Several commands parsed only the space-separated `--graph PATH` form. The `=`
form fell through their flag loops, so the explicitly selected graph was
ignored and the command used the default graphify-out/graph.json with no
warning (`diagnose multigraph` rejected it as an unknown option instead).
`query`, `path` and `explain` were fixed first; `section`, `diagnose`, `tree`,
`export` and `cluster-only`/`label` follow here. `affected`, `god-nodes` and
`cycles` already accepted both.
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
    graph.add_node("notes", label="Notes", source_file="notes.md", node_kind="page")
    graph_path = tmp_path / "somewhere" / "graph.json"
    graph_path.parent.mkdir()
    (graph_path.parent / "notes.md").write_text("# Notes\n\nSelectedGraphBody\n", encoding="utf-8")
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


def _run_ok(monkeypatch, tmp_path, argv):
    """Run a command that may finish through `sys.exit(0)`."""
    try:
        _run(monkeypatch, tmp_path, argv)
    except SystemExit as exc:
        assert exc.code in (0, None), f"exit {exc.code}"


def _graph_arg(form, graph_path):
    return [f"--graph={graph_path}"] if form == "equals" else ["--graph", str(graph_path)]


_FORMS = ["equals", "space"]


@pytest.mark.parametrize("form", _FORMS)
def test_section_reads_the_selected_graph(form, monkeypatch, tmp_path, capsys):
    graph_path = _write_graph(tmp_path)
    _run_ok(monkeypatch, tmp_path, ["section", "Notes", *_graph_arg(form, graph_path)])
    assert "SelectedGraphBody" in capsys.readouterr().out


@pytest.mark.parametrize("form", _FORMS)
def test_diagnose_reads_the_selected_graph(form, monkeypatch, tmp_path, capsys):
    graph_path = _write_graph(tmp_path)
    _run_ok(monkeypatch, tmp_path,
            ["diagnose", "multigraph", "--json", *_graph_arg(form, graph_path)])
    assert json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("form", _FORMS)
def test_tree_renders_the_selected_graph(form, monkeypatch, tmp_path):
    graph_path = _write_graph(tmp_path)
    out = tmp_path / "tree.html"
    _run_ok(monkeypatch, tmp_path,
            ["tree", "--output", str(out), *_graph_arg(form, graph_path)])
    assert "AlphaFn" in out.read_text(encoding="utf-8")


@pytest.mark.parametrize("form", _FORMS)
def test_export_exports_the_selected_graph(form, monkeypatch, tmp_path):
    graph_path = _write_graph(tmp_path)
    _run_ok(monkeypatch, tmp_path, ["export", "graphml", *_graph_arg(form, graph_path)])
    assert "AlphaFn" in (graph_path.parent / "graph.graphml").read_text(encoding="utf-8")


@pytest.mark.parametrize("form", _FORMS)
def test_cluster_only_reads_the_selected_graph(form, monkeypatch, tmp_path):
    graph_path = _write_graph(tmp_path)
    _run_ok(monkeypatch, tmp_path,
            ["cluster-only", "--no-viz", "--no-label", *_graph_arg(form, graph_path)])
    rewritten = json.loads((tmp_path / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    assert {n["label"] for n in rewritten["nodes"]} >= {"AlphaFn", "BetaFn"}
