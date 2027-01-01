"""Text captured by ``graphify add <url>`` is the page's text, not its HTML source."""
from __future__ import annotations

import json
import sys

import pytest
import yaml

import graphify.ingest as ingest_mod


def _capture(monkeypatch, tmp_path, url: str, body: str) -> tuple[dict, str]:
    monkeypatch.setattr(ingest_mod, "validate_url", lambda url: url)
    monkeypatch.setattr(ingest_mod, "safe_fetch_text", lambda url: body)
    # Pin the converter: markdownify is optional, and it decodes entities itself.
    monkeypatch.setitem(sys.modules, "markdownify", None)
    text = ingest_mod.ingest(url, tmp_path).read_text(encoding="utf-8")
    _, frontmatter, content = text.split("---\n", 2)
    return yaml.safe_load(frontmatter), content


def test_webpage_title_and_body_decode_entities(tmp_path, monkeypatch):
    meta, content = _capture(
        monkeypatch, tmp_path, "https://example.com/post",
        "<title>Q&amp;A: Rust&#39;s &lt;T&gt;</title><p>AT&amp;T&nbsp;uses &lt;div&gt;</p>",
    )
    assert meta["title"] == "Q&A: Rust's <T>"
    assert "# Q&A: Rust's <T>\n" in content
    assert "AT&T uses <div>" in content


def test_webpage_title_stays_on_one_line_after_decoding(tmp_path, monkeypatch):
    """An encoded line break must not end the heading and start new Markdown."""
    meta, content = _capture(
        monkeypatch, tmp_path, "https://example.com/post", "<title>One&#10;&#10;# Two</title>"
    )
    assert meta["title"] == "One # Two"
    assert "# One # Two\n" in content


def test_tweet_text_decodes_entities(tmp_path, monkeypatch):
    oembed = {
        "html": "<blockquote><p>R&amp;D isn&#39;t free</p>&mdash; Ada (@ada)</blockquote>",
        "author_name": "Ada",
    }
    _, content = _capture(
        monkeypatch, tmp_path, "https://x.com/ada/status/1", json.dumps(oembed)
    )
    assert "R&D isn't free— Ada (@ada)" in content


@pytest.mark.parametrize("label_gap", ["", "\n   "])
def test_arxiv_fields_drop_the_page_labels(tmp_path, monkeypatch, label_gap):
    """arXiv prints "Title:", "Authors:" and "Abstract:" inside the elements we read."""
    page = (
        f'<h1 class="title mathjax"><span class="descriptor">Title:</span>{label_gap}Search &amp; Rescue</h1>'
        f'<div class="authors"><span class="descriptor">Authors:</span>{label_gap}<a href="#">Ada L.</a>, <a href="#">Bo O&#39;K.</a></div>'
        f'<blockquote class="abstract mathjax"><span class="descriptor">Abstract:</span>{label_gap}If p &lt; q we win.</blockquote>'
    )
    meta, content = _capture(monkeypatch, tmp_path, "https://arxiv.org/abs/1706.03762", page)
    assert meta["title"] == "Search & Rescue"
    assert meta["paper_authors"] == "Ada L., Bo O'K."
    assert "# Search & Rescue\n" in content
    assert "**Authors:** Ada L., Bo O'K.\n" in content
    assert "## Abstract\n\nIf p < q we win.\n" in content
