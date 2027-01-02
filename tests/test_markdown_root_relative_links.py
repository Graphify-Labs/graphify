"""Leading-slash markdown links resolve against the scan root, not the host root (#5672).

``[Guide](/docs/guide.md)`` written in ``docs/index.md`` is a docs-site link to a
file in the corpus. Resolution treated the leading slash as the filesystem root,
so the edge pointed outside the indexed tree and was dropped from the graph.
"""
from __future__ import annotations

import json


def _edges(tmp_path, files):
    from graphify.paths import GRAPHIFY_OUT_NAME
    from graphify.watch import _rebuild_code

    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    assert _rebuild_code(tmp_path, no_cluster=True, acquire_lock=False) is True

    graph = json.loads((tmp_path / GRAPHIFY_OUT_NAME / "graph.json").read_text(encoding="utf-8"))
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


def test_leading_slash_link_stays_under_the_scan_root(tmp_path, monkeypatch):
    """An existing host file outside the corpus must not win over the scan root."""
    from graphify.extractors import markdown as md

    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    outside = tmp_path / "outside.md"
    outside.write_text("# outside\n", encoding="utf-8")
    monkeypatch.setattr(md, "_active_scan_root", lambda: repo)

    resolved = md._resolve_markdown_link(str(outside), repo / "docs")
    assert resolved is not None
    assert repo in resolved.parents, resolved

    assert md._resolve_markdown_link("/../outside.md", repo / "docs") is None
