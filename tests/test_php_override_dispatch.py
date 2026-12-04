"""PHP calls typed to a base class also reach its subclasses' overrides.

Legacy PHP builds one service per sport through a factory (`new NflRoster()`,
`new MlbRoster()`) and hands it on typed as the base class. A call typed to the base
therefore runs whichever subclass the factory chose, so the subclasses' overrides get an
INFERRED edge next to the base method's own. Only an override a factory can hand out is
reached: one some non-test function returns an object of (or of a subclass that inherits
it). A subclass nothing returns (a handler a dispatcher builds from a string, a test
double) is not. A class outside the hierarchy that defines the same method is never
reached, and a non-virtual `parent::`/`self::` call stays on the one method it names.
"""
from __future__ import annotations

import importlib

import pytest

from graphify.extract import extract

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("tree_sitter_php") is None,
    reason="tree_sitter_php not installed",
)

BASE = "<?php\nclass Roster {\n    public function is_editable() { return true; }\n}\n"
NFL = "<?php\nclass NflRoster extends Roster {\n    public function is_editable() { return false; }\n}\n"
MLB = "<?php\nclass MlbRoster extends Roster {\n    public function is_editable() { return false; }\n}\n"
OTHER = "<?php\nclass Unrelated {\n    public function is_editable() { return true; }\n}\n"
FACTORY = ("<?php\nclass RosterFactory {\n    function nfl() { return new NflRoster(); }\n"
           "    function mlb() { return new MlbRoster(); }\n}\n")
HIERARCHY = {"Roster.php": BASE, "NflRoster.php": NFL, "MlbRoster.php": MLB, "Unrelated.php": OTHER,
             "RosterFactory.php": FACTORY}


def _edges(tmp_path, files: dict[str, str], caller: str = "run", callee: str = ".is_editable()"):
    """{target file: confidence} for every `callee` that `caller` calls."""
    files = {**HIERARCHY, **files}
    for name, body in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(body, encoding="utf-8")
    result = extract([tmp_path / n for n in files], cache_root=tmp_path / "graphify-out", parallel=False)
    node = {n["id"]: n for n in result["nodes"]}
    return {str(node[e["target"]].get("source_file", "")).rsplit("/", 1)[-1]: e["confidence"]
            for e in result["edges"] if e["relation"] == "calls"
            and str(node[e["source"]]["label"]) == f".{caller}()" and node[e["target"]]["label"] == callee}


def test_a_call_typed_to_the_base_reaches_every_override(tmp_path):
    assert _edges(tmp_path, {"Page.php": (
        "<?php\nclass Page {\n    function run(Roster $r) { $r->is_editable(); }\n}\n")}) == {
        "Roster.php": "INFERRED", "NflRoster.php": "INFERRED", "MlbRoster.php": "INFERRED"}


def test_this_in_the_base_reaches_the_overrides(tmp_path):
    base = ("<?php\nclass Roster {\n    public function is_editable() { return true; }\n"
            "    function run() { $this->is_editable(); }\n}\n")
    assert _edges(tmp_path, {"Roster.php": base}) == {
        "Roster.php": "EXTRACTED", "NflRoster.php": "INFERRED", "MlbRoster.php": "INFERRED"}


def test_a_grandchild_override_is_reached(tmp_path):
    assert _edges(tmp_path, {
        "NflKeeperRoster.php": ("<?php\nclass NflKeeperRoster extends NflRoster {\n"
                                "    public function is_editable() { return true; }\n"
                                "    static function make() { return new NflKeeperRoster(); }\n}\n"),
        "Page.php": "<?php\nclass Page {\n    function run(Roster $r) { $r->is_editable(); }\n}\n",
    }) == {"Roster.php": "INFERRED", "NflRoster.php": "INFERRED", "MlbRoster.php": "INFERRED",
           "NflKeeperRoster.php": "INFERRED"}


def test_a_method_only_the_subclasses_define_is_reached_from_the_base(tmp_path):
    base = "<?php\nclass Roster {\n    function run() { $this->is_editable(); }\n}\n"
    assert _edges(tmp_path, {"Roster.php": base}) == {
        "NflRoster.php": "INFERRED", "MlbRoster.php": "INFERRED"}


def test_a_call_typed_to_a_subclass_does_not_reach_its_siblings(tmp_path):
    assert _edges(tmp_path, {"Page.php": (
        "<?php\nclass Page {\n    function run(NflRoster $r) { $r->is_editable(); }\n}\n")}) == {
        "NflRoster.php": "INFERRED"}


def test_parent_and_self_calls_stay_on_the_method_they_name(tmp_path):
    nfl = ("<?php\nclass NflRoster extends Roster {\n    public function is_editable() { return false; }\n"
           "    function run() { parent::is_editable(); }\n}\n")
    assert _edges(tmp_path, {"NflRoster.php": nfl}) == {"Roster.php": "EXTRACTED"}
    base = ("<?php\nclass Roster {\n    public function is_editable() { return true; }\n"
            "    function run() { self::is_editable(); }\n}\n")
    assert _edges(tmp_path, {"Roster.php": base}) == {"Roster.php": "EXTRACTED"}


def test_an_inherited_override_is_reached_through_the_subclass_a_factory_returns(tmp_path):
    # Only NflKeeperRoster is handed out; it runs NflRoster's override, not its own.
    factory = "<?php\nclass RosterFactory {\n    function nfl() { return new NflKeeperRoster(); }\n}\n"
    assert _edges(tmp_path, {
        "RosterFactory.php": factory,
        "NflKeeperRoster.php": "<?php\nclass NflKeeperRoster extends NflRoster {\n}\n",
        "Page.php": "<?php\nclass Page {\n    function run(Roster $r) { $r->is_editable(); }\n}\n",
    }) == {"Roster.php": "INFERRED", "NflRoster.php": "INFERRED"}


def test_a_subclass_no_factory_returns_is_not_reached(tmp_path):
    # MlbRoster is built only from a string and a test double only in a test: neither is handed out.
    factory = ("<?php\nclass RosterFactory {\n    function nfl() { return new NflRoster(); }\n"
               "    function any($cls) { return new $cls(); }\n}\n")
    assert _edges(tmp_path, {
        "RosterFactory.php": factory,
        "tests/FakeRoster.php": ("<?php\nclass FakeRoster extends Roster {\n"
                                 "    public function is_editable() { return true; }\n"
                                 "    static function make() { return new FakeRoster(); }\n}\n"),
        "Page.php": "<?php\nclass Page {\n    function run(Roster $r) { $r->is_editable(); }\n}\n",
    }) == {"Roster.php": "INFERRED", "NflRoster.php": "INFERRED"}


def test_a_private_base_method_reaches_no_override(tmp_path):
    # PHP runs the declaring class's private method from its own code, whatever `$this` is.
    base = ("<?php\nclass Roster {\n    private function is_editable() { return true; }\n"
            "    function run() { $this->is_editable(); }\n}\n")
    assert _edges(tmp_path, {"Roster.php": base}) == {"Roster.php": "EXTRACTED"}
