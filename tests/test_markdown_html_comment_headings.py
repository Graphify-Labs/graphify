"""A heading line inside an HTML comment is not a heading (#6162).

CommonMark treats a block opened by `<!--` as raw HTML that runs to the line
containing `-->`, so a commented-out `## Old steps` is not Markdown. The
extractor made it a heading node, and `get_section` / `graphify section`, which
share the extractor's heading rules, ended the surrounding section at it, so
the text after the comment was dropped.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from graphify.extractors.markdown import extract_markdown
from graphify.sections import read_section

DOC = """\
# Guide

## Install

Run the installer.

<!--
## Old manual steps
These are obsolete.
```
-->

More install notes that belong to Install.

## Usage

Use it.
"""


def _headings(path: Path) -> list[tuple[str, str]]:
    return [
        (n["source_location"], n["label"])
        for n in extract_markdown(path)["nodes"]
        if n.get("node_kind") == "heading"
    ]


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "guide.md"
    path.write_text(text, encoding="utf-8")
    return path


def test_heading_inside_a_comment_is_not_a_node_6162(tmp_path: Path) -> None:
    # The stray ``` inside the comment must not open a fence either, or
    # `## Usage` would be swallowed.
    assert _headings(_write(tmp_path, DOC)) == [
        ("L1", "Guide"), ("L3", "Install"), ("L15", "Usage"),
    ]


def test_section_runs_past_a_commented_heading_6162(tmp_path: Path) -> None:
    path = _write(tmp_path, DOC)
    node = next(n for n in extract_markdown(path)["nodes"] if n["label"] == "Install")
    section, reason = read_section({**node, "source_file": path.name}, tmp_path)
    assert section is not None, reason
    assert (section.start, section.end) == (3, 13)
    assert "More install notes that belong to Install." in section.text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(
            "<!-- one-line comment -->\n## Real\n",
            [("L2", "Real")],
            id="comment-closed-on-its-own-line",
        ),
        pytest.param(
            "<!-->\n## Real\n",
            [("L2", "Real")],
            id="degenerate-empty-comment-closes-itself",
        ),
        pytest.param(
            "<!--->\n## Real\n",
            [("L2", "Real")],
            id="degenerate-dash-comment-closes-itself",
        ),
        pytest.param(
            "<!-- open\n## Hidden -->\n## Real\n",
            [("L3", "Real")],
            id="closes-on-the-heading-line",
        ),
        pytest.param(
            "    <!--\n## Real\n",
            [("L2", "Real")],
            id="indented-four-spaces-is-code-not-a-comment",
        ),
        pytest.param(
            "Text with <!-- inline\n## Real\n-->\n",
            [("L2", "Real")],
            id="mid-line-comment-is-not-a-block",
        ),
        pytest.param(
            "```\n<!--\n```\n## Real\n",
            [("L4", "Real")],
            id="comment-marker-inside-a-fence",
        ),
    ],
)
def test_comment_block_boundaries_6162(tmp_path: Path, text: str, expected) -> None:
    assert _headings(_write(tmp_path, text)) == expected


def test_every_heading_outside_comments_is_readable_6162(tmp_path: Path) -> None:
    path = _write(tmp_path, DOC)
    for n in extract_markdown(path)["nodes"]:
        section, reason = read_section({**n, "source_file": path.name}, tmp_path)
        assert section is not None and not section.moved, reason
