"""PHP method parameters typed from what their callers pass.

A legacy singleton takes its factory through a static getter and only then hands it to the
constructor: `static function get_instance($factory) { self::$_instance = new RegActions($factory); }`,
called as `RegActions::get_instance($this)` from the factory. The constructor's parameter is
typed from its `new` site, but that site passes another untyped parameter, so `_factory`
stayed unknown. Each call with arguments now types the called method's untyped parameters,
the way a `new` site types a constructor's; several callers meet at their nearest common base.

Each case has two classes that both define the called method, in different files, so a
match on the method name alone cannot pass.
"""
from __future__ import annotations

import importlib

import pytest

from graphify.extract import extract

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("tree_sitter_php") is None,
    reason="tree_sitter_php not installed",
)

ACTIONS = "<?php\nclass Actions {\n    public function is_game_over() { return false; }\n}\n"
OTHER = "<?php\nclass OtherActions {\n    public function is_game_over() { return true; }\n}\n"
FACTORY = ("<?php\nclass Factory {\n    /** @return Actions */\n"
           "    public function get_actions_instance() { return new Actions(); }\n"
           "    public function get_reg() { return RegActions::get_instance($this); }\n}\n")
REG = ("<?php\nclass RegActions {\n    static protected $_instance;\n    private $_factory;\n"
       "    static function get_instance($factory) {\n"
       "        if (!isset(RegActions::$_instance)) { RegActions::$_instance = new RegActions($factory); }\n"
       "        return RegActions::$_instance;\n    }\n"
       "    function __construct($factory) { $this->_factory = $factory; }\n"
       "    function run() { $this->_factory->get_actions_instance()->is_game_over(); }\n}\n")


def _targets(tmp_path, files: dict[str, str], caller: str = "run", callee: str = ".is_game_over()"):
    """Source files of every `callee` that `caller` calls."""
    files = {"Actions.php": ACTIONS, "OtherActions.php": OTHER, **files}
    for name, body in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(body, encoding="utf-8")
    result = extract([tmp_path / n for n in files], cache_root=tmp_path / "graphify-out", parallel=False)
    node = {n["id"]: n for n in result["nodes"]}
    edges = [e for e in result["edges"] if e["relation"] == "calls"
             and caller in str(node[e["source"]]["label"]) and node[e["target"]]["label"] == callee]
    assert all(e["confidence"] == "INFERRED" for e in edges), edges
    return {str(node[e["target"]].get("source_file", "")).rsplit("/", 1)[-1] for e in edges}


def test_a_singleton_getter_types_the_factory_it_hands_to_new(tmp_path):
    assert _targets(tmp_path, {"Factory.php": FACTORY, "RegActions.php": REG}) == {"Actions.php"}


def test_a_member_call_types_the_parameter(tmp_path):
    # `$this->helper->attach($this)`: the typed helper's untyped `$f` is the caller's class.
    assert _targets(tmp_path, {
        "Factory.php": "<?php\nclass Factory {\n    /** @return Actions */\n"
                       "    public function get_actions_instance() { return new Actions(); }\n"
                       "    public function wire(Helper $h) { $h->attach($this); }\n}\n",
        "Helper.php": "<?php\nclass Helper {\n    function attach($f) { $this->f = $f; }\n"
                      "    function run() { $this->f->get_actions_instance()->is_game_over(); }\n}\n",
    }) == {"Actions.php"}


def test_callers_passing_unrelated_classes_type_nothing(tmp_path):
    assert _targets(tmp_path, {
        "Holder.php": "<?php\nclass Holder {\n    static function make($a) { return new Holder($a); }\n"
                      "    function __construct($a) { $this->a = $a; }\n"
                      "    function run() { $this->a->is_game_over(); }\n}\n",
        "Main.php": "<?php\nclass Main {\n    function one() { return Holder::make(new Actions()); }\n"
                    "    function two() { return Holder::make(new OtherActions()); }\n}\n",
    }) == set()


def test_a_declared_parameter_type_wins_over_its_callers(tmp_path):
    # `$a` is declared Actions; a caller passing OtherActions does not retype it.
    assert _targets(tmp_path, {
        "Holder.php": "<?php\nclass Holder {\n    static function make(Actions $a) { $a->is_game_over(); }\n}\n",
        "Main.php": "<?php\nclass Main {\n    function one() { return Holder::make(new OtherActions()); }\n}\n",
    }, caller="make") == {"Actions.php"}


def test_an_untyped_caller_argument_types_nothing(tmp_path):
    assert _targets(tmp_path, {
        "Factory.php": FACTORY.replace("RegActions::get_instance($this)", "RegActions::get_instance($x)"),
        "RegActions.php": REG,
    }) == set()


SERVICE = "<?php\nclass Service {\n    function run($actions) { $actions->is_game_over(); }\n}\n"
SERVICE_TEST = ("<?php\nclass ServiceTest {\n    function test_it() {\n"
                "        $s = new Service();\n        $s->run(new OtherActions());\n    }\n}\n")


def test_a_test_caller_types_no_parameter(tmp_path):
    assert _targets(tmp_path, {"Service.php": SERVICE, "tests/ServiceTest.php": SERVICE_TEST}) == set()


def test_a_test_caller_does_not_widen_what_production_passes(tmp_path):
    page = "<?php\nclass Page {\n    function show() { $s = new Service(); $s->run(new Actions()); }\n}\n"
    assert _targets(tmp_path, {"Service.php": SERVICE, "Page.php": page,
                               "tests/ServiceTest.php": SERVICE_TEST}) == {"Actions.php"}
