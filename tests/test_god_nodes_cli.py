"""`graphify god-nodes` CLI subcommand (#2004 part 2).

god_nodes has long been an analyzer + MCP tool + README-advertised capability
but was never wired as a CLI subcommand, so `graphify god_nodes` errored with
"unknown command". These tests pin the subcommand (both spellings), its flags,
and that file nodes are excluded from the ranking.
"""
from __future__ import annotations

import json

import networkx as nx
import pytest
from networkx.readwrite import json_graph

import graphify.__main__ as mainmod


def _write_graph(tmp_path):
    g = nx.DiGraph()
    # A high-degree real entity (not a file/concept node): label != basename.
    g.add_node("hub", label="Auth", file_type="code", source_file="auth.py", source_location="L1")
    g.add_node("f", label="auth.py", file_type="code", source_file="auth.py", source_location=None)
    for i in range(4):
        g.add_node(f"caller{i}", label=f"c{i}()", file_type="code", source_file=f"m{i}.py", source_location="L1")
        g.add_edge(f"caller{i}", "hub", relation="calls", confidence="EXTRACTED")
    g.add_edge("f", "hub", relation="contains", confidence="EXTRACTED")
    gp = tmp_path / "graph.json"
    gp.write_text(json.dumps(json_graph.node_link_data(g, edges="links")), encoding="utf-8")
    return gp


def _run(monkeypatch, argv):
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(mainmod.sys, "argv", argv)
    mainmod.main()


def test_god_nodes_cli_text_output(monkeypatch, tmp_path, capsys):
    gp = _write_graph(tmp_path)
    _run(monkeypatch, ["graphify", "god-nodes", "--graph", str(gp)])
    out = capsys.readouterr().out
    assert "God nodes (most connected):" in out
    assert "Auth" in out
    assert "edges" in out
    assert "auth.py" not in out  # file node excluded from the ranking


def test_god_nodes_cli_underscore_alias(monkeypatch, tmp_path, capsys):
    # The exact spelling from the issue title.
    gp = _write_graph(tmp_path)
    _run(monkeypatch, ["graphify", "god_nodes", "--graph", str(gp)])
    assert "Auth" in capsys.readouterr().out


def test_god_nodes_cli_top_limits(monkeypatch, tmp_path, capsys):
    gp = _write_graph(tmp_path)
    _run(monkeypatch, ["graphify", "god-nodes", "--graph", str(gp), "--top", "1"])
    body = capsys.readouterr().out
    assert body.count(" edges") == 1


def test_god_nodes_cli_json(monkeypatch, tmp_path, capsys):
    gp = _write_graph(tmp_path)
    _run(monkeypatch, ["graphify", "god-nodes", "--graph", str(gp), "--json"])
    data = json.loads(capsys.readouterr().out)
    assert isinstance(data, list) and data
    assert {"id", "label", "degree"} <= set(data[0])
    assert data[0]["label"] == "Auth"


def test_god_nodes_cli_missing_graph_errors(monkeypatch, tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        _run(monkeypatch, ["graphify", "god-nodes", "--graph", str(tmp_path / "nope.json")])
    assert exc.value.code == 1
    assert "graph file not found" in capsys.readouterr().err


def test_god_nodes_cli_top_zero_and_negative(monkeypatch, tmp_path, capsys):
    gp = _write_graph(tmp_path)
    _run(monkeypatch, ["graphify", "god-nodes", "--graph", str(gp), "--top", "0", "--json"])
    assert json.loads(capsys.readouterr().out) == []

    with pytest.raises(SystemExit) as exc:
        _run(monkeypatch, ["graphify", "god-nodes", "--graph", str(gp), "--top", "-1"])
    assert exc.value.code == 1
    assert "--top must be >= 0" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("extra_args", "expected_err"),
    [
        (["--graph"], "--graph requires a path"),
        (["--graph", ""], "--graph requires a path"),
        (["--graph="], "--graph requires a path"),
        (["--top"], "--top requires a value"),
        (["--exclude-hubs"], "--exclude-hubs requires a value"),
    ],
)
def test_god_nodes_cli_rejects_missing_flag_values(monkeypatch, tmp_path, capsys, extra_args, expected_err):
    gp = _write_graph(tmp_path)
    base = ["graphify", "god-nodes"] if extra_args[0].startswith("--graph") else ["graphify", "god-nodes", "--graph", str(gp)]
    with pytest.raises(SystemExit) as exc:
        _run(monkeypatch, [*base, *extra_args])
    assert exc.value.code == 1
    assert expected_err in capsys.readouterr().err


@pytest.mark.parametrize("bad_pct", ["NaN", "inf", "-inf", "-1", "100.1"])
def test_god_nodes_cli_rejects_out_of_range_or_non_finite_exclude_hubs(
    monkeypatch, tmp_path, capsys, bad_pct
):
    gp = _write_graph(tmp_path)
    for argv in (
        ["graphify", "god-nodes", "--graph", str(gp), "--exclude-hubs", bad_pct],
        ["graphify", "god-nodes", "--graph", str(gp), f"--exclude-hubs={bad_pct}"],
    ):
        with pytest.raises(SystemExit) as exc:
            _run(monkeypatch, argv)
        assert exc.value.code == 1
        assert "--exclude-hubs must be between 0 and 100" in capsys.readouterr().err


def test_god_nodes_cli_accepts_valid_exclude_hubs(monkeypatch, tmp_path, capsys):
    gp = _write_graph(tmp_path)
    _run(monkeypatch, ["graphify", "god-nodes", "--graph", str(gp), "--exclude-hubs", "50", "--json"])
    data = json.loads(capsys.readouterr().out)
    assert isinstance(data, list)
