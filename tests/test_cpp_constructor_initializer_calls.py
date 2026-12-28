"""Calls in a C++ constructor's member-initializer list belong to the constructor.

tree-sitter-cpp puts the list (`S() : v(make()) {}`) beside the function body,
not inside it, and graphify walked only the body for calls, so every call in
the list was lost. A constructor written as a function-try-block
(`S::S() try : v(make()) {} catch (...) {}`) lost all of its calls: with no
return type, its `try` statement is not on the `body` field at all.
"""
import pytest

from graphify.extract import extract

pytest.importorskip("tree_sitter_cpp")


def _calls(tmp_path, files):
    paths = []
    for name, code in files.items():
        path = tmp_path / name
        path.write_text(code, encoding="utf-8")
        paths.append(path)
    result = extract(paths, root=tmp_path, cache_root=tmp_path / "cache", parallel=False)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    return {(labels[e["source"]], labels[e["target"]], e.get("source_location"))
            for e in result["edges"] if e["relation"] == "calls"}


_FREE = "".join(f"int {name}() {{ return 0; }}\n" for name in (
    "f_base", "f_field", "f_body", "f_deleg", "f_brace", "f_lambda", "f_out", "f_tmpl",
    "f_try", "f_handler"))


@pytest.mark.parametrize("code, expected", [
    # Arguments of a base, a member and a brace initializer; the body still counts.
    ("struct Base { Base(int) {} };\n"
     "struct A : Base { A() : Base(f_base()), v(f_field()) { f_body(); } int v; };\n",
     {(".A()", "f_base()"), (".A()", "f_field()"), (".A()", "f_body()")}),
    ("struct B { B(int); B() : B(f_deleg()) {} };\n", {(".B()", "f_deleg()")}),
    ("struct C { C() : w{f_brace()} {} int w; };\n", {(".C()", "f_brace()")}),
    ("struct F { F() : v([] { return f_lambda(); }()) {} int v; };\n", {(".F()", "f_lambda()")}),
    # Defined outside the class, and a member of a class template.
    ("struct G { G(); int v; };\nG::G() : v(f_out()) {}\n", {("G::G()", "f_out()")}),
    ("template <class U> struct Box { Box(); int q; };\n"
     "template <class U> Box<U>::Box() : q(f_tmpl()) {}\n", {("Box<U>::Box()", "f_tmpl()")}),
    # A function-try-block: the list, the body and the handler.
    ("struct H { H(); int v; };\n"
     "H::H() try : v(f_try()) {} catch (...) { f_handler(); }\n",
     {("H::H()", "f_try()"), ("H::H()", "f_handler()")}),
])
def test_initializer_list_calls_belong_to_the_constructor(tmp_path, code, expected):
    pairs = {(src, tgt) for src, tgt, _ in _calls(tmp_path, {"a.cpp": _FREE + code})}
    assert expected <= pairs, pairs


def test_an_initializer_call_keeps_its_own_line(tmp_path):
    code = _FREE + "struct G { G(); int v; };\nG::G()\n    : v(f_out())\n{}\n"
    calls = _calls(tmp_path, {"a.cpp": code})
    line = code.splitlines().index("    : v(f_out())") + 1
    assert ("G::G()", "f_out()", f"L{line}") in calls, calls


def test_a_member_call_on_a_constructor_parameter_resolves_across_files(tmp_path):
    calls = _calls(tmp_path, {
        "helper.hpp": "class Helper { public: int make(); };\n",
        "a.cpp": '#include "helper.hpp"\nstruct D { D(Helper& h) : v(h.make()) {} int v; };\n',
    })
    assert (".D()", ".make()") in {(src, tgt) for src, tgt, _ in calls}, calls


def test_a_member_function_called_in_the_list_resolves_to_the_class(tmp_path):
    calls = _calls(tmp_path, {"a.cpp": "struct E { E() : v(own()) {} int own(); int v; };\n"})
    assert (".E()", ".own()") in {(src, tgt) for src, tgt, _ in calls}, calls


def test_a_callable_parameter_called_in_the_list_is_not_the_global_function(tmp_path):
    calls = _calls(tmp_path, {"a.cpp": (
        "#include <functional>\nint make() { return 1; }\n"
        "struct P { P(std::function<int()> make) : v(make()) {} int v; };\n")})
    assert not {c for c in calls if c[0] == ".P()"}, calls


def test_a_member_named_like_a_function_is_not_a_call(tmp_path):
    calls = _calls(tmp_path, {"a.cpp": "int v() { return 1; }\nstruct S { S() : v(2) {} int v; };\n"})
    assert not {c for c in calls if c[0] == ".S()"}, calls


def test_the_body_keeps_its_own_local_callables(tmp_path):
    # The list is walked on its own, not as a second body: a body local that
    # shadows a global function must still hide it from the body's call.
    calls = _calls(tmp_path, {"a.cpp": _FREE + (
        "int make() { return 1; }\n"
        "struct S { S() : v(f_field()) { auto make = [] { return 0; }; v = make(); } int v; };\n")})
    pairs = {(src, tgt) for src, tgt, _ in calls}
    assert (".S()", "f_field()") in pairs, pairs
    assert (".S()", "make()") not in pairs, pairs


@pytest.mark.parametrize("member", [
    # Overloads share one id. The second overload's `const char* s` used to
    # replace the first's bindings, so `s` in the first was unknown and
    # `s.data()` bound by bare name to the class's own `data()`.
    "Slice(const std::string& s) : data_(s.data()) {}",
    "Slice(const std::string& s) { data_ = s.data(); }",
])
def test_an_overload_keeps_its_own_parameters(tmp_path, member):
    calls = _calls(tmp_path, {"a.h": (
        "#include <string>\nclass Slice {\n public:\n"
        f"  {member}\n  Slice(const char* s) : data_(s) {{}}\n"
        "  const char* data() const { return data_; }\n private:\n  const char* data_;\n};\n")})
    assert (".Slice()", ".data()") not in {(src, tgt) for src, tgt, _ in calls}, calls


def test_a_local_typed_in_one_overload_still_resolves(tmp_path):
    calls = _calls(tmp_path, {
        "w.hpp": "class Writer { public: void Append(int); };\n",
        "a.cpp": ('#include "w.hpp"\n'
                  "void run(int n) { Writer w; w.Append(n); }\n"
                  "void run(const char* s) { int w = 0; (void)s; (void)w; }\n"),
    })
    assert ("run()", ".Append()") in {(src, tgt) for src, tgt, _ in calls}, calls


_APPLY = "int make() { return 0; }\ntemplate <class F> int apply(F f);\n"


@pytest.mark.parametrize("ctor", [
    # A name declared inside the list (a lambda parameter, an init-capture)
    # hides the global function, as it does in a body.
    "S() : v(apply([](auto make) { return make(); })) {}",
    "S() : v([make = 3] { return make(); }()) {}",
])
def test_a_name_declared_in_the_list_is_local(tmp_path, ctor):
    calls = _calls(tmp_path, {"a.cpp": _APPLY + f"struct S {{ {ctor} int v; }};\n"})
    assert not {c for c in calls if c[0] == ".S()"}, calls


def test_a_lambda_parameter_in_the_list_hides_a_field(tmp_path):
    # Both classes have a `make()`; the edge must go to `Other::make` (line 2),
    # the lambda parameter's type, not `Helper::make` (line 1), the field's.
    (tmp_path / "h.hpp").write_text(
        "class Helper { public: int make(); };\nclass Other { public: int make(); };\n", encoding="utf-8")
    (tmp_path / "a.cpp").write_text(
        '#include "h.hpp"\ntemplate <class F> int apply(F f);\n'
        "struct S { Helper h; S() : v(apply([](Other& h) { return h.make(); })) {} int v; };\n",
        encoding="utf-8")
    result = extract([tmp_path / "h.hpp", tmp_path / "a.cpp"], root=tmp_path,
                     cache_root=tmp_path / "cache", parallel=False)
    node = {n["id"]: n for n in result["nodes"]}
    targets = {(node[e["target"]]["label"], node[e["target"]].get("source_location"))
               for e in result["edges"] if e["relation"] == "calls" and node[e["source"]]["label"] == ".S()"}
    assert targets == {(".make()", "L2")}, targets
