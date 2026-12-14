"""Regression tests for malformed node fields and types in graphify.tree_html."""

from __future__ import annotations

import json
from pathlib import Path

from graphify.tree_html import build_tree, write_tree_html


def test_build_tree_skips_non_dict_nodes_and_non_string_source_file() -> None:
    graph = {
        "nodes": [
            "stray-string-entry",
            None,
            42,
            {"id": "bad_int_src", "label": "bad_fn", "source_file": 456, "file_type": "code"},
            {"id": "bad_none_src", "label": "none_fn", "source_file": None, "file_type": "code"},
            {"id": "blank_src", "label": "blank_fn", "source_file": "   ", "file_type": "code"},
            {"id": "good_fn", "label": "good_fn", "source_file": "src/app.py", "file_type": "code"},
        ],
        "links": [],
    }

    tree = build_tree(graph, root="src")
    rendered = json.dumps(tree)

    assert "good_fn" in rendered
    assert "app.py" in rendered


def test_build_tree_coerces_null_and_numeric_labels_for_code_nodes() -> None:
    graph = {
        "nodes": [
            {"id": "n_none", "label": None, "source_file": "src/app.py", "file_type": "code"},
            {"id": 999, "label": 123, "source_file": "src/app.py", "file_type": "code"},
            {"id": 777, "source_file": "src/app.py", "file_type": "code"},
            {"id": "real_sym", "label": "helper", "source_file": "src/app.py", "file_type": "code"},
        ],
        "links": [],
    }

    tree = build_tree(graph, root="src")
    rendered = json.dumps(tree)

    assert "helper" in rendered
    assert "123" in rendered
    assert "777" in rendered


def test_write_tree_html_handles_malformed_graph_json(tmp_path: Path) -> None:
    graph_path = tmp_path / "graph.json"
    out_path = tmp_path / "tree.html"
    graph_path.write_text(
        json.dumps(
            {
                "nodes": [
                    "bad-entry",
                    {"id": 1, "label": None, "source_file": 456, "file_type": "code"},
                    {"id": 2, "label": 99, "source_file": "pkg/mod.py", "file_type": "code"},
                    {"id": "sym", "label": "run_job", "source_file": "pkg/mod.py", "file_type": "code"},
                ],
                "links": [],
            }
        ),
        encoding="utf-8",
    )

    result = write_tree_html(graph_path, out_path, root="pkg")
    html = result.read_text(encoding="utf-8")

    assert result == out_path
    assert "run_job" in html
    assert "mod.py" in html
