"""Tests for the opt-in 3D (WebGL) exporter, graphify export html3d."""
from __future__ import annotations

import json
import re
from pathlib import Path

import networkx as nx
import pytest

from graphify.exporters.html3d import _3DFG_SRI, _3DFG_URL, to_html3d
from tests.test_cli_export import _make_graph, _run


def _graph(label: str = "Alpha") -> tuple[nx.Graph, dict[int, list[str]]]:
    G = nx.Graph()
    G.add_node("a", label=label, source_file="a.py", file_type="code")
    G.add_node("b", label="Beta", source_file="b.py", file_type="code")
    G.add_edge("a", "b", relation="calls", confidence="INFERRED", _src="b", _tgt="a")
    return G, {0: ["a"], 1: ["b"]}


def _payload(html: str, name: str):
    m = re.search(rf"var NODES = (.*?), LINKS = (.*?), LEGEND = (.*?);\n", html, re.S)
    assert m, "payload not found"
    return json.loads({"NODES": m.group(1), "LINKS": m.group(2), "LEGEND": m.group(3)}[name])


def test_writes_pinned_sri_script_and_payload(tmp_path):
    G, comms = _graph()
    out = tmp_path / "graph3d.html"
    assert to_html3d(G, comms, str(out), community_labels={0: "One", 1: "Two"}) is True
    html = out.read_text(encoding="utf-8")
    assert _3DFG_URL in html and _3DFG_SRI in html
    assert re.search(r"3d-force-graph@\d+\.\d+\.\d+/", _3DFG_URL), "version must be pinned exactly"
    nodes = _payload(html, "NODES")
    assert {n["id"] for n in nodes} == {"a", "b"}
    assert {n["community_name"] for n in nodes} == {"One", "Two"}


def test_edge_direction_restored_from_src_tgt(tmp_path):
    G, comms = _graph()
    out = tmp_path / "g.html"
    to_html3d(G, comms, str(out))
    (link,) = _payload(out.read_text(encoding="utf-8"), "LINKS")
    assert (link["source"], link["target"]) == ("b", "a")


def test_script_breakout_label_is_escaped(tmp_path):
    G, comms = _graph(label="</script><script>alert(1)</script><!--")
    out = tmp_path / "g.html"
    to_html3d(G, comms, str(out))
    html = out.read_text(encoding="utf-8")
    assert "<script>alert(1)" not in html
    assert html.count("<script") == 2  # CDN loader + our one inline script
    assert "<" not in html.split("var NODES = ", 1)[1].split("function esc", 1)[0]


def test_over_limit_raises(tmp_path):
    G, comms = _graph()
    with pytest.raises(ValueError, match="too large for 3D viz"):
        to_html3d(G, comms, str(tmp_path / "g.html"), node_limit=1)
    assert not (tmp_path / "g.html").exists()


def test_cli_export_html3d(tmp_path):
    _make_graph(tmp_path)
    r = _run(["export", "html3d"], tmp_path)
    assert r.returncode == 0, r.stderr
    out = tmp_path / "graphify-out" / "graph3d.html"
    assert out.exists() and "3d-force-graph" in out.read_text(encoding="utf-8")
    assert not (tmp_path / "graphify-out" / "graph.html").exists()


def test_cli_export_html3d_over_limit_exits_1(tmp_path):
    _make_graph(tmp_path)
    r = _run(["export", "html3d", "--node-limit", "1"], tmp_path)
    assert r.returncode == 1
    assert "too large for 3D viz" in r.stderr
