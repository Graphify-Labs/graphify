"""Calls in TS/JS class field initializers and static blocks belong to the class.

`client = Factory.build()` and `static { init(); }` run when the class or an
instance is set up, but only method and function bodies were walked for calls,
so every call there was lost. They are now credited to the class, as a Java
field initializer's are (#6132). A field whose value is a function
(`h = () => f()`) is still a method of its own.
"""
import pytest

from graphify.extract import extract

_LIB = """export class Factory {
  static build(): Client { return new Client(); }
  static next(): number { return 1; }
  static f(i: number): number { return i; }
}
export class Client { run(): number { return 1; } }
export class Base { load(): number { return 1; } static sload(): number { return 1; } }
export function helper(): number { return 1; }
"""
_IMPORT = "import { Factory, Client, Base, helper } from './lib';\n"


def _calls(tmp_path, source, ext="ts"):
    """``{(caller, target)}`` for use.<ext>, a method written ``Class.method``."""
    lib, use = tmp_path / f"lib.{ext}", tmp_path / f"use.{ext}"
    text = _LIB
    if ext == "js":
        for annotation in (": Client", ": number", "(i: number)"):
            text = text.replace(annotation, "(i)" if annotation.startswith("(") else "")
    lib.write_text(text, encoding="utf-8")
    use.write_text(source, encoding="utf-8")
    result = extract([lib, use], root=tmp_path, cache_root=tmp_path / "cache", parallel=False)
    label = {n["id"]: n["label"] for n in result["nodes"]}
    owner = {e["target"]: label[e["source"]] for e in result["edges"] if e["relation"] == "method"}

    def name(nid):
        return owner.get(nid, "") + label[nid].removesuffix("()")

    return {(name(e["source"]), name(e["target"])) for e in result["edges"]
            if e["relation"] == "calls" and str(e.get("source_file", "")).endswith(f"use.{ext}")}


@pytest.mark.parametrize("ext", ["ts", "js"])
@pytest.mark.parametrize("member, target", [
    ("client = Factory.build();", "Factory.build"),
    ("static count = Factory.next();", "Factory.next"),
    ("#secret = Factory.next();", "Factory.next"),
    ("static { Factory.build(); }", "Factory.build"),
    ("state = { v: helper() };", "helper"),
    ("xs = [1].map(i => Factory.f(i));", "Factory.f"),
    ("t = setTimeout(function () { Factory.next(); });", "Factory.next"),
    ("c = new Client();", "Client"),
    ("a = Factory?.build?.();", "Factory.build"),
])
def test_initializer_call_is_credited_to_the_class(tmp_path, ext, member, target):
    calls = _calls(tmp_path, _IMPORT + f"export class S {{ {member} }}\n", ext)
    assert ("S", target) in calls


@pytest.mark.parametrize("ext", ["ts", "js"])
def test_function_valued_field_stays_a_method(tmp_path, ext):
    calls = _calls(tmp_path, _IMPORT + "export class S { h = () => Factory.next(); }\n", ext)
    assert calls == {("S.h", "Factory.next")}


def test_typescript_only_members(tmp_path):
    calls = _calls(tmp_path, _IMPORT + """export abstract class S {
  declare d: number;
  abstract x: number;
  private readonly a: number = helper();
  accessor b = Factory.next();
}
""")
    assert calls == {("S", "helper"), ("S", "Factory.next")}


@pytest.mark.parametrize("ext", ["ts", "js"])
def test_this_call_names_the_class_own_method(tmp_path, ext):
    # T.load is declared last in the file; `this` is S.
    calls = _calls(tmp_path, """export class S {
  a = this.load();
  static { this.make(); }
  load() { return 1; }
  static make() { return 1; }
}
export class T { load() { return 2; } static make() { return 2; } }
""", ext)
    assert calls == {("S", "S.load"), ("S", "S.make")}


@pytest.mark.parametrize("ext", ["ts", "js"])
def test_this_call_to_an_inherited_method(tmp_path, ext):
    calls = _calls(tmp_path, _IMPORT + """export class S extends Base {
  a = this.load();
  static { this.sload(); }
}
export class T { load() { return 2; } }
""", ext)
    assert calls == {("S", "Base.load"), ("S", "Base.sload")}


@pytest.mark.parametrize("ext", ["ts", "js"])
def test_static_initializer_reaches_only_static_methods(tmp_path, ext):
    # In a static field or block `this` and `super` are the classes, which
    # carry the static methods; an instance field reaches instance methods.
    calls = _calls(tmp_path, _IMPORT + """export class S extends Base {
  static a = this.run();
  static { this.run(); super.load(); this.sload(); }
  b = this.make();
  c = super.sload();
  run() { return 1; }
  static make() { return 1; }
  sload() { return 2; }
}
""", ext)
    assert calls == {("S", "Base.sload")}


@pytest.mark.parametrize("ext", ["ts", "js"])
def test_function_valued_static_field_is_a_static_method(tmp_path, ext):
    calls = _calls(tmp_path, """export class S {
  static f = () => 1;
  g = () => 2;
  static { this.f(); this.g(); }
}
export class U {
  static f = () => 1;
  g = () => 2;
  a = this.f();
  b = this.g();
}
""", ext)
    assert calls == {("S", "S.f"), ("U", "U.g")}


@pytest.mark.parametrize("ext", ["ts", "js"])
@pytest.mark.parametrize("members", [
    "load() { return 1; } static load = () => 2;",
    "static load = () => 2; load() { return 1; }",
    "static load() { return 2; } load() { return 1; }",
    "load = () => 1; static load() { return 2; }",
])
def test_same_named_static_and_instance_members_are_both_reachable(tmp_path, ext, members):
    # The two share one node; neither the instance field nor the static
    # block may lose it to the other's staticness.
    calls = _calls(tmp_path, f"""export class S {{ {members} a = this.load(); }}
export class U {{ {members} static {{ this.load(); }} }}
""", ext)
    assert calls == {("S", "S.load"), ("U", "U.load")}


@pytest.mark.parametrize("ext", ["ts", "js"])
def test_same_named_static_and_instance_members_of_a_base_class(tmp_path, ext):
    lib, use = tmp_path / f"base.{ext}", tmp_path / f"use.{ext}"
    lib.write_text("export class Base { load() { return 1; } static load = () => 2; }\n", encoding="utf-8")
    use.write_text("""import { Base } from './base';
export class S extends Base { a = this.load(); }
export class U extends Base { static { this.load(); } }
""", encoding="utf-8")
    result = extract([lib, use], root=tmp_path, cache_root=tmp_path / "cache", parallel=False)
    label = {n["id"]: n["label"] for n in result["nodes"]}
    calls = {(label[e["source"]], label[e["target"]]) for e in result["edges"] if e["relation"] == "calls"}
    assert calls == {("S", ".load()"), ("U", ".load()")}


@pytest.mark.parametrize("ext", ["ts", "js"])
def test_an_id_shared_with_another_class_member_keeps_its_staticness(tmp_path, ext):
    # `S_a.b` and `S.a_b` map to one id; S's static member must not make
    # S_a's instance method reachable from a static block.
    calls = _calls(tmp_path, """export class S_a { b() { return 1; } static { this.b(); } }
export class S { static a_b() { return 2; } }
""", ext)
    assert calls == set()


def test_this_field_receiver_is_typed(tmp_path):
    # U, declared later, holds a same-named field of another type.
    calls = _calls(tmp_path, _IMPORT + """export class S {
  constructor(private c: Client) {}
  r = this.c.run();
}
export class U { constructor(private c: Factory) {} }
""")
    assert calls == {("S", "Client.run")}


@pytest.mark.parametrize("ext", ["ts", "js"])
def test_own_static_method_named_by_the_class(tmp_path, ext):
    calls = _calls(tmp_path, """export class F { static make() { return 1; } }
export class S {
  static instance = S.make();
  static make() { return 1; }
}
""", ext)
    assert calls == {("S", "S.make")}


@pytest.mark.parametrize("ext", ["ts", "js"])
def test_bare_call_never_names_a_method(tmp_path, ext):
    # `load()` is not `this.load()`; T.load, declared last, must not answer.
    calls = _calls(tmp_path, """export class S {
  a = load();
  static { load(); }
  load() { return 1; }
}
export class T { load() { return 2; } }
""", ext)
    assert calls == set()


@pytest.mark.parametrize("ext", ["ts", "js"])
def test_this_in_a_class_written_inside_a_field_is_not_the_outer_class(tmp_path, ext):
    calls = _calls(tmp_path, """export class S {
  b = class { y = this.load(); };
  c = class Inner { static { this.load(); } };
  load() { return 1; }
}
""", ext)
    assert ("S", "S.load") not in calls


@pytest.mark.parametrize("ext", ["ts", "js"])
def test_arrow_field_method_this_call_reaches_an_inherited_method(tmp_path, ext):
    calls = _calls(tmp_path, _IMPORT + """export class S extends Base {
  h = () => this.load();
  static sh = () => this.sload();
}
""", ext)
    assert calls == {("S.h", "Base.load"), ("S.sh", "Base.sload")}


@pytest.mark.parametrize("ext", ["ts", "js"])
def test_this_in_a_nested_function_or_object_is_not_the_class(tmp_path, ext):
    calls = _calls(tmp_path, """export class S {
  a = [1].map(function () { return this.load(); });
  b = { f() { return this.load(); } };
  c = [1].map(() => this.size());
  load() { return 1; }
  size() { return 1; }
}
""", ext)
    # An arrow function keeps the class's `this`; a function or method does not.
    assert {target for caller, target in calls if caller == "S"} == {"S.size"}


@pytest.mark.parametrize("ext", ["ts", "js"])
def test_unimported_name_is_not_bound(tmp_path, ext):
    calls = _calls(tmp_path, "export class S { a = Factory.build(); b = helper(); }\n", ext)
    assert calls == set()


@pytest.mark.parametrize("ext", ["ts", "js"])
def test_values_without_calls_add_nothing(tmp_path, ext):
    assert _calls(tmp_path, _IMPORT + "export class S { a = 1; b = 'x'; c; static d = [1, 2]; }\n",
                  ext) == set()
