import json
import os
import subprocess
import sys
from pathlib import Path

import networkx as nx
import pytest

from graphify.analyze import file_level_graph


def run_extract(root, *options, limit=5000):
    subprocess.run(
        [sys.executable, "-m", "graphify", "extract", str(root), "--code-only", *options],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "GRAPHIFY_VIZ_NODE_LIMIT": str(limit), "GRAPHIFY_NO_AUTO_REFRESH": "1"},
        check=True, capture_output=True, text=True,
    )


def test_file_projection_preserves_import_timing_and_evidence() -> None:
    graph = nx.DiGraph()
    graph.add_nodes_from([
        ("a", {"source_file": "a.ts"}), ("a_symbol", {"source_file": "a.ts"}),
        ("b", {"source_file": "b.ts"}), ("b_symbol", {"source_file": "b.ts"}),
        ("external", {"source_file": "", "external": True}),
    ])
    graph.add_edge("a", "b", relation="imports_from", confidence="EXTRACTED",
                   source_file="a.ts", source_location="L1")
    graph.add_edge("a_symbol", "b_symbol", relation="imports_from", confidence="INFERRED",
                   source_file="a.ts", source_location="L2")
    graph.add_edge("a", "b_symbol", relation="imports_from", confidence="EXTRACTED",
                   source_file="a.ts", source_location="L3", deferred=True)
    graph.add_edge("b", "a", relation="imports_from", source_file="b.ts", source_location="L1")
    graph.add_edge("a", "a_symbol", relation="contains", source_file="a.ts")
    graph.add_edge("a", "external", relation="imports_from", source_file="a.ts")

    projected = file_level_graph(graph)

    assert set(projected) == {"a.ts", "b.ts"}
    assert projected.number_of_edges() == 3
    assert projected.has_edge("b.ts", "a.ts")
    forward = list(projected["a.ts"]["b.ts"].values())
    deferred = next(edge for edge in forward if edge.get("deferred"))
    immediate = next(edge for edge in forward if not edge.get("deferred"))
    assert deferred["weight"] == 1
    assert immediate["weight"] == 2
    assert immediate["confidence"] == "INFERRED"
    assert immediate["source_location"] == "L2"
    assert immediate["also_seen"][0]["source_location"] == "L1"
    assert immediate["also_seen"][0]["confidence"] == "EXTRACTED"


def test_file_partition_counts_all_relationship_groups(monkeypatch):
    from importlib import import_module

    clustering = import_module("graphify.cluster")

    graph = nx.MultiDiGraph(granularity="file")
    graph.add_edge("a", "b", relation="calls", weight=3)
    graph.add_edge("a", "b", relation="imports_from", weight=2, confidence="AMBIGUOUS")
    # Both directions can have the same networkx edge key (0).
    graph.add_edge("b", "a", relation="calls", weight=4)
    monkeypatch.setenv("GRAPHIFY_AMBIGUOUS_SCALE", "0.5")
    seen = []

    def partition(g, resolution, ambiguous_scale, **kwargs):
        stable = clustering._stable_partition_graph(g, ambiguous_scale)
        seen.append(stable["a"]["b"]["weight"])
        return dict.fromkeys(g, 0)

    monkeypatch.setattr(clustering, "_partition", partition)
    clustering.cluster(graph)
    assert seen == [8]
    assert graph.number_of_edges() == 3


def test_file_hub_filter_and_cache_count_relationship_groups(monkeypatch, tmp_path):
    from importlib import import_module

    clustering = import_module("graphify.cluster")
    graph = nx.MultiDiGraph(granularity="file")
    graph.add_edge("a", "b", key=0, weight=2)
    graph.add_edges_from([("b", "c"), ("c", "d"), ("d", "a")])
    selected = []

    def partition(g, *, nodes, **kwargs):
        selected.append(set(nodes))
        return dict.fromkeys(nodes, 0)

    monkeypatch.setattr(clustering, "_partition", partition)
    clustering.cluster(graph, exclude_hubs_percentile=50, cache_dir=tmp_path)
    # Same summed weights, but now a and b have three relationships each.
    graph.add_edge("a", "b", key=0, weight=1)
    graph.add_edge("b", "a", weight=1)
    clustering.cluster(graph, exclude_hubs_percentile=50, cache_dir=tmp_path)
    assert selected == [{"a", "b", "c", "d"}, {"c", "d"}]


def test_file_only_inherits_main_filters_without_replacing_them(tmp_path):
    from graphify.watch import _write_build_config

    output = tmp_path / "graphify-out"
    _write_build_config(output, excludes=["hidden.py"], gitignore=False)
    (tmp_path / ".gitignore").write_text("ignored.py\n", encoding="utf-8")
    for name in ("visible", "hidden", "ignored"):
        (tmp_path / f"{name}.py").write_text(f"def {name}(): pass\n", encoding="utf-8")

    def files(*options):
        run_extract(tmp_path, "--file-only", *options)
        data = json.loads((output / "file-only" / "graph.json").read_text(encoding="utf-8"))
        return {node["source_file"] for node in data["nodes"]}

    assert files() == {"visible.py", "ignored.py"}
    assert files("--exclude", "visible.py") == {"hidden.py", "ignored.py"}
    assert files() == {"visible.py", "ignored.py"}


@pytest.mark.parametrize("limit", [0, -1, 1])
def test_disabled_or_unavailable_file_html_removes_only_stale_view(tmp_path, limit):
    output = tmp_path / "graphify-out"
    view = output / "file-only"
    view.mkdir(parents=True)
    (output / "graph.html").write_text("symbols", encoding="utf-8")
    (view / "graph.html").write_text("stale", encoding="utf-8")
    for name in ("a", "b"):
        (tmp_path / f"{name}.py").write_text(f"def {name}(): pass\n", encoding="utf-8")
    # Multiple isolated communities can aggregate even at zero unless explicitly disabled.
    options = ("--no-cluster",) if limit > 0 else ()
    run_extract(tmp_path, "--file-only", *options, limit=limit)
    assert (view / "graph.json").exists()
    assert not (view / "graph.html").exists()
    assert (output / "graph.html").read_text(encoding="utf-8") == "symbols"


def test_file_only_extract_writes_weighted_json_and_html_without_replacing_symbols(
    tmp_path: Path,
) -> None:
    (tmp_path / "library.py").write_text(
        "def first(): pass\ndef second(): pass\n", encoding="utf-8",
    )
    (tmp_path / "app.py").write_text(
        "from library import first, second\n\ndef run():\n    first()\n    second()\n",
        encoding="utf-8",
    )
    (tmp_path / "isolated.py").write_text("def alone(): pass\n", encoding="utf-8")
    run_extract(tmp_path)
    output = tmp_path / "graphify-out"
    original = (output / "graph.json").read_bytes()

    run_extract(tmp_path, "--file-only")

    view = output / "file-only"
    data = json.loads((view / "graph.json").read_text(encoding="utf-8"))
    assert (output / "graph.json").read_bytes() == original
    assert data["directed"]
    assert sorted(node["source_file"] for node in data["nodes"]) == [
        "app.py", "isolated.py", "library.py",
    ]
    call = next(edge for edge in data["links"] if edge["relation"] == "calls")
    assert (call["source"], call["target"], call["weight"]) == ("app.py", "library.py", 2)
    html = (view / "graph.html").read_text(encoding="utf-8")
    edges, _ = json.JSONDecoder().raw_decode(html.split("const RAW_EDGES = ", 1)[1])
    assert ("app.py", "library.py", "calls (2)") in {
        (edge["from"], edge["to"], edge["label"]) for edge in edges
    }

    (tmp_path / "isolated.py").unlink()
    run_extract(tmp_path, "--file-only", "--no-cluster")
    rebuilt = json.loads((view / "graph.json").read_text(encoding="utf-8"))
    assert sorted(node["source_file"] for node in rebuilt["nodes"]) == ["app.py", "library.py"]
    assert (output / "graph.json").read_bytes() == original
