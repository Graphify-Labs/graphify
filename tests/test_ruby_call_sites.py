"""Repeated calls on a known Ruby receiver retain all distinct source lines."""

from pathlib import Path

from graphify.build import build_from_json, edge_lines
from graphify.extract import extract


def test_ruby_constructor_and_method_call_lines(tmp_path: Path):
    path = tmp_path / "demo.rb"
    path.write_text(
        "class Service\n"
        "  def initialize(v)\n    @v = v\n  end\n"
        "  def post(v)\n    v\n  end\n"
        "end\n"
        "def run\n"
        "  s = Service.new(1)\n"
        "  s.post(1)\n"
        "  s.post(2); s.post(3)\n"
        "  t = Service.new(2)\n"
        "end\n",
        encoding="utf-8",
    )
    for _ in range(2):
        raw = extract([path], root=tmp_path, cache_root=tmp_path / "out", parallel=False)
        graph = build_from_json(raw, directed=True, root=tmp_path)
        calls = {
            graph.nodes[v]["label"]: edge_lines(edge)
            for u, v, edge in graph.edges(data=True)
            if graph.nodes[u]["label"] == "run()" and edge["relation"] == "calls"
        }
        assert calls == {".initialize()": [10, 13], ".post()": [11, 12]}
        # Two calls on line 12 are one site at the graph's line granularity.
        assert sum(e["relation"] == "calls" for e in raw["edges"]) == 4
