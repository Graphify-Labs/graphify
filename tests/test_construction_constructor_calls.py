"""Construction edges land on the constructor, not the class (#1373 parity).

In Python/JS/TS/PHP/Ruby a `new Foo()` / `Foo()` / `Foo.new` was extracted as a
`calls` edge onto the class node, so "who calls this constructor?" found nobody
and a call-chain from the caller never reached what the constructor body calls.
These tests pin the moved edge: when a class declares an explicit constructor the
construction edge targets it (and the constructor's own body call is reachable
from the caller), and a class with no written constructor keeps the class edge.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from graphify.extract import extract


def _calls(tmp_path: Path, name: str, body: str) -> set[tuple[str, str]]:
    p = tmp_path / name
    p.write_text(body, encoding="utf-8")
    r = extract([p], cache_root=tmp_path / "graphify-out", parallel=False)
    lbl = {n["id"]: n["label"] for n in r["nodes"]}
    return {
        (lbl.get(e["source"]), lbl.get(e["target"]))
        for e in r["edges"]
        if e["relation"] == "calls"
    }


# (filename, source, constructor method label) per language. Each builds a Box
# whose constructor calls a free function `check`, constructed by `make`.
_CASES = {
    "python": (
        "box.py",
        "def check(v):\n    return v\n\n"
        "class Box:\n    def __init__(self, v):\n        self.v = check(v)\n\n"
        "def make():\n    return Box(1)\n",
        ".__init__()",
    ),
    "typescript": (
        "box.ts",
        "export class Box { constructor(v: number) { this.v = check(v) } }\n"
        "function check(v: number) { return v }\n"
        "export function make() { return new Box(1) }\n",
        ".constructor()",
    ),
    "javascript": (
        "box.js",
        "export class Box { constructor(v) { this.v = check(v) } }\n"
        "function check(v) { return v }\n"
        "export function make() { return new Box(1) }\n",
        ".constructor()",
    ),
    "php": (
        "Box.php",
        "<?php\n"
        "class Box {\n"
        "    public $v;\n"
        "    public function __construct($v) { $this->v = check($v); }\n"
        "}\n"
        "function check($v) { return $v; }\n"
        "function make() { return new Box(1); }\n",
        ".__construct()",
    ),
    "ruby": (
        "Box.rb",
        "def check(v)\n  v\nend\n\n"
        "class Box\n  def initialize(v)\n    @v = check(v)\n  end\nend\n\n"
        "def make\n  Box.new(1)\nend\n",
        ".initialize()",
    ),
}


@pytest.mark.parametrize("lang", sorted(_CASES))
def test_construction_edge_targets_the_constructor(tmp_path: Path, lang: str) -> None:
    name, body, ctor = _CASES[lang]
    calls = _calls(tmp_path, name, body)
    # The construction edge moved onto the constructor, and the class is no longer
    # a call target of the caller.
    assert ("make()", ctor) in calls
    assert ("make()", "Box") not in calls
    # The constructor's own body call survives, so make() -> check() is reachable
    # through the constructor.
    assert (ctor, "check()") in calls


def test_class_without_constructor_keeps_the_class_edge(tmp_path: Path) -> None:
    calls = _calls(
        tmp_path,
        "bare.py",
        "class Bare:\n    pass\n\ndef make():\n    return Bare()\n",
    )
    assert ("make()", "Bare") in calls


def test_construction_redirect_resolves_cross_file(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "mod.py").write_text(
        "def helper(v):\n    return v\n\n"
        "class Widget:\n    def __init__(self, v):\n        self.v = helper(v)\n",
        encoding="utf-8",
    )
    (tmp_path / "caller.py").write_text(
        "from pkg.mod import Widget\n\ndef run():\n    return Widget(1)\n",
        encoding="utf-8",
    )
    files = [tmp_path / "caller.py", pkg / "__init__.py", pkg / "mod.py"]
    r = extract(files, root=tmp_path, cache_root=tmp_path / "graphify-out", parallel=False)
    lbl = {n["id"]: n["label"] for n in r["nodes"]}
    calls = {
        (lbl.get(e["source"]), lbl.get(e["target"]))
        for e in r["edges"]
        if e["relation"] == "calls"
    }
    assert ("run()", ".__init__()") in calls
    assert ("run()", "Widget") not in calls
    assert (".__init__()", "helper()") in calls


def test_self_construction_does_not_become_a_self_loop(tmp_path: Path) -> None:
    # A constructor that constructs its own class would redirect onto itself; the
    # guard leaves the class edge instead of minting a `__init__ -> __init__` loop.
    calls = _calls(
        tmp_path,
        "node.py",
        "class Node:\n"
        "    def __init__(self, n):\n"
        "        if n > 0:\n            self.child = Node(n - 1)\n\n"
        "def build():\n    return Node(3)\n",
    )
    assert ("build()", ".__init__()") in calls
    assert (".__init__()", "Node") in calls
    assert (".__init__()", ".__init__()") not in calls
