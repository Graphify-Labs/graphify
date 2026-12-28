"""Calls in C# field, property and event initializers belong to the type.

`private readonly Client _c = Factory.Build();` runs when the type or an
instance is set up, but only method, constructor and accessor bodies were
walked for calls, so every call in an initializer was lost. They are now
credited to the type, as a Java field initializer's are (#6132) and a Kotlin
property initializer's (#2565).
"""
import pytest

from graphify.build import build_from_json
from graphify.extract import extract

pytest.importorskip("tree_sitter_c_sharp")

_HELPER = """namespace App;
public class Helper {
  public Helper() { }
  public Helper(int n) { }
  public int Run() { return 1; }
  public static Helper Make() { return null; }
  public static T Get<T>() { return default; }
}
public class Other { public int Run() { return 2; } }
"""


def _extract(tmp_path, source, others=None):
    paths = []
    files = {"Helper.cs": _HELPER, "Use.cs": source, **(others or {})}
    for name, code in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        code = code if name == "Helper.cs" else "namespace App;\n" + code
        path.write_text(code, encoding="utf-8")
        paths.append(path)
    return extract(paths, root=tmp_path, cache_root=tmp_path / "cache", parallel=False)


def _calls(tmp_path, source, others=None):
    """``{(caller, target)}`` for Use.cs, a method written ``Type.Method``."""
    result = _extract(tmp_path, source, others)
    label = {n["id"]: n["label"] for n in result["nodes"]}
    owner = {e["target"]: label[e["source"]] for e in result["edges"] if e["relation"] == "method"}

    def name(nid):
        return owner.get(nid, "") + label[nid].removesuffix("()")

    return {(name(e["source"]), name(e["target"])) for e in result["edges"]
            if e["relation"] == "calls" and str(e.get("source_file", "")).endswith("Use.cs")}


@pytest.mark.parametrize("member", [
    "Helper f = Helper.Make();",
    "private static readonly Helper F = Helper.Make();",
    "Helper a, b = /* why */ Helper.Make();",
    "public Helper P { get; set; } = Helper.Make();",
    "public static Helper P { get; } = Helper.Make();",
    "event System.Action E = () => Helper.Make();",
    "System.Func<Helper> f = () => { return Helper.Make(); };",
    "System.Lazy<Helper> f = new System.Lazy<Helper>(() => Helper.Make());",
    "Helper[] f = { Helper.Make() };",
    "Box f = new(Helper.Make());",
])
@pytest.mark.parametrize("kind", ["class", "struct", "record"])
def test_initializer_call_is_credited_to_the_type(tmp_path, kind, member):
    calls = _calls(tmp_path, f"public {kind} C {{ {member} }}\npublic class Box {{ }}\n")
    assert ("C", "Helper.Make") in calls


def test_static_interface_field(tmp_path):
    assert _calls(tmp_path, "interface I { static Helper F = Helper.Make(); }") == {
        ("I", "Helper.Make")}


def test_each_declarator_is_walked(tmp_path):
    calls = _calls(tmp_path, """class C {
  static int F() { return 1; }
  static int G() { return 1; }
  int a = F(), b, c = G();
}""")
    assert calls == {("C", "C.F"), ("C", "C.G")}


def test_new_links_the_type_and_the_matching_constructor(tmp_path):
    result = _extract(tmp_path, "class C { Helper h = new Helper(3); }")
    node = {n["id"]: n for n in result["nodes"]}
    targets = [node[e["target"]] for e in result["edges"]
               if e["relation"] == "calls" and node[e["source"]]["label"] == "C"]
    assert {(t["label"], (t.get("metadata") or {}).get("arity")) for t in targets} == {
        ("Helper", None), (".Helper()", 1)}


def test_type_parameter_field_is_walked(tmp_path):
    calls = _calls(tmp_path, "class C<T> { static T Mk() { return default; } T t = Mk(); }")
    assert {target.rsplit(".", 1)[-1] for _, target in calls} == {"Mk"}


def test_unqualified_call_prefers_the_types_own_method(tmp_path):
    # `Load` is declared by three types: own, inherited and enclosing win over
    # the last one in the file.
    calls = _calls(tmp_path, """class Own { static int Load() { return 1; } int a = Load(); }
class Outer { static int Open() { return 1; } class Inner { int a = Open(); } }
class Parent { protected static int Init() { return 1; } }
class Child : Parent { int a = Init(); }
class Last {
  static int Load() { return 1; }
  static int Open() { return 1; }
  static int Init() { return 1; }
}""")
    assert calls == {("Own", "Own.Load"), ("Inner", "Outer.Open"), ("Child", "Parent.Init")}


def test_receivers_are_typed_by_fields_and_primary_parameters(tmp_path):
    calls = _calls(tmp_path, """class A { static Helper h; int a = h.Run(); }
class B(Other o) { int b = o.Run(); }""")
    assert calls == {("A", "Helper.Run"), ("B", "Other.Run")}


def test_lambda_local_is_typed(tmp_path):
    calls = _calls(tmp_path, """class C {
  System.Func<int> f = () => { var o = new Other(); return o.Run(); };
}""")
    assert ("C", "Other.Run") in calls


@pytest.mark.parametrize("value", [
    "x => x.Run()",
    "(x) => x.Run()",
    "(Other x) => x.Run()",
    "delegate(Other x) { return x.Run(); }",
])
def test_lambda_parameter_is_not_the_field_it_hides(tmp_path, value):
    # `x` is the parameter, so Helper.Run is never the target.
    calls = _calls(tmp_path, f"class C {{ static Helper x; System.Func<Other, int> f = {value}; }}")
    assert ("C", "Helper.Run") not in calls


def test_delegate_parameter_hides_a_field_only_inside_the_delegate(tmp_path):
    calls = _calls(tmp_path, """class C {
  static Helper x;
  void In() { System.Func<Other, int> f = delegate(Other x) { return x.Run(); }; }
  void Out() { x.Run(); System.Action<Other> f = delegate(Other x) { }; }
}""")
    assert calls == {("C.In", "Other.Run"), ("C.Out", "Helper.Run")}


@pytest.mark.parametrize("body", [
    "delegate(Other x) { this.x.Run(); }",
    "delegate(int x) { this.x.Run(); }",
    "delegate(Other[] xs) { foreach (var o in this.xs) o.Run(); }",
])
def test_this_field_is_not_the_delegate_parameter_of_that_name(tmp_path, body):
    calls = _calls(tmp_path, f"""class C {{
  Helper x; Helper[] xs;
  void M() {{ object f = {body}; }}
}}""")
    assert calls == {("C.M", "Helper.Run")}


@pytest.mark.parametrize("member", [
    "C(Helper x) { this.x.Run(); }",
    "C(Other x) { this.x.Run(); }",
    "C() { object f = delegate(Other x) { this.x.Run(); }; }",
])
def test_this_field_declared_in_another_file(tmp_path, member):
    calls = _calls(tmp_path, f"class C : Base {{ {member} }}",
                   {"Base.cs": "class Base { protected Helper x; }"})
    assert calls == {("C.C", "Helper.Run")}


@pytest.mark.parametrize("member", [
    "int a = Q() is Other x ? this.x.Run() : 0;",
    "int M() => Q() is Other x ? this.x.Run() : 0;",
    "void M(Other x) { this.x.Run(); }",
    "void M() { var x = new Other(); this.x.Run(); }",
])
def test_this_field_is_typed_when_a_same_named_binding_drops_the_name(tmp_path, member):
    calls = _calls(tmp_path, f"class C {{ Helper x; {member} }}")
    assert ("Helper.Run" in {target for _, target in calls}) and (
        "Other.Run" not in {target for _, target in calls})


@pytest.mark.parametrize("member", [
    "int P { get { var svc = new Other(); return svc.Run(); } }",
    "int this[int i] { get { Other svc = null; return svc.Run(); } }",
    "int P { set { System.Func<Other, int> f = svc => svc.Run(); } }",
])
def test_accessor_local_is_not_the_field_of_that_name(tmp_path, member):
    calls = _calls(tmp_path, f"class C {{ Helper svc; {member} }}")
    assert ("Helper.Run" not in {target for _, target in calls})


def test_expression_bodied_property_binds_its_own_pattern(tmp_path):
    # The pattern `v` hides the field: Other.Run, or no edge, never Helper.Run.
    calls = _calls(tmp_path, "class C { Helper v; int P => Q() is Other v ? v.Run() : 0; }")
    assert ("P", "Helper.Run") not in calls


def test_initializer_lambda_local_does_not_hide_the_field_in_an_accessor(tmp_path):
    calls = _calls(tmp_path, """class C {
  Helper v;
  public int P { get => v.Run(); set { } } = L(() => { Other v = null; return v.Run(); });
}""")
    assert calls == {("P", "Helper.Run"), ("C", "Other.Run")}


@pytest.mark.parametrize("neighbour", ["Invoice", "Unrelated"])
@pytest.mark.parametrize("overload", ["", "static int Load(int n) => n; "])
def test_partial_type_calls_its_own_method_in_the_other_file(tmp_path, overload, neighbour):
    # `Load` is Cart's own, in its other file, not the nearer Invoice.Load.
    calls = _calls(tmp_path, "partial class Unused { }", {
        "Orders/Use.cs": "partial class Cart { int n = Load(); }",
        "Orders/Invoice.cs": f"class {neighbour} {{ public static int "
                             f"{'Load' if neighbour == 'Invoice' else 'Other'}() => 1; }}",
        "Generated/Cart.g.cs": "partial class Cart { static int Load() => 1; " + overload + "}",
    })
    assert calls == {("Cart", "Cart.Load")}


def test_overloads_with_optional_parameters_stay_in_the_type(tmp_path):
    calls = _calls(tmp_path, "partial class Unused { }", {
        "Orders/Use.cs": "partial class Cart { int n = Load(); }",
        "Orders/Invoice.cs": "class Invoice { public static int Load() => 1; }",
        "Generated/Cart.g.cs": "partial class Cart { static int Load(int a = 1) => a; "
                               "static int Load(int a = 1, int b = 2) => b; }",
    })
    assert calls == {("Cart", "Cart.Load")}


@pytest.mark.parametrize("lam", [
    "x => x.Run()",
    "(x) => x.Run()",
    "(Other x) => x.Run()",
    "delegate(Other x) { return x.Run(); }",
    "() => { Other x = null; return x.Run(); }",
])
def test_lambda_binding_does_not_hide_the_field_outside_the_lambda(tmp_path, lam):
    calls = _calls(tmp_path, f"class C {{ static Helper x; object f = T.Of({lam}, x.Run()); }}")
    if "Other" in lam:
        assert calls == {("C", "Helper.Run"), ("C", "Other.Run")}
    else:
        # An untyped parameter types nothing, and still hides the field.
        assert calls == {("C", "Helper.Run")}


@pytest.mark.parametrize("value", [
    "Q() switch { Other x => 1, _ => x.Run() }",
    "L(() => { switch (Q()) { case Other x: return 1; default: return x.Run(); } })",
    "L(() => { while (Q() is Other x) { } return x.Run(); })",
])
def test_pattern_variable_is_not_the_field_outside_its_branch(tmp_path, value):
    # The last `x` is the field: Helper.Run or no edge, never Other.Run.
    calls = _calls(tmp_path, f"class C {{ static Helper x; int a = {value}; }}")
    assert ("C", "Other.Run") not in calls


def test_lambda_parameter_does_not_hide_the_field_in_the_rest_of_a_method(tmp_path):
    calls = _calls(tmp_path, """class C {
  Helper x;
  void Typed() { x.Run(); System.Func<Other, int> f = (Other x) => x.Run(); }
  void Untyped() { x.Run(); System.Func<Other, int> f = (x) => x.Run(); }
}""")
    assert calls == {("C.Typed", "Helper.Run"), ("C.Typed", "Other.Run"),
                     ("C.Untyped", "Helper.Run")}


def test_accessor_and_constructor_calls_keep_their_own_caller(tmp_path):
    calls = _calls(tmp_path, """class C {
  public Helper Q => Helper.Make();
  public Helper R { get { return Helper.Make(); } }
  public C() { Helper.Make(); }
}""")
    assert calls == {("Q", "Helper.Make"), ("R", "Helper.Make"), ("C.C", "Helper.Make")}


def test_values_without_calls_add_nothing(tmp_path):
    assert _calls(tmp_path, """class C {
  const int K = 3; string s = nameof(Helper); int[] z = { 1, 2 }; int u; Helper n = null;
}""") == set()


def test_built_graph_keeps_the_method_edge_to_the_types_own_method(tmp_path):
    result = _extract(tmp_path, "class C { static int F() { return 1; } int a = F(); }")
    graph = build_from_json(result, directed=True)
    label = {n["id"]: n["label"] for n in result["nodes"]}
    assert [d["relation"] for u, v, d in graph.edges(data=True)
            if (label[u], label[v]) == ("C", ".F()")] == ["method"]
