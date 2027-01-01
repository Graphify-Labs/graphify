"""Go receiver dispatch retains separate call lines while preferring direct calls."""

from pathlib import Path

from graphify.build import build_from_json, edge_lines
from graphify.extract import extract


def test_go_repeated_method_calls(tmp_path: Path):
    src = tmp_path / "main.go"
    src.write_text(
        """package main
type Job struct{}
func (j Job) Run() {}
func run(j Job) {
    _ = []func(){j.Run}
    j.Run()
    j.Run(); j.Run()
}
""",
        encoding="utf-8",
    )
    for _ in range(2):
        raw = extract([src], root=tmp_path, cache_root=tmp_path / "out", parallel=False)
        graph = build_from_json(raw, root=tmp_path, directed=True)
        edges = [
            edge for u, v, edge in graph.edges(data=True)
            if graph.nodes[u]["label"] == "run()" and graph.nodes[v]["label"] == ".Run()"
        ]
        assert len(edges) == 1
        assert edges[0]["relation"] == "calls"
        assert edge_lines(edges[0]) == [6, 7]
        assert [e["relation"] for e in raw["edges"] if e["relation"] in ("calls", "indirect_call")] == [
            "calls", "calls",
        ]
