"""Leading-slash markdown links resolve against the scan root, not the host root (#5672).

``[Guide](/docs/guide.md)`` written in ``docs/index.md`` is a docs-site link to a
file in the corpus. Resolution treated the leading slash as the filesystem root,
so the edge pointed outside the indexed tree and was dropped from the graph.
"""
from __future__ import annotations

import json


def _edges(tmp_path, files):
    from graphify.watch import _rebuild_code

    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    assert _rebuild_code(tmp_path, no_cluster=True, acquire_lock=False) is True

    graph = json.loads((tmp_path / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    links = graph.get("links", graph.get("edges", []))
    return {
        (edge["source"], edge["target"])
        for edge in links
        if edge.get("relation") == "references"
    }


def test_leading_slash_links_resolve_against_the_scan_root(tmp_path):
    edges = _edges(tmp_path, {
        "README.md": "# t\n",
        "docs/guide.md": "# guide\n",
        "docs/index.md": (
            "# i\n\n[Guide](/docs/guide.md)\n[Readme](/README.md)\n"
            "[anchor](/docs/guide.md#setup)\n[rel](../README.md)\n"
        ),
    })
    assert ("docs_index", "docs_guide") in edges
    assert ("docs_index", "readme") in edges


def test_absolute_path_inside_the_corpus_keeps_its_meaning(tmp_path):
    guide = tmp_path / "docs" / "guide.md"
    edges = _edges(tmp_path, {
        "README.md": f"# t\n\n[Guide]({guide})\n",
        "docs/guide.md": "# guide\n",
    })
    assert ("readme", "docs_guide") in edges
