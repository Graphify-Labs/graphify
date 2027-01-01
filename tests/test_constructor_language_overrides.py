"""Use the same language for construction resolution as for parsing."""

from pathlib import Path

import pytest

from graphify.extract import extract
from graphify.rcfile import get_language_overrides, set_language_overrides


@pytest.mark.parametrize(("name", "config", "source", "ctor"), [
    ("box.rake", "", """\
class Box
  def initialize(v)
    @v = v
  end
end
def make
  Box.new(1)
end
""", ".initialize()"),
    ("box.inc", "language.inc=php", """\
<?php
class Box { public function __construct($v) {} }
function make() { return new Box(1); }
""", ".__construct()"),
    ("box.pysrc", "language.pysrc=python", """\
class Box:
    def __init__(self, v): self.v = v
def make(): return Box(1)
""", ".__init__()"),
    ("box.jssrc", "language.jssrc=javascript", """\
class Box { constructor(v) { this.v = v } }
function make() { return new Box(1) }
""", ".constructor()"),
])
def test_construction_uses_effective_language(tmp_path: Path, name, config, source, ctor):
    path = tmp_path / name
    path.write_text(source, encoding="utf-8")
    (tmp_path / ".graphifyrc").write_text(config + "\n", encoding="utf-8")
    previous = get_language_overrides()
    try:
        result = extract([path], root=tmp_path, cache_root=tmp_path / "out", parallel=False)
    finally:
        set_language_overrides(previous)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    assert [
        labels[e["target"]] for e in result["edges"]
        if e["relation"] == "calls" and labels[e["source"]] == "make()"
    ] == [ctor]
