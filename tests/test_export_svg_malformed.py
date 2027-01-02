"""Regression tests for `export.to_svg` handling null, non-numeric, and non-finite edge weights."""

from __future__ import annotations

from pathlib import Path

import networkx as nx
import pytest

from graphify.export import to_svg


def test_to_svg_handles_null_bool_string_and_non_finite_weights(tmp_path: Path) -> None:
    pytest.importorskip("matplotlib")
    G = nx.Graph()
    for nid in ("a", "b", "c", "d", "e", "f", "g"):
        G.add_node(nid, label=None if nid == "a" else (123 if nid == "b" else nid))
    G.add_edge("a", "b", weight=None, confidence=None)
    G.add_edge("b", "c", weight="nan_str", confidence="EXTRACTED")
    G.add_edge("c", "d", weight=True, confidence="INFERRED")
    G.add_edge("d", "e", weight=float("nan"), confidence="EXTRACTED")
    G.add_edge("e", "f", weight=float("inf"), confidence="EXTRACTED")
    G.add_edge("f", "g", weight="2.5", confidence="EXTRACTED")

    out = tmp_path / "graph.svg"
    to_svg(G, {0: list(G.nodes)}, str(out), community_labels={0: None})  # type: ignore[dict-item]
    svg = out.read_text(encoding="utf-8")
    assert "<svg" in svg
    assert "</svg>" in svg
    # Caller graph edge attributes must not be mutated.
    assert G["a"]["b"]["weight"] is None
    assert G["b"]["c"]["weight"] == "nan_str"


def test_to_svg_closes_figure_when_output_parent_is_a_file(tmp_path: Path) -> None:
    import matplotlib.pyplot as plt

    graph = nx.path_graph(["a", "b"])
    blocked_parent = tmp_path / "not-a-directory"
    blocked_parent.write_text("keep this file", encoding="utf-8")
    existing = set(plt.get_fignums())

    try:
        with pytest.raises(OSError):
            to_svg(graph, {0: ["a", "b"]}, str(blocked_parent / "graph.svg"))

        assert set(plt.get_fignums()) == existing
        assert blocked_parent.read_text(encoding="utf-8") == "keep this file"
    finally:
        for figure_number in set(plt.get_fignums()) - existing:
            plt.close(figure_number)


@pytest.mark.parametrize("step", ["spring_layout", "draw_networkx_nodes"])
def test_to_svg_closes_figure_when_rendering_fails(
    step: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import matplotlib
    import matplotlib.pyplot as plt

    matplotlib.use("Agg")
    caller_figure = plt.figure()
    existing = set(plt.get_fignums())
    graph = nx.path_graph(["a", "b"])
    output = tmp_path / "graph.svg"

    def fail(*args: object, **kwargs: object) -> None:
        raise RuntimeError("rendering failed")

    monkeypatch.setattr(nx, step, fail)
    try:
        with pytest.raises(RuntimeError, match="rendering failed"):
            to_svg(graph, {0: ["a", "b"]}, str(output))

        assert set(plt.get_fignums()) == existing
        assert not output.exists()
    finally:
        for number in set(plt.get_fignums()) - existing:
            plt.close(number)
        plt.close(caller_figure)
