"""A redirected construction must still account for each source line."""

from pathlib import Path

import pytest

from graphify.build import build_from_json, edge_lines
from graphify.extract import extract


@pytest.mark.parametrize(("name", "source", "ctor"), [
    ("box.py", """\
class Box:
    def __init__(self, value): self.value = value
def make():
    first = Box(1)
    second = Box(2)
    return first, second
""", ".__init__()"),
    ("box.php", """\
<?php
class Box { public function __construct($value) {} }
function make() {
    $first = new Box(1);
    $second = new Box(2);
    return [$first, $second];
}
""", ".__construct()"),
])
def test_preserve_construction_lines(tmp_path: Path, name, source, ctor):
    path = tmp_path / name
    path.write_text(source, encoding="utf-8")
    for _ in range(2):  # Cold extraction, then the same files from the AST cache.
        raw = extract([path], root=tmp_path, cache_root=tmp_path / "out", parallel=False)
        graph = build_from_json(raw, root=tmp_path, directed=True)
        calls = [
            (graph.nodes[v]["label"], edge_lines(data))
            for u, v, data in graph.edges(data=True)
            if graph.nodes[u]["label"] == "make()" and data["relation"] == "calls"
        ]
        assert calls == [(ctor, [4, 5])]
