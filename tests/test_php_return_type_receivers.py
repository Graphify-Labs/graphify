"""PHP receivers typed from what produced them: return types, docblocks and call chains.

Legacy PHP rarely types a receiver where it is used. The object comes out of a factory
method whose class is written only as its return type (`: Actions` or `@return Actions`),
sits in a local, and is called a few lines later: `$a = $f->get_actions(); $a->go();`.
The flat per-file table never saw that local, so the call stayed unresolved. Each case
below has two classes that both define the called method, in different files, so a match
on the method name alone cannot pass: only the right class's method may be the target.
"""
from __future__ import annotations

import importlib

import pytest

from graphify.extract import extract

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("tree_sitter_php") is None,
    reason="tree_sitter_php not installed",
)

ACTIONS = "<?php\nclass Actions {\n    public function is_done() { return false; }\n}\n"
OTHER = "<?php\nclass OtherActions {\n    public function is_done() { return true; }\n}\n"


def _targets(tmp_path, files: dict[str, str], caller: str = "run", callee: str = ".is_done()"):
    """Source files of every `callee` that `caller` calls, and the edges themselves."""
    files = {"Actions.php": ACTIONS, "OtherActions.php": OTHER, **files}
    for name, body in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    result = extract([tmp_path / n for n in files], cache_root=tmp_path / "graphify-out", parallel=False)
    node = {n["id"]: n for n in result["nodes"]}
    edges = [e for e in result["edges"] if e["relation"] == "calls"
             and caller in str(node[e["source"]]["label"]) and node[e["target"]]["label"] == callee]
    return {str(node[e["target"]].get("source_file", "")).rsplit("/", 1)[-1] for e in edges}, edges


FACTORY_DOC = ("<?php\nclass Factory {\n    /**\n     * @return Actions\n     */\n"
               "    public function get_actions() { return new Actions(); }\n}\n")


def test_a_docblock_return_types_a_local_assigned_from_a_typed_receiver(tmp_path):
    targets, edges = _targets(tmp_path, {
        "Factory.php": FACTORY_DOC,
        "App.php": "<?php\nclass App {\n    public function run(Factory $f) {\n"
                   "        $a = $f->get_actions();\n        $a->is_done();\n    }\n}\n",
    })
    assert targets == {"Actions.php"}, targets
    assert all(e["confidence"] == "INFERRED" for e in edges)


def test_a_native_return_type_types_the_local(tmp_path):
    targets, _ = _targets(tmp_path, {
        "Factory.php": "<?php\nclass Factory {\n"
                       "    public function get_actions(): Actions { return new Actions(); }\n}\n",
        "App.php": "<?php\nclass App {\n    public function run(Factory $f) {\n"
                   "        $a = $f->get_actions();\n        $a->is_done();\n    }\n}\n",
    })
    assert targets == {"Actions.php"}, targets


def test_a_this_call_types_the_local_through_the_enclosing_class(tmp_path):
    # `$this->get_actions()` names the enclosing class, then its return type.
    targets, _ = _targets(tmp_path, {
        "App.php": "<?php\nclass App {\n    /** @return Actions */\n"
                   "    public function get_actions() { return new Actions(); }\n"
                   "    public function run() {\n        $a = $this->get_actions();\n"
                   "        $a->is_done();\n    }\n}\n",
    })
    assert targets == {"Actions.php"}, targets


def test_an_inherited_factory_method_types_the_local(tmp_path):
    # The validator calls a factory method its base class declares: the inherits walk
    # finds the method, and its docblock gives the type.
    targets, _ = _targets(tmp_path, {
        "Base.php": "<?php\nclass Base {\n    /** @return Actions */\n"
                    "    public function get_actions() { return new Actions(); }\n}\n",
        "App.php": "<?php\nclass App extends Base {\n    public function run() {\n"
                   "        $a = $this->get_actions();\n        $a->is_done();\n    }\n}\n",
    })
    assert targets == {"Actions.php"}, targets


def test_a_static_factory_types_the_local(tmp_path):
    targets, _ = _targets(tmp_path, {
        "Factory.php": "<?php\nclass Factory {\n    /** @return Actions */\n"
                       "    public static function make() { return new Actions(); }\n}\n",
        "App.php": "<?php\nclass App {\n    public function run() {\n"
                   "        $a = Factory::make();\n        $a->is_done();\n    }\n}\n",
    })
    assert targets == {"Actions.php"}, targets


def test_return_self_names_the_declaring_class(tmp_path):
    targets, _ = _targets(tmp_path, {
        "Actions.php": "<?php\nclass Actions {\n    /** @return self */\n"
                       "    public static function instance() { return new Actions(); }\n"
                       "    public function is_done() { return false; }\n}\n",
        "App.php": "<?php\nclass App {\n    public function run() {\n"
                   "        $a = Actions::instance();\n        $a->is_done();\n    }\n}\n",
    })
    assert targets == {"Actions.php"}, targets


def test_a_call_chain_is_typed_step_by_step(tmp_path):
    targets, _ = _targets(tmp_path, {
        "Factory.php": FACTORY_DOC,
        "App.php": "<?php\nclass App {\n    public function run(Factory $f) {\n"
                   "        $f->get_actions()->is_done();\n    }\n}\n",
    })
    assert targets == {"Actions.php"}, targets


def test_a_local_assigned_from_another_local_is_followed(tmp_path):
    targets, _ = _targets(tmp_path, {
        "Factory.php": FACTORY_DOC,
        "App.php": "<?php\nclass App {\n    public function run() {\n        $f = new Factory();\n"
                   "        $a = $f->get_actions();\n        $a->is_done();\n    }\n}\n",
    })
    assert targets == {"Actions.php"}, targets


def test_an_inline_var_docblock_types_an_untyped_local(tmp_path):
    # The value comes out of an array, so only the `@var` comment names its class.
    targets, _ = _targets(tmp_path, {
        "App.php": "<?php\nclass App {\n    public function run($vars) {\n"
                   "        /** @var Actions $a */\n        $a = $vars['actions'];\n"
                   "        $a->is_done();\n    }\n}\n",
    })
    assert targets == {"Actions.php"}, targets


def test_a_param_docblock_types_an_untyped_parameter(tmp_path):
    targets, _ = _targets(tmp_path, {
        "App.php": "<?php\nclass App {\n    /**\n     * @param Actions $a the actions\n     */\n"
                   "    public function run($a) {\n        $a->is_done();\n    }\n}\n",
    })
    assert targets == {"Actions.php"}, targets


def test_a_property_var_docblock_types_this_property(tmp_path):
    targets, _ = _targets(tmp_path, {
        "Factory.php": FACTORY_DOC,
        "App.php": "<?php\nclass App {\n    /** @var Factory */\n    var $_factory;\n"
                   "    public function run() {\n        $a = $this->_factory->get_actions();\n"
                   "        $a->is_done();\n    }\n}\n",
    })
    assert targets == {"Actions.php"}, targets


def test_a_nullable_docblock_return_still_names_one_class(tmp_path):
    targets, _ = _targets(tmp_path, {
        "Factory.php": "<?php\nclass Factory {\n    /** @return Actions|null */\n"
                       "    public function get_actions() { return null; }\n}\n",
        "App.php": "<?php\nclass App {\n    public function run(Factory $f) {\n"
                   "        $a = $f->get_actions();\n        $a->is_done();\n    }\n}\n",
    })
    assert targets == {"Actions.php"}, targets


def test_a_union_docblock_return_resolves_to_nothing(tmp_path):
    targets, _ = _targets(tmp_path, {
        "Factory.php": "<?php\nclass Factory {\n    /** @return Actions|OtherActions */\n"
                       "    public function get_actions() { return new Actions(); }\n}\n",
        "App.php": "<?php\nclass App {\n    public function run(Factory $f) {\n"
                   "        $a = $f->get_actions();\n        $a->is_done();\n    }\n}\n",
    })
    assert targets == set(), targets


def test_a_reassigned_local_loses_its_type(tmp_path):
    # The nearest earlier assignment wins: once `$a` holds an untyped value, the
    # factory's type no longer applies.
    targets, _ = _targets(tmp_path, {
        "Factory.php": FACTORY_DOC,
        "App.php": "<?php\nclass App {\n    public function run(Factory $f, $vars) {\n"
                   "        $a = $f->get_actions();\n        $a = $vars['other'];\n"
                   "        $a->is_done();\n    }\n}\n",
    })
    assert targets == set(), targets


def test_the_nearest_assignment_before_the_call_wins(tmp_path):
    targets, _ = _targets(tmp_path, {
        "App.php": "<?php\nclass App {\n    public function run() {\n"
                   "        $a = new OtherActions();\n        $a = new Actions();\n"
                   "        $a->is_done();\n    }\n}\n",
    })
    assert targets == {"Actions.php"}, targets


def test_a_local_does_not_leak_into_another_method(tmp_path):
    targets, _ = _targets(tmp_path, {
        "Factory.php": FACTORY_DOC,
        "App.php": "<?php\nclass App {\n    public function setup(Factory $f) {\n"
                   "        $a = $f->get_actions();\n    }\n"
                   "    public function run($a) {\n        $a->is_done();\n    }\n}\n",
    })
    assert targets == set(), targets


def test_a_primitive_docblock_return_resolves_to_nothing(tmp_path):
    targets, _ = _targets(tmp_path, {
        "Factory.php": "<?php\nclass Factory {\n    /** @return array */\n"
                       "    public function get_actions() { return []; }\n}\n",
        "App.php": "<?php\nclass App {\n    public function run(Factory $f) {\n"
                   "        $a = $f->get_actions();\n        $a->is_done();\n    }\n}\n",
    })
    assert targets == set(), targets


def test_an_untyped_chain_takes_no_type_from_another_method(tmp_path):
    # `_factory` has no type, so the chain's type is unknown. Another method's `Ledger $l`
    # is a different variable and must not type this one.
    files = {
        "Ledger.php": "<?php\nclass Ledger {\n    public function mark_dirty() { return 1; }\n}\n",
        "App.php": "<?php\nclass App {\n    var $_factory;\n    public function keep(Ledger $l) { return $l; }\n"
                   "    public function run() {\n"
                   "        $l = $this->_factory->get_ledger();\n        $l->mark_dirty();\n    }\n}\n",
    }
    targets, _ = _targets(tmp_path, files, callee=".mark_dirty()")
    assert targets == set(), targets


def test_a_closure_does_not_see_the_methods_variables(tmp_path):
    # `$l` is the method's parameter; the closure takes no `use ($l)`, and the arrow fn
    # has a parameter of its own with that name.
    files = {
        "Ledger.php": "<?php\nclass Ledger {\n    public function mark_dirty() { return 1; }\n}\n",
        "App.php": "<?php\nclass App {\n    public function run(Ledger $l) {\n"
                   "        $f = function () {\n            $l->mark_dirty();\n        };\n"
                   "        $g = fn($l) =>\n            $l->mark_dirty();\n    }\n}\n",
    }
    for name, body in files.items():
        (tmp_path / name).write_text(body, encoding="utf-8")
    result = extract([tmp_path / n for n in files], cache_root=tmp_path / "graphify-out", parallel=False)
    label = {n["id"]: n["label"] for n in result["nodes"]}
    assert not [e for e in result["edges"]
                if e["relation"] == "calls" and label[e["target"]] == ".mark_dirty()"]


@pytest.mark.parametrize("body", [
    "$x->get()->is_done();",
    "$y = $x->get(); $y->is_done();",
    "$this->use_it($x->get());",
], ids=["parameter", "local", "passed-on"])
def test_methods_on_one_line_keep_their_own_types(tmp_path, body):
    # Every method on the line had one method's parameters and locals.
    app = (f"<?php\nclass App {{ public function first(Factory $x) {{ {body} }} "
           f"public function second(OtherFactory $x) {{ {body} }}\n")
    if "use_it" in body:
        app = app.replace("$this->use_it", "(new One())->use_it", 1).replace("$this->use_it", "(new Two())->use_it")
    files = {
        "Factory.php": "<?php\nclass Factory {\n    public function get(): Actions { return new Actions(); }\n}\n",
        "OtherFactory.php": "<?php\nclass OtherFactory {\n"
                            "    public function get(): OtherActions { return new OtherActions(); }\n}\n",
        "One.php": "<?php\nclass One {\n    public function use_it($first) { $first->is_done(); }\n}\n",
        "Two.php": "<?php\nclass Two {\n    public function use_it($second) { $second->is_done(); }\n}\n",
        "App.php": app + "}\n",
    }
    _, edges = _targets(tmp_path, files, caller="")
    calls = {(e["source_file"].rsplit("/", 1)[-1], e["source"].rsplit("_", 1)[-1],
              "Other" if "otheractions" in e["target"] else "Actions") for e in edges}
    if "use_it" in body:
        assert calls == {("One.php", "it", "Actions"), ("Two.php", "it", "Other")}, calls
    else:
        assert calls == {("App.php", "first", "Actions"), ("App.php", "second", "Other")}, calls


def test_one_line_classes_keep_their_own_properties(tmp_path):
    store = "public $p; function __construct() { $this->p = new %s(); } function %s() { $this->p->is_done(); }"
    app = f"<?php\nclass Alpha {{ {store % ('Actions', 'first')} }} class Beta {{ {store % ('OtherActions', 'second')} }}\n"
    assert _targets(tmp_path, {"App.php": app}, caller="first")[0] == {"Actions.php"}
    assert _targets(tmp_path, {"App.php": app}, caller="second")[0] == {"OtherActions.php"}


NS_ACTIONS = "<?php\nnamespace App\\Game;\nclass Rules {\n    public function is_done() { return false; }\n}\n"


@pytest.mark.parametrize(("header", "doc", "bound"), [
    ("", "\\Vendor\\Rules", False),
    ("", "\\App\\Game\\Rules", True),
    ("", "\\app\\game\\rules|null", True),
    ("", "\\Rules", False),
    ("", "Vendor\\Rules", False),
    ("namespace App;", "Game\\Rules", True),
    ("namespace App;", "\\Game\\Rules", False),
    ("use App\\Game;", "Game\\Rules", True),
    ("use App\\Game as G;", "G\\Rules", True),
    ("use App\\{Game, Other};", "Game\\Rules", True),
    ("use Vendor\\Rules;", "Rules", False),
    ("use App\\Game\\Rules;", "Rules", True),
    ("use function Vendor\\rules;", "Rules", True),
    ("", "Rules", True),
])
@pytest.mark.parametrize("tag", ["return", "param", "var-local", "var-property"])
def test_a_full_docblock_name_binds_only_that_class(tmp_path, tag, header, doc, bound):
    # `\\Vendor\\Rules` lost its namespace and bound to the project's only `Rules`.
    members = {
        "return": f"/** @return {doc} */\n    function make() {{ return build(); }}\n"
                  "    function run() { $this->make()->is_done(); }",
        "param": f"/** @param {doc} $r */\n    function run($r) {{ $r->is_done(); }}",
        "var-local": f"function run() {{\n        /** @var {doc} $r */\n        $r = build();\n"
                     "        $r->is_done();\n    }",
        "var-property": f"/** @var {doc} */\n    private $r;\n    function run() {{ $this->r->is_done(); }}",
    }[tag]
    targets, _ = _targets(tmp_path, {
        "Rules.php": NS_ACTIONS,
        "App.php": f"<?php\n{header}\nclass App {{\n    {members}\n}}\n",
    })
    assert targets == ({"Rules.php"} if bound else set()), targets


@pytest.mark.parametrize("layout", ["namespace %s;\n%s", "namespace %s {\n%s}\n"], ids=["plain", "braced"])
def test_a_full_docblock_name_picks_one_of_two_classes_with_that_name(tmp_path, layout):
    rules = "class Rules {\n    public function is_done() { return 1; }\n}\n"
    app = ("use App\\Two\\Rules as R;\nclass App {\n    /** @param \\App\\One\\Rules $r */\n"
           "    function first($r) { $r->is_done(); }\n    /** @param R $r */\n"
           "    function second($r) { $r->is_done(); }\n}\n")
    files = {"One.php": "<?php\n" + layout % ("App\\One", rules),
             "Two.php": "<?php\n" + layout % ("App\\Two", rules),
             "App.php": "<?php\n" + layout % ("App", app)}
    assert _targets(tmp_path, files, caller="first")[0] == {"One.php"}
    assert _targets(tmp_path, files, caller="second")[0] == {"Two.php"}


def test_a_full_name_no_file_declares_is_not_parked(tmp_path):
    # A merged graph matches parked calls by short name, which could bind another `Rules`.
    (tmp_path / "App.php").write_text(
        "<?php\nclass App {\n    /** @param \\Vendor\\Rules $r */\n"
        "    function run($r) { $r->is_done(); }\n}\n", encoding="utf-8")
    result = extract([tmp_path / "App.php"], cache_root=tmp_path / "graphify-out", parallel=False)
    assert "unresolved_calls" not in str(result["nodes"])


def _plain_name_shop(tag: str, header: str = "namespace App\\Game;") -> str:
    # `Rules` in a docblock, with no `use` and no namespace of its own.
    docs = {
        "return": "    /** @return Rules */\n    function make() { return load(); }\n"
                  "    function run() { $this->make()->is_done(); }\n",
        "param": "    /** @param Rules $r */\n    function run($r) { $r->is_done(); }\n",
        "var": "    /** @var Rules */\n    private $r;\n    function run() { $this->r->is_done(); }\n",
        "inline-var": "    function run() {\n        /** @var Rules $r */\n        $r = load();\n"
                      "        $r->is_done();\n    }\n",
    }
    return f"<?php\n{header}\nclass Shop {{\n{docs[tag]}}}\n"


@pytest.mark.parametrize("tag", ["return", "param", "var", "inline-var"])
def test_a_plain_docblock_name_is_the_class_of_its_own_namespace(tmp_path, tag):
    vendor = NS_ACTIONS.replace("App\\Game", "Vendor")
    assert _targets(tmp_path, {"Rules.php": NS_ACTIONS, "Vendor.php": vendor,
                               "Shop.php": _plain_name_shop(tag)})[0] == {"Rules.php"}


@pytest.mark.parametrize("tag", ["return", "param", "var", "inline-var"])
def test_a_plain_docblock_name_its_namespace_lacks_is_the_only_class_of_that_name(tmp_path, tag):
    # Docblocks often leave out the `use`; one candidate is kept, two are a guess.
    shop = _plain_name_shop(tag, "namespace Other;")
    assert _targets(tmp_path, {"Rules.php": NS_ACTIONS, "Shop.php": shop})[0] == {"Rules.php"}
    vendor = NS_ACTIONS.replace("App\\Game", "Vendor")
    assert _targets(tmp_path, {"Rules.php": NS_ACTIONS, "Vendor.php": vendor, "Shop.php": shop})[0] == set()


def test_a_plain_docblock_name_no_file_declares_is_parked_by_its_short_name(tmp_path):
    (tmp_path / "Shop.php").write_text(_plain_name_shop("var"), encoding="utf-8")
    result = extract([tmp_path / "Shop.php"], cache_root=tmp_path / "graphify-out", parallel=False)
    parked = [c for n in result["nodes"] for c in (n.get("metadata") or {}).get("unresolved_calls", [])]
    assert [c["receiver_type"] for c in parked] == ["Rules"], parked
