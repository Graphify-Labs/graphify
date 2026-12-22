"""PHP nullsafe calls (`$obj?->method()`, PHP 8.0) resolve like `$obj->method()`.

tree-sitter-php parses `?->` as its own node types, `nullsafe_member_call_expression`
and `nullsafe_member_access_expression`, with the same fields as the plain ones. The
PHP call types listed only `member_call_expression`, so a nullsafe call was never
visited as a call: `$this->logger?->info()` gave no edge even on a typed receiver,
while `$this->logger->info()` did. Every case below holds `?->` to exactly the edges
`->` gives, including the ones that must stay unresolved.

The last tests pin what that parity exposed in `->` itself: a member call on any
receiver but `$this` fell back to whatever same-named function or method the file
declares, so `save() { $this->inner->save(); }` bound to itself. Such a call now
goes to the receiver-typed resolver, like C#, Java, Python, JS/TS and C++ calls.
"""
from __future__ import annotations

import importlib
import json

import pytest

from graphify.extract import extract

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("tree_sitter_php") is None,
    reason="tree_sitter_php not installed",
)

GREETER = "<?php\nclass Greeter {\n    public function greet(): void {}\n}\n"


def _calls(tmp_path, files: dict[str, str]) -> list[tuple[str, str, str]]:
    """(caller label, callee label, confidence) for every `calls` edge."""
    for name, body in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    result = extract([tmp_path / n for n in files],
                     cache_root=tmp_path / "graphify-out", parallel=False)
    label = {n["id"]: n["label"] for n in result["nodes"]}
    return sorted((label.get(e["source"]), label.get(e["target"]), e.get("confidence"))
                  for e in result["edges"] if e["relation"] == "calls")


def _app(members: str, run: str) -> str:
    return "<?php\nclass App {\n" + members + "    public function run(): void { " + run + " }\n}\n"


# (class members, body of run() with ARROW standing for `->` or `?->`)
CASES = {
    "typed property": ("    private ?Greeter $greeter = null;\n", "$this->greeterARROWgreet();"),
    "promoted constructor parameter": (
        "    public function __construct(private ?Greeter $greeter) {}\n", "$this->greeterARROWgreet();"),
    "nullable parameter": ("    public function with(?Greeter $g): void { $gARROWgreet(); }\n", ""),
    "plain parameter": ("    public function with(Greeter $g): void { $gARROWgreet(); }\n", ""),
    "local from new": ("", "$g = new Greeter(); $gARROWgreet();"),
    "nullsafe property read": ("    private ?Greeter $greeter = null;\n", "$thisARROWgreeter->greet();"),
    "own method": ("    public function own(): void {}\n", "$thisARROWown();"),
    "first-class callable": ("    private ?Greeter $greeter = null;\n", "$f = $this->greeterARROWgreet(...);"),
    "typed chain": ("    public function make(): ?Greeter { return null; }\n", "$this->make()ARROWgreet();"),
    # Must stay unresolved either way: no type, a union, a chain with an untyped step.
    "untyped parameter": ("    public function with($g): void { $gARROWgreet(); }\n", ""),
    "union type": ("    public function with(Greeter|Other $g): void { $gARROWgreet(); }\n", ""),
    "untyped chain": ("    public function make() { return build(); }\n", "$this->make()ARROWgreet();"),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_nullsafe_call_resolves_like_a_plain_one(tmp_path, case):
    members, run = CASES[case]
    plain = _calls(tmp_path / "plain", {
        "Greeter.php": GREETER,
        "App.php": _app(members.replace("ARROW", "->"), run.replace("ARROW", "->")),
    })
    nullsafe = _calls(tmp_path / "nullsafe", {
        "Greeter.php": GREETER,
        "App.php": _app(members.replace("ARROW", "?->"), run.replace("ARROW", "?->")),
    })
    assert nullsafe == plain


@pytest.mark.parametrize(("case", "caller"), [
    ("typed property", ".run()"),
    ("promoted constructor parameter", ".run()"),
    ("nullable parameter", ".with()"),
    ("plain parameter", ".with()"),
    ("local from new", ".run()"),
    ("nullsafe property read", ".run()"),
    ("first-class callable", ".run()"),
    ("typed chain", ".run()"),
])
def test_a_typed_nullsafe_receiver_reaches_the_method(tmp_path, case, caller):
    # The parity test alone would pass if both forms lost the edge.
    members, run = CASES[case]
    calls = _calls(tmp_path, {
        "Greeter.php": GREETER,
        "App.php": _app(members.replace("ARROW", "?->"), run.replace("ARROW", "?->")),
    })
    assert (caller, ".greet()", "INFERRED") in calls, calls


@pytest.mark.parametrize("case", ["untyped parameter", "union type", "untyped chain"])
def test_an_untyped_nullsafe_receiver_resolves_to_nothing(tmp_path, case):
    members, run = CASES[case]
    calls = _calls(tmp_path, {
        "Greeter.php": GREETER,
        "App.php": _app(members.replace("ARROW", "?->"), run.replace("ARROW", "?->")),
    })
    assert not [c for c in calls if c[1] == ".greet()"], calls


def _bindings(tmp_path, arrow: str) -> set[tuple[str, str]]:
    # The binding pass links classes declared in the same file, as in
    # tests/fixtures/sample_php_container.php.
    path = tmp_path / arrow.replace("?", "q").replace(">", "") / "Provider.php"
    path.parent.mkdir(parents=True)
    path.write_text("<?php\nclass Mailer {}\nclass SmtpMailer {}\n"
                    "class Provider {\n    public function register(): void {\n"
                    f"        $this->app{arrow}bind(Mailer::class, SmtpMailer::class);\n"
                    "    }\n}\n", encoding="utf-8")
    result = extract([path], cache_root=path.parent / "graphify-out", parallel=False)
    label = {n["id"]: n["label"] for n in result["nodes"]}
    return {(label.get(e["source"]), label.get(e["target"]))
            for e in result["edges"] if e["relation"] == "bound_to"}


def test_a_nullsafe_container_binding_links_contract_to_implementation(tmp_path):
    nullsafe = _bindings(tmp_path, "?->")
    assert ("Mailer", "SmtpMailer") in nullsafe, nullsafe
    assert nullsafe == _bindings(tmp_path, "->")


# A member call names a method of the receiver's class. Treating `?->` like `->`
# exposed that `->` itself fell back to "any `save` declared in this file", so a
# delegating decorator bound to itself. Only `$this->m()` may bind in the file.
DECORATOR = (
    "<?php\nfunction helper(): void {}\nclass CachedRepo {\n"
    "    public function __construct(private ?Repo $inner) {}\n"
    "    public function save(): void { $this->innerARROWsave(); }\n"
    "    public function other(Repo $r): void { $rARROWsave(); }\n"
    "    public function untyped($x): void { $xARROWhelper(); $xARROWown(); }\n"
    "    public function own(): void { $thisARROWsave(); }\n"
    "}\n"
)
REPO = "<?php\nclass Repo {\n    public function save(): void {}\n}\n"


def _file_calls(tmp_path, arrow: str) -> set[tuple[str, str, str]]:
    """(caller label, callee label@file, confidence) for the decorator fixture."""
    root = tmp_path / arrow.replace("?", "q").replace(">", "")
    root.mkdir()
    (root / "Repo.php").write_text(REPO, encoding="utf-8")
    (root / "CachedRepo.php").write_text(DECORATOR.replace("ARROW", arrow), encoding="utf-8")
    result = extract([root / "Repo.php", root / "CachedRepo.php"],
                     cache_root=root / "graphify-out", parallel=False)
    node = {n["id"]: n for n in result["nodes"]}

    def name(nid: str) -> str:
        n = node.get(nid) or {}
        return f'{n.get("label")}@{str(n.get("source_file") or "").replace(chr(92), "/").rsplit("/", 1)[-1]}'
    return {(name(e["source"]).split("@")[0], name(e["target"]), e.get("confidence"))
            for e in result["edges"] if e["relation"] == "calls"}


@pytest.mark.parametrize("arrow", ["->", "?->"])
def test_a_delegating_call_reaches_the_receivers_method_not_the_callers(tmp_path, arrow):
    calls = _file_calls(tmp_path, arrow)
    assert (".save()", ".save()@Repo.php", "INFERRED") in calls, calls
    assert (".other()", ".save()@Repo.php", "INFERRED") in calls, calls
    # Never the caller's own same-named method: a false self-loop.
    assert not [c for c in calls if c[0] in (".save()", ".other()") and c[1].endswith("@CachedRepo.php")], calls


@pytest.mark.parametrize("arrow", ["->", "?->"])
def test_an_untyped_receiver_binds_to_no_same_file_name(tmp_path, arrow):
    calls = _file_calls(tmp_path, arrow)
    assert not [c for c in calls if c[0] == ".untyped()"], calls


@pytest.mark.parametrize("arrow", ["->", "?->"])
def test_a_this_call_still_binds_in_the_callers_class(tmp_path, arrow):
    calls = _file_calls(tmp_path, arrow)
    assert (".own()", ".save()@CachedRepo.php", "EXTRACTED") in calls, calls


@pytest.mark.parametrize("arrow", ["->", "?->"])
def test_a_receiver_with_no_name_binds_to_no_same_file_method(tmp_path, arrow):
    # An untyped chain or an array element names no typed receiver; the file's own
    # `save()` must not answer for it. A chain through a declared return type does.
    root = tmp_path / "chain"
    root.mkdir()
    (root / "C.php").write_text(
        "<?php\nclass C {\n    public function save(): void {}\n"
        "    public function make() { return build(); }\n"
        "    public function typed(): C { return $this; }\n"
        f"    public function a(): void {{ $this->make(){arrow}save(); }}\n"
        f"    public function c(): void {{ $this->typed(){arrow}save(); }}\n"
        f"    public function b(array $xs): void {{ $xs[0]{arrow}save(); }}\n}}\n", encoding="utf-8")
    result = extract([root / "C.php"], cache_root=root / "graphify-out", parallel=False)
    label = {n["id"]: n["label"] for n in result["nodes"]}
    calls = {(label[e["source"]], label[e["target"]]) for e in result["edges"] if e["relation"] == "calls"}
    assert (".a()", ".make()") in calls, calls
    assert {c for c in calls if c[1] == ".save()"} == {(".c()", ".save()")}, calls


# Receiver types are scoped like PHP variables: a parameter types its own
# function only, a property types `$this->prop` only, and a closure sees an outer
# variable only through `use` (an arrow fn sees them all). Of two assignments in a
# row, the one before the call wins (`f`).
SCOPED = """<?php
class Foo { public function bar(): void {} }
class Other { public function bar(): void {} }
class U {
    private Foo $g;
    public function a(Foo $g) { $gARROWbar(); }
    public function b(Other $g) { $gARROWbar(); }
    public function c($g) { $gARROWbar(); }
    public function d() { $this->gARROWbar(); }
    public function e() { $g = new Other(); $gARROWbar(); }
    public function f() { $g = new Foo(); $g = new Other(); $gARROWbar(); }
    public function g(Foo $x) { $x = make(); $xARROWbar(); }
    public function h(Foo $x) { return fn() => $xARROWbar(); }
    public function i(Foo $x) { return function () use ($x) { $xARROWbar(); }; }
    public function j(Foo $x) { return function () { $xARROWbar(); }; }
    public function k(array $xs) { foreach ($xs as $x) { $xARROWbar(); } }
    public function l(Other $x, array $xs) { foreach ($xs as $x) {} $xARROWbar(); }
    public function m() { $this->thisARROWbar(); }
    public function n() { $This = new Foo(); $ThisARROWbar(); }
}
"""
SCOPED_EXPECTED = {
    "a": "Foo", "b": "Other", "c": None, "d": "Foo", "e": "Other", "f": "Other", "g": None,
    "h": "Foo", "i": "Foo", "j": None, "k": None, "l": None, "m": None, "n": "Foo",
}


@pytest.mark.parametrize("arrow", ["->", "?->"])
def test_a_receiver_is_typed_by_its_own_scope(tmp_path, arrow):
    path = tmp_path / "U.php"
    path.write_text(SCOPED.replace("ARROW", arrow), encoding="utf-8")
    result = extract([path], cache_root=tmp_path / "graphify-out", parallel=False)
    node = {n["id"]: n for n in result["nodes"]}
    owner = {e["target"]: node[e["source"]]["label"] for e in result["edges"] if e["relation"] == "method"}
    line_to_method = {int(str(n.get("source_location"))[1:]): n["label"].strip(".()")
                      for n in result["nodes"] if n.get("label", "").startswith(".")
                      and owner.get(n["id"]) == "U"}
    got: dict[str, str | None] = dict.fromkeys(SCOPED_EXPECTED)
    for e in result["edges"]:
        if e["relation"] == "calls" and node[e["target"]]["label"] == ".bar()":
            method = line_to_method[int(str(e["source_location"])[1:])]
            assert got[method] is None, (method, "two targets")
            got[method] = owner[e["target"]]
    assert got == SCOPED_EXPECTED


@pytest.mark.parametrize("arrow", ["->", "?->"])
def test_a_variable_named_like_a_keyword_is_not_the_keyword(tmp_path, arrow):
    # `$parent->m()` is a variable, not `parent::m()`; `$static` is not `static::`.
    path = tmp_path / "Category.php"
    path.write_text(
        "<?php\nclass Model { public function title() {} }\n"
        "class Category extends Model {\n    public function title() {}\n"
        f"    public function viaLocal(Category $parent) {{ return $parent{arrow}title(); }}\n"
        f"    public function viaUntyped($static) {{ return $static{arrow}title(); }}\n"
        "    public function viaKeyword() { return parent::title(); }\n}\n", encoding="utf-8")
    result = extract([path], cache_root=tmp_path / "graphify-out", parallel=False)
    node = {n["id"]: n for n in result["nodes"]}
    owner = {e["target"]: node[e["source"]]["label"] for e in result["edges"] if e["relation"] == "method"}
    calls = {(node[e["source"]]["label"], owner.get(e["target"]), e.get("confidence"))
             for e in result["edges"] if e["relation"] == "calls"}
    assert (".viaLocal()", "Category", "INFERRED") in calls, calls
    assert (".viaKeyword()", "Model", "EXTRACTED") in calls, calls
    assert not [c for c in calls if c[0] in (".viaUntyped()",)], calls
    assert not [c for c in calls if c[0] == ".viaLocal()" and c[1] == "Model"], calls


# An untyped private property (`private $p;`, the pre-7.4 style) is typed by what
# its own class assigns to it; a written type always wins. A protected one is typed
# by what every class sharing it assigns (`g`), see tests/test_php_property_types.py.
PROPS = """<?php
class Foo { public function bar(): void {} }
class Other { public function bar(): void {} }
class Sub extends Foo {}
class P {
    private $fromParam;
    private $fromNew;
    private $twice;
    private $untyped;
    private $never;
    protected $shared;
    private Foo $declared;
    public function __construct(Foo $fromParam, $raw) {
        $this->fromParam = $fromParam;
        $this->fromNew = new Other();
        $this->twice = new Foo();
        $this->untyped = $raw;
        $this->declared = new Sub();
        $this->shared = new Foo();
    }
    public function reset(): void { $this->twice = new Other(); }
    public function a() { $this->fromParamARROWbar(); }
    public function b() { $this->fromNewARROWbar(); }
    public function c() { $this->twiceARROWbar(); }
    public function d() { $this->untypedARROWbar(); }
    public function e() { $this->neverARROWbar(); }
    public function f() { $this->declaredARROWbar(); }
    public function g() { $this->sharedARROWbar(); }
}
"""
PROPS_EXPECTED = {"a": "Foo", "b": "Other", "c": None, "d": None, "e": None, "f": "Foo", "g": "Foo"}


@pytest.mark.parametrize("arrow", ["->", "?->"])
def test_an_untyped_property_is_typed_by_its_class_assignments(tmp_path, arrow):
    path = tmp_path / "P.php"
    path.write_text(PROPS.replace("ARROW", arrow), encoding="utf-8")
    result = extract([path], cache_root=tmp_path / "graphify-out", parallel=False)
    node = {n["id"]: n for n in result["nodes"]}
    owner = {e["target"]: node[e["source"]]["label"] for e in result["edges"] if e["relation"] == "method"}
    got: dict[str, str | None] = dict.fromkeys(PROPS_EXPECTED)
    for e in result["edges"]:
        method = node[e["source"]]["label"].strip(".()")
        if e["relation"] == "calls" and node[e["target"]]["label"] == ".bar()" and method in got:
            assert got[method] is None, (method, "two targets")
            got[method] = owner[e["target"]]
    assert got == PROPS_EXPECTED


def _bar_owner_by_method(tmp_path, source: str) -> dict[str, str | None]:
    """For each `function NAME` line of ``source`` (one per line; the one-line
    `class X { function bar() }` targets are skipped): the class whose `bar()`
    the calls on that line reach, None when they reach none."""
    path = tmp_path / "F.php"
    path.write_text(source, encoding="utf-8")
    result = extract([path], cache_root=tmp_path / "graphify-out", parallel=False)
    node = {n["id"]: n for n in result["nodes"]}
    owner = {e["target"]: node[e["source"]]["label"] for e in result["edges"] if e["relation"] == "method"}
    lines = source.splitlines()
    got: dict[str, str | None] = {}
    for number, text in enumerate(lines, 1):
        if " function " in text and "class " not in text.split(" function ")[0]:
            got[text.split(" function ")[1].split("(")[0]] = None
    for e in result["edges"]:
        if e["relation"] == "calls" and node[e["target"]]["label"] == ".bar()":
            text = lines[int(str(e["source_location"])[1:]) - 1]
            method = text.split(" function ")[1].split("(")[0]
            assert got[method] is None, (method, "two targets")
            got[method] = owner[e["target"]]
    return got


# Every way PHP rebinds a variable leaves it untyped, so no call on it binds,
# until a plain assignment after it types it again (`static1`).
REBINDS = """<?php
class Foo { public function bar(): void {} }
class Other { public function bar(): void {} }
class R {
    public function useRebound(Foo $y) { return function () use ($y) { $yARROWbar(); $y = new Other(); }; }
    public function useKept(Foo $y) { return function () use ($y) { $yARROWbar(); }; }
    public function refUse(Foo $y) { $f = function () use (&$y) { $y = new Other(); }; $yARROWbar(); }
    public function caught(Foo $e) { try {} catch (\\Exception $e) {} $eARROWbar(); }
    public function global1(Foo $x) { global $x; $xARROWbar(); }
    public function static1() { static $x = null; $x = new Foo(); $xARROWbar(); }
    public function static2() { $x = new Foo(); static $x; $xARROWbar(); }
    public function listed() { $x = new Foo(); [$x] = [1]; $xARROWbar(); }
    public function concat() { $x = new Foo(); $x .= 'a'; $xARROWbar(); }
    public function byRef(Foo $x) { $x = &$y; $xARROWbar(); }
    public function variadic(Foo ...$xs) { $xsARROWbar(); }
    public function arrowParam(Other $x) { return fn(Foo $x) => $xARROWbar(); }
}
"""
REBINDS_EXPECTED = {
    "useRebound": None, "useKept": "Foo", "refUse": None, "caught": None,
    "global1": None, "static1": "Foo", "static2": None, "listed": None, "concat": None, "byRef": None,
    "variadic": None, "arrowParam": "Foo",
}


@pytest.mark.parametrize("arrow", ["->", "?->"])
def test_every_rebinding_leaves_a_variable_untyped(tmp_path, arrow):
    assert _bar_owner_by_method(tmp_path, REBINDS.replace("ARROW", arrow)) == REBINDS_EXPECTED


# A property is typed from its class's assignments only when nothing else
# writes it (nothing in the corpus writes `pub`); an anonymous class is a class of its own, its constructor arguments
# are not.
PROP_WRITES = """<?php
class Foo { public function bar(): void {} }
class Other { public function bar(): void {} }
trait T { public function t(): void {} }
class Q {
    public $pub;
    private $listed;
    private $looped;
    private $foreign;
    private Foo $p;
    public function __construct(array $xs, Q $o) { $this->pub = new Foo(); $this->listed = new Foo(); [$this->listed] = [new Other()]; $this->looped = new Foo(); foreach ($xs as $this->looped) {} $this->foreign = new Foo(); $o->foreign = new Other(); }
    public function a() { $this->pubARROWbar(); }
    public function b() { $this->listedARROWbar(); }
    public function c() { $this->loopedARROWbar(); }
    public function d() { $this->foreignARROWbar(); }
    public function e() { return new class($this->pARROWbar()) { private Other $p; }; }
    public function f() { return new class {
        private Other $p;
        public function g() { $this->pARROWbar(); }
    }; }
}
class WithTrait {
    use T;
    private $p;
    public function __construct() { $this->p = new Foo(); }
    public function h() { $this->pARROWbar(); }
}
"""
PROP_WRITES_EXPECTED = {
    "t": None, "__construct": None, "a": "Foo", "b": None, "c": None, "d": None,
    "e": "Foo", "f": None, "g": "Other", "h": "Foo",
}


@pytest.mark.parametrize("arrow", ["->", "?->"])
def test_a_property_any_other_code_can_write_stays_untyped(tmp_path, arrow):
    assert _bar_owner_by_method(tmp_path, PROP_WRITES.replace("ARROW", arrow)) == PROP_WRITES_EXPECTED


@pytest.mark.parametrize(("extra", "typed"), [
    ("", "Foo"),
    ("$r = &$this->p; $r = new Other();", None),
    ("$a = [&$this->p]; $a[0] = new Other();", None),
    ("$k = 'p'; $this->$k = new Other();", None),
    # The callee may take it by reference (`function fill(&$x)`), in another file.
    ("fill($this->p);", None),
    ("fill(($this->p));", None),
])
def test_a_reference_or_computed_property_write_untypes_it(tmp_path, extra, typed):
    source = (
        "<?php\nclass Foo { public function bar(): void {} }\nclass Other { public function bar(): void {} }\n"
        "class W {\n    private $p;\n"
        f"    public function init() {{ $this->p = new Foo(); {extra} }}\n"
        "    public function run() { $this->p->bar(); }\n}\n"
    )
    assert _bar_owner_by_method(tmp_path, source) == {"init": None, "run": typed}


def test_a_php_file_cached_before_per_call_types_resolves_as_it_did(tmp_path):
    # A cache entry written before raw calls carried `php_receiver_type` (same
    # graphify version, e.g. an editable install between releases) still holds
    # the flat per-file table that typed its receivers then. The entry below
    # is rewritten to that shape, with a table that names `Other`, so only a
    # served entry read through the table can produce the `Other` edge.
    from graphify.cache import _ROOT_MARKER

    src = tmp_path / "src"
    src.mkdir()
    (src / "Greeter.php").write_text(
        "<?php\nclass Greeter { public function greet(): void {} }\n", encoding="utf-8")
    (src / "Other.php").write_text(
        "<?php\nclass Other { public function greet(): void {} }\n", encoding="utf-8")
    (src / "App.php").write_text(
        "<?php\nclass App {\n    private Greeter $g;\n"
        "    public function run(): void { $this->g->greet(); }\n}\n", encoding="utf-8")
    files = sorted(src.glob("*.php"))
    cache = tmp_path / "cache"
    extract(files, root=src, cache_root=cache, parallel=False)

    entries = [e for e in cache.rglob("*.json") if "php_receiver_type" in e.read_text(encoding="utf-8")]
    assert len(entries) == 1, entries
    data = json.loads(entries[0].read_text(encoding="utf-8"))
    for raw_call in data["raw_calls"]:
        raw_call.pop("php_receiver_type", None)
        raw_call.pop("php_this", None)
    data["php_type_table"] = {"path": f"{_ROOT_MARKER}/App.php", "table": {"g": "Other"}}
    entries[0].write_text(json.dumps(data), encoding="utf-8")

    result = extract(files, root=src, cache_root=cache, parallel=False)
    node = {n["id"]: n for n in result["nodes"]}
    calls = {(node[e["source"]]["label"], str(node[e["target"]].get("source_file", "")).replace("\\", "/").rsplit("/", 1)[-1])
             for e in result["edges"] if e["relation"] == "calls"}
    assert (".run()", "Other.php") in calls, calls
