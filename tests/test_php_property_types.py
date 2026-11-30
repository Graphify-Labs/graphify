"""PHP properties typed from what is stored in them.

Legacy PHP hands a service its factory through the constructor and keeps it in an
untyped property: `function __construct(&$o_factory) { $this->_factory = $o_factory; }`,
built with `new Players($this)` inside the factory. Nothing at the property or the
parameter names a class, so every `$this->_factory->...` call stayed unresolved. The
property's class comes from what the constructor is handed at each `new` site; several
classes meet at their nearest common base, and classes with no common base type nothing.
A method with no declared return type returns what each of its `return` statements
evaluates to, which covers the memoized `$this->_objects['k'] = new X(); return
$this->_objects['k'];` factory getter.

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
           "    public function get_players() { return new Players($this); }\n}\n")
PLAYERS = ("<?php\nclass Players {\n    var $_factory;\n"
           "    function __construct(&$o_factory) { $this->_factory = $o_factory; }\n"
           "    function run() { $this->_factory->get_actions_instance()->is_game_over(); }\n}\n")


def _targets(tmp_path, files: dict[str, str], caller: str = "run", callee: str = ".is_game_over()"):
    """Source files of every `callee` that `caller` calls."""
    files = {"Actions.php": ACTIONS, "OtherActions.php": OTHER, **files}
    for name, body in files.items():
        (tmp_path / name).write_text(body, encoding="utf-8")
    result = extract([tmp_path / n for n in files], cache_root=tmp_path / "graphify-out", parallel=False)
    node = {n["id"]: n for n in result["nodes"]}
    edges = [e for e in result["edges"] if e["relation"] == "calls"
             and caller in str(node[e["source"]]["label"]) and node[e["target"]]["label"] == callee]
    assert all(e["confidence"] == "INFERRED" for e in edges), edges
    return {str(node[e["target"]].get("source_file", "")).rsplit("/", 1)[-1] for e in edges}


def test_a_constructor_property_is_typed_by_what_new_hands_it(tmp_path):
    assert _targets(tmp_path, {"Factory.php": FACTORY, "Players.php": PLAYERS}) == {"Actions.php"}


def test_a_property_assigned_a_new_object_is_typed(tmp_path):
    assert _targets(tmp_path, {"Holder.php": (
        "<?php\nclass Holder {\n    function __construct() { $this->a = new Actions(); }\n"
        "    function run() { $this->a->is_game_over(); }\n}\n")}) == {"Actions.php"}


def test_two_factories_meet_at_their_common_base(tmp_path):
    # Base and FullFactory both build Players: `$this` is each one, Base is the common class.
    assert _targets(tmp_path, {
        "Base.php": FACTORY.replace("class Factory", "class Base"),
        "FullFactory.php": "<?php\nclass FullFactory extends Base {\n"
                           "    public function get_players() { return new Players($this); }\n}\n",
        "Players.php": PLAYERS,
    }) == {"Actions.php"}


def test_classes_with_no_common_base_type_nothing(tmp_path):
    assert _targets(tmp_path, {
        "Holder.php": "<?php\nclass Holder {\n    function __construct($a) { $this->a = $a; }\n"
                      "    function run() { $this->a->is_game_over(); }\n}\n",
        "Main.php": "<?php\nclass Main {\n    function one() { return new Holder(new Actions()); }\n"
                    "    function two() { return new Holder(new OtherActions()); }\n}\n",
    }) == set()


def test_an_inherited_constructor_types_the_subclass_property(tmp_path):
    assert _targets(tmp_path, {
        "Factory.php": FACTORY.replace("new Players($this)", "new Child($this)"),
        "Players.php": PLAYERS.replace("    function run() { $this->_factory->get_actions_instance()"
                                       "->is_game_over(); }\n", ""),
        "Child.php": "<?php\nclass Child extends Players {\n"
                     "    function run() { $this->_factory->get_actions_instance()->is_game_over(); }\n}\n",
    }) == {"Actions.php"}


def test_a_property_handed_on_carries_its_type(tmp_path):
    # Players passes its own typed `_factory` to Notes, as YSFFullLeague does.
    assert _targets(tmp_path, {
        "Factory.php": FACTORY,
        "Players.php": PLAYERS.replace("function run()", "function notes() { return new Notes($this->_factory); }\n"
                                                         "    function unused()"),
        "Notes.php": "<?php\nclass Notes {\n    function __construct($f) { $this->_factory = $f; }\n"
                     "    function run() { $this->_factory->get_actions_instance()->is_game_over(); }\n}\n",
    }) == {"Actions.php"}


def test_a_memoized_getter_returns_what_it_stores(tmp_path):
    assert _targets(tmp_path, {
        "Factory.php": "<?php\nclass Factory {\n    function get_x() {\n"
                       "        if (!isset($this->_objects['x'])) { $this->_objects['x'] = new Actions(); }\n"
                       "        return $this->_objects['x'];\n    }\n}\n",
        "App.php": "<?php\nclass App {\n    function run(Factory $f) { $f->get_x()->is_game_over(); }\n}\n",
    }) == {"Actions.php"}


def test_an_undeclared_return_of_a_new_object_is_typed(tmp_path):
    assert _targets(tmp_path, {
        "Factory.php": "<?php\nclass Factory {\n    function make() { return new Actions(); }\n}\n",
        "App.php": "<?php\nclass App {\n    function run(Factory $f) { $f->make()->is_game_over(); }\n}\n",
    }) == {"Actions.php"}


def test_returns_of_two_unrelated_classes_type_nothing(tmp_path):
    assert _targets(tmp_path, {
        "Factory.php": "<?php\nclass Factory {\n    function make($k) {\n"
                       "        if ($k) { return new Actions(); }\n        return new OtherActions();\n    }\n}\n",
        "App.php": "<?php\nclass App {\n    function run(Factory $f) { $f->make(1)->is_game_over(); }\n}\n",
    }) == set()
