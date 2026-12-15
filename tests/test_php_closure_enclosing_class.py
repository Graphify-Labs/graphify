"""A PHP closure or arrow function inside a method calls through the method's
class: its `self::`, `static::`, `parent::` and `$this` are that class's (#6080).

The closure's node hangs off the file, not the class, so the resolver did not
know which class those receivers named and every such call got no edge.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from graphify.extract import extract

_OTHER = """<?php
namespace App;

final class Other
{
    public static function helper(int $n): int { return $n; }
    public function boot(): void {}
}
"""


def _calls(tmp_path: Path, files: dict[str, str], cache: Path | None = None) -> list[tuple[str, str, str, str]]:
    """(caller file, caller label, callee file, callee label) for every `calls` edge."""
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    result = extract(sorted(tmp_path / name for name in files), root=tmp_path,
                     cache_root=cache or tmp_path / "graphify-out", parallel=False)
    nodes = {node["id"]: node for node in result["nodes"]}

    def where(nid: str) -> tuple[str, str]:
        node = nodes[nid]
        return Path(node.get("source_file", "")).as_posix(), node["label"]

    return sorted((*where(e["source"]), *where(e["target"]))
                  for e in result["edges"] if e["relation"] == "calls")


def _seeder(body: str, head: str = "final class Seeder") -> str:
    return ("<?php\nnamespace App;\n\n" + head + "\n{\n" + body
            + "\n    public static function helper(int $n): int { return $n; }\n"
            + "    public function own(): int { return 0; }\n}\n")


def test_the_issue_repro_links_each_closure_to_the_method(tmp_path: Path):
    # Other::helper() is a same-named decoy in another class.
    seeder = _seeder("""
    public function direct(): int { return self::helper(1); }
    public function viaArrow(): int { return (fn () => self::helper(2))(); }
    public function viaClosure(): int { return (function () { return self::helper(3); })(); }
    public function viaArg(): array { return array_map(fn ($n) => self::helper($n), [1]); }
    public function viaClosureArg(): array { return array_map(function ($n) { return self::helper($n); }, [1]); }
""")
    calls = _calls(tmp_path, {"src/Seeder.php": seeder, "src/Other.php": _OTHER})
    assert calls == [
        ("src/Seeder.php", ".direct()", "src/Seeder.php", ".helper()"),
        *[("src/Seeder.php", f"{{closure#{n}}}()", "src/Seeder.php", ".helper()") for n in (1, 2, 3, 4)],
    ]


@pytest.mark.parametrize("call", ["self::helper(1)", "static::helper(1)", "$this->own()",
                                  "Seeder::helper(1)"])
def test_every_receiver_of_the_enclosing_class_resolves(tmp_path: Path, call: str):
    seeder = _seeder(f"    public function run(): mixed {{ return (fn () => {call})(); }}\n")
    target = ".own()" if "own" in call else ".helper()"
    assert _calls(tmp_path, {"src/Seeder.php": seeder, "src/Other.php": _OTHER}) == [
        ("src/Seeder.php", "{closure#1}()", "src/Seeder.php", target)]


_BASE = "<?php\nnamespace App;\n\nclass Base\n{\n    public function boot(): void {}\n}\n"


def _child(body: str) -> str:
    return "<?php\nnamespace App;\n\nclass Child extends Base\n{\n" + body + "}\n"


@pytest.mark.parametrize("call", ["parent::boot()", "$this->boot()"])
def test_a_method_inherited_from_another_file_resolves(tmp_path: Path, call: str):
    # The same-file pass cannot see Base::boot(), so only the resolver links it.
    child = _child(f"    public function run(): void {{ (function () {{ {call}; }})(); }}\n")
    assert _calls(tmp_path, {"src/Child.php": child, "src/Base.php": _BASE, "src/Other.php": _OTHER}) == [
        ("src/Child.php", "{closure#1}()", "src/Base.php", ".boot()")]


def test_a_nested_closure_resolves_through_every_enclosing_closure(tmp_path: Path):
    seeder = _seeder("    public function run(): int { return (fn () => (function () { return self::helper(1); })())(); }\n")
    assert _calls(tmp_path, {"src/Seeder.php": seeder}) == [
        ("src/Seeder.php", "{closure#2}()", "src/Seeder.php", ".helper()")]


def test_a_static_closure_has_the_class_scope_but_no_this(tmp_path: Path):
    child = _child("""
    public static function helper(): void {}
    public function scoped(): void { (static fn () => self::helper())(); }
    public function instance(): void { (static function () { $this->boot(); })(); }
""")
    assert _calls(tmp_path, {"src/Child.php": child, "src/Base.php": _BASE}) == [
        ("src/Child.php", "{closure#1}()", "src/Child.php", ".helper()")]


def test_a_closure_in_a_static_method_has_no_this(tmp_path: Path):
    # Nor does a closure nested in one: `$this` is never bound there.
    child = _child("""
    public static function helper(): void {}
    public static function scoped(): void { (fn () => self::helper())(); }
    public static function instance(): void { (function () { (fn () => $this->boot())(); })(); }
""")
    assert _calls(tmp_path, {"src/Child.php": child, "src/Base.php": _BASE}) == [
        ("src/Child.php", "{closure#1}()", "src/Child.php", ".helper()")]


_BOOT = [("src/Child.php", "{closure#1}()", "src/Base.php", ".boot()")]
_HELPER = [("src/Child.php", "{closure#1}()", "src/Child.php", ".helper()")]


@pytest.mark.parametrize(("rebound", "expected"), [
    # A new class scope, or one that may be new: nothing is known.
    ("Str::macro('shout', fn () => parent::boot());", []),
    ("$this->builder->macro('shout', function () { return parent::boot(); });", []),
    ("$b = \\Closure::bind(function () { return parent::boot(); }, null, Other::class);", []),
    ("$b = (function () { return parent::boot(); })->bindTo($other, Other::class);", []),
    ("(function () { return parent::boot(); })->call($other);", []),
    # A new object only: `$this` and `static::` follow it...
    ("$b = (fn () => $this->boot())->bindTo($other);", []),
    ("$b = \\Closure::bind(fn () => $this->boot(), $other);", []),
    ("$b = (fn () => static::helper())->bindTo($other);", []),
    # ...while `self::` and `parent::` keep the class the closure is written in.
    ("$b = (fn () => parent::boot())->bindTo($other);", _BOOT),
    ("$b = \\Closure::bind(fn () => parent::boot(), $other);", _BOOT),
    ("$b = (fn () => self::helper())->bindTo(null);", _HELPER),
    # A rebound copy nobody keeps never runs; the closure itself is unchanged.
    ("(function () { return parent::boot(); })->bindTo($other, Other::class);", _BOOT),
    ("\\Closure::bind(function () { return parent::boot(); }, null, Other::class);", _BOOT),
])
def test_a_rebound_closure_resolves_only_what_keeps_its_class(
    tmp_path: Path, rebound: str, expected: list,
):
    child = _child("    public static function helper(): void {}\n"
                   f"    public function run(): void {{ {rebound} }}\n")
    assert _calls(tmp_path, {"src/Child.php": child, "src/Base.php": _BASE, "src/Other.php": _OTHER}) == expected


@pytest.mark.parametrize(("body", "expected"), [
    # Stored in a variable first, then rebound later in the same method.
    ("$fn = fn () => $this->boot(); $b = $fn->bindTo($other);", []),
    ("$fn = function () { return parent::boot(); }; $fn->call($other);", []),
    ("$fn = fn () => parent::boot(); Str::macro('shout', $fn);", []),
    ("$fn = fn () => parent::boot(); $bound = \\Closure::bind($fn, $other, Other::class);", []),
    # ...rebound to a new object only, or not rebound at all: `parent::` still links.
    ("$fn = fn () => parent::boot(); $bound = \\Closure::bind($fn, $other);", _BOOT),
    ("$fn = fn () => parent::boot(); $fn();", _BOOT),
    ("$fn = fn () => parent::boot(); $fn->bindTo($other, Other::class); $fn();", _BOOT),
    # A nested closure sees `$fn` only through `use ($fn)` (an arrow function
    # captures it), and never through a parameter of its own with that name.
    ("$fn = fn () => parent::boot(); $g = function () use ($fn) { $fn->call($this); };", []),
    ("$fn = fn () => parent::boot(); $g = fn () => $fn->call($this);", []),
    ("$fn = fn () => parent::boot(); $g = function ($fn) { $fn->call($this); }; $fn();", _BOOT),
    ("$fn = fn () => parent::boot(); $g = function () { $fn = null; $fn->call($this); }; $fn();", _BOOT),
    ("$fn = fn () => parent::boot(); $g = fn ($fn) => $fn->call($this); $fn();", _BOOT),
    # A kept rebound copy does not change the original: when the original still
    # runs (called, or handed to a call), its own calls are real...
    ("$fn = fn () => parent::boot(); $b = $fn->bindTo($other, Other::class); $fn();", _BOOT),
    ("$fn = fn () => parent::boot(); $b = $fn->bindTo($other, Other::class); array_map($fn, [1]);", _BOOT),
    ("$fn = fn () => $this->boot(); $b = $fn->bindTo($other); $fn->__invoke();", _BOOT),
    # ...but not when `$fn` itself is replaced by the copy, or nothing shows the
    # original running.
    ("$fn = fn () => parent::boot(); $fn = $fn->bindTo($other, Other::class); $fn();", []),
    ("$fn = fn () => parent::boot(); $b = $fn->bindTo($other, Other::class); isset($fn); $b();", []),
    ("$fn = fn () => parent::boot(); $b = \\Closure::bind($fn, $other, Other::class); $b();", []),
])
def test_a_closure_stored_in_a_variable_is_rebound_through_it(
    tmp_path: Path, body: str, expected: list,
):
    child = _child(f"    public function run(): void {{ {body} }}\n")
    assert _calls(tmp_path, {"src/Child.php": child, "src/Base.php": _BASE, "src/Other.php": _OTHER}) == expected


def test_closure_bind_under_an_imported_alias_is_still_a_rebinding(tmp_path: Path):
    child = ("<?php\nnamespace App;\n\nuse Closure as C;\n\nclass Child extends Base\n{\n"
             "    public function run(): void { $b = C::bind(function () { return parent::boot(); }, null, Other::class); }\n}\n")
    assert _calls(tmp_path, {"src/Child.php": child, "src/Base.php": _BASE, "src/Other.php": _OTHER}) == []


@pytest.mark.parametrize(("head", "expected"), [
    # Inside a namespace a bare `Closure` names `App\\Closure`, not PHP's...
    ("", _BOOT),
    ("use Foo\\{Closure};\n", _BOOT),
    ("use function Closure;\n", _BOOT),
    # ...unless the file imports PHP's own.
    ("use Closure;\n", []),
    ("use \\Closure;\n", []),
])
def test_bare_closure_inside_a_namespace(tmp_path: Path, head: str, expected: list):
    child = ("<?php\nnamespace App;\n\n" + head + "\nclass Child extends Base\n{\n"
             "    public function run(): void { $b = Closure::bind(function () { return parent::boot(); }, null, Other::class); }\n}\n")
    assert _calls(tmp_path, {"src/Child.php": child, "src/Base.php": _BASE, "src/Other.php": _OTHER}) == expected


def test_bare_closure_outside_a_namespace_is_php_closure(tmp_path: Path):
    child = ("<?php\n\nclass Child extends Base\n{\n"
             "    public function run(): void { $b = Closure::bind(function () { return parent::boot(); }, null, Other::class); }\n}\n")
    base = "<?php\n\nclass Base\n{\n    public function boot(): void {}\n}\n"
    assert _calls(tmp_path, {"src/Child.php": child, "src/Base.php": base}) == []


def test_a_group_import_alias_is_not_php_closure(tmp_path: Path):
    child = ("<?php\nnamespace App;\n\nuse Foo\\{Closure as Z};\n\nclass Child extends Base\n{\n"
             "    public function run(): void { $b = Z::bind(function () { return parent::boot(); }, null, Other::class); }\n}\n")
    assert _calls(tmp_path, {"src/Child.php": child, "src/Base.php": _BASE, "src/Other.php": _OTHER}) == _BOOT


@pytest.mark.parametrize(("body", "expected"), [
    # The string 'static' as the scope keeps the class, like leaving it out...
    ("$b = (function () { return parent::boot(); })->bindTo($other, 'static');", _BOOT),
    ("$b = \\Closure::bind(fn () => parent::boot(), $other, \"static\");", _BOOT),
    # ...while `$this` still follows the new object...
    ("$b = (fn () => $this->boot())->bindTo($other, 'static');", []),
    # ...and an explicit null clears the class scope.
    ("$b = (function () { return parent::boot(); })->bindTo($other, null);", []),
    ("$b = \\Closure::bind(fn () => parent::boot(), $other, null);", []),
])
def test_the_scope_argument_of_a_rebinding(tmp_path: Path, body: str, expected: list):
    child = _child(f"    public function run(): void {{ {body} }}\n")
    assert _calls(tmp_path, {"src/Child.php": child, "src/Base.php": _BASE, "src/Other.php": _OTHER}) == expected


@pytest.mark.parametrize("body", [
    # Nullsafe calls rebind like plain ones.
    "$fn = fn () => parent::boot(); $b = $fn?->bindTo($o, Other::class); $b();",
    "$fn = fn () => parent::boot(); $fn?->call($o);",
    "$b?->macro('x', fn () => parent::boot());",
    "macro('x', fn () => parent::boot());",
    # The closure reaches a variable some other way than a plain `$v = fn`, or
    # the variable is copied, aliased or captured by reference: not followed,
    # so nothing resolves rather than a possibly wrong edge.
    "$fn = fn () => parent::boot(); $g = $fn; $g->call($o);",
    "$fn = fn () => parent::boot(); $g = &$fn; $g->call($o);",
    "$a = $fn = fn () => parent::boot(); $a->call($o);",
    "$fn = $o ? fn () => parent::boot() : null; $fn->call($o);",
    "$fn = $o ?? fn () => parent::boot(); $fn->call($o);",
    "[$fn] = [fn () => parent::boot()]; $fn->call($o);",
    "$hs = ['a' => fn () => parent::boot()]; foreach ($hs as $h) { $h->call($o); }",
    "$make = function () use (&$fn) { $fn = fn () => parent::boot(); }; $make(); $fn->call($o);",
    "static $fn; $fn = fn () => parent::boot(); $fn->call($o);",
    # Replaced or copied in ways a plain `$fn = ...` check would miss.
    "$fn = fn () => parent::boot(); [$fn] = [$fn->bindTo($o, Other::class)]; $fn();",
    "$fn = fn () => parent::boot(); foreach ([$fn->bindTo($o, Other::class)] as $fn) { $fn(); }",
    "$fn = fn () => parent::boot(); $b = $fn->bindTo($o, Other::class); $c = $fn(...); $b();",
    "$b = ($fn = fn () => parent::boot())->bindTo($o, Other::class); $b();",
    # Named or spread arguments, and `Closure::fromCallable`, are not matched up.
    "$b = \\Closure::bind(newThis: $o, closure: fn () => parent::boot(), newScope: Other::class); $b();",
    "$b = (fn () => parent::boot())->bindTo(newScope: Other::class, newThis: $o); $b();",
    "$args = [$o, Other::class]; $b = (fn () => parent::boot())->bindTo(...$args); $b();",
    "$b = \\Closure::fromCallable(fn () => parent::boot())->bindTo($o, Other::class); $b();",
])
def test_a_closure_whose_path_is_not_followed_resolves_nothing(tmp_path: Path, body: str):
    child = _child(f"    public function run($o): void {{ {body} }}\n")
    assert _calls(tmp_path, {"src/Child.php": child, "src/Base.php": _BASE, "src/Other.php": _OTHER}) == []


@pytest.mark.parametrize(("body", "expected"), [
    # A scope argument naming the closure's own class keeps it, like 'static'.
    ("$b = (fn () => parent::boot())->bindTo($o, self::class); $b();", _BOOT),
    ("$b = \\Closure::bind(fn () => parent::boot(), $o, __CLASS__); $b();", _BOOT),
    ("$b = (fn () => parent::boot())->bindTo(null, Child::class); $b();", _BOOT),
    # A nullsafe `?->bindTo($o)` keeps the class like `->bindTo($o)`.
    ("$fn = fn () => parent::boot(); $b = $fn?->bindTo($o); $b();", _BOOT),
    # `static::class` is the runtime class, which may be a subclass.
    ("$b = (fn () => parent::boot())->bindTo($o, static::class); $b();", []),
    # Comparing or testing the variable neither runs nor hands it on.
    ("$fn = fn () => parent::boot(); if ($fn !== null && !$fn instanceof \\Closure) {} $fn();", _BOOT),
])
def test_scope_arguments_and_harmless_uses(tmp_path: Path, body: str, expected: list):
    child = _child(f"    public function run($o): void {{ {body} }}\n")
    assert _calls(tmp_path, {"src/Child.php": child, "src/Base.php": _BASE, "src/Other.php": _OTHER}) == expected


@pytest.mark.parametrize("file_level", [
    # A route closure at file level shares its node with the method's one, but
    # its calls are not in the method's closure and resolve nothing.
    "$router->get('/x', fn () => $this->other());",
    "$router->get('/x', function () { return (fn () => $this->other())(); });",
])
def test_a_file_level_route_closure_sharing_a_node(tmp_path: Path, file_level: str):
    child = _child("    public function a($r): void { $r->get('/x', fn () => $this->boot()); }\n") + file_level + "\n"
    base = "<?php\nnamespace App;\n\nclass Base\n{\n    public function boot(): void {}\n    public function other(): void {}\n}\n"
    assert _calls(tmp_path, {"src/Child.php": child, "src/Base.php": base}) == [
        ("src/Child.php", "GET /x()", "src/Base.php", ".boot()")]


@pytest.mark.parametrize(("head", "expected"), [
    # In the global braced namespace a bare `Closure` is PHP's, whatever other
    # namespaces the file has...
    ("namespace App { }\nnamespace {\n", []),
    # ...and an import counts only in the namespace it is in.
    ("namespace Lib { use Closure; }\nnamespace App {\n", None),
])
def test_closure_in_braced_namespaces(tmp_path: Path, head: str, expected: list | None):
    child = ("<?php\n" + head + "class Child extends \\App\\Base\n{\n"
             "    public function run(): void { $b = Closure::bind(function () { return parent::boot(); }, null, \\App\\Other::class); $b(); }\n}\n}\n")
    want = _BOOT if expected is None else expected
    assert _calls(tmp_path, {"src/Child.php": child, "src/Base.php": _BASE, "src/Other.php": _OTHER}) == want


def test_another_class_bind_is_not_a_rebinding(tmp_path: Path):
    # Only `Closure::bind` (or an alias of `Closure`) rebinds; `Binder::bind`
    # is an ordinary static method that may hand the closure back unchanged.
    child = _child("    public function run(): void { $b = Binder::bind(function () { return parent::boot(); }, null, Other::class); }\n")
    assert _calls(tmp_path, {"src/Child.php": child, "src/Base.php": _BASE, "src/Other.php": _OTHER}) == _BOOT


def test_closures_in_same_line_methods_of_two_classes(tmp_path: Path):
    # Both methods are `.f()` on line 4, so label and line alone cannot tell the
    # two closures' enclosing methods apart.
    two = ("<?php\nnamespace App;\n\n"
           "class A extends Base { public function f() { return fn () => parent::boot(); } } "
           "class B { public function f() { return fn () => self::helper(); } public static function helper() {} }\n")
    assert _calls(tmp_path, {"src/Two.php": two, "src/Base.php": _BASE}) == [
        ("src/Two.php", "{closure#1}()", "src/Base.php", ".boot()"),
        ("src/Two.php", "{closure#2}()", "src/Two.php", ".helper()"),
    ]


@pytest.mark.parametrize(("methods", "expected"), [
    # Two route closures with one label share a node. In one method they share
    # its context too, and keep the edge...
    ("    public function a($r): void { $r->get('/x', fn () => $this->boot()); $r->get('/x', fn () => $this->boot()); }\n",
     [("src/Child.php", "GET /x()", "src/Base.php", ".boot()")]),
    # ...in two methods, each call takes the context of the closure on its line:
    # the one in the static method has no `$this`, the other links.
    ("    public static function a($r): void { $r->get('/x', fn () => $this->boot()); }\n"
     "    public function b($r): void { $r->get('/x', fn () => $this->boot()); }\n",
     [("src/Child.php", "GET /x()", "src/Base.php", ".boot()")]),
    ("    public function b($r): void { $r->get('/x', fn () => $this->boot()); }\n"
     "    public static function a($r): void { $r->get('/x', fn () => $this->boot()); }\n",
     [("src/Child.php", "GET /x()", "src/Base.php", ".boot()")]),
    # On one line the calls cannot be told apart, and the contexts disagree.
    ("    public static function a($r): void { $r->get('/x', fn () => $this->boot()); }"
     " public function b($r): void { $r->get('/x', fn () => $this->boot()); }\n", []),
])
def test_route_closures_sharing_one_node(tmp_path: Path, methods: str, expected: list):
    assert _calls(tmp_path, {"src/Child.php": _child(methods), "src/Base.php": _BASE}) == expected


def test_a_closure_in_a_trait_resolves_nothing(tmp_path: Path):
    # In a trait, `self::`, `static::` and `$this` name the class using it, which
    # may override the trait's method (Greeter::shout() here), so no closure edge.
    greets = ("<?php\nnamespace App;\n\ntrait Greets\n{\n"
              "    public function viaSelf(): string { return (fn () => self::shout())(); }\n"
              "    public function viaStatic(): string { return (fn () => static::shout())(); }\n"
              "    public function viaParent(): void { (function () { parent::boot(); })(); }\n"
              "    public static function shout(): string { return 'T'; }\n}\n")
    greeter = ("<?php\nnamespace App;\n\nfinal class Greeter extends Base\n{\n    use Greets;\n"
               "    public static function shout(): string { return 'G'; }\n}\n")
    calls = _calls(tmp_path, {"src/Greets.php": greets, "src/Greeter.php": greeter, "src/Base.php": _BASE})
    assert [c for c in calls if c[1].startswith("{closure")] == []


@pytest.mark.parametrize("source", [
    "<?php\nnamespace App;\n\n$top = fn () => self::helper(1);\n",
    "<?php\nnamespace App;\n\nfunction run() { return (fn () => self::helper(1))(); }\n",
])
def test_a_closure_outside_any_class_still_gets_no_edge(tmp_path: Path, source: str):
    assert _calls(tmp_path, {"src/run.php": source, "src/Other.php": _OTHER}) == []


def test_same_named_files_keep_their_closures_apart(tmp_path: Path):
    # Both files mint the same closure, class and method ids, which are then
    # salted by path: each closure must still reach its own class's helper().
    a = _seeder("    public function run(): int { return (fn () => self::helper(1))(); }\n").replace(
        "namespace App;", "namespace App\\A;")
    b = _seeder("    public function run(): int { return (fn () => self::helper(2))(); }\n").replace(
        "namespace App;", "namespace App\\B;")
    assert _calls(tmp_path, {"a/Seeder.php": a, "b/Seeder.php": b}) == [
        ("a/Seeder.php", "{closure#1}()", "a/Seeder.php", ".helper()"),
        ("b/Seeder.php", "{closure#1}()", "b/Seeder.php", ".helper()"),
    ]


def test_a_cached_rebuild_keeps_the_closure_edge(tmp_path: Path):
    seeder = _seeder("    public function run(): int { return (fn () => self::helper(1))(); }\n")
    files = {"src/Seeder.php": seeder}
    cache = tmp_path / "cache"
    first = _calls(tmp_path / "p", files, cache=cache)
    assert first == [("src/Seeder.php", "{closure#1}()", "src/Seeder.php", ".helper()")]
    assert _calls(tmp_path / "p", files, cache=cache) == first
