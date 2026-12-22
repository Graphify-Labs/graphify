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

ACTIONS = "<?php\nclass Actions {\n    public function is_done() { return false; }\n}\n"
OTHER = "<?php\nclass OtherActions {\n    public function is_done() { return true; }\n}\n"
FACTORY = ("<?php\nclass Factory {\n    /** @return Actions */\n"
           "    public function get_actions() { return new Actions(); }\n"
           "    public function get_players() { return new Players($this); }\n}\n")
PLAYERS = ("<?php\nclass Players {\n    var $_factory;\n"
           "    function __construct(&$o_factory) { $this->_factory = $o_factory; }\n"
           "    function run() { $this->_factory->get_actions()->is_done(); }\n}\n")


def _targets(tmp_path, files: dict[str, str], caller: str = "run", callee: str = ".is_done()"):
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
        "    function run() { $this->a->is_done(); }\n}\n")}) == {"Actions.php"}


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
                      "    function run() { $this->a->is_done(); }\n}\n",
        "Main.php": "<?php\nclass Main {\n    function one() { return new Holder(new Actions()); }\n"
                    "    function two() { return new Holder(new OtherActions()); }\n}\n",
    }) == set()


def test_an_inherited_constructor_types_the_subclass_property(tmp_path):
    assert _targets(tmp_path, {
        "Factory.php": FACTORY.replace("new Players($this)", "new Child($this)"),
        "Players.php": PLAYERS.replace("    function run() { $this->_factory->get_actions()"
                                       "->is_done(); }\n", ""),
        "Child.php": "<?php\nclass Child extends Players {\n"
                     "    function run() { $this->_factory->get_actions()->is_done(); }\n}\n",
    }) == {"Actions.php"}


def test_a_property_handed_on_carries_its_type(tmp_path):
    # Players passes its own typed `_factory` to Notes.
    assert _targets(tmp_path, {
        "Factory.php": FACTORY,
        "Players.php": PLAYERS.replace("function run()", "function notes() { return new Notes($this->_factory); }\n"
                                                         "    function unused()"),
        "Notes.php": "<?php\nclass Notes {\n    function __construct($f) { $this->_factory = $f; }\n"
                     "    function run() { $this->_factory->get_actions()->is_done(); }\n}\n",
    }) == {"Actions.php"}


def test_a_memoized_getter_returns_what_it_stores(tmp_path):
    assert _targets(tmp_path, {
        "Factory.php": "<?php\nclass Factory {\n    function get_x() {\n"
                       "        if (!isset($this->_objects['x'])) { $this->_objects['x'] = new Actions(); }\n"
                       "        return $this->_objects['x'];\n    }\n}\n",
        "App.php": "<?php\nclass App {\n    function run(Factory $f) { $f->get_x()->is_done(); }\n}\n",
    }) == {"Actions.php"}


def test_an_undeclared_return_of_a_new_object_is_typed(tmp_path):
    assert _targets(tmp_path, {
        "Factory.php": "<?php\nclass Factory {\n    function make() { return new Actions(); }\n}\n",
        "App.php": "<?php\nclass App {\n    function run(Factory $f) { $f->make()->is_done(); }\n}\n",
    }) == {"Actions.php"}


def test_returns_of_two_unrelated_classes_type_nothing(tmp_path):
    assert _targets(tmp_path, {
        "Factory.php": "<?php\nclass Factory {\n    function make($k) {\n"
                       "        if ($k) { return new Actions(); }\n        return new OtherActions();\n    }\n}\n",
        "App.php": "<?php\nclass App {\n    function run(Factory $f) { $f->make(1)->is_done(); }\n}\n",
    }) == set()


# A static property is typed the same way from what its class stores in it, and a slot
# with a variable key (or an appended one) shares one type: the per-key singleton cache,
# `self::$_instance[$k] = new X(...)` then `self::$_instance[$k]->m()`.

def test_a_static_singleton_cache_with_a_variable_key_types_its_slot(tmp_path):
    assert _targets(tmp_path, {
        "User.php": "<?php\nclass User extends Actions {\n"
                    "    protected static $_instance = array();\n"
                    "    public static function run($k) {\n"
                    "        if (!isset(self::$_instance[$k])) { self::$_instance[$k] = new User(); }\n"
                    "        self::$_instance[$k]->is_done();\n"
                    "        return self::$_instance[$k];\n    }\n}\n",
    }) == {"Actions.php"}


def test_static_scope_and_a_plain_static_property_are_typed(tmp_path):
    assert _targets(tmp_path, {
        "Holder.php": "<?php\nclass Holder {\n    private static $one;\n"
                      "    public static function set() { static::$one = new Actions(); }\n"
                      "    public static function run() { static::$one->is_done(); }\n}\n",
    }) == {"Actions.php"}


def test_a_declared_static_property_type_is_used(tmp_path):
    assert _targets(tmp_path, {
        "Holder.php": "<?php\nclass Holder {\n    private static ?Actions $one = null;\n"
                      "    public static function run() { self::$one->is_done(); }\n}\n",
    }) == {"Actions.php"}


def test_an_appended_registry_types_its_slots(tmp_path):
    assert _targets(tmp_path, {
        "Registry.php": "<?php\nclass Registry {\n    private $items = [];\n"
                        "    function add() { $this->items[] = new Actions(); }\n"
                        "    function run($i) { $this->items[$i]->is_done(); }\n}\n",
    }) == {"Actions.php"}


def test_a_slot_holding_two_unrelated_classes_types_nothing(tmp_path):
    assert _targets(tmp_path, {
        "Registry.php": "<?php\nclass Registry {\n    private static $items = [];\n"
                        "    static function add($k) { self::$items[$k] = new Actions(); }\n"
                        "    static function more($k) { self::$items[$k] = new OtherActions(); }\n"
                        "    static function run($k) { self::$items[$k]->is_done(); }\n}\n",
    }) == set()


HOLDER = ("<?php\nclass Holder {\n    protected $a;\n"
          "    function __construct() { $this->a = new Actions(); }\n"
          "    function run() { $this->a->is_done(); }\n}\n")


def test_a_protected_property_no_other_class_writes_is_typed(tmp_path):
    assert _targets(tmp_path, {"Holder.php": HOLDER}) == {"Actions.php"}


@pytest.mark.parametrize(("file", "body"), [
    ("Sub.php", "class Sub extends Holder { function set($xs) { [$this->a] = $xs; } }"),
    ("Sub.php", "class Sub extends Holder { function set($xs) { foreach ($xs as $this->a) {} } }"),
    ("Sub.php", "class Sub extends Holder { function set() { fill($this->a); } }"),
    ("Sub.php", "class Sub extends Holder { function set($k) { $this->$k = new OtherActions(); } }"),
    ("Sub.php", "class Sub extends Holder { function set($k, $xs) { [$this->$k] = $xs; } }"),
    ("Sub.php", "class Sub extends Holder { function set() { return function () { $this->a = new OtherActions(); }; } }"),
    ("Sub.php", "trait Sets { function set() { $this->a = new OtherActions(); } }\n"
                "class Sub extends Holder { use Sets; }"),
    ("Setter.php", "class Setter { function set(Holder $h) { $h->a = new OtherActions(); } }"),
    ("setter.php", "$h = new Holder(); $h->a = new OtherActions();"),
], ids=["destructured", "foreach", "by-reference", "computed-name", "computed-destructured", "closure", "trait",
        "other-class", "no-class"])
def test_a_shared_property_written_out_of_sight_is_untyped(tmp_path, file, body):
    # The write is in another file, so only the whole corpus shows it.
    assert _targets(tmp_path, {"Holder.php": HOLDER, file: f"<?php\n{body}\n"}) == set()


def test_a_subclass_storing_an_unrelated_class_leaves_the_property_untyped(tmp_path):
    assert _targets(tmp_path, {"Holder.php": HOLDER, "Sub.php": (
        "<?php\nclass Sub extends Holder {\n"
        "    function set() { $this->a = new OtherActions(); }\n}\n")}) == set()


def test_a_private_property_of_a_base_is_not_the_subclass_property(tmp_path):
    assert _targets(tmp_path, {
        "Base.php": "<?php\nclass Base {\n    private $a;\n"
                    "    function setup() { $this->a = new Actions(); }\n}\n",
        "Sub.php": "<?php\nclass Sub extends Base {\n    public $a;\n"
                   "    function run() { $this->a->is_done(); }\n}\n",
    }) == set()


def test_a_null_check_does_not_untype_a_lazy_property(tmp_path):
    assert _targets(tmp_path, {"Lazy.php": (
        "<?php\nclass Lazy {\n    protected $a;\n"
        "    function get() { if (is_null($this->a)) { $this->a = new Actions(); } return $this->a; }\n"
        "    function run() { $this->get()->is_done(); }\n}\n")}) == {"Actions.php"}


# `Actions` is taken by the shared fixtures, so the service here is `Service`.
SHOP = ("<?php\nclass Shop {\n    function get_actions() { return new Actions(); }\n}\n"
        "class Main {\n    function go() { $s = new Service(new Shop()); return $s->run(); }\n}\n")
SERVICE = ("<?php\nclass Service {\n    var $_shop;\n"
           "    function __construct(&$shop) { $this->_shop = $shop; }\n"
           "    function run() { $this->_shop->get_actions()->is_done(); }\n}\n")
UNRELATED = ("<?php\nclass Unrelated {\n    var $_shop;\n"
             "    static function make($shop) {\n        $made = new Unrelated();\n"
             "        $made->_shop = $shop;\n        return $made;\n    }\n}\n")


@pytest.mark.parametrize("body", [
    UNRELATED,
    "<?php\nfunction fill($x, $v) { $x->_shop = $v; }\n",
    "<?php\nfunction fill($x, $xs) { foreach ($xs as $x->_shop) {} }\n",
    "<?php\nfunction fill($x, $k, $v) { $x->$k = $v; }\n",
    "<?php\nfunction fill($k) { $o = new Unrelated(); $o->$k = 1; }\nclass Unrelated { public $_shop; }\n",
    "<?php\n$x->_shop = 1;\n",
], ids=["other-class", "unknown-object", "unknown-destructured", "unknown-computed", "computed-other-class", "file-level"])
def test_a_write_to_another_class_leaves_a_property_of_the_same_name_typed(tmp_path, body):
    # One such write anywhere used to untype the property in every class that has one.
    assert _targets(tmp_path, {"Shop.php": SHOP, "Service.php": SERVICE, "Unrelated.php": body}) == {"Actions.php"}


@pytest.mark.parametrize("fill", [
    "function fill($x, $v) { $x->_shop = $v; }\n",
    "function fill($x, $k, $v) { $x->$k = $v; }\n",
    "$x->_shop = 1;\n",
], ids=["function", "computed-name", "file-level"])
def test_a_write_through_an_unknown_object_untypes_the_classes_of_its_file(tmp_path, fill):
    assert _targets(tmp_path, {"Shop.php": SHOP, "Service.php": SERVICE + fill}) == set()


@pytest.mark.parametrize("write", [
    "$o->$k = new OtherActions();",
    "[$o->a] = $k;",
    "foreach ($k as $o->a) {}",
    "fill($o->a);",
], ids=["computed-name", "destructured", "foreach", "by-reference"])
def test_a_write_that_is_not_followed_untypes_the_class_of_its_object(tmp_path, write):
    setter = f"<?php\nclass Setter {{ function set($k) {{ $o = new Holder(); {write} }} }}\n"
    assert _targets(tmp_path, {"Holder.php": HOLDER, "Setter.php": setter}) == set()


@pytest.mark.parametrize("write", ["$o->a = new OtherActions();", "[$o->a] = $xs;", "foreach ($xs as $o->a) {}"],
                         ids=["plain", "destructured", "foreach"])
def test_a_write_in_a_closure_untypes_the_class_of_its_object(tmp_path, write):
    setter = f"<?php\n$set = function (Holder $o, $xs) {{ {write} }};\n"
    assert _targets(tmp_path, {"Holder.php": HOLDER, "Setter.php": setter}) == set()


def test_a_write_through_an_object_typed_in_a_later_round_counts(tmp_path):
    # `$this->h` gets its class from the first round, so only the second places the write.
    assert _targets(tmp_path, {"Holder.php": HOLDER, "Setter.php": (
        "<?php\nclass Setter {\n    function __construct() { $this->h = new Holder(); }\n"
        "    function set() { fill($this->h->a); }\n}\n")}) == set()


def test_a_factory_method_that_fills_the_property_types_it(tmp_path):
    assert _targets(tmp_path, {"Made.php": (
        "<?php\nclass Made {\n    var $a;\n"
        "    static function make() { $m = new Made(); $m->a = new Actions(); return $m; }\n"
        "    function run() { $this->a->is_done(); }\n}\n")}) == {"Actions.php"}


def test_a_write_through_a_subclass_object_counts_for_the_shared_property(tmp_path):
    assert _targets(tmp_path, {"Holder.php": HOLDER, "Sub.php": (
        "<?php\nclass Sub extends Holder {}\n"
        "class Setter { function set() { $s = new Sub(); $s->a = new OtherActions(); } }\n")}) == set()


@pytest.mark.parametrize("write", ["$h->a = new OtherActions();", "[$h->a] = $xs;"], ids=["plain", "destructured"])
def test_a_test_file_writing_a_double_changes_nothing(tmp_path, write):
    (tmp_path / "tests").mkdir()
    assert _targets(tmp_path, {"Holder.php": HOLDER, "tests/HolderTest.php": (
        f"<?php\nclass HolderTest {{ function test_it($xs) {{ $h = new Holder(); {write} }} }}\n")}) == {"Actions.php"}


def test_a_test_file_writing_a_double_outside_a_function_changes_nothing(tmp_path):
    (tmp_path / "tests").mkdir()
    assert _targets(tmp_path, {"Holder.php": HOLDER, "tests/setup.php": (
        "<?php\n$h = new Holder(); $h->a = new OtherActions();\n")}) == {"Actions.php"}


def test_a_test_file_writing_a_class_of_the_tests_counts(tmp_path):
    (tmp_path / "tests").mkdir()
    assert _targets(tmp_path, {"tests/Holder.php": HOLDER, "tests/HolderTest.php": (
        "<?php\nclass HolderTest { function test_it() { $h = new Holder(); $h->a = new OtherActions(); } }\n")
    }) == set()


TRAIT_USER = ("<?php\nclass Holder {\n    use Extra;\n    protected $a;\n"
              "    function __construct() { $this->a = new Actions(); }\n"
              "    function run() { $this->a->is_done(); }\n}\n")


@pytest.mark.parametrize(("traits", "expected"), [
    ("trait Extra { function note() { $this->noted = 1; } }", {"Actions.php"}),
    ("trait Extra { function set() { $this->a = new Actions(); } }", {"Actions.php"}),
    ("trait Extra { function set() { $this->a = new OtherActions(); } }", set()),
    ("trait Extra { function set($xs) { [$this->a] = $xs; } }", set()),
    ("trait Extra { function set($k) { $this->$k = 1; } }", set()),
    ("trait Extra { function set() { $this->a = $this; } }", set()),
    ("trait Extra { use Deeper; }\ntrait Deeper { function set() { $this->a = new OtherActions(); } }", set()),
    ("trait Unused { }", set()),
], ids=["writes-another", "same-class", "other-class", "destructured", "computed", "this", "nested", "not-found"])
def test_a_trait_counts_as_the_code_of_the_class_that_uses_it(tmp_path, traits, expected):
    assert _targets(tmp_path, {"Holder.php": TRAIT_USER, "Extra.php": f"<?php\n{traits}\n"}) == expected


def test_a_private_property_a_trait_also_writes_is_untyped(tmp_path):
    user = TRAIT_USER.replace("protected $a", "private $a")
    assert _targets(tmp_path, {"Holder.php": user, "Extra.php": (
        "<?php\ntrait Extra { function set() { $this->a = new OtherActions(); } }\n")}) == set()


def test_a_trait_that_alone_stores_this_does_not_link_to_the_trait(tmp_path):
    user = TRAIT_USER.replace("    function __construct() { $this->a = new Actions(); }\n", "    function is_done() {}\n")
    assert _targets(tmp_path, {"Holder.php": user, "Extra.php": (
        "<?php\ntrait Extra {\n    function set() { $this->a = $this; }\n    function is_done() {}\n}\n")}) == set()


def test_a_private_property_of_a_base_trait_is_not_the_subclass_property(tmp_path):
    assert _targets(tmp_path, {"Base.php": (
        "<?php\ntrait Extra { private $a; }\n"
        "class Base { use Extra; function setup() { $this->a = new Actions(); } }\n"
        "class Sub extends Base { public $a; function run() { $this->a->is_done(); } }\n")}) == set()


def test_a_property_read_in_a_trait_stays_untyped(tmp_path):
    # Each class using the trait has its own.
    assert _targets(tmp_path, {"Extra.php": (
        "<?php\ntrait Extra {\n    function set() { $this->a = new Actions(); }\n"
        "    function run() { $this->a->is_done(); }\n}\n"
        "class User { use Extra; public $a; function other() { $this->a = new OtherActions(); } }\n")}) == set()


@pytest.mark.parametrize("used", ["use \\App\\Extra;", "use Plain, Extra;", "use Plain; use Extra;"],
                         ids=["qualified", "list", "two-lines"])
def test_every_way_to_name_a_trait_is_read(tmp_path, used):
    assert _targets(tmp_path, {
        "Holder.php": TRAIT_USER.replace("use Extra;", used),
        "Plain.php": "<?php\ntrait Plain { function note() {} }\n",
        "Extra.php": "<?php\nnamespace App;\ntrait Extra { function set($x) { [$this->a] = $x; } }\n"
                     if "App" in used else "<?php\ntrait Extra { function set($x) { [$this->a] = $x; } }\n",
    }) == set()


def test_a_trait_that_declares_the_property_types_it(tmp_path):
    user = TRAIT_USER.replace("    protected $a;\n", "")
    assert _targets(tmp_path, {"Holder.php": user, "Extra.php": (
        "<?php\ntrait Extra { protected OtherActions $a; }\n")}) == {"OtherActions.php"}


@pytest.mark.parametrize("write", ["$this->a = new OtherActions();", "[$this->a] = $x;"],
                         ids=["plain", "destructured"])
def test_a_subclass_in_a_test_file_changes_nothing(tmp_path, write):
    (tmp_path / "tests").mkdir()
    assert _targets(tmp_path, {"Holder.php": HOLDER, "tests/HolderTest.php": (
        f"<?php\nclass FakeHolder extends Holder {{ function setUp($x) {{ {write} }} }}\n")}) == {"Actions.php"}


def test_a_trait_storing_this_in_another_object_untypes_the_property(tmp_path):
    # `$this` there is the class using the trait, whose own method may be the one that runs.
    holder = HOLDER.replace("    function __construct() { $this->a = new Actions(); }\n", "")
    assert _targets(tmp_path, {"Holder.php": holder, "Extra.php": (
        "<?php\ntrait Extra {\n    function set(Holder $h) { $h->a = $this; }\n"
        "    function is_done() {}\n}\n")}) == set()


def test_a_trait_types_a_property_it_alone_fills(tmp_path):
    user = TRAIT_USER.replace("    function __construct() { $this->a = new Actions(); }\n", "")
    assert _targets(tmp_path, {"Holder.php": user, "Extra.php": (
        "<?php\ntrait Extra { function fill() { $this->a = new Actions(); } }\n")}) == {"Actions.php"}


def test_a_trait_in_one_subclass_leaves_the_shared_property_typed(tmp_path):
    assert _targets(tmp_path, {"Holder.php": HOLDER, "Sub.php": (
        "<?php\nclass Sub extends Holder { use Extra; }\n"
        "trait Extra { function note() { return 1; } }\n")}) == {"Actions.php"}


def test_a_computed_name_in_one_class_leaves_the_others_of_its_file_typed(tmp_path):
    bag = "class Bag { function set($k, $v) { $this->$k = $v; } }\n"
    assert _targets(tmp_path, {"Holder.php": HOLDER + bag}) == {"Actions.php"}


def test_a_builtin_that_only_reads_leaves_a_registry_typed(tmp_path):
    assert _targets(tmp_path, {"Registry.php": (
        "<?php\nclass Registry {\n    protected $items = [];\n    function run() {\n"
        "        if (!array_key_exists('a', $this->items)) { $this->items['a'] = new Actions(); }\n"
        "        $this->items['a']->is_done();\n    }\n}\n")}) == {"Actions.php"}


# The property is shared with a class above, so it holds either shop: only their base is
# certain, and the base does not declare the getter.
BASE_SHOPS = ("<?php\nclass BaseShop {{}}\n"
              "class RedShop extends BaseShop {{ function get_actions() {{ return new Actions(); }} }}\n"
              "class BlueShop extends BaseShop {{ function get_actions() {{ {blue} }} }}\n"
              "class Main {{ function go() {{ new Service(new RedShop()); new Service(new BlueShop()); }} }}\n")


@pytest.mark.parametrize(("blue", "expected"), [
    ("return new Actions();", {"Actions.php"}),
    ("return new OtherActions();", set()),
    ("return $this->unknown;", set()),
], ids=["same-class", "unrelated", "unknown"])
def test_a_chain_through_a_base_without_the_method_follows_its_subclasses(tmp_path, blue, expected):
    assert _targets(tmp_path, {"Shops.php": BASE_SHOPS.format(blue=blue), "Service.php": SERVICE}) == expected


def test_a_fake_shop_in_a_test_file_does_not_change_a_chain(tmp_path):
    (tmp_path / "tests").mkdir()
    assert _targets(tmp_path, {
        "Shops.php": BASE_SHOPS.format(blue="return new Actions();"), "Service.php": SERVICE,
        "tests/ShopTest.php": "<?php\nclass FakeShop extends BaseShop { function get_actions() { return new OtherActions(); } }\n",
    }) == {"Actions.php"}


# `$o->fill($this->a)` hands over the property itself when `fill` takes `&$x`: what `fill`
# assigns to `$x` lands in `$this->a`.

@pytest.mark.parametrize(("params", "body", "expected"), [
    ("&$x", "$x = new OtherActions();", set()),
    ("&$x", "$x = load();", set()),
    ("&$x", "[$x] = load();", set()),
    ("&...$xs", "$xs[0] = new OtherActions();", set()),
    ("&$x", "$x = new Actions();", {"Actions.php"}),
    ("&$x", "$x->is_done();", {"Actions.php"}),
    ("$x", "$x = new OtherActions();", {"Actions.php"}),
    ("$x, &$y = null", "$y = new OtherActions();", {"Actions.php"}),
], ids=["other-class", "unknown", "destructured", "variadic", "same-class", "only-read", "by-value", "other-parameter"])
@pytest.mark.parametrize("call", ["$f->fill($this->a);", "Filler::fill($this->a);", "new Filler($this->a);"],
                         ids=["method", "static", "constructor"])
def test_a_property_passed_by_reference_takes_what_the_method_assigns(tmp_path, params, body, expected, call):
    name = "__construct" if call.startswith("new") else "fill"
    static = "static " if "::" in call else ""
    assert _targets(tmp_path, {
        "Holder.php": HOLDER.rstrip()[:-1]
        + f"    function swap(Filler $f) {{ {call} }}\n}}\n",
        "Filler.php": f"<?php\nclass Filler {{ {static}function {name}({params}) {{ {body} }} }}\n",
    }) == expected


# A class handed from property to property is found however many hands it goes through.

@pytest.mark.parametrize("hops", [6, 7, 25])
def test_a_long_chain_of_properties_carries_the_class(tmp_path, hops):
    chain = "".join(f"$this->p{i} = $this->p{i + 1}; " for i in range(hops))
    assert _targets(tmp_path, {"Holder.php": (
        f"<?php\nclass Holder {{\n    function __construct() {{ {chain}$this->p{hops} = new Actions(); }}\n"
        "    function run() { $this->p0->is_done(); }\n}\n")}) == {"Actions.php"}


@pytest.mark.parametrize("hops", [6, 12])
def test_a_long_chain_of_constructors_carries_the_class(tmp_path, hops):
    keep = "function __construct($x) { $this->x = $x; }"
    files = {f"C{i}.php": f"<?php\nclass C{i} {{ {keep} function go() {{ return new C{i + 1}($this->x); }} }}\n"
             for i in range(hops)}
    files[f"C{hops}.php"] = f"<?php\nclass C{hops} {{ {keep} function run() {{ $this->x->is_done(); }} }}\n"
    files["Main.php"] = "<?php\nclass Main { function go() { return new C0(new Actions()); } }\n"
    assert _targets(tmp_path, files) == {"Actions.php"}


# `$n->next->next = load()` writes `next` of whatever class `next` holds: typing the
# property is what shows the write that would untype it, so the two never settle. The
# answer must not depend on how many rounds came first.
@pytest.mark.parametrize("hops", [0, 1, 2, 3, 8])
def test_a_write_reached_through_the_property_it_writes_keeps_the_class(tmp_path, hops):
    chain = "".join(f"$this->q{i} = $this->q{i + 1}; " for i in range(hops))
    assert _targets(tmp_path, {
        "Node.php": "<?php\nclass Node {\n"
                    f"    function __construct() {{ $this->next = $this->q0; {chain}$this->q{hops} = new Node(); }}\n"
                    "    function is_done() {}\n    function run() { $this->next->is_done(); }\n}\n",
        "Filler.php": "<?php\nclass Filler { function fill(Node $n) { $n->next->next = load(); } }\n",
    }) == {"Node.php"}
