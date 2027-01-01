"""Regression tests for malformed graph, label, and section inputs in callflow_html."""

from __future__ import annotations

import json
from pathlib import Path

from graphify.callflow_html import write_callflow_html


def test_write_callflow_html_handles_malformed_nodes_links_and_hyperedges(tmp_path: Path) -> None:
    out = tmp_path / "graphify-out"
    out.mkdir()
    graph = {
        "directed": False,
        "multigraph": False,
        "graph": {},
        "nodes": [
            "bad-node-str",
            None,
            42,
            {"id": None, "label": None, "source_file": 123, "community": "not-int"},
            {"id": "api", "label": "ApiClient", "source_file": "src/api.py", "file_type": "code", "community": 0},
            {"id": "run", "label": 999, "source_file": "src/main.py", "file_type": "code", "community": 0},
        ],
        "links": [
            "bad-link-str",
            None,
            {"source": "run", "target": "api", "relation": "calls", "confidence": "EXTRACTED", "confidence_score": "invalid", "weight": "bad"},
            {"source": None, "target": "api", "relation": None},
            {"source": "run", "target": "api", "relation": "calls", "confidence": "EXTRACTED", "confidence_score": 1.0},
        ],
        "hyperedges": [
            "bad-hyperedge",
            None,
            {"id": None, "label": None, "nodes": None, "relation": None},
            {"id": "he_int", "label": "IntNodes", "nodes": 42, "relation": "groups"},
            {"id": "he1", "label": "Flow", "nodes": ["run", "api"], "relation": "pipeline"},
        ],
    }
    (out / "graph.json").write_text(json.dumps(graph), encoding="utf-8")
    (out / ".graphify_labels.json").write_text(json.dumps(["not", "a", "dict"]), encoding="utf-8")

    html_path = write_callflow_html(
        tmp_path,
        output="graphify-out/callflow.html",
        max_sections=4,
    )

    content = html_path.read_text(encoding="utf-8")
    assert html_path.exists()
    assert "ApiClient" in content
    assert "Flow" in content
    assert "<tr><td>Hyperedges</td><td>3</td></tr>" in content


def test_write_callflow_html_handles_malformed_sections_and_null_labels(tmp_path: Path) -> None:
    out = tmp_path / "graphify-out"
    out.mkdir()
    graph = {
        "nodes": [
            {"id": "a", "label": "AlphaService", "source_file": "src/a.py", "file_type": "code", "community": 0},
            {"id": "b", "label": "BetaWorker", "source_file": "src/b.py", "file_type": "code", "community": 1},
        ],
        "links": [
            {"source": "a", "target": "b", "relation": "calls", "confidence_score": None},
        ],
    }
    (out / "graph.json").write_text(json.dumps(graph), encoding="utf-8")
    (out / ".graphify_labels.json").write_text(
        json.dumps({"0": None, "1": "   "}),
        encoding="utf-8",
    )

    html_path = write_callflow_html(
        tmp_path,
        output="graphify-out/callflow.html",
        max_sections=4,
    )

    content = html_path.read_text(encoding="utf-8")
    assert html_path.exists()
    assert "AlphaService" in content
    assert "BetaWorker" in content
    assert ". None<" not in content


def test_write_callflow_html_skips_non_dict_sections_file_entries(tmp_path: Path) -> None:
    out = tmp_path / "graphify-out"
    out.mkdir()
    graph = {
        "nodes": [
            {"id": "a", "label": "AlphaService", "source_file": "src/a.py", "file_type": "code", "community": 0},
            {"id": "b", "label": "BetaWorker", "source_file": "src/b.py", "file_type": "code", "community": 1},
        ],
        "links": [
            {"source": "a", "target": "b", "relation": "calls"},
        ],
    }
    (out / "graph.json").write_text(json.dumps(graph), encoding="utf-8")
    sections_path = tmp_path / "sections.json"
    sections_path.write_text(
        json.dumps(
            [
                "not-a-section-dict",
                None,
                {"id": "sec0", "name": None, "communities": "bad-comm-type"},
                {"id": "sec1", "name": "Core", "communities": [0, 1]},
            ]
        ),
        encoding="utf-8",
    )

    html_path = write_callflow_html(
        tmp_path,
        output="graphify-out/callflow.html",
        sections=str(sections_path),
        max_sections=4,
    )

    content = html_path.read_text(encoding="utf-8")
    assert html_path.exists()
    assert "Core" in content
    assert "AlphaService" in content
