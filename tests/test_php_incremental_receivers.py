"""Updating one PHP file gives the calls a full build gives.

An update re-extracts only the changed file. The unchanged ones reach the resolver as
their graph.json nodes, with the markers kept there, and as the facts in their cached
extractions: what they return, store in a property and pass to a parameter.
"""
from __future__ import annotations

import importlib
import json

import pytest

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("tree_sitter_php") is None,
    reason="tree_sitter_php not installed",
)

ACTIONS = "<?php\nclass Actions {\n    public function go() { return 1; }\n}\n"
OTHER = "<?php\nclass Other {\n    public function go() { return 1; }\n}\n"
CASES = {
    "documented-return": (
        {"Factory.php": "<?php\nclass Factory {\n    /** @return Actions */\n"
                        "    public function make() { return build(); }\n}\n"},
        "function run(Factory $f) { $f->make()->go(); }", {"Actions.php"}),
    "undeclared-return": (
        {"Factory.php": "<?php\nclass Factory {\n    public function make() { return new Actions(); }\n}\n"},
        "function run(Factory $f) { $f->make()->go(); }", {"Actions.php"}),
    "full-name": (
        {"Rules.php": "<?php\nnamespace App\\Game;\nclass Rules {\n    public function go() { return 1; }\n}\n"},
        "/** @param \\App\\Game\\Rules $r */\n    function run($r) { $r->go(); }", {"Rules.php"}),
    "private-method": (
        {"Base.php": "<?php\nclass Base {\n    private function go() { return 1; }\n}\n",
         "Sub.php": "<?php\nclass Sub extends Base {\n    function go() { return 1; }\n}\n",
         "Factory.php": "<?php\nclass Factory {\n    public function make() { return new Sub(); }\n}\n"},
        "function run(Base $b) { $b->go(); }", {"Base.php"}),
    "written-elsewhere": (
        {"Writer.php": "<?php\nclass Writer {\n    function write(App $a) { $a->p = new Other(); }\n}\n"},
        "public $p;\n    function __construct() { $this->p = new Actions(); }\n"
        "    function run() { $this->p->go(); }", set()),
    "same-name-written-elsewhere": (
        {"Writer.php": "<?php\nclass Writer {\n    public $p;\n"
                       "    static function make($v) { $w = new Writer(); $w->p = $v; return $w; }\n}\n"
                       "function fill($x) { $x->p = new Other(); }\n"},
        "public $p;\n    function __construct() { $this->p = new Actions(); }\n"
        "    function run() { $this->p->go(); }", {"Actions.php"}),
    "trait-writes-it": (
        {"Fills.php": "<?php\ntrait Fills {\n    function fill() { $this->p = new Actions(); }\n}\n"},
        "use Fills;\n    public $p;\n    function run() { $this->p->go(); }", {"Actions.php"}),
    "passed-by-a-caller": (
        {"Caller.php": "<?php\nclass Caller {\n    function call() { $a = new App(); $a->run(new Actions()); }\n}\n"},
        "function run($r) { $r->go(); }", {"Actions.php"}),
}


def _targets(root):
    graph = json.loads((root / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    node = {n["id"]: n for n in graph["nodes"]}
    return {node[e["target"]]["source_file"] for e in graph.get("links", graph.get("edges", []))
            if e["relation"] == "calls" and node[e["source"]]["label"] == ".run()"
            and node[e["target"]]["label"] == ".go()"}


def _write(root, case):
    files, members, expected = CASES[case]
    files = {"Actions.php": ACTIONS, "Other.php": OTHER, **files,
             "App.php": f"<?php\nclass App {{\n    {members}\n}}\n"}
    for name, body in files.items():
        (root / name).write_text(body, encoding="utf-8")
    return root / "App.php", expected


@pytest.mark.parametrize("case", CASES)
def test_a_watch_rebuild_matches_a_full_build(tmp_path, case):
    from graphify.watch import _rebuild_code

    app, expected = _write(tmp_path, case)
    assert _rebuild_code(tmp_path, no_cluster=True, acquire_lock=False, force=True)
    assert _targets(tmp_path) == expected
    app.write_text(app.read_text(encoding="utf-8") + "// touched\n", encoding="utf-8")
    assert _rebuild_code(tmp_path, changed_paths=[app], no_cluster=True, acquire_lock=False)
    assert _targets(tmp_path) == expected


@pytest.mark.parametrize("case", CASES)
def test_an_incremental_extract_matches_a_full_build(tmp_path, case, monkeypatch):
    import graphify.__main__ as cli

    app, expected = _write(tmp_path, case)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["graphify", "extract", ".", "--code-only", "--no-cluster"])
    for _ in ("full", "after touching App.php"):
        try:
            cli.main()
        except SystemExit as done:
            assert not done.code
        assert _targets(tmp_path) == expected
        app.write_text(app.read_text(encoding="utf-8") + "// touched\n", encoding="utf-8")
