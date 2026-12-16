"""Calls in Java code that runs when a class is set up belong to the class.

Field initializers (`Log log = LogFactory.getLog(A.class)`), `static { }` and
instance `{ }` blocks, enum constant arguments and interface constants have no
method of their own, and only method and constructor bodies were walked for
calls, so every call in them was lost. They are now credited to the class, the
way a Kotlin property initializer or `init` block is (#2565, #4935), with the
class's fields and their own locals typing member-call receivers.
"""
import pytest

from graphify.extract import extract

pytest.importorskip("tree_sitter_java")

_HELPER = ("package p;\npublic class Helper {\n"
           "  public int make() { return 1; }\n  public int run() { return 1; }\n}\n")
_OTHER = "package p;\npublic class Other {\n  public int run() { return 2; }\n}\n"


def _calls(tmp_path, files):
    paths = []
    for name, code in {"Helper.java": _HELPER, "Other.java": _OTHER, **files}.items():
        path = tmp_path / name
        path.write_text(code, encoding="utf-8")
        paths.append(path)
    result = extract(paths, root=tmp_path, cache_root=tmp_path / "cache", parallel=False)
    node = {n["id"]: n for n in result["nodes"]}

    def where(nid):
        n = node[nid]
        return f'{str(n.get("source_file", "")).replace(chr(92), "/").rsplit("/", 1)[-1]}:{n["label"]}'

    return {(node[e["source"]]["label"], where(e["target"]), e.get("source_location"))
            for e in result["edges"] if e["relation"] == "calls"}


def _pairs(calls):
    return {(src, tgt) for src, tgt, _ in calls}


_SETUP = """package p;
public class A {
  static int fromField() { return 1; }
  static int fromStatic() { return 1; }
  static int fromStaticBlock() { return 1; }
  static int fromInstanceBlock() { return 1; }
  static int fromLambda() { return 1; }
  int field = fromField();
  static int counter = fromStatic();
  static { fromStaticBlock(); }
  { fromInstanceBlock(); }
  Runnable task = () -> fromLambda();
}
"""


@pytest.mark.parametrize("callee, line", [
    ("fromField", 8), ("fromStatic", 9), ("fromStaticBlock", 10),
    ("fromInstanceBlock", 11), ("fromLambda", 12),
])
def test_setup_code_calls_belong_to_the_class(tmp_path, callee, line):
    calls = _calls(tmp_path, {"A.java": _SETUP})
    assert ("A", f"A.java:.{callee}()", f"L{line}") in calls, calls


def test_a_field_typed_receiver_resolves_across_files(tmp_path):
    calls = _calls(tmp_path, {"A.java": (
        "package p;\npublic class A {\n  Helper h = new Helper();\n  int v = h.make();\n}\n")})
    assert ("A", "Helper.java:.make()") in _pairs(calls), calls


def test_an_inherited_field_receiver_resolves(tmp_path):
    calls = _calls(tmp_path, {
        "Base.java": "package p;\npublic class Base {\n  protected Helper inh = new Helper();\n}\n",
        "A.java": "package p;\npublic class A extends Base {\n  int g = inh.make();\n}\n",
    })
    assert ("A", "Helper.java:.make()") in _pairs(calls), calls


def test_a_block_local_shadows_a_field_of_another_type(tmp_path):
    # A local whose type conflicts with a field's is untyped, as in a method
    # (raw calls keep no lexical scope): never the field's type.
    calls = _calls(tmp_path, {"A.java": (
        "package p;\npublic class A {\n  static Helper h = new Helper();\n"
        "  static { Other h = new Other(); h.run(); }\n}\n")})
    assert ("A", "Helper.java:.run()") not in _pairs(calls), calls


def test_a_block_local_types_its_receiver(tmp_path):
    calls = _calls(tmp_path, {"A.java": (
        "package p;\npublic class A {\n  static { Other o = new Other(); o.run(); }\n}\n")})
    assert ("A", "Other.java:.run()") in _pairs(calls), calls


def test_a_lambda_parameter_shadows_a_field(tmp_path):
    calls = _calls(tmp_path, {"A.java": (
        "package p;\nimport java.util.function.Function;\npublic class A {\n"
        "  Helper h = new Helper();\n  Function<Other, Integer> f = h -> h.run();\n}\n")})
    assert ("A", "Helper.java:.run()") not in _pairs(calls), calls


def test_an_untyped_receiver_does_not_bind_to_a_same_named_method(tmp_path):
    calls = _calls(tmp_path, {"A.java": (
        "package p;\nimport java.util.List;\npublic class A {\n"
        "  int size() { return 0; }\n  List<String> xs = List.of(\"a\");\n  int n = xs.size();\n}\n")})
    assert ("A", "A.java:.size()") not in _pairs(calls), calls


def test_a_nested_class_initializer_belongs_to_the_nested_class(tmp_path):
    calls = _calls(tmp_path, {"A.java": (
        "package p;\npublic class A {\n  static int load() { return 1; }\n"
        "  static class N { int z = load(); }\n}\n")})
    pairs = _pairs(calls)
    assert ("N", "A.java:.load()") in pairs, calls
    assert ("A", "A.java:.load()") not in pairs, calls


def test_enum_constant_arguments_belong_to_the_enum(tmp_path):
    calls = _calls(tmp_path, {"E.java": (
        "package p;\npublic enum E {\n  RED(load()), BLUE(load()) { int m() { return 0; } };\n"
        "  static int load() { return 1; }\n  E(int v) {}\n}\n")})
    assert ("E", "E.java:.load()") in _pairs(calls), calls


def test_an_interface_constant_belongs_to_the_interface(tmp_path):
    calls = _calls(tmp_path, {"I.java": (
        "package p;\npublic interface I {\n  static int load() { return 1; }\n  int X = load();\n}\n")})
    assert ("I", "I.java:.load()") in _pairs(calls), calls


def test_a_block_local_is_not_an_inherited_field(tmp_path):
    # `inh` is an untyped lambda parameter bound in the block; it must not be
    # read as the field `Base` declares, which would bind `run()` to `Helper`.
    calls = _calls(tmp_path, {
        "Base.java": "package p;\npublic class Base {\n  protected Helper inh = new Helper();\n}\n",
        "A.java": ("package p;\nimport java.util.List;\npublic class A extends Base {\n"
                   "  static { List.of(new Other()).forEach(inh -> inh.run()); }\n}\n"),
    })
    assert ("A", "Helper.java:.run()") not in _pairs(calls), calls


def test_a_class_declared_in_a_block_keeps_its_methods(tmp_path):
    # gson's JsonReader installs an anonymous class from a static block. The
    # block is walked for its own calls, but its anonymous class's method is
    # still a node with its own calls, not the outer class's.
    calls = _calls(tmp_path, {"A.java": (
        "package p;\npublic class A {\n  static Runnable hook;\n  static int setUp() { return 1; }\n"
        "  static {\n    setUp();\n    hook = new Runnable() {\n"
        "      public void run() { new Helper().make(); }\n    };\n  }\n}\n")})
    pairs = _pairs(calls)
    assert ("A", "A.java:.setUp()") in pairs, calls
    assert ("run()", "Helper.java:.make()") in pairs, calls
    assert ("A", "Helper.java:.make()") not in pairs, calls


def test_an_anonymous_class_body_is_not_counted_twice(tmp_path):
    # The method that creates the object already walks its body, as on v8.
    calls = _calls(tmp_path, {"A.java": (
        "package p;\nimport java.util.HashMap;\npublic class A {\n"
        "  static int other() { return 1; }\n  void meth() {\n"
        "    new HashMap<String, Integer>() {{ put(\"b\", other()); }};\n"
        "    new Runnable() { int z = other(); public void run() {} };\n  }\n}\n")})
    pairs = _pairs(calls)
    assert (".meth()", "A.java:.other()") in pairs, calls
    assert {src for src, tgt in pairs if tgt == "A.java:.other()"} == {".meth()"}, calls


_BASE = "package p;\npublic class Base {\n  protected Helper inh = new Helper();\n}\n"


def test_one_initializers_local_does_not_hide_an_inherited_field_in_another(tmp_path):
    calls = _calls(tmp_path, {"Base.java": _BASE, "A.java": (
        "package p;\npublic class A extends Base {\n"
        "  static { Other inh = new Other(); inh.run(); }\n  int g = inh.make();\n}\n")})
    pairs = _pairs(calls)
    assert ("A", "Helper.java:.make()") in pairs, calls
    assert ("A", "Other.java:.run()") in pairs, calls
    assert ("A", "Helper.java:.run()") not in pairs, calls


@pytest.mark.parametrize("scope", [
    "  int g = use(new Sink() { public void on(Other inh) {} }, inh.make());\n",
    "  int m() { return use(new Sink() { public void on(Other inh) {} }, inh.make()); }\n",
])
def test_a_nested_methods_parameter_does_not_hide_an_inherited_field(tmp_path, scope):
    calls = _calls(tmp_path, {
        "Base.java": _BASE,
        "Sink.java": "package p;\npublic interface Sink {\n  void on(Other o);\n}\n",
        "A.java": ("package p;\npublic class A extends Base {\n"
                   "  static int use(Sink s, int v) { return v; }\n" + scope + "}\n"),
    })
    assert any(tgt == "Helper.java:.make()" for _, tgt in _pairs(calls)), calls


@pytest.mark.parametrize("scope", [
    "  Sink s = new Sink() { public void on(Other inh) { inh.run(); } };\n",
    "  void m() { new Sink() { public void on(Other inh) { inh.run(); } }; }\n",
    "  void m() { class L { void on(Other inh) { inh.run(); } } }\n",
    "  static { new Sink() { public void on(Other inh) { inh.run(); } }; }\n",
])
def test_a_nested_methods_own_parameter_is_never_the_inherited_field(tmp_path, scope):
    calls = _calls(tmp_path, {
        "Base.java": _BASE,
        "Sink.java": "package p;\npublic interface Sink {\n  void on(Other o);\n}\n",
        "A.java": "package p;\npublic class A extends Base {\n" + scope + "}\n",
    })
    assert all(tgt != "Helper.java:.run()" for _, tgt in _pairs(calls)), calls


@pytest.mark.parametrize("scope", [
    "  void m() { record R(int x) { R { Other inh = new Other(); inh.run(); } } }\n",
    "  static { record R(int x) { R { Other inh = new Other(); inh.run(); } } }\n",
])
def test_a_compact_constructor_walked_in_place_keeps_its_locals(tmp_path, scope):
    # walk_calls walks a local record's compact constructor as part of the code
    # around it, so its locals stay names of that scope, never the field.
    calls = _calls(tmp_path, {"Base.java": _BASE, "A.java": (
        "package p;\npublic class A extends Base {\n" + scope + "}\n")})
    assert all(tgt != "Helper.java:.run()" for _, tgt in _pairs(calls)), calls


_USE = ("  static int use(Object o, int v) { return v; }\n"
        "  static int use(java.util.function.IntUnaryOperator f, int v) { return v; }\n")


@pytest.mark.parametrize("scope", [
    # A field of a nested anonymous class is in scope only in its body.
    "  int g = use(new Object() { Other inh = new Other(); }, inh.make());\n",
    "  int m() { return use(new Object() { Other inh = new Other(); }, inh.make()); }\n",
    # A lambda parameter is in scope only in its lambda.
    "  int g = use(inh -> inh, inh.make());\n",
    "  int m() { return use(inh -> inh, inh.make()); }\n",
])
def test_a_name_scoped_to_a_subtree_does_not_hide_an_inherited_field_outside_it(tmp_path, scope):
    calls = _calls(tmp_path, {"Base.java": _BASE, "A.java": (
        "package p;\npublic class A extends Base {\n" + _USE + scope + "}\n")})
    assert any(tgt == "Helper.java:.make()" for _, tgt in _pairs(calls)), calls


@pytest.mark.parametrize("scope", [
    "  Object o = new Object() { Other inh = new Other(); { inh.run(); } };\n",
    "  void m() { new Object() { Other inh = new Other(); { inh.run(); } }; }\n",
    "  void m() { java.util.List.of(new Other()).forEach(inh -> inh.run()); }\n",
    "  Runnable r = () -> java.util.List.of(new Other()).forEach(inh -> inh.run());\n",
])
def test_a_name_scoped_to_a_subtree_still_shadows_the_field_inside_it(tmp_path, scope):
    calls = _calls(tmp_path, {"Base.java": _BASE, "A.java": (
        "package p;\npublic class A extends Base {\n" + scope + "}\n")})
    assert all(tgt != "Helper.java:.run()" for _, tgt in _pairs(calls)), calls


@pytest.mark.parametrize("scope", [
    "  void m() { enum L { A; Other inh = new Other(); int g = inh.run(); } }\n",
    "  void m() { enum L { A; Other inh = new Other(); { inh.run(); } } }\n",
    "  void m() { interface I { Other inh = new Other(); int g = inh.run(); } }\n",
    "  static { interface I { Other inh = new Other(); int g = inh.run(); } }\n",
])
def test_a_local_enum_or_interface_field_still_shadows_the_inherited_field(tmp_path, scope):
    calls = _calls(tmp_path, {"Base.java": _BASE, "A.java": (
        "package p;\npublic class A extends Base {\n" + scope + "}\n")})
    assert all(tgt != "Helper.java:.run()" for _, tgt in _pairs(calls)), calls
