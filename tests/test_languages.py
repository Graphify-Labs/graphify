"""Tests for language extractors: Java, C, C++, Ruby, C#, Kotlin, Scala, PHP, Swift, Go, Julia, Fortran, JS/TS, .NET project files, XAML, Robot Framework."""
from __future__ import annotations
from pathlib import Path
import pytest
from graphify.extract import (
    extract_python,
    extract_java, extract_c, extract_cpp, extract_ruby,
    extract_csharp, extract_kotlin, extract_scala, extract_php,
    extract_swift, extract_go, extract_julia, extract_js, extract_fortran,
    extract_groovy, extract_sln, extract_csproj, extract_xaml, extract_razor,
    extract_dm, extract_dmi, extract_dmm, extract_dmf,
    extract_powershell, extract_apex, extract_commonlisp, extract_verilog,
    extract_powershell_manifest, extract_robot, extract_advpl,
)

FIXTURES = Path(__file__).parent / "fixtures"

# tree-sitter-dm is an optional extra (#1104) - it ships no Linux/Mac wheel, so it
# is not installed by a default `uv sync`. Skip the .dm/.dme grammar tests when the
# grammar is absent (.dmi/.dmm/.dmf use no tree-sitter and are always tested).
import importlib.util as _ilu
_needs_dm = pytest.mark.skipif(
    _ilu.find_spec("tree_sitter_dm") is None,
    reason="tree-sitter-dm not installed (optional [dm] extra)",
)
_needs_commonlisp = pytest.mark.skipif(
    _ilu.find_spec("tree_sitter_commonlisp") is None,
    reason="tree-sitter-commonlisp not installed (optional [commonlisp] extra)",
)
_needs_robot = pytest.mark.skipif(
    _ilu.find_spec("robot") is None,
    reason="robotframework not installed (optional [robot] extra)",
)


def _labels(r):
    return [n["label"] for n in r["nodes"]]

def _relations(r):
    return {e["relation"] for e in r["edges"]}

def _calls(r):
    node_by_id = {n["id"]: n["label"] for n in r["nodes"]}
    return {
        (node_by_id.get(e["source"], e["source"]), node_by_id.get(e["target"], e["target"]))
        for e in r["edges"] if e["relation"] == "calls"
    }


def _references(r):
    node_by_id = {n["id"]: n["label"] for n in r["nodes"]}
    return [
        (
            node_by_id.get(e["source"], e["source"]),
            node_by_id.get(e["target"], e["target"]),
            e,
        )
        for e in r["edges"] if e["relation"] == "references"
    ]


def _edges_with_relation(r, *relations):
    return [e for e in r["edges"] if e["relation"] in relations]


def _normalize_symbol_label(label: str) -> str:
    return label.strip("()").lstrip(".")


def _node_by_label(result: dict, label: str) -> dict:
    for node in result["nodes"]:
        if node.get("label") == label or _normalize_symbol_label(node.get("label", "")) == label:
            return node
    raise AssertionError(f"missing node label {label!r}")


def _edge_labels(result: dict, relation: str, context: str | None = None) -> set[tuple[str, str]]:
    labels = {node["id"]: _normalize_symbol_label(node["label"]) for node in result["nodes"]}
    pairs = set()
    for edge in result["edges"]:
        if edge.get("relation") != relation:
            continue
        if context is not None and edge.get("context") != context:
            continue
        pairs.add((labels.get(edge["source"], edge["source"]), labels.get(edge["target"], edge["target"])))
    return pairs


# ── Java ──────────────────────────────────────────────────────────────────────

def test_java_no_error():
    r = extract_java(FIXTURES / "sample.java")
    assert "error" not in r

def test_java_finds_class():
    r = extract_java(FIXTURES / "sample.java")
    assert any("DataProcessor" in l for l in _labels(r))

def test_java_finds_interface():
    r = extract_java(FIXTURES / "sample.java")
    assert any("Processor" in l for l in _labels(r))

def test_java_finds_methods():
    r = extract_java(FIXTURES / "sample.java")
    labels = _labels(r)
    assert any("addItem" in l for l in labels)
    assert any("process" in l for l in labels)

def test_java_finds_imports():
    r = extract_java(FIXTURES / "sample.java")
    assert "imports" in _relations(r)


def test_java_import_edges_have_import_context():
    r = extract_java(FIXTURES / "sample.java")
    import_edges = _edges_with_relation(r, "imports", "imports_from")
    assert import_edges
    assert all(e.get("context") == "import" for e in import_edges)

def test_java_no_dangling_edges():
    r = extract_java(FIXTURES / "sample.java")
    node_ids = {n["id"] for n in r["nodes"]}
    for e in r["edges"]:
        assert e["source"] in node_ids


def test_java_enum_constants_have_case_of_edge():
    r = extract_java(FIXTURES / "sample.java")
    labels = _labels(r)
    assert "OK" in labels
    assert "GAME_DONE" in labels
    assert ("ErrorCode", "OK") in _edge_labels(r, "case_of")
    assert ("ErrorCode", "GAME_DONE") in _edge_labels(r, "case_of")


# ── C ────────────────────────────────────────────────────────────────────────

def test_c_no_error():
    r = extract_c(FIXTURES / "sample.c")
    assert "error" not in r

def test_c_finds_functions():
    r = extract_c(FIXTURES / "sample.c")
    labels = _labels(r)
    assert any("process" in l for l in labels)
    assert any("main" in l for l in labels)

def test_c_finds_includes():
    r = extract_c(FIXTURES / "sample.c")
    assert "imports" in _relations(r)

def test_c_emits_calls():
    r = extract_c(FIXTURES / "sample.c")
    assert any(e["relation"] == "calls" for e in r["edges"])

def test_c_calls_are_extracted():
    r = extract_c(FIXTURES / "sample.c")
    for e in r["edges"]:
        if e["relation"] == "calls":
            assert e["confidence"] == "EXTRACTED"


def test_c_import_edges_have_import_context():
    r = extract_c(FIXTURES / "sample.c")
    import_edges = _edges_with_relation(r, "imports", "imports_from")
    assert import_edges
    assert all(e.get("context") == "import" for e in import_edges)


def test_c_parameter_and_return_type_contexts():
    r = extract_c(FIXTURES / "sample.c")
    assert ("make_rect", "Rectangle") in _edge_labels(r, "references", "parameter_type")
    assert ("make_rect", "Rectangle") in _edge_labels(r, "references", "return_type")


def test_c_call_edges_have_call_context():
    r = extract_c(FIXTURES / "sample.c")
    call_edges = _edges_with_relation(r, "calls")
    assert call_edges
    assert all(e.get("context") == "call" for e in call_edges)


# ── C++ ───────────────────────────────────────────────────────────────────────

def test_cpp_no_error():
    r = extract_cpp(FIXTURES / "sample.cpp")
    assert "error" not in r

def test_cpp_finds_class():
    r = extract_cpp(FIXTURES / "sample.cpp")
    assert any("HttpClient" in l for l in _labels(r))

def test_cpp_finds_methods():
    r = extract_cpp(FIXTURES / "sample.cpp")
    labels = _labels(r)
    # C++ extractor captures the constructor and public-visible methods
    assert any("HttpClient" in l for l in labels)

def test_cpp_recovers_doctest_string_named_test_cases():
    """doctest/Catch2 ``TEST_CASE("name")`` uses a string literal where the
    grammar expects an identifier, so tree-sitter-cpp drops the whole test
    function as an ERROR node (#2594). The regex fallback must recover one
    callable node per test case, keeping the raw name as the label, without
    losing the surrounding functions the tree-sitter pass still parses.
    """
    r = extract_cpp(FIXTURES / "sample_doctest.cpp")
    labels = _labels(r)
    assert '"addition works"' in labels
    assert '"subtraction works"' in labels
    # The plain function next to the test cases must still be present.
    assert any(l.startswith("add") for l in labels)
    # A nested SUBCASE is a scope inside a test body, not a file-level test
    # function, so it must not be emitted as its own callable node.
    assert '"small operands"' not in labels
    # An escaped quote inside the test name is captured whole, not truncated
    # at the first ``\"``.
    assert r'"handles \"quoted\" names"' in labels
    # Each recovered test case is contained by its file node.
    file_id = next(n["id"] for n in r["nodes"] if n["label"] == "sample_doctest.cpp")
    test_ids = {n["id"] for n in r["nodes"] if n["label"].startswith('"')}
    contained = {
        e["target"] for e in r["edges"]
        if e["relation"] == "contains" and e["source"] == file_id
    }
    assert test_ids and test_ids <= contained


def test_cpp_string_tests_punctuation_only_names_stay_distinct(tmp_path):
    """A punctuation-only test name normalizes to empty, so a naive
    ``_make_id(stem, name)`` collapses onto the bare file-stem id — colliding
    with the file namespace and swallowing every later such test under one id
    (#1899). The guard gives each a distinct line-positional id."""
    f = tmp_path / "punct_tests.cpp"
    f.write_text(
        'TEST_CASE("***") { CHECK(1); }\n'
        'TEST_CASE("...") { CHECK(2); }\n'
        'SCENARIO("boots up") { REQUIRE(1); }\n',
        encoding="utf-8",
    )
    r = extract_cpp(f)
    from graphify.extract import _make_id, _file_stem
    stem_collapse = _make_id(_file_stem(f))
    tests = [n for n in r["nodes"] if n["label"].startswith('"')]
    ids = [n["id"] for n in tests]
    # both punctuation-only cases recovered, plus the SCENARIO macro
    assert '"***"' in {n["label"] for n in tests}
    assert '"..."' in {n["label"] for n in tests}
    assert '"boots up"' in {n["label"] for n in tests}
    assert len(set(ids)) == len(ids)                      # all distinct
    assert all(i != stem_collapse for i in ids)           # none squats on the file stem

def test_cpp_finds_includes():
    r = extract_cpp(FIXTURES / "sample.cpp")
    assert "imports" in _relations(r)


def test_cpp_import_edges_have_import_context():
    r = extract_cpp(FIXTURES / "sample.cpp")
    import_edges = _edges_with_relation(r, "imports", "imports_from")
    assert import_edges
    assert all(e.get("context") == "import" for e in import_edges)


def test_cpp_method_parameter_and_return_type_contexts():
    r = extract_cpp(FIXTURES / "sample.cpp")
    assert ("get", "string") in _edge_labels(r, "references", "parameter_type")
    assert ("get", "string") in _edge_labels(r, "references", "return_type")


def test_cpp_field_and_template_argument_contexts():
    r = extract_cpp(FIXTURES / "sample.cpp")
    assert ("HttpClient", "string") in _edge_labels(r, "references", "field")
    assert ("HttpClient", "vector") in _edge_labels(r, "references", "field")
    assert ("HttpClient", "string") in _edge_labels(r, "references", "generic_arg")


def test_cpp_class_inherits_edge():
    """Regression for #915: `class Derived : public Base {}` should emit an inherits edge."""
    r = extract_cpp(FIXTURES / "sample.cpp")
    node_by_id = {n["id"]: n["label"] for n in r["nodes"]}
    found = any(
        "AuthedHttpClient" in node_by_id.get(e["source"], "")
        and "HttpClient" in node_by_id.get(e["target"], "")
        for e in r["edges"] if e["relation"] == "inherits"
    )
    assert found, "AuthedHttpClient should have inherits edge to HttpClient"


def test_cpp_struct_inherits_edge():
    """Structs use the same `: Base` syntax as classes and must also emit inherits."""
    r = extract_cpp(FIXTURES / "sample.cpp")
    node_by_id = {n["id"]: n["label"] for n in r["nodes"]}
    found = any(
        "RetryingHttpClient" in node_by_id.get(e["source"], "")
        and "HttpClient" in node_by_id.get(e["target"], "")
        for e in r["edges"] if e["relation"] == "inherits"
    )
    assert found, "RetryingHttpClient (struct) should have inherits edge to HttpClient"


def test_cpp_generic_parents_include_type_argument_references():
    """`class PooledClient : public Connection<HttpClient>` must emit the inherits
    edge to Connection AND a generic_arg reference to the HttpClient type argument,
    matching the Java base-class behaviour (_emit_java_parent_type)."""
    r = extract_cpp(FIXTURES / "sample.cpp")
    assert ("PooledClient", "Connection") in _edge_labels(r, "inherits")
    assert ("PooledClient", "HttpClient") in _edge_labels(r, "references", "generic_arg")


# ── CUDA ──────────────────────────────────────────────────────────────────────
# CUDA is a C++ superset, so .cu/.cuh route through the C++ (tree-sitter-cpp)
# extractor. These tests guard that __global__/__device__ kernels, host
# functions, structs and includes are all extracted.

def test_cuda_no_error():
    r = extract_cpp(FIXTURES / "sample.cu")
    assert "error" not in r

def test_cuda_finds_kernel_and_device_functions():
    r = extract_cpp(FIXTURES / "sample.cu")
    labels = _labels(r)
    assert any("saxpy" in l for l in labels)   # __global__ kernel
    assert any("dot" in l for l in labels)     # __device__ function

def test_cuda_finds_struct():
    r = extract_cpp(FIXTURES / "sample.cu")
    assert any("Vec3" in l for l in _labels(r))

def test_cuda_finds_includes():
    r = extract_cpp(FIXTURES / "sample.cu")
    assert "imports" in _relations(r)

def test_cuda_host_call_edges():
    r = extract_cpp(FIXTURES / "sample.cu")
    calls = _calls(r)
    assert ("host_norm()", "dot()") in calls
    assert ("main()", "host_norm()") in calls


def test_cuda_execution_space_qualifiers_do_not_mint_sourceless_god_nodes():
    """CUDA's `__global__`/`__device__`/`__host__` are execution-space
    qualifiers, not C++ types. tree-sitter-cpp parses the leading qualifier as
    the declaration's `type_identifier`; before the fix each became a sourceless
    corpus-shared god node (ids `global`/`device`/`host`) that every kernel
    `references` — a provenance violation. The real struct `Vec3` still resolves.
    """
    r = extract_cpp(FIXTURES / "sample.cu")
    sourceless = {n["label"] for n in r["nodes"] if not n.get("source_file")}
    for qualifier in ("__global__", "__device__", "__host__"):
        assert qualifier not in sourceless, (
            f"CUDA qualifier {qualifier!r} leaked as a sourceless god node"
        )
    id_to_label = {n["id"]: n["label"] for n in r["nodes"]}
    referenced = {
        id_to_label.get(e["target"])
        for e in r["edges"]
        if e["relation"] == "references"
    }
    assert referenced.isdisjoint({"__global__", "__device__", "__host__"})
    assert "Vec3" in referenced


# Metal Shading Language is a C++14-derived language, so .metal files route
# through the C++ extractor just like CUDA does.

def test_metal_is_code_extension():
    from graphify.detect import CODE_EXTENSIONS
    assert ".metal" in CODE_EXTENSIONS


def test_metal_no_error():
    r = extract_cpp(FIXTURES / "sample.metal")
    assert "error" not in r


def test_metal_finds_kernel_function_and_struct():
    r = extract_cpp(FIXTURES / "sample.metal")
    labels = _labels(r)
    assert any("Vec3" in l for l in labels)
    assert any("dot3" in l for l in labels)
    assert any("saxpy" in l for l in labels)


def test_metal_qualifiers_do_not_mint_sourceless_god_nodes():
    """Metal's `kernel`/`device`/`constant` qualifiers are not C++ types.

    tree-sitter-cpp has no grammar for them, so it parses the leading qualifier
    as the declaration's `type_identifier`. Before the fix each one became a
    sourceless, corpus-shared god node that every shader `references` — a
    provenance violation (a node with no source_file). The real user type (the
    `Vec3` struct) must still resolve.
    """
    r = extract_cpp(FIXTURES / "sample.metal")
    sourceless = {n["label"] for n in r["nodes"] if not n.get("source_file")}
    for qualifier in ("kernel", "device", "constant"):
        assert qualifier not in sourceless, (
            f"Metal qualifier {qualifier!r} leaked as a sourceless god node"
        )
    id_to_label = {n["id"]: n["label"] for n in r["nodes"]}
    referenced = {
        id_to_label.get(e["target"])
        for e in r["edges"]
        if e["relation"] == "references"
    }
    assert referenced.isdisjoint({"kernel", "device", "constant"})
    # The genuine user-defined struct reference is preserved.
    assert "Vec3" in referenced


# ── Ruby ─────────────────────────────────────────────────────────────────────

def test_ruby_no_error():
    r = extract_ruby(FIXTURES / "sample.rb")
    assert "error" not in r

def test_ruby_finds_class():
    r = extract_ruby(FIXTURES / "sample.rb")
    assert any("ApiClient" in l for l in _labels(r))

def test_ruby_finds_methods():
    r = extract_ruby(FIXTURES / "sample.rb")
    labels = _labels(r)
    assert any("get" in l for l in labels)
    assert any("post" in l for l in labels)

def test_ruby_finds_function():
    r = extract_ruby(FIXTURES / "sample.rb")
    assert any("parse_response" in l for l in _labels(r))


def test_ruby_inherits_edge():
    """`class Sub < Base` must emit an inherits edge.

    Ruby exposes the base class in the `superclass` field, but there was no
    Ruby branch in the inheritance handler, so the edge was silently dropped.
    """
    r = extract_ruby(FIXTURES / "sample.rb")
    node_by_id = {n["id"]: n["label"] for n in r["nodes"]}
    found = any(
        "TimeoutApiClient" in node_by_id.get(e["source"], "")
        and node_by_id.get(e["target"], "") == "ApiClient"
        for e in r["edges"] if e["relation"] == "inherits"
    )
    assert found, "TimeoutApiClient should have inherits edge to ApiClient"


def test_ruby_suffixed_methods_survive_extraction(tmp_path: Path):
    """#3077: foo, foo!, foo?, and foo= must all survive extraction with distinct IDs."""
    f = tmp_path / "service.rb"
    f.write_text("""\
class Service
  def foo; end
  def foo!; end
  def foo?; end
  def foo=(val); end
end
""")
    r = extract_ruby(f)
    assert "error" not in r
    methods = [n for n in r["nodes"] if n["label"].startswith(".")]
    assert len(methods) == 4
    labels = {n["label"] for n in methods}
    assert labels == {".foo()", ".foo!()", ".foo?()", ".foo=()"}
    ids = {n["id"] for n in methods}
    assert len(ids) == 4
    assert any(i.endswith("_foo") for i in ids)
    assert any(i.endswith("_foo_bang") for i in ids)
    assert any(i.endswith("_foo_pred") for i in ids)
    assert any(i.endswith("_foo_eq") for i in ids)


def test_ruby_def_passed_to_access_modifier_stays_a_method(tmp_path: Path):
    """`private def x` passes the method definition as an argument to a call.

    The call node used to drop the class link, so the method became a
    file-level function and calls to it bound to that function instead.
    """
    f = tmp_path / "billing.rb"
    f.write_text("""\
class Billing
  def charge
    validate
  end

  private def validate
  end

  private_class_method def self.audit
  end
end
""")
    r = extract_ruby(f)
    assert "error" not in r
    labels = {n["label"] for n in r["nodes"]}
    assert ".validate()" in labels and "validate()" not in labels
    assert ".audit()" in labels and "audit()" not in labels
    methods = _edge_labels(r, "method")
    assert ("Billing", "validate") in methods
    assert ("Billing", "audit") in methods
    assert (".charge()", ".validate()") in _calls(r)


# ── Python ──────────────────────────────────────────────────────────────────

def test_python_parameterized_base_inherits_edge(tmp_path):
    """`class C(Base[T])` must still emit an inherits edge to the base type.

    The Python heritage handler only matched bare `identifier` bases in the
    `superclasses` list. A parameterized base parses as a `subscript` node
    (its `value` field is the base type; the `[...]` holds only type params),
    so it fell through and the heritage edge was silently dropped -- every
    `Generic[T]` / `Repo[User]` base lost its `inherits` edge.
    """
    source = tmp_path / "heritage.py"
    source.write_text(
        "class Base: pass\n"
        "class Mixin: pass\n"
        "class Repo(Base[int]): pass\n"
        "class Multi(Mixin, Base[list[str]]): pass\n"
        "def make_base(): return Base\n"
        "class Dynamic(make_base()): pass\n"
    )
    result = extract_python(source)
    inherits = _edge_labels(result, "inherits")
    # Parameterized base must resolve to the base type, not be dropped.
    assert ("Repo", "Base") in inherits
    assert ("Multi", "Base") in inherits
    # Bare-identifier bases must keep working (regression guard).
    assert ("Multi", "Mixin") in inherits
    # Generic arguments and dynamic base factories are not concrete parents.
    assert ("Multi", "list") not in inherits
    assert ("Multi", "str") not in inherits
    assert ("Dynamic", "make_base") not in inherits


# ── C# ───────────────────────────────────────────────────────────────────────

def test_csharp_no_error():
    r = extract_csharp(FIXTURES / "sample.cs")
    assert "error" not in r

def test_csharp_finds_class():
    r = extract_csharp(FIXTURES / "sample.cs")
    assert any("DataProcessor" in l for l in _labels(r))

def test_csharp_finds_interface():
    r = extract_csharp(FIXTURES / "sample.cs")
    assert any("IProcessor" in l for l in _labels(r))

def test_csharp_finds_methods():
    r = extract_csharp(FIXTURES / "sample.cs")
    labels = _labels(r)
    assert any("Process" in l for l in labels)

def test_csharp_finds_usings():
    r = extract_csharp(FIXTURES / "sample.cs")
    assert "imports" in _relations(r)

def test_csharp_inherits_edge():
    r = extract_csharp(FIXTURES / "sample.cs")
    inherits = [e for e in r["edges"] if e["relation"] == "inherits"]
    assert len(inherits) >= 1

def test_csharp_implements_iprocessor():
    r = extract_csharp(FIXTURES / "sample.cs")
    node_by_id = {n["id"]: n["label"] for n in r["nodes"]}
    found = any(
        "DataProcessor" in node_by_id.get(e["source"], "") and
        "IProcessor" in node_by_id.get(e["target"], "")
        for e in r["edges"] if e["relation"] == "implements"
    )
    assert found, "DataProcessor should have implements edge to IProcessor"


def test_csharp_splits_inherits_and_implements_edges():
    result = extract_csharp(FIXTURES / "sample.cs")
    assert ("DataProcessor", "Processor") in _edge_labels(result, "inherits")
    assert ("DataProcessor", "IProcessor") in _edge_labels(result, "implements")


def test_csharp_interface_extends_is_inherits_not_implements(tmp_path):
    # A C# `interface`'s base_list holds base interfaces, so extending another
    # interface is interface *inheritance* -- mirroring how the Java extractor
    # treats `extends_interfaces`. These edges used to be mislabeled `implements`,
    # which is reserved for a class/struct/record realizing an interface.
    source = tmp_path / "Interfaces.cs"
    source.write_text(
        "public interface IBase {}\n"
        "public interface IOther {}\n"
        "public interface IDerived : IBase {}\n"
        "public interface IMulti : IBase, IOther {}\n"
        "public class Impl : IBase {}\n"
    )
    result = extract_csharp(source)
    inherits = _edge_labels(result, "inherits")
    implements = _edge_labels(result, "implements")

    # interface-extends-interface is inheritance, not implementation
    assert ("IDerived", "IBase") in inherits
    assert ("IMulti", "IBase") in inherits
    assert ("IMulti", "IOther") in inherits
    assert ("IDerived", "IBase") not in implements
    assert ("IMulti", "IBase") not in implements

    # a class realizing an interface is still `implements`
    assert ("Impl", "IBase") in implements
    assert ("Impl", "IBase") not in inherits


def test_csharp_parameter_return_and_generic_contexts():
    result = extract_csharp(FIXTURES / "sample.cs")
    assert ("Build", "HttpClient") in _edge_labels(result, "references", "parameter_type")
    assert ("Build", "Result") in _edge_labels(result, "references", "return_type")
    assert ("Build", "DataProcessor") in _edge_labels(result, "references", "generic_arg")


def test_java_normalizes_inherits_and_implements():
    result = extract_java(FIXTURES / "sample.java")
    assert ("DataProcessor", "BaseProcessor") in _edge_labels(result, "inherits")
    assert ("DataProcessor", "Processor") in _edge_labels(result, "implements")


def test_java_generic_parents_include_type_argument_references(tmp_path):
    source = tmp_path / "GenericParents.java"
    source.write_text(
        "class Dependency {}\n"
        "interface Event {}\n"
        "class Base<T> {}\n"
        "interface Handler<T> {}\n"
        "interface DerivedHandler extends Handler<Event> {}\n"
        "class Service extends Base<Dependency> implements Handler<Event> {}\n"
    )

    result = extract_java(source)

    assert ("Service", "Base") in _edge_labels(result, "inherits")
    assert ("Service", "Handler") in _edge_labels(result, "implements")
    refs = _edge_labels(result, "references", "generic_arg")
    assert ("Service", "Dependency") in refs
    assert ("Service", "Event") in refs
    assert ("DerivedHandler", "Handler") in _edge_labels(result, "inherits")
    assert ("DerivedHandler", "Event") in refs


def test_java_type_parameters_do_not_emit_references(tmp_path):
    source = tmp_path / "TypeParameters.java"
    source.write_text(
        "class Payload {}\n"
        "class Base<X> {}\n"
        "class Box<T> extends Base<T> {\n"
        "    T value;\n"
        "    List<T> values;\n"
        "    <U> U convert(T input, List<U> mapped, List<Payload> retained) {\n"
        "        return null;\n"
        "    }\n"
        "    <V> Box(V value) {}\n"
        "}\n"
    )

    result = extract_java(source)

    references = _references(result)
    assert not [edge for _, target, edge in references if target in {"T", "U", "V"}]
    assert not [
        node
        for node in result["nodes"]
        if node.get("label") in {"T", "U", "V"} and not node.get("source_file")
    ]
    assert ("Box", "Base") in _edge_labels(result, "inherits")
    assert ("convert", "Payload") in _edge_labels(result, "references", "generic_arg")


def test_java_parameter_return_generic_and_attribute_contexts():
    result = extract_java(FIXTURES / "sample.java")
    assert ("build", "HttpClient") in _edge_labels(result, "references", "parameter_type")
    assert ("build", "Result") in _edge_labels(result, "references", "return_type")
    assert ("build", "DataProcessor") in _edge_labels(result, "references", "generic_arg")
    assert ("build", "Override") in _edge_labels(result, "references", "attribute")


def test_java_field_type_references_have_field_context(tmp_path):
    source = tmp_path / "Fields.java"
    source.write_text(
        "class PaymentGateway {}\n"
        "class Handler {}\n"
        "class CheckoutService {\n"
        "    PaymentGateway gateway;\n"
        "    List<Handler> handlers;\n"
        "}\n"
    )
    result = extract_java(source)
    assert ("CheckoutService", "PaymentGateway") in _edge_labels(
        result, "references", "field"
    )
    assert ("CheckoutService", "Handler") in _edge_labels(
        result, "references", "generic_arg"
    )


def test_java_record_component_type_references(tmp_path):
    source = tmp_path / "RecordComponents.java"
    source.write_text(
        "class Payload {}\n"
        "class Item {}\n"
        "class Attachment {}\n"
        "record Order(Payload payload, List<Item> items, int count, "
        "Attachment... attachments) {}\n"
    )

    result = extract_java(source)

    assert ("Order", "Payload") in _edge_labels(result, "references", "field")
    # `List` is a java.util library type: skipped as noise, so only its user-type
    # generic argument (`Item`) survives, not the container itself.
    assert ("Order", "List") not in _edge_labels(result, "references")
    assert ("Order", "Item") in _edge_labels(result, "references", "generic_arg")
    assert ("Order", "Attachment") in _edge_labels(result, "references", "field")


def test_java_record_components_skip_type_parameters(tmp_path):
    source = tmp_path / "GenericRecord.java"
    source.write_text(
        "class Payload {}\n"
        "class Box<X> {}\n"
        "record Batch<T>(T value, Box<T> boxed, Box<Payload> retained) {}\n"
    )

    result = extract_java(source)

    assert ("Batch", "T") not in _edge_labels(result, "references")
    assert not [
        node
        for node in result["nodes"]
        if node.get("label") == "T" and not node.get("source_file")
    ]
    assert ("Batch", "Box") in _edge_labels(result, "references", "field")
    assert ("Batch", "Payload") in _edge_labels(result, "references", "generic_arg")


def test_java_type_annotations_have_attribute_context(tmp_path):
    source = tmp_path / "TypeAnnotations.java"
    source.write_text(
        '@Service\n'
        '@Entity(name = "checkout")\n'
        'class CheckoutService {}\n'
    )

    result = extract_java(source)

    refs = _edge_labels(result, "references", "attribute")
    assert ("CheckoutService", "Service") in refs
    assert ("CheckoutService", "Entity") in refs


def test_java_annotation_class_literal_arguments(tmp_path):
    source = tmp_path / "AnnotationArguments.java"
    source.write_text(
        "class PrimaryRule {}\n"
        "class BackupRule {}\n"
        "@interface UsesRules { Class<?>[] value(); }\n"
        "@UsesRules({PrimaryRule.class, BackupRule.class, java.lang.String.class})\n"
        "class RuleHandler {\n"
        "    @UsesRules(PrimaryRule.class)\n"
        "    void apply() {}\n"
        "}\n"
    )

    result = extract_java(source)

    refs = _edge_labels(result, "references", "attribute")
    assert ("RuleHandler", "PrimaryRule") in refs
    assert ("RuleHandler", "BackupRule") in refs
    assert ("apply", "PrimaryRule") in refs
    assert ("RuleHandler", "java.lang.String") not in refs


def test_java_annotation_references_are_not_duplicated(tmp_path):
    from graphify.extract import extract

    annotation = tmp_path / "pkg" / "Uses.java"
    annotation.parent.mkdir()
    annotation.write_text(
        "package pkg;\n"
        "public @interface Uses { Class<?>[] value(); }\n"
    )
    consumer = tmp_path / "app" / "Consumer.java"
    consumer.parent.mkdir()
    consumer.write_text(
        "package app;\n"
        "import pkg.Uses;\n"
        "@Uses({pkg.Uses.class, pkg.Uses.class})\n"
        "class Consumer {\n"
        "    @Uses({pkg.Uses.class, pkg.Uses.class})\n"
        "    void apply() {}\n"
        "}\n"
    )

    result = extract([annotation, consumer], cache_root=tmp_path / "cache")

    # Count RAW edge occurrences, not _edge_labels (which returns a set and would
    # trivially satisfy count()==1 whether or not the dedup ran). @Uses({X, X})
    # names the same class literal twice, so without dedup this would be 2.
    lab = {n["id"]: _normalize_symbol_label(n["label"]) for n in result["nodes"]}
    raw_pairs = [
        (lab.get(e["source"]), lab.get(e["target"]))
        for e in result["edges"]
        if e["relation"] == "references" and e.get("context") == "attribute"
    ]
    assert raw_pairs.count(("Consumer", "Uses")) == 1, raw_pairs
    assert raw_pairs.count(("apply", "Uses")) == 1, raw_pairs


def test_java_annotation_string_and_enum_args_are_not_type_refs(tmp_path):
    """Only class-literal args (Foo.class) are type references. String and
    enum-constant annotation arguments must NOT fabricate reference edges."""
    source = tmp_path / "Config.java"
    source.write_text(
        "class Config {\n"
        '    @RequestMapping("/users")\n'
        "    @Retention(RetentionPolicy.RUNTIME)\n"
        "    void handle() {}\n"
        "}\n"
    )
    result = extract_java(source)
    ref_targets = {t for _s, t in _edge_labels(result, "references", "attribute")}
    # the string literal and the enum path must not become type-reference targets
    assert "/users" not in ref_targets
    assert "RUNTIME" not in ref_targets
    assert "RetentionPolicy.RUNTIME" not in ref_targets


def test_java_annotation_class_literal_keeps_qualified_type_identity(tmp_path):
    from graphify.extract import extract

    internal = tmp_path / "internal" / "Rule.java"
    internal.parent.mkdir()
    internal.write_text("package internal;\npublic class Rule {}\n")
    outer = tmp_path / "internal" / "Outer.java"
    outer.write_text(
        "package internal;\n"
        "public class Outer { public static class Nested {} }\n"
    )
    consumer = tmp_path / "app" / "Consumer.java"
    consumer.parent.mkdir()
    consumer.write_text(
        "package app;\n"
        "@interface Uses { Class<?>[] value(); }\n"
        "@Uses({internal.Rule.class, internal.Outer.Nested.class, "
        "external.Rule.class})\n"
        "public class Consumer {}\n"
    )

    result = extract([internal, outer, consumer], cache_root=tmp_path / "cache")

    by_id = {node["id"]: node for node in result["nodes"]}
    targets = [
        by_id[edge["target"]]
        for edge in result["edges"]
        if edge.get("relation") == "references"
        and edge.get("context") == "attribute"
        and edge.get("source_file", "").endswith("Consumer.java")
        and by_id[edge["target"]].get("label")
        in {"Rule", "Nested", "external.Rule"}
    ]
    assert any(
        target.get("label") == "Rule"
        and target.get("source_file", "").endswith("internal/Rule.java")
        for target in targets
    )
    assert any(
        target.get("label") == "external.Rule" and not target.get("source_file")
        for target in targets
    )
    assert any(
        target.get("label") == "Nested"
        and target.get("source_file", "").endswith("Outer.java")
        for target in targets
    )


def test_java_repeatable_annotation_references_container_and_element_type(tmp_path):
    from graphify.extract import extract

    annotation = tmp_path / "RubricFor.java"
    annotation.write_text(
        "package com.example;\n"
        "import java.lang.annotation.Repeatable;\n"
        "@Repeatable(RubricsFor.class)\n"
        "public @interface RubricFor {}\n"
    )
    container = tmp_path / "RubricsFor.java"
    container.write_text(
        "package com.example;\n"
        "public @interface RubricsFor {\n"
        "    RubricFor[] value();\n"
        "}\n"
    )

    result = extract([annotation, container], cache_root=tmp_path / "cache")

    assert ("RubricFor", "RubricsFor") in _edge_labels(
        result, "references", "attribute"
    )
    assert ("RubricsFor", "RubricFor") in _edge_labels(
        result, "references", "return_type"
    )
    assert not [
        node
        for node in result["nodes"]
        if node.get("label") in {"RubricFor", "RubricsFor"}
        and not node.get("source_file")
    ]


def test_java_annotation_member_keeps_qualified_type_identity(tmp_path):
    from graphify.extract import extract

    internal = tmp_path / "internal" / "Rule.java"
    internal.parent.mkdir()
    internal.write_text("package internal;\npublic class Rule {}\n")
    outer = tmp_path / "internal" / "Outer.java"
    outer.write_text(
        "package internal;\n"
        "public class Outer { public static class Nested {} }\n"
    )
    local = tmp_path / "app" / "Rule.java"
    local.parent.mkdir()
    local.write_text("package app;\npublic class Rule {}\n")
    annotation = tmp_path / "app" / "Uses.java"
    annotation.write_text(
        "package app;\n"
        "public @interface Uses {\n"
        "    internal.Rule[] direct();\n"
        "    Class<internal.Rule> generic();\n"
        "    internal.Outer.Nested[] nestedDirect();\n"
        "    Class<internal.Outer.Nested> nestedGeneric();\n"
        "    java.lang.String label();\n"
        "}\n"
    )

    result = extract(
        [internal, outer, local, annotation], cache_root=tmp_path / "cache"
    )

    by_id = {node["id"]: node for node in result["nodes"]}
    targets = [
        (by_id[edge["target"]], edge.get("context"))
        for edge in result["edges"]
        if edge.get("relation") == "references"
        and edge.get("source_file", "").endswith("Uses.java")
        and by_id[edge["source"]].get("label") == "Uses"
        and by_id[edge["target"]].get("label") == "Rule"
    ]
    assert {
        context
        for target, context in targets
        if target.get("source_file", "").endswith("internal/Rule.java")
    } == {"return_type", "generic_arg"}
    assert not [
        target
        for target, _context in targets
        if target.get("source_file", "").endswith("app/Rule.java")
    ]
    assert not [
        node
        for node in result["nodes"]
        if node.get("label") == "java.lang.String"
    ]
    assert {
        context
        for target, context in [
            (by_id[edge["target"]], edge.get("context"))
            for edge in result["edges"]
            if edge.get("relation") == "references"
            and edge.get("source_file", "").endswith("Uses.java")
            and by_id[edge["source"]].get("label") == "Uses"
            and by_id[edge["target"]].get("label") == "Nested"
        ]
        if target.get("source_file", "").endswith("Outer.java")
    } == {"return_type", "generic_arg"}


def test_java_enum_and_annotation_declarations_are_type_nodes(tmp_path):
    source = tmp_path / "TypeDeclarations.java"
    source.write_text(
        "enum PaymentStatus { PENDING, PAID }\n"
        "@interface Audited {}\n"
        "class Order { PaymentStatus status; }\n"
        "@Audited class CheckoutService {}\n"
    )

    result = extract_java(source)

    assert ("TypeDeclarations.java", "PaymentStatus") in _edge_labels(
        result, "contains"
    )
    assert ("TypeDeclarations.java", "Audited") in _edge_labels(result, "contains")
    assert ("Order", "PaymentStatus") in _edge_labels(
        result, "references", "field"
    )
    assert ("CheckoutService", "Audited") in _edge_labels(
        result, "references", "attribute"
    )
    definitions = {
        node["label"]: node
        for node in result["nodes"]
        if node.get("label") in {"PaymentStatus", "Audited"}
    }
    assert definitions["PaymentStatus"].get("source_file") == str(source)
    assert definitions["Audited"].get("source_file") == str(source)


def test_nested_types_contained_by_enclosing_type(tmp_path):
    """#2040: a nested class/object/trait's `contains` edge sources from its
    ENCLOSING type, not the file node; top-level types still source from the file
    (keeping the tree connected: file -> Outer -> Inner)."""
    # Java inner class
    j = tmp_path / "Outer.java"
    j.write_text("class Outer {\n  class Inner { void m() {} }\n}\n")
    cj = _edge_labels(extract_java(j), "contains")
    assert ("Outer.java", "Outer") in cj      # top-level still file-sourced
    assert ("Outer", "Inner") in cj           # nested sourced from enclosing type
    assert ("Outer.java", "Inner") not in cj  # NOT from the file (the bug)

    # Scala nested class + object (the issue's repro shape)
    s = tmp_path / "Outer.scala"
    s.write_text("class Outer {\n  class Inner\n  object Obj\n}\n")
    cs = _edge_labels(extract_scala(s), "contains")
    assert ("Outer.scala", "Outer") in cs
    assert ("Outer", "Inner") in cs
    assert ("Outer", "Obj") in cs
    assert ("Outer.scala", "Inner") not in cs


def test_csharp_nested_type_gets_containment_edge(tmp_path):
    """#2040 for C#: the nested type now gets a real `contains` edge from its
    enclosing type (the is_nested_type flag it already carried is retained and
    covered by test_csharp_type_resolution)."""
    c = tmp_path / "N.cs"
    c.write_text("namespace N {\n  class Outer {\n    class Inner {}\n  }\n}\n")
    cc = _edge_labels(extract_csharp(c), "contains")
    assert ("Outer", "Inner") in cc
    assert ("N.cs", "Inner") not in cc


def test_csharp_field_type_references_have_field_context():
    r = extract_csharp(FIXTURES / "sample.cs")
    refs = _references(r)
    assert any(
        "DataProcessor" in src and "HttpClient" in tgt and edge.get("context") == "field"
        for src, tgt, edge in refs
    ), "DataProcessor field declarations should reference HttpClient with field context"


def test_csharp_property_type_references_have_field_context():
    r = extract_csharp(FIXTURES / "sample.cs")
    field_refs = _edge_labels(r, "references", "field")
    # `public Processor Owner { get; set; }` — property type -> field ref.
    assert ("DataProcessor", "Processor") in field_refs
    # `public List<Processor> Workers { get; set; }` — the List container -> field.
    assert ("DataProcessor", "List") in field_refs
    # ...and the generic argument -> generic_arg.
    assert ("DataProcessor", "Processor") in _edge_labels(r, "references", "generic_arg")


def test_csharp_call_edges_have_call_context():
    r = extract_csharp(FIXTURES / "sample.cs")
    node_by_id = {n["id"]: n["label"] for n in r["nodes"]}
    assert any(
        "Process" in node_by_id.get(e["source"], "")
        and "Validate" in node_by_id.get(e["target"], "")
        and e.get("context") == "call"
        for e in r["edges"] if e["relation"] == "calls"
    ), "C# call edges should retain call context"


def test_csharp_import_edges_have_import_context():
    r = extract_csharp(FIXTURES / "sample.cs")
    import_edges = [e for e in r["edges"] if e["relation"] == "imports"]
    assert import_edges
    assert all(e.get("context") == "import" for e in import_edges)


# ── Kotlin ───────────────────────────────────────────────────────────────────

def test_kotlin_no_error():
    r = extract_kotlin(FIXTURES / "sample.kt")
    assert "error" not in r

def test_kotlin_finds_class():
    r = extract_kotlin(FIXTURES / "sample.kt")
    assert any("HttpClient" in l for l in _labels(r))

def test_kotlin_finds_data_class():
    r = extract_kotlin(FIXTURES / "sample.kt")
    assert any("Config" in l for l in _labels(r))

def test_kotlin_finds_methods():
    r = extract_kotlin(FIXTURES / "sample.kt")
    labels = _labels(r)
    assert any("get" in l for l in labels)
    assert any("post" in l for l in labels)

def test_kotlin_finds_function():
    r = extract_kotlin(FIXTURES / "sample.kt")
    assert any("createClient" in l for l in _labels(r))

def test_kotlin_enum_entries_have_case_of_edge():
    # #1700 (Kotlin half): enum entries must be nodes with case_of edges to the enum.
    r = extract_kotlin(FIXTURES / "sample.kt")
    labels = _labels(r)
    assert "NORMAL" in labels and "GROUP" in labels and "SYSTEM" in labels
    assert ("ChatType", "NORMAL") in _edge_labels(r, "case_of")
    assert ("ChatType", "SYSTEM") in _edge_labels(r, "case_of")

def test_kotlin_emits_in_file_calls():
    """Regression test for the call-walker `simple_identifier` /
    `identifier` rename — see graphify-kmp's PythonParityTest."""
    r = extract_kotlin(FIXTURES / "sample.kt")
    calls = _calls(r)
    # In sample.kt: get() and post() both call buildRequest(), and
    # createClient() invokes Config and HttpClient (constructor calls).
    assert (".get()", ".buildRequest()") in calls
    assert (".post()", ".buildRequest()") in calls
    assert ("createClient()", "Config") in calls
    assert ("createClient()", "HttpClient") in calls


def test_kotlin_call_under_prefix_operator_is_kept(tmp_path):
    """tree-sitter-kotlin parses `!isEmpty()` as `(!isEmpty)()`: the callee
    slot holds the `unary_expression`, so the call itself was dropped."""
    f = tmp_path / "Validator.kt"
    f.write_text("""\
class Validator {
    fun check(): Boolean = !isEmpty()
    fun negated(): Int = -bonus()
    fun isEmpty(): Boolean {
        return false
    }
    fun bonus(): Int {
        return 1
    }
}
""")
    calls = _calls(extract_kotlin(f))
    assert (".check()", ".isEmpty()") in calls
    assert (".negated()", ".bonus()") in calls


def test_kotlin_splits_inherits_and_implements():
    r = extract_kotlin(FIXTURES / "sample.kt")
    assert ("DataProcessor", "BaseProcessor") in _edge_labels(r, "inherits")
    assert ("DataProcessor", "Loggable") in _edge_labels(r, "implements")


def test_kotlin_interface_delegation_emits_implements():
    """`class Foo : Bar by baz` wraps the delegated interface in an
    `explicit_delegation` node — it must still emit an implements edge."""
    r = extract_kotlin(FIXTURES / "sample.kt")
    assert ("LoggingList", "MutableList") in _edge_labels(r, "implements")


def test_kotlin_qualified_supertype_uses_tail_name(tmp_path):
    """A qualified supertype like `com.example.Base` must resolve to the tail
    type name (`Base`), not the package root (`com`). The Kotlin user_type lists
    its segments as flat identifier children, and the walker returned the first
    one, so every qualified base/interface collapsed onto a bogus `com` node.
    """
    f = tmp_path / "foo.kt"
    f.write_text("class Foo : com.example.Base(), com.example.Iface\n")
    r = extract_kotlin(f)
    assert ("Foo", "Base") in _edge_labels(r, "inherits")
    assert ("Foo", "Iface") in _edge_labels(r, "implements")
    # the package root must not leak in as a heritage target
    assert ("Foo", "com") not in _edge_labels(r, "inherits")
    assert ("Foo", "com") not in _edge_labels(r, "implements")


def test_kotlin_parameter_return_generic_and_field_contexts():
    r = extract_kotlin(FIXTURES / "sample.kt")
    assert ("run", "DataProcessor") in _edge_labels(r, "references", "parameter_type")
    assert ("run", "Result") in _edge_labels(r, "references", "return_type")
    assert ("run", "DataProcessor") in _edge_labels(r, "references", "generic_arg")
    assert ("DataProcessor", "Result") in _edge_labels(r, "references", "field")

def test_kotlin_builtin_types_not_emitted_as_references():
    # kotlin.* scalar/collection/core types used as parameter, return, or field
    # types carry no useful graph meaning: they never resolve to a project node,
    # so emitting `references` edges to them is pure noise (mirrors the Java
    # _JAVA_BUILTIN_TYPES / Python _PYTHON_ANNOTATION_NOISE handling).
    r = extract_kotlin(FIXTURES / "sample.kt")
    ref_targets = {target for (_, target) in _edge_labels(r, "references")}
    for builtin in ("String", "Int"):
        assert builtin not in ref_targets, (
            f"builtin type {builtin!r} should not be a references target"
        )

def test_kotlin_user_types_still_emit_references():
    # Guard against over-filtering: a user-defined class sharing its name with a
    # common domain-modeling identifier (Result) must still resolve to a real
    # edge - the builtin filter is a fixed name list, so it must stay narrow
    # enough not to swallow common user-chosen names like a sealed-class "Result".
    r = extract_kotlin(FIXTURES / "sample.kt")
    assert ("DataProcessor", "Result") in _edge_labels(r, "references", "field")
    assert ("run", "DataProcessor") in _edge_labels(r, "references", "parameter_type")


# ── Scala ─────────────────────────────────────────────────────────────────────

def test_scala_no_error():
    r = extract_scala(FIXTURES / "sample.scala")
    assert "error" not in r

def test_scala_finds_class():
    r = extract_scala(FIXTURES / "sample.scala")
    assert any("HttpClient" in l for l in _labels(r))

def test_scala_finds_object():
    r = extract_scala(FIXTURES / "sample.scala")
    assert any("HttpClientFactory" in l for l in _labels(r))

def test_scala_finds_methods():
    r = extract_scala(FIXTURES / "sample.scala")
    labels = _labels(r)
    assert any("get" in l for l in labels)
    assert any("post" in l for l in labels)


def test_scala_import_edges_have_import_context():
    r = extract_scala(FIXTURES / "sample.scala")
    import_edges = _edges_with_relation(r, "imports", "imports_from")
    assert import_edges
    assert all(e.get("context") == "import" for e in import_edges)


def test_scala_splits_inherits_and_mixes_in():
    r = extract_scala(FIXTURES / "sample.scala")
    assert ("HttpClient", "BaseClient") in _edge_labels(r, "inherits")
    assert ("HttpClient", "Loggable") in _edge_labels(r, "mixes_in")


def test_scala_trait_definition_heritage(tmp_path):
    """A `trait` is a class-like container and must get a node plus heritage
    edges. `trait_definition` was missing from the Scala class_types, so traits
    produced no node and their `extends`/`with` edges were dropped.
    """
    f = tmp_path / "greeter.scala"
    f.write_text("trait Greeter extends Base with Logging { def greet(): Unit }\n")
    r = extract_scala(f)
    assert any("Greeter" in l for l in _labels(r))
    assert ("Greeter", "Base") in _edge_labels(r, "inherits")
    assert ("Greeter", "Logging") in _edge_labels(r, "mixes_in")
def test_scala_qualified_extends_uses_tail_name(tmp_path):
    """A qualified base like `pkg.Base` is a `stable_type_identifier` node in the
    extends_clause. The handler only matched `type_identifier`/`generic_type`, so
    qualified extends/with clauses were dropped. Resolve them to the tail type
    name (`Base`, `Trait1`), not the package path.
    """
    f = tmp_path / "foo.scala"
    f.write_text(
        "class Foo extends pkg.Base with other.Trait1\n"
        "class Generic extends pkg.Base[Int] with other.Trait1[String]\n"
        "class Constructed extends outer.pkg.Base[Int](42) "
        "with a.b.Trait1[String]\n"
    )
    r = extract_scala(f)
    inherits = _edge_labels(r, "inherits")
    mixes_in = _edge_labels(r, "mixes_in")
    assert ("Foo", "Base") in inherits
    assert ("Foo", "Trait1") in mixes_in
    assert ("Generic", "Base") in inherits
    assert ("Generic", "Trait1") in mixes_in
    assert ("Constructed", "Base") in inherits
    assert ("Constructed", "Trait1") in mixes_in
    # Package qualifiers and generic arguments are not parent type names.
    assert ("Generic", "pkg.Base") not in inherits
    assert ("Generic", "other.Trait1") not in mixes_in
    assert ("Constructed", "Int") not in inherits
    assert ("Constructed", "String") not in mixes_in


def test_scala_constructor_parameter_field_context():
    r = extract_scala(FIXTURES / "sample.scala")
    assert ("HttpClient", "Config") in _edge_labels(r, "references", "field")


def test_scala_val_definition_field_context():
    r = extract_scala(FIXTURES / "sample.scala")
    assert ("HttpClient", "Config") in _edge_labels(r, "references", "field")


def test_scala_enum_definition_cases_and_methods(tmp_path):
    """A Scala 3 `enum` is a class-like container that owns cases and methods.
    `enum_definition` was missing from the Scala class_types, so the enum type,
    all of its cases (`case Red`, `case Add(...)`), and its methods produced no
    nodes at all — the type vanished from the graph. The cases must each become
    a node with a `case_of` edge (parity with Java #1719 / Kotlin #1738 / Swift).
    """
    f = tmp_path / "color.scala"
    f.write_text(
        "enum Color { case Red, Green, Blue }\n"
        "enum Op[A] {\n"
        "  case Add(x: Int, y: Int)\n"
        "  case Noop\n"
        "  def run: A = ???\n"
        "}\n"
    )
    r = extract_scala(f)
    labels = _labels(r)
    # The enum types themselves are contained by the file.
    contains = _edge_labels(r, "contains")
    assert ("color.scala", "Color") in contains
    assert ("color.scala", "Op") in contains
    # Every case is emitted with a case_of edge back to its enum.
    case_of = _edge_labels(r, "case_of")
    assert ("Color", "Red") in case_of
    assert ("Color", "Green") in case_of
    assert ("Color", "Blue") in case_of
    assert ("Op", "Add") in case_of
    assert ("Op", "Noop") in case_of
    # A method declared in the enum body is still captured.
    assert any(_normalize_symbol_label(l) == "run" for l in labels)


def test_scala_var_definition_field_context():
    r = extract_scala(FIXTURES / "sample.scala")
    assert ("HttpClient", "BaseClient") in _edge_labels(r, "references", "field")


def test_scala_method_return_type_context():
    r = extract_scala(FIXTURES / "sample.scala")
    assert ("create", "HttpClient") in _edge_labels(r, "references", "return_type")


def test_scala_call_edges_have_call_context():
    r = extract_scala(FIXTURES / "sample.scala")
    call_edges = _edges_with_relation(r, "calls")
    assert call_edges
    assert all(e.get("context") == "call" for e in call_edges)


# ── PHP ───────────────────────────────────────────────────────────────────────

def test_php_no_error():
    r = extract_php(FIXTURES / "sample.php")
    assert "error" not in r

def test_php_finds_class():
    r = extract_php(FIXTURES / "sample.php")
    assert any("ApiClient" in l for l in _labels(r))

def test_php_finds_methods():
    r = extract_php(FIXTURES / "sample.php")
    labels = _labels(r)
    assert any("get" in l for l in labels)
    assert any("post" in l for l in labels)

def test_php_finds_function():
    r = extract_php(FIXTURES / "sample.php")
    assert any("parseResponse" in l for l in _labels(r))

def test_php_finds_imports():
    r = extract_php(FIXTURES / "sample.php")
    assert "imports" in _relations(r)


def test_php_import_edges_have_import_context():
    r = extract_php(FIXTURES / "sample.php")
    import_edges = _edges_with_relation(r, "imports", "imports_from")
    assert import_edges
    assert all(e.get("context") == "import" for e in import_edges)


def test_php_call_edges_have_call_context():
    r = extract_php(FIXTURES / "sample.php")
    call_edges = _edges_with_relation(r, "calls")
    assert call_edges
    assert all(e.get("context") == "call" for e in call_edges)

def test_php_finds_static_property_access():
    r = extract_php(FIXTURES / "sample_php_static_prop.php")
    assert "uses_static_prop" in _relations(r)


def test_php_enum_cases_have_case_of_edge(tmp_path):
    """Each PHP 8.1 enum case must be a node with a `case_of` edge to its enum.

    `enum_declaration` is in PHP's class_types, so the enum type and its methods
    were captured, but the cases nest in the `enum_declaration_list` body as
    `enum_case` nodes that nothing handled — so they were dropped and the enum was
    left a caseless leaf. This brings PHP to parity with Java #1719, Scala, Swift,
    and C++. Backed enums (`: string` with `= 'H'`) and pure enums both apply, and
    enum methods must still be captured.
    """
    f = tmp_path / "suit.php"
    f.write_text(
        "<?php\n"
        "enum Suit: string {\n"
        "    case Hearts = 'H';\n"
        "    case Spades = 'S';\n"
        "    public function color(): string { return 'x'; }\n"
        "}\n"
        "enum Status {\n"
        "    case Active;\n"
        "    case Closed;\n"
        "}\n"
    )
    r = extract_php(f)
    assert "error" not in r
    labels = set(_labels(r))
    assert {"Hearts", "Spades", "Active", "Closed"} <= labels
    case_of = _edge_labels(r, "case_of")
    assert ("Suit", "Hearts") in case_of
    assert ("Suit", "Spades") in case_of
    assert ("Status", "Active") in case_of
    assert ("Status", "Closed") in case_of
    # The enum's method must still be present (body walk not broken by the cases).
    assert any(l == ".color()" for l in labels)

def test_php_static_prop_target_is_holding_class():
    r = extract_php(FIXTURES / "sample_php_static_prop.php")
    node_by_id = {n["id"]: n["label"] for n in r["nodes"]}
    uses_prop = [
        (node_by_id.get(e["source"], e["source"]), node_by_id.get(e["target"], e["target"]))
        for e in r["edges"] if e["relation"] == "uses_static_prop"
    ]
    assert any("DefaultPalette" in tgt for _, tgt in uses_prop)

def test_php_finds_config_helper_call():
    r = extract_php(FIXTURES / "sample_php_config.php")
    assert "uses_config" in _relations(r)

def test_php_config_helper_target_matches_first_segment():
    r = extract_php(FIXTURES / "sample_php_config.php")
    node_by_id = {n["id"]: n["label"] for n in r["nodes"]}
    uses_cfg = [
        (node_by_id.get(e["source"], e["source"]), node_by_id.get(e["target"], e["target"]))
        for e in r["edges"] if e["relation"] == "uses_config"
    ]
    assert any("Throttle" in tgt for _, tgt in uses_cfg)

def test_php_finds_container_bind():
    r = extract_php(FIXTURES / "sample_php_container.php")
    assert "bound_to" in _relations(r)

def test_php_container_bind_links_contract_to_implementation():
    r = extract_php(FIXTURES / "sample_php_container.php")
    node_by_id = {n["id"]: n["label"] for n in r["nodes"]}
    bound = [
        (node_by_id.get(e["source"], e["source"]), node_by_id.get(e["target"], e["target"]))
        for e in r["edges"] if e["relation"] == "bound_to"
    ]
    assert any("PaymentGateway" in src and "StripeGateway" in tgt for src, tgt in bound)

def test_php_finds_event_listeners():
    r = extract_php(FIXTURES / "sample_php_listen.php")
    assert "listened_by" in _relations(r)

def test_php_event_listener_links_event_to_listener():
    r = extract_php(FIXTURES / "sample_php_listen.php")
    node_by_id = {n["id"]: n["label"] for n in r["nodes"]}
    listened = [
        (node_by_id.get(e["source"], e["source"]), node_by_id.get(e["target"], e["target"]))
        for e in r["edges"] if e["relation"] == "listened_by"
    ]
    assert any("UserRegistered" in src and "SendWelcomeEmail" in tgt for src, tgt in listened)


def test_php_splits_inherits_implements_mixes_in():
    r = extract_php(FIXTURES / "sample.php")
    assert ("DataProcessor", "BaseProcessor") in _edge_labels(r, "inherits")
    assert ("DataProcessor", "Loggable") in _edge_labels(r, "implements")
    assert ("DataProcessor", "HasName") in _edge_labels(r, "mixes_in")


def test_php_interface_enum_trait_heritage(tmp_path):
    """Interfaces, enums, and traits must be captured as class-like nodes so
    their heritage edges are emitted. Previously only `class_declaration` was a
    class type, so interface/enum/trait declarations produced no node and their
    extends/implements/use edges were dropped entirely. Enum members live under
    an `enum_declaration_list` (not a `declaration_list`), so the body walk must
    reach them too.
    """
    src = (
        "<?php\n"
        "interface Identifiable {}\n"
        "interface Nameable extends Identifiable {}\n"
        "enum Suit: string implements Nameable {\n"
        "    case Hearts = 'H';\n"
        "    public function label(): string { return 'x'; }\n"
        "}\n"
        "trait Named {}\n"
        "trait Greets { use Named; }\n"
    )
    f = tmp_path / "heritage.php"
    f.write_text(src)
    r = extract_php(f)
    labels = _labels(r)
    assert "Nameable" in labels and "Suit" in labels and "Greets" in labels
    assert ("Nameable", "Identifiable") in _edge_labels(r, "inherits")
    assert ("Suit", "Nameable") in _edge_labels(r, "implements")
    assert ("Greets", "Named") in _edge_labels(r, "mixes_in")
    # enum body (enum_declaration_list) must be walked to reach enum methods
    assert ("Suit", "label") in _edge_labels(r, "method")


def test_php_property_parameter_and_return_contexts():
    r = extract_php(FIXTURES / "sample.php")
    assert ("DataProcessor", "Result") in _edge_labels(r, "references", "field")
    assert ("run", "DataProcessor") in _edge_labels(r, "references", "parameter_type")
    assert ("run", "Result") in _edge_labels(r, "references", "return_type")


def test_php_constructor_property_promotion_contexts():
    # PHP 8 constructor property promotion: a promoted param is both a
    # constructor parameter (parameter_type) and a class field (field).
    r = extract_php(FIXTURES / "sample.php")
    assert ("Service", "Result") in _edge_labels(r, "references", "field")
    assert ("__construct", "Result") in _edge_labels(r, "references", "parameter_type")
    # A non-promoted param must not leak a field edge onto the class.
    assert ("Service", "string") not in _edge_labels(r, "references", "field")


def test_php_indexes_inline_script_block(tmp_path):
    """#2320: tree-sitter-php treats an inline <script> as opaque markup, so JS
    declared there was previously entirely absent from the graph. Both
    functions and the call edge between them must now be extracted."""
    f = tmp_path / "page.php"
    f.write_text(
        "<?php\n"
        "function phpSideHelper(): string { return 'i am php'; }\n"
        "?>\n"
        "<div id=\"app\"></div>\n"
        "<script>\n"
        "function inlineJsHelper(x){ return x * 2; }\n"
        "function inlineJsCaller(y){ return inlineJsHelper(y) + 1; }\n"
        "</script>\n"
    )
    r = extract_php(f)
    labels = {n["label"] for n in r["nodes"]}
    assert "phpSideHelper()" in labels
    assert "inlineJsHelper()" in labels
    assert "inlineJsCaller()" in labels
    assert ("inlineJsCaller", "inlineJsHelper") in _edge_labels(r, "calls")


def test_php_inline_script_line_numbers_match_source(tmp_path):
    """The masking pass must preserve line numbers so a script-block symbol
    points at its real line, not line 1 or an offset guess."""
    f = tmp_path / "page.php"
    f.write_text(
        "<?php\n"
        "// line 2\n"
        "?>\n"
        "<script>\n"
        "function onLineFive() {}\n"
        "</script>\n"
    )
    r = extract_php(f)
    node = next(n for n in r["nodes"] if n["label"] == "onLineFive()")
    assert node["source_location"] == "L5"


def test_php_external_script_src_contributes_nothing(tmp_path):
    """A <script src="..."> with no inline body must not crash or fabricate a
    node — it masks to an empty region, which is valid (empty) JS. A sibling
    inline block with real content must still be extracted."""
    f = tmp_path / "page.php"
    f.write_text(
        "<?php\n"
        "function helper(): string { return 'x'; }\n"
        "?>\n"
        '<script src="app.js"></script>\n'
        "<script>\n"
        "function realFn() { return 1; }\n"
        "</script>\n"
    )
    r = extract_php(f)
    assert "error" not in r
    labels = {n["label"] for n in r["nodes"]}
    assert "helper()" in labels
    assert "realFn()" in labels


def test_php_file_without_script_block_is_unaffected(tmp_path):
    """A plain .php file with no <script> tag must not pay for or trigger the
    JS pass at all — same node/edge shape as before this fix."""
    f = tmp_path / "plain.php"
    f.write_text("<?php\nfunction plainPhpHelper(): string { return 'also php'; }\n")
    r = extract_php(f)
    assert "error" not in r
    labels = {n["label"] for n in r["nodes"]}
    assert labels == {"plain.php", "plainPhpHelper()"}


def test_php_js_name_collision_drops_the_dropped_js_nodes_edges(tmp_path):
    """Follow up finding: when a JS symbol's id collides with an existing PHP
    node (same name, one file), the JS node is correctly dropped in favor of
    the PHP one, but its edges were still being merged in unconditionally —
    an edge meant for the discarded JS symbol silently attached to the
    unrelated retained PHP node sharing its id. A JS call to the colliding
    name must vanish along with the node, not misattach to the PHP function
    of the same name (which the inline script never actually calls)."""
    f = tmp_path / "page.php"
    f.write_text(
        "<?php\n"
        "function sharedName() { return 1; }\n"
        "?>\n"
        "<script>\n"
        "function sharedName(x) { return x; }\n"
        "function jsCaller(y) { return sharedName(y); }\n"
        "</script>\n"
    )
    r = extract_php(f)
    labels = {n["label"] for n in r["nodes"]}
    # Exactly one sharedName node survives (the PHP one) -- no duplicate.
    assert labels == {"page.php", "sharedName()", "jsCaller()"}
    # The JS call to the colliding name must not appear as a calls edge at
    # all (misattaching it to the PHP node would be a wrong edge, not a
    # missing one).
    assert _edge_labels(r, "calls") == set()
    # The file's own contains edges for the surviving, non colliding JS node
    # must still be present -- the fix for the collision must not also drop
    # unrelated JS edges sourced from the shared file node.
    assert ("page.php", "jsCaller") in _edge_labels(r, "contains")


# ── Swift ────────────────────────────────────────────────────────────────────

def test_swift_no_error():
    r = extract_swift(FIXTURES / "sample.swift")
    assert "error" not in r

def test_swift_finds_class():
    r = extract_swift(FIXTURES / "sample.swift")
    assert any("DataProcessor" in l for l in _labels(r))

def test_swift_finds_protocol():
    r = extract_swift(FIXTURES / "sample.swift")
    assert any("Processor" in l for l in _labels(r))

def test_swift_finds_struct():
    r = extract_swift(FIXTURES / "sample.swift")
    assert any("Config" in l for l in _labels(r))

def test_swift_finds_methods():
    r = extract_swift(FIXTURES / "sample.swift")
    labels = _labels(r)
    assert any("addItem" in l for l in labels)
    assert any("process" in l for l in labels)

def test_swift_finds_function():
    r = extract_swift(FIXTURES / "sample.swift")
    assert any("createProcessor" in l for l in _labels(r))

def test_swift_finds_imports():
    r = extract_swift(FIXTURES / "sample.swift")
    assert "imports" in _relations(r)


def test_swift_import_edges_have_import_context():
    r = extract_swift(FIXTURES / "sample.swift")
    import_edges = _edges_with_relation(r, "imports", "imports_from")
    assert import_edges
    assert all(e.get("context") == "import" for e in import_edges)

def test_swift_no_dangling_edges():
    r = extract_swift(FIXTURES / "sample.swift")
    node_ids = {n["id"] for n in r["nodes"]}
    for e in r["edges"]:
        assert e["source"] in node_ids
        # #1327: targets must resolve to a node too, else build.py prunes the edge.
        assert e["target"] in node_ids, f"dangling target {e['target']} ({e['relation']})"


def test_swift_imports_survive_build():
    # #1327: `import Foundation` / `import UIKit` previously emitted edges to bare
    # module ids with no backing node, so build.py dropped 100% of Swift imports.
    from graphify.build import build_from_json
    r = extract_swift(FIXTURES / "sample.swift")
    import_edges = [e for e in r["edges"] if e["relation"] == "imports"]
    assert import_edges, "extractor should emit Swift import edges"
    node_ids = {n["id"] for n in r["nodes"]}
    for e in import_edges:
        assert e["target"] in node_ids  # synthesized module node exists
    # Imported modules are tagged type=module (anchor nodes, #1327/#1330).
    module_labels = {n["label"] for n in r["nodes"] if n.get("type") == "module"}
    assert {"Foundation", "UIKit"} <= module_labels
    # No private bookkeeping key should leak into output edges.
    assert all("_import_label" not in e for e in r["edges"])
    # Edges must survive the build (which prunes edges with unknown endpoints).
    G = build_from_json(r)
    surviving = [
        (u, v) for u, v, d in G.edges(data=True) if d.get("relation") == "imports"
    ]
    assert surviving, "Swift import edges must survive build_from_json (#1327)"

def test_swift_finds_actor():
    r = extract_swift(FIXTURES / "sample.swift")
    assert any("CacheManager" in l for l in _labels(r))

def test_swift_finds_enum():
    r = extract_swift(FIXTURES / "sample.swift")
    assert any("NetworkError" in l for l in _labels(r))

def test_swift_finds_enum_methods():
    r = extract_swift(FIXTURES / "sample.swift")
    assert any("describe" in l for l in _labels(r))

def test_swift_finds_enum_cases():
    r = extract_swift(FIXTURES / "sample.swift")
    labels = _labels(r)
    assert any("timeout" in l for l in labels)
    assert any("connectionFailed" in l for l in labels)

def test_swift_enum_cases_have_case_of_edge():
    r = extract_swift(FIXTURES / "sample.swift")
    case_edges = [e for e in r["edges"] if e["relation"] == "case_of"]
    assert len(case_edges) >= 2

def test_swift_enum_associated_value_type_emits_references():
    r = extract_swift(FIXTURES / "sample.swift")
    assert ("NetworkError", "Config") in _edge_labels(r, "references", "type")

def test_swift_finds_deinit():
    r = extract_swift(FIXTURES / "sample.swift")
    assert any("deinit" in l for l in _labels(r))

def test_swift_finds_subscript():
    r = extract_swift(FIXTURES / "sample.swift")
    assert any("subscript" in l for l in _labels(r))

def test_swift_extension_methods_attach_to_type():
    r = extract_swift(FIXTURES / "sample.swift")
    node_by_id = {n["id"]: n["label"] for n in r["nodes"]}
    method_edges = [e for e in r["edges"] if e["relation"] == "method"]
    found = False
    for e in method_edges:
        src_label = node_by_id.get(e["source"], "")
        tgt_label = node_by_id.get(e["target"], "")
        if "Config" in src_label and "isValid" in tgt_label:
            found = True
            break
    assert found, "extension method isValid should attach to Config"

def test_swift_extension_does_not_duplicate_type_node():
    r = extract_swift(FIXTURES / "sample.swift")
    config_nodes = [n for n in r["nodes"] if n["label"] == "Config"]
    assert len(config_nodes) == 1, f"Config should appear once, got {len(config_nodes)}"

def test_swift_protocol_conformance_emits_implements():
    r = extract_swift(FIXTURES / "sample.swift")
    assert ("DataProcessor", "Processor") in _edge_labels(r, "implements")


def test_swift_extension_conformance_emits_implements():
    r = extract_swift(FIXTURES / "sample.swift")
    assert ("DataProcessor", "Loggable") in _edge_labels(r, "implements")


def test_swift_splits_inherits_and_implements():
    r = extract_swift(FIXTURES / "sample.swift")
    assert ("DataProcessor", "BaseProcessor") in _edge_labels(r, "inherits")
    assert ("DataProcessor", "Processor") in _edge_labels(r, "implements")


def test_swift_parameter_return_generic_and_field_contexts():
    r = extract_swift(FIXTURES / "sample.swift")
    assert ("run", "DataProcessor") in _edge_labels(r, "references", "parameter_type")
    assert ("run", "Result") in _edge_labels(r, "references", "return_type")
    assert ("run", "DataProcessor") in _edge_labels(r, "references", "generic_arg")
    assert ("DataProcessor", "Result") in _edge_labels(r, "references", "field")

def test_swift_emits_calls():
    r = extract_swift(FIXTURES / "sample.swift")
    calls = _calls(r)
    assert any("process" in src and "validate" in tgt for src, tgt in calls)

def test_swift_call_edges_have_call_context():
    r = extract_swift(FIXTURES / "sample.swift")
    call_edges = _edges_with_relation(r, "calls")
    assert call_edges
    assert all(e.get("context") == "call" for e in call_edges)


def test_swift_call_that_is_an_operator_operand_is_kept(tmp_path):
    """tree-sitter-swift parses `base + bonus()` as `(base + bonus)()` and
    `!isEmpty()` as `(!isEmpty)()`: the callee slot holds the operator
    expression, so the call to its last operand was dropped."""
    f = tmp_path / "Validator.swift"
    f.write_text("""\
final class Validator {
    var base: Int { 1 }
    func check() -> Bool { return !isEmpty() }
    func total() -> Int { return base + bonus() }
    func scaled() -> Int { return base * self.factor() }
    func mixed() -> Int { return base + base * factor() }
    func implicit() -> Other { return .make() }
    func isEmpty() -> Bool { false }
    func bonus() -> Int { 1 }
    func factor() -> Int { 2 }
    func make() -> Int { 3 }
}
""")
    calls = _calls(extract_swift(f))
    assert (".check()", ".isEmpty()") in calls
    assert (".total()", ".bonus()") in calls
    assert (".scaled()", ".factor()") in calls
    assert (".mixed()", ".factor()") in calls
    # `.make()` is an implicit member of `Other`, not a call on self.
    assert (".implicit()", ".make()") not in calls


def test_swift_extension_across_files_merges_into_canonical_type():
    """`extension Foo` in a separate file from `class Foo` must resolve to a
    single Foo node. tree-sitter-swift parses both as `class_declaration` and
    node ids carry the file stem, so without a corpus-level merge each file
    would emit its own Foo."""
    from graphify.extract import extract
    paths = sorted((FIXTURES / "swift_cross_file").glob("*.swift"))
    r = extract(paths, cache_root=Path("/tmp/graphify-test-no-cache"))
    foo_nodes = [n for n in r["nodes"] if n["label"] == "Foo"]
    assert len(foo_nodes) == 1, f"Foo should appear once, got {len(foo_nodes)}: {[n['id'] for n in foo_nodes]}"
    foo_id = foo_nodes[0]["id"]
    method_targets = {
        e["target"] for e in r["edges"]
        if e["relation"] == "method" and e["source"] == foo_id
    }
    method_labels = {n["label"] for n in r["nodes"] if n["id"] in method_targets}
    assert any("one" in l for l in method_labels), f"one() should attach to Foo, got {method_labels}"
    assert any("two" in l for l in method_labels), f"extension method two() should attach to Foo, got {method_labels}"


# ── Elixir ────────────────────────────────────────────────────────────────────

from graphify.extract import extract_elixir

def test_elixir_finds_module():
    r = extract_elixir(FIXTURES / "sample.ex")
    assert "error" not in r
    labels = [n["label"] for n in r["nodes"]]
    assert any("MyApp.Accounts.User" in l for l in labels)

def test_elixir_finds_functions():
    r = extract_elixir(FIXTURES / "sample.ex")
    labels = [n["label"] for n in r["nodes"]]
    assert any("create" in l for l in labels)
    assert any("find" in l for l in labels)
    assert any("validate" in l for l in labels)

def test_elixir_finds_imports():
    r = extract_elixir(FIXTURES / "sample.ex")
    import_edges = [e for e in r["edges"] if e["relation"] == "imports"]
    assert len(import_edges) >= 2


def test_elixir_import_edges_have_import_context():
    r = extract_elixir(FIXTURES / "sample.ex")
    import_edges = _edges_with_relation(r, "imports", "imports_from")
    assert import_edges
    assert all(e.get("context") == "import" for e in import_edges)


def test_elixir_multi_alias_expands():
    """`alias Foo.{Bar, Baz}` must emit one imports edge per expanded module.

    The brace form is a `dot` node with a trailing `tuple`; the single-alias
    handler only matched a bare `alias` child, so every multi-alias import was
    silently dropped.
    """
    r = extract_elixir(FIXTURES / "sample.ex")
    import_segs = [
        e["target"].rsplit("_", 1)[-1]
        for e in r["edges"] if e["relation"] == "imports"
    ]
    # from `alias MyApp.Schemas.{Account, Token}`
    assert "account" in import_segs, "MyApp.Schemas.Account import missing"
    assert "token" in import_segs, "MyApp.Schemas.Token import missing"

def test_elixir_finds_calls():
    r = extract_elixir(FIXTURES / "sample.ex")
    calls = {(e["source"], e["target"]) for e in r["edges"] if e["relation"] == "calls"}
    labels = {n["id"]: n["label"] for n in r["nodes"]}
    assert any("create" in labels.get(src, "") and "validate" in labels.get(tgt, "") for src, tgt in calls)


def test_elixir_call_edges_have_call_context():
    r = extract_elixir(FIXTURES / "sample.ex")
    call_edges = _edges_with_relation(r, "calls")
    assert call_edges
    assert all(e.get("context") == "call" for e in call_edges)

def test_elixir_method_edges():
    r = extract_elixir(FIXTURES / "sample.ex")
    methods = [e for e in r["edges"] if e["relation"] == "method"]
    assert len(methods) >= 3


def test_elixir_guarded_single_clause_is_extracted(tmp_path):
    """A function whose only clause has a `when` guard must still get a node.

    tree-sitter-elixir wraps `def f(x) when guard` in a `binary_operator`,
    so the head is not a direct `call` child of `arguments`. Multi-clause
    functions survive via an unguarded clause; a single guarded clause
    was dropped entirely (#3111).
    """
    src = tmp_path / "demo.ex"
    src.write_text(
        "defmodule Demo do\n"
        "  def plain(x) do\n"
        "    x + 1\n"
        "  end\n"
        "\n"
        "  def guarded(x) when is_integer(x) do\n"
        "    x + 1\n"
        "  end\n"
        "\n"
        "  def mixed(x) when is_integer(x) do\n"
        "    x + 1\n"
        "  end\n"
        "\n"
        "  def mixed(_), do: :error\n"
        "\n"
        "  defp guarded_private(x) when is_binary(x) do\n"
        "    String.upcase(x)\n"
        "  end\n"
        "end\n"
    )
    r = extract_elixir(src)
    assert "error" not in r
    labels = {(n.get("label") or "").rstrip("()") for n in r["nodes"]}
    assert "plain" in labels
    assert "mixed" in labels
    assert "guarded" in labels, f"single-clause guarded def dropped: {sorted(labels)}"
    assert "guarded_private" in labels, (
        f"single-clause guarded defp dropped: {sorted(labels)}"
    )


def test_elixir_defmacro_and_defguard_are_extracted(tmp_path):
    """`defmacro`/`defmacrop`/`defguard`/`defguardp` must become member nodes.

    They define named, invocable members with the same head shape as `def`/`defp`
    (a `call` head, optionally wrapped in a `when` binary_operator), but only
    def/defp were handled — so macros and guard macros fell through to the generic
    recursion and were dropped entirely. The member was never a node, and a call
    to a locally-defined macro had nothing to resolve to.
    """
    src = tmp_path / "macros.ex"
    src.write_text(
        "defmodule MyMod do\n"
        "  defmacro trace(expr) do\n"
        "    quote do: unquote(expr)\n"
        "  end\n"
        "\n"
        "  defmacrop priv_macro(x) do\n"
        "    quote do: unquote(x)\n"
        "  end\n"
        "\n"
        "  defguard is_even(x) when is_integer(x) and rem(x, 2) == 0\n"
        "\n"
        "  defguardp is_small(x) when is_integer(x) and x < 10\n"
        "\n"
        "  def run(x) do\n"
        "    trace(priv_macro(x))\n"
        "  end\n"
        "end\n"
    )
    r = extract_elixir(src)
    assert "error" not in r
    labels = {(n.get("label") or "").rstrip("()") for n in r["nodes"]}
    assert "trace" in labels, f"defmacro dropped: {sorted(labels)}"
    assert "priv_macro" in labels, f"defmacrop dropped: {sorted(labels)}"
    assert "is_even" in labels, f"defguard dropped: {sorted(labels)}"
    assert "is_small" in labels, f"defguardp dropped: {sorted(labels)}"
    # A call to a locally-defined macro now resolves to the macro's node.
    calls = _calls(r)
    assert ("run()", "trace()") in calls


def test_elixir_protocol_and_impl_are_extracted(tmp_path):
    """`defprotocol`/`defimpl` are module-like containers. Before they were
    handled, the protocol and implementation nodes were never minted and their
    functions leaked onto the FILE node instead of their container."""
    src = tmp_path / "sizeable.ex"
    src.write_text(
        "defprotocol Sizeable do\n"
        "  def size(data)\n"
        "end\n"
        "\n"
        "defimpl Sizeable, for: List do\n"
        "  def size(data), do: length(data)\n"
        "end\n"
    )
    r = extract_elixir(src)
    assert "error" not in r

    file_nid = next(n["id"] for n in r["nodes"] if n["label"] == "sizeable.ex")
    labels = {n["label"] for n in r["nodes"]}
    assert "Sizeable" in labels
    assert "Sizeable (for List)" in labels

    lab = {n["id"]: n["label"] for n in r["nodes"]}
    method_pairs = {
        (lab.get(e["source"]), lab.get(e["target"]))
        for e in r["edges"] if e["relation"] == "method"
    }
    # the callback and the implementation function belong to their containers
    assert ("Sizeable", "size()") in method_pairs
    assert ("Sizeable (for List)", "size()") in method_pairs
    # ...and NOT to the file (the pre-fix symptom)
    assert not [
        e for e in r["edges"]
        if e["source"] == file_nid and lab.get(e["target"]) == "size()"
    ]
    # the implementation is linked to the protocol it satisfies
    impl_pairs = {
        (lab.get(e["source"]), lab.get(e["target"]))
        for e in r["edges"] if e["relation"] == "implements"
    }
    assert ("Sizeable (for List)", "Sizeable") in impl_pairs


def test_elixir_protocol_impl_produce_no_dangling_edges(tmp_path):
    """An implementation of a protocol defined in ANOTHER file must not leave a
    dangling `implements` edge behind."""
    src = tmp_path / "impl_only.ex"
    src.write_text(
        "defimpl Sizeable, for: Map do\n"
        "  def size(data), do: map_size(data)\n"
        "end\n"
    )
    r = extract_elixir(src)
    ids = {n["id"] for n in r["nodes"]}
    for e in r["edges"]:
        if e["relation"] == "imports":
            continue
        assert e["source"] in ids and e["target"] in ids, e


# ── Objective-C ──────────────────────────────────────────────────────────────
from graphify.extract import extract_objc


def test_objc_finds_interface():
    r = extract_objc(FIXTURES / "sample.m")
    labels = [n["label"] for n in r["nodes"]]
    assert "Animal" in labels


def test_objc_finds_subclass():
    r = extract_objc(FIXTURES / "sample.m")
    labels = [n["label"] for n in r["nodes"]]
    assert "Dog" in labels


def test_objc_finds_methods():
    r = extract_objc(FIXTURES / "sample.m")
    labels = [n["label"] for n in r["nodes"]]
    assert any("speak" in l or "fetch" in l or "initWithName" in l for l in labels)


def test_objc_finds_imports():
    r = extract_objc(FIXTURES / "sample.m")
    import_edges = [e for e in r["edges"] if e["relation"] == "imports"]
    assert len(import_edges) >= 1


def test_objc_import_edges_have_import_context():
    r = extract_objc(FIXTURES / "sample.m")
    import_edges = _edges_with_relation(r, "imports", "imports_from")
    assert import_edges
    assert all(e.get("context") == "import" for e in import_edges)


def test_objc_inherits_edge():
    r = extract_objc(FIXTURES / "sample.m")
    inherits = [e for e in r["edges"] if e["relation"] == "inherits"]
    assert len(inherits) >= 1


def test_objc_splits_inherits_and_implements():
    r = extract_objc(FIXTURES / "sample.m")
    assert ("Animal", "NSObject") in _edge_labels(r, "inherits")
    assert ("Dog", "Animal") in _edge_labels(r, "inherits")
    assert ("Animal", "SampleDelegate") in _edge_labels(r, "implements")


def test_objc_protocol_adopts_protocol():
    """`@protocol Derived <Base>` must emit an implements edge Derived->Base.
    Protocol-on-protocol adoption nests under a protocol_reference_list node
    (distinct from the parameterized_arguments node used by @interface
    adoption), so the edge was previously dropped. Protocol nodes are labeled
    `<Name>`, so the edge reads (<Derived>, <Base>)."""
    r = extract_objc(FIXTURES / "sample.m")
    assert ("<Derived>", "<Base>") in _edge_labels(r, "implements")


def test_objc_property_type_context():
    r = extract_objc(FIXTURES / "sample.m")
    assert ("Animal", "NSString") in _edge_labels(r, "references", "field")


def test_objc_no_dangling_edges():
    r = extract_objc(FIXTURES / "sample.m")
    node_ids = {n["id"] for n in r["nodes"]}
    for e in r["edges"]:
        assert e["source"] in node_ids, f"Dangling source: {e}"


def test_objc_resolves_self_method_calls():
    """`[self speak]` inside Dog.fetch must produce a calls edge. The method-body
    second pass was dead code for ObjC because the grammar emits a simple selector
    as `identifier`, not `selector`/`keyword_argument_list` (#1475)."""
    r = extract_objc(FIXTURES / "sample.m")
    nid2label = {n["id"]: n["label"] for n in r["nodes"]}
    calls = [nid2label.get(e["target"]) for e in r["edges"] if e["relation"] == "calls"]
    assert any(t and "speak" in t for t in calls), calls


def test_objc_class_method_labeled_with_plus(tmp_path):
    """`+ (…)shared` is a class method and must be labeled +shared, not -shared (#1475)."""
    p = tmp_path / "S.m"
    p.write_text("@implementation S\n+ (instancetype)shared { return nil; }\n- (void)go { }\n@end\n")
    labels = {n["label"] for n in extract_objc(p)["nodes"]}
    assert "+shared" in labels and "-go" in labels


def test_objc_compound_selector_call_resolves(tmp_path):
    """A compound message `[self a:x b:y]` resolves to the compound method def (#1475)."""
    p = tmp_path / "V.m"
    p.write_text(
        "@implementation V\n"
        "- (void)tableView:(id)tv numberOfRowsInSection:(int)s { }\n"
        "- (void)go { [self tableView:nil numberOfRowsInSection:0]; }\n"
        "@end\n"
    )
    r = extract_objc(p)
    nid2label = {n["id"]: n["label"] for n in r["nodes"]}
    calls = [nid2label.get(e["target"]) for e in r["edges"] if e["relation"] == "calls"]
    assert any(t and "tableViewnumberOfRowsInSection" in t for t in calls), calls


def test_objc_generic_property_type_extracted(tmp_path):
    """`NSArray<Product *> *` must reference the element type Product (and the
    container NSArray); the generic wrapper made the type invisible before (#1475)."""
    p = tmp_path / "M.h"
    p.write_text("@interface M : NSObject\n@property (strong) NSArray<Product *> *items;\n@end\n")
    refs = _edge_labels(extract_objc(p), "references", "field")
    assert ("M", "Product") in refs
    assert ("M", "NSArray") in refs


def test_objc_module_import_edge(tmp_path):
    """`@import Foundation;` / `@import UIKit.UIView;` produce imports edges (#1475)."""
    from graphify.extract import _make_id
    p = tmp_path / "X.m"
    p.write_text("@import Foundation;\n@import UIKit.UIView;\n@implementation X\n@end\n")
    targets = {e["target"] for e in extract_objc(p)["edges"] if e["relation"] == "imports"}
    assert _make_id("Foundation") in targets and _make_id("UIKit") in targets


def test_objc_header_dispatch_routes_objc_not_c(tmp_path):
    """An ObjC `.h` (has @interface) routes to extract_objc; a plain C `.h` stays
    on extract_c, so C/C++ headers are never hijacked by the sniff (#1475)."""
    from graphify.extract import _get_extractor, extract_objc as _eo, extract_c as _ec
    objc_h = tmp_path / "AppDelegate.h"
    objc_h.write_text("@interface AppDelegate : NSObject <UIApplicationDelegate>\n@end\n")
    c_h = tmp_path / "util.h"
    c_h.write_text("#include <stdio.h>\nint add(int a, int b);\nstruct Point { int x; };\n")
    assert _get_extractor(objc_h) is _eo
    assert _get_extractor(c_h) is _ec


def test_objc_ns_assume_nonnull_macro_does_not_break_parsing(tmp_path):
    """`NS_ASSUME_NONNULL_BEGIN` before `@interface` made tree-sitter-objc fail to
    emit a class_interface node, swallowing the whole interface; blanking the
    argument-less macro restores it (#1475)."""
    p = tmp_path / "AlertManager.h"
    p.write_text(
        "#import <Foundation/Foundation.h>\n"
        "NS_ASSUME_NONNULL_BEGIN\n"
        "@class Other;\n"
        "@interface AlertManager : NSObject\n"
        "- (void)show;\n"
        "@end\n"
        "NS_ASSUME_NONNULL_END\n"
    )
    r = extract_objc(p)
    labels = {n["label"] for n in r["nodes"]}
    assert "AlertManager" in labels
    assert ("AlertManager", "NSObject") in _edge_labels(r, "inherits")
    # `@class Other;` is only a forward declaration; it must not mint a class node.
    assert "Other" not in labels


def test_objc_macro_free_header_unchanged(tmp_path):
    """A macro-free header still parses exactly as before (regression)."""
    p = tmp_path / "Plain.h"
    p.write_text(
        "@interface Plain : NSObject\n"
        "- (void)go;\n"
        "@end\n"
    )
    r = extract_objc(p)
    labels = {n["label"] for n in r["nodes"]}
    assert "Plain" in labels
    assert ("Plain", "NSObject") in _edge_labels(r, "inherits")


def test_objc_quoted_import_edges_resolve_to_real_nodes(tmp_path):
    """Quoted `#import "X.h"` edges must target the real (disambiguated) file node id,
    not the bare stem, which gets salted away when a `.h`/`.m` pair exists and left
    the import edge dangling (#1475)."""
    from graphify.extract import extract
    (tmp_path / "Product.h").write_text("@interface Product : NSObject\n@end\n")
    (tmp_path / "Product.m").write_text("#import \"Product.h\"\n@implementation Product\n@end\n")
    (tmp_path / "Order.h").write_text("@interface Order : NSObject\n@end\n")
    (tmp_path / "Order.m").write_text("#import \"Order.h\"\n@implementation Order\n@end\n")
    consumer_a = tmp_path / "ConsumerA.m"
    consumer_a.write_text("#import \"Product.h\"\n@implementation ConsumerA\n@end\n")
    consumer_b = tmp_path / "ConsumerB.m"
    consumer_b.write_text("#import \"Order.h\"\n@implementation ConsumerB\n@end\n")
    files = [
        tmp_path / "Product.h", tmp_path / "Product.m",
        tmp_path / "Order.h", tmp_path / "Order.m",
        consumer_a, consumer_b,
    ]
    r = extract(files, parallel=False)
    node_ids = {n["id"] for n in r["nodes"]}
    id_to_label = {n["id"]: n.get("label", "") for n in r["nodes"]}
    import_edges = [e for e in r["edges"] if e["relation"] in ("imports", "imports_from")]
    assert import_edges
    for e in import_edges:
        # No dangling targets...
        assert e["target"] in node_ids, f"dangling import target: {e}"
        # ...and no self-loops: a `.m` importing its own `.h` must resolve to the
        # header file node, not get salted back to the importing `.m` (#1475).
        assert e["source"] != e["target"], f"self-loop import edge: {e}"
        # every quoted import targets a header (.h) file node
        assert str(id_to_label.get(e["target"], "")).endswith(".h"), (
            f"import target is not a header file node: {e} -> {id_to_label.get(e['target'])}"
        )
    # the self-import (Product.m -> Product.h) specifically lands on the .h variant
    prod_imports = [e for e in import_edges if id_to_label.get(e["source"], "").endswith("Product.m")]
    assert prod_imports and all(id_to_label.get(e["target"]) == "Product.h" for e in prod_imports), (
        f"Product.m should import the Product.h node, got {[(id_to_label.get(e['source']), id_to_label.get(e['target'])) for e in prod_imports]}"
    )


def test_objc_alloc_init_emits_type_reference(tmp_path):
    """`[[Foo alloc] init]` must emit a `references` edge to the project class Foo (#1475)."""
    from graphify.extract import extract
    (tmp_path / "Foo.h").write_text("@interface Foo : NSObject\n@end\n")
    (tmp_path / "Foo.m").write_text("#import \"Foo.h\"\n@implementation Foo\n@end\n")
    user = tmp_path / "User.m"
    user.write_text(
        "#import \"Foo.h\"\n"
        "@implementation User\n"
        "- (void)build { Foo *x = [[Foo alloc] init]; }\n"
        "@end\n"
    )
    r = extract([tmp_path / "Foo.h", tmp_path / "Foo.m", user], parallel=False)
    assert ("-build", "Foo") in _edge_labels(r, "references")


def test_objc_alloc_init_unknown_class_no_resolved_edge(tmp_path):
    """`[[Unknown alloc] init]` with no such class must not produce a resolved
    reference edge (the sourceless stub is collapsed only when a real class exists)."""
    p = tmp_path / "Caller.m"
    p.write_text(
        "@implementation Caller\n"
        "- (void)build { id x = [[Unknown alloc] init]; }\n"
        "- (void)other { [self build]; [x doStuff]; }\n"
        "@end\n"
    )
    r = extract_objc(p)
    # The single-file extractor emits the edge to a sourceless stub; assert there is
    # no resolved reference to a *real* (sourced) Unknown node and that ordinary
    # selector sends ([self build] / [x doStuff]) produce no alloc reference.
    sourced_ids = {n["id"] for n in r["nodes"] if n.get("source_file")}
    refs = [e for e in r["edges"] if e["relation"] == "references"]
    for e in refs:
        assert e["target"] not in sourced_ids, f"unexpected resolved ref: {e}"


def test_objc_dot_syntax_property_accesses_edge(tmp_path):
    """self.name dot-syntax resolves to an accesses edge within the same class."""
    p = tmp_path / "Dog.m"
    p.write_text(
        "@implementation Dog\n"
        "- (NSString *)name { return @\"Rex\"; }\n"
        "- (void)greet { NSLog(@\"%@\", self.name); }\n"
        "@end\n"
    )
    r = extract_objc(p)
    accesses = [(e["source"], e["target"]) for e in r["edges"]
                if e["relation"] == "accesses"]
    nid2label = {n["id"]: n["label"] for n in r["nodes"]}
    assert len(accesses) == 1
    assert nid2label[accesses[0][1]] == "-name"


def test_objc_dot_syntax_no_fanout_two_same_named_properties(tmp_path):
    """Two classes each declaring -name: self.name in A must NOT fan out to B's -name."""
    p = tmp_path / "AB.m"
    p.write_text(
        "@implementation A\n"
        "- (NSString *)name { return @\"A\"; }\n"
        "- (void)show { NSLog(@\"%@\", self.name); }\n"
        "@end\n"
        "@implementation B\n"
        "- (NSString *)name { return @\"B\"; }\n"
        "- (void)show { NSLog(@\"%@\", self.name); }\n"
        "@end\n"
    )
    r = extract_objc(p)
    accesses = [e for e in r["edges"] if e["relation"] == "accesses"]
    assert len(accesses) == 2, f"expected 2 scoped accesses, got {len(accesses)}: {accesses}"
    nid2label = {n["id"]: n["label"] for n in r["nodes"]}
    for e in accesses:
        src_label = nid2label[e["source"]]
        tgt_label = nid2label[e["target"]]
        assert src_label == "-show" and tgt_label == "-name"


def test_objc_dot_syntax_unresolvable_property_zero_edges(tmp_path):
    """Accessing a property not defined in the current class produces zero accesses edges."""
    p = tmp_path / "X.m"
    p.write_text(
        "@implementation X\n"
        "- (void)run { NSLog(@\"%@\", self.missing); }\n"
        "@end\n"
    )
    r = extract_objc(p)
    accesses = [e for e in r["edges"] if e["relation"] == "accesses"]
    assert len(accesses) == 0


def test_objc_selector_expression_calls_edge(tmp_path):
    """@selector(uniqueMethod) with exactly one match produces a calls edge."""
    p = tmp_path / "Sched.m"
    p.write_text(
        "@implementation Sched\n"
        "- (void)fetch { }\n"
        "- (void)schedule { [self performSelector:@selector(fetch)]; }\n"
        "@end\n"
    )
    r = extract_objc(p)
    nid2label = {n["id"]: n["label"] for n in r["nodes"]}
    sel_calls = [(nid2label.get(e["source"]), nid2label.get(e["target"]))
                 for e in r["edges"]
                 if e["relation"] == "calls" and e.get("context") == "call"]
    assert ("-schedule", "-fetch") in sel_calls


def test_objc_selector_no_fanout_two_same_named_methods(tmp_path):
    """@selector(doThing) with two doThing methods must emit zero calls edges."""
    p = tmp_path / "Dual.m"
    p.write_text(
        "@implementation A\n"
        "- (void)doThing { }\n"
        "- (void)run { [self performSelector:@selector(doThing)]; }\n"
        "@end\n"
        "@implementation B\n"
        "- (void)doThing { }\n"
        "@end\n"
    )
    r = extract_objc(p)
    nid2label = {n["id"]: n["label"] for n in r["nodes"]}
    sel_edges = [e for e in r["edges"]
                 if e["relation"] == "calls"
                 and nid2label.get(e["target"], "").endswith("doThing")]
    assert len(sel_edges) == 0, f"expected 0 selector edges with ambiguous name, got {sel_edges}"


def test_objc_dot_syntax_substring_sibling_exact_match(tmp_path):
    """A substring-colliding sibling must neither be falsely matched nor suppress
    the real match: `self.name` with both `-name` and `-surname` present resolves
    to `-name` ONLY (exact id, not a `endswith` suffix) (#1475)."""
    p = tmp_path / "Person.m"
    p.write_text(
        "@implementation Person\n"
        "- (NSString *)name { return @\"n\"; }\n"
        "- (NSString *)surname { return @\"s\"; }\n"
        "- (void)show { NSLog(@\"%@\", self.name); }\n"
        "@end\n"
    )
    r = extract_objc(p)
    nid2label = {n["id"]: n["label"] for n in r["nodes"]}
    accesses = [(nid2label.get(e["source"]), nid2label.get(e["target"]))
                for e in r["edges"] if e["relation"] == "accesses"]
    assert ("-show", "-name") in accesses, f"self.name must resolve to -name: {accesses}"
    assert ("-show", "-surname") not in accesses, f"self.name must NOT match -surname: {accesses}"


def test_objc_selector_substring_method_exact_match(tmp_path):
    """@selector(doThing) must resolve to `-doThing` exactly, not be suppressed by
    a substring-colliding `-reallyDoThing` (exact match, not suffix) (#1475)."""
    p = tmp_path / "Worker.m"
    p.write_text(
        "@implementation Worker\n"
        "- (void)doThing { }\n"
        "- (void)reallyDoThing { }\n"
        "- (void)run { [self performSelector:@selector(doThing)]; }\n"
        "@end\n"
    )
    r = extract_objc(p)
    nid2label = {n["id"]: n["label"] for n in r["nodes"]}
    sel_calls = [(nid2label.get(e["source"]), nid2label.get(e["target"]))
                 for e in r["edges"]
                 if e["relation"] == "calls" and e.get("context") == "call"]
    assert ("-run", "-doThing") in sel_calls, f"@selector(doThing) must resolve to -doThing: {sel_calls}"
    assert ("-run", "-reallyDoThing") not in sel_calls


# ---------------------------------------------------------------------------
# Go
# ---------------------------------------------------------------------------

def test_go_receiver_methods_share_type_node():
    """Methods on the same receiver type must share one canonical type node."""
    r = extract_go(FIXTURES / "sample.go")
    server_nodes = [n for n in r["nodes"] if n["label"] == "Server"]
    # Both Start() and Stop() are on *Server — should produce exactly one Server node
    assert len(server_nodes) == 1

def test_go_receiver_uses_pkg_scope():
    """Type node id should be scoped to directory, not file stem."""
    r = extract_go(FIXTURES / "sample.go")
    server_nodes = [n for n in r["nodes"] if n["label"] == "Server"]
    assert server_nodes
    # Should NOT contain the file stem "sample" in the type node id
    assert "sample" not in server_nodes[0]["id"].split(":")[0]


def test_go_interface_embedding_emits_embeds():
    """`type ReaderLogger interface { Logger; Reader }` embeds both interfaces."""
    r = extract_go(FIXTURES / "sample.go")
    embeds = _edge_labels(r, "embeds")
    assert ("ReaderLogger", "Logger") in embeds
    assert ("ReaderLogger", "Reader") in embeds


def test_go_struct_embedding_emits_embeds():
    """`type DataProcessor struct { BaseProcessor }` embeds the base struct."""
    r = extract_go(FIXTURES / "sample.go")
    assert ("DataProcessor", "BaseProcessor") in _edge_labels(r, "embeds")


def test_go_interface_type_union_is_not_embedding(tmp_path):
    """A generics type-set constraint (`A | B`) is NOT interface embedding.

    Go only allows *interfaces* to be embedded, and each embed is its own
    element. A union of type terms (`MyInt | MyFloat`) is a constraint type
    set that can never be embedded, so its terms must not emit `embeds`
    heritage edges. They are reclassified as `references` (type_constraint)
    so the type link is preserved without asserting false composition.
    """
    source = tmp_path / "constraint.go"
    source.write_text(
        "package p\n"
        "type MyInt int\n"
        "type MyFloat float64\n"
        "type Number interface {\n"
        "\tMyInt | MyFloat\n"
        "}\n"
    )
    r = extract_go(source)
    embeds = _edge_labels(r, "embeds")
    assert ("Number", "MyInt") not in embeds
    assert ("Number", "MyFloat") not in embeds
    refs = _edge_labels(r, "references", "type_constraint")
    assert ("Number", "MyInt") in refs
    assert ("Number", "MyFloat") in refs


# ---------------------------------------------------------------------------
# Julia
# ---------------------------------------------------------------------------

def test_julia_finds_module():
    r = extract_julia(FIXTURES / "sample.jl")
    labels = [n["label"] for n in r["nodes"]]
    assert "Geometry" in labels


def test_julia_finds_structs():
    r = extract_julia(FIXTURES / "sample.jl")
    labels = [n["label"] for n in r["nodes"]]
    assert "Point" in labels
    assert "Circle" in labels


def test_julia_finds_abstract_type():
    r = extract_julia(FIXTURES / "sample.jl")
    labels = [n["label"] for n in r["nodes"]]
    assert "Shape" in labels


def test_julia_finds_functions():
    r = extract_julia(FIXTURES / "sample.jl")
    labels = [n["label"] for n in r["nodes"]]
    assert any("area" in l for l in labels)
    assert any("distance" in l for l in labels)


def test_julia_finds_short_function():
    r = extract_julia(FIXTURES / "sample.jl")
    labels = [n["label"] for n in r["nodes"]]
    assert any("perimeter" in l for l in labels)


def test_julia_finds_imports():
    r = extract_julia(FIXTURES / "sample.jl")
    import_edges = [e for e in r["edges"] if e["relation"] == "imports"]
    assert len(import_edges) >= 1


def test_julia_import_edges_have_import_context():
    r = extract_julia(FIXTURES / "sample.jl")
    import_edges = _edges_with_relation(r, "imports", "imports_from")
    assert import_edges
    assert all(e.get("context") == "import" for e in import_edges)


def test_julia_qualified_and_relative_imports():
    """Qualified (`using Base.Threads`) and relative (`using ..Mod`) imports
    must emit edges.

    The handler only matched bare identifiers, so scoped_identifier and
    import_path forms — and the scoped package of a selected_import — were
    silently dropped.
    """
    r = extract_julia(FIXTURES / "sample.jl")
    targets = [e["target"] for e in r["edges"] if e["relation"] == "imports"]
    assert any("base_threads" in t for t in targets), "qualified import Base.Threads missing"
    assert any("parentmodule" in t for t in targets), "relative import ParentModule missing"


def test_julia_finds_inherits():
    r = extract_julia(FIXTURES / "sample.jl")
    inherits = [e for e in r["edges"] if e["relation"] == "inherits"]
    assert len(inherits) >= 1


def test_julia_abstract_concrete_hierarchy_inherits():
    r = extract_julia(FIXTURES / "sample.jl")
    assert ("Point", "Shape") in _edge_labels(r, "inherits")
    assert ("Circle", "Shape") in _edge_labels(r, "inherits")


def test_julia_abstract_type_with_supertype_is_extracted(tmp_path):
    """`abstract type Dog <: Animal end` must yield a node and an inherits edge.

    The abstract-type path only matched a bare `identifier` type_head, so the
    subtyping form (a `binary_expression`) dropped the type entirely — losing an
    intermediate node in the dispatch hierarchy and the inheritance edge with it.
    """
    f = tmp_path / "types.jl"
    f.write_text(
        "abstract type Animal end\n"
        "abstract type Dog <: Animal end\n"
    )
    r = extract_julia(f)
    assert "error" not in r
    assert "Dog" in [n["label"] for n in r["nodes"]], "abstract subtype node dropped"
    assert ("Dog", "Animal") in _edge_labels(r, "inherits"), "abstract inherits edge dropped"


def test_julia_macro_definition_is_extracted(tmp_path):
    """`macro name(...) ... end` must be a definition, with the calls in its
    body attributed to it. Macros are first-class Julia definitions and were
    dropped entirely."""
    f = tmp_path / "macros.jl"
    f.write_text(
        "function helper(x)\n"
        "    return x + 1\n"
        "end\n"
        "macro sayhello(name)\n"
        "    return :( helper($name) )\n"
        "end\n"
    )
    r = extract_julia(f)
    assert "error" not in r
    labels = [n["label"] for n in r["nodes"]]
    assert "@sayhello" in labels, "macro definition dropped"
    # the macro body's call to a helper is credited to the macro, not a self-loop
    assert ("@sayhello", "helper") in _edge_labels(r, "calls")
    assert ("@sayhello", "@sayhello") not in _edge_labels(r, "calls")


def test_julia_where_clause_functions_are_extracted(tmp_path):
    """Methods with a `where` clause (long and short form) must be extracted with
    their body calls. The `where` clause wraps the call head in a
    `where_expression`, so the name lookup missed it and the whole method (and its
    calls) was dropped (#4126)."""
    f = tmp_path / "where.jl"
    f.write_text(
        "function combine(a::Vector{T}, b::Vector{T}) where {T<:Number}\n"
        "    merge_all(a, b)\n"
        "end\n"
        "function merge_all(a, b)\n"
        "    return a\n"
        "end\n"
        "short(x::T) where {T} = merge_all(x, x)\n"
    )
    r = extract_julia(f)
    assert "error" not in r
    labels = [n["label"] for n in r["nodes"]]
    assert "combine()" in labels, "long-form where method dropped"
    assert "short()" in labels, "short-form where method dropped"
    calls = _edge_labels(r, "calls")
    assert ("combine", "merge_all") in calls
    assert ("short", "merge_all") in calls


def test_julia_parametric_types_are_extracted(tmp_path):
    """Parametric type definitions (`struct Box{T}`, `abstract type Shape{T}`,
    `struct Sq{T} <: Shape{T}`, `mutable struct M{T,U}`) must be extracted. The
    name sits inside a `parametrized_type_expression`, so the head-name lookup
    missed it and dropped the type entirely (#4128). A declared type parameter
    (`value::T`) must not leak out as a phantom field-type reference node."""
    f = tmp_path / "params.jl"
    f.write_text(
        "struct Box{T}\n"
        "    value::T\n"
        "end\n"
        "abstract type Shape{T} end\n"
        "struct Sq{T} <: Shape{T}\n"
        "end\n"
        "mutable struct M{T,U}\n"
        "    a::T\n"
        "end\n"
    )
    r = extract_julia(f)
    assert "error" not in r
    labels = [n["label"] for n in r["nodes"]]
    assert {"Box", "Shape", "Sq", "M"} <= set(labels), f"parametric type dropped: {labels}"
    assert ("Sq", "Shape") in _edge_labels(r, "inherits")
    assert "T" not in labels, "type parameter leaked as a phantom field-type node"


def test_julia_enum_and_members_are_extracted(tmp_path):
    """`@enum` defines a type and its members across the inline, begin/end block,
    explicit-value, and typed forms. The whole macrocall was previously ignored,
    and valued/typed forms silently dropped their members or mislabeled the type."""
    f = tmp_path / "enums.jl"
    f.write_text(
        "@enum Fruit apple orange banana\n"
        "@enum Color begin\n"
        "  red\n"
        "  green\n"
        "end\n"
        "@enum Priority low=1 high=2\n"
        "@enum Size::UInt8 small medium large\n"
    )
    r = extract_julia(f)
    assert "error" not in r
    labels = {n["label"] for n in r["nodes"]}
    assert {"Fruit", "apple", "orange", "banana", "Color", "red", "green",
            "Priority", "low", "high", "Size", "small", "medium", "large"} <= labels
    # enum members use `case_of` (shared tree-sitter convention), not `contains`
    case_of = _edge_labels(r, "case_of")
    assert {("Fruit", "apple"), ("Fruit", "banana"),
            ("Color", "red"), ("Color", "green"),
            ("Priority", "low"), ("Priority", "high"),  # explicit values
            ("Size", "small"), ("Size", "large")} <= case_of  # typed enum
    # the typed enum's backing type is not mistaken for a member
    assert ("Size", "UInt8") not in case_of
    # the members hang off their enum, not the file
    file_nid = next(n["id"] for n in r["nodes"] if n["label"] == "enums.jl")
    lab = {n["id"]: n["label"] for n in r["nodes"]}
    assert not [
        e for e in r["edges"]
        if e["source"] == file_nid and lab.get(e["target"]) in {"apple", "red", "low", "small"}
    ]


def test_julia_struct_field_type_context():
    r = extract_julia(FIXTURES / "sample.jl")
    assert ("Point", "Float64") in _edge_labels(r, "references", "field")
    assert ("Circle", "Point") in _edge_labels(r, "references", "field")
    assert ("Circle", "Float64") in _edge_labels(r, "references", "field")


def test_julia_finds_calls():
    r = extract_julia(FIXTURES / "sample.jl")
    call_edges = [e for e in r["edges"] if e["relation"] == "calls"]
    assert len(call_edges) >= 1


def test_julia_call_edges_have_call_context():
    r = extract_julia(FIXTURES / "sample.jl")
    call_edges = _edges_with_relation(r, "calls")
    assert call_edges
    assert all(e.get("context") == "call" for e in call_edges)


def test_julia_no_dangling_edges():
    r = extract_julia(FIXTURES / "sample.jl")
    node_ids = {n["id"] for n in r["nodes"]}
    for e in r["edges"]:
        assert e["source"] in node_ids, f"Dangling source: {e}"


# ── Fortran extractor ────────────────────────────────────────────────────────

def test_fortran_finds_module():
    r = extract_fortran(FIXTURES / "sample.f90")
    assert "error" not in r
    labels = [n["label"] for n in r["nodes"]]
    assert "geometry" in labels


def test_fortran_finds_subroutines():
    r = extract_fortran(FIXTURES / "sample.f90")
    labels = [n["label"] for n in r["nodes"]]
    assert any("circle_area" in l for l in labels)
    assert any("print_area" in l for l in labels)


def test_fortran_finds_function():
    r = extract_fortran(FIXTURES / "sample.f90")
    labels = [n["label"] for n in r["nodes"]]
    assert any("distance" in l for l in labels)


def test_fortran_finds_program():
    r = extract_fortran(FIXTURES / "sample.f90")
    labels = [n["label"] for n in r["nodes"]]
    assert "main" in labels


def test_fortran_finds_use_imports():
    r = extract_fortran(FIXTURES / "sample.f90")
    import_edges = [e for e in r["edges"] if e["relation"] == "imports"]
    assert len(import_edges) >= 2


def test_fortran_use_edges_have_use_context():
    r = extract_fortran(FIXTURES / "sample.f90")
    import_edges = [e for e in r["edges"] if e["relation"] == "imports"]
    assert all(e.get("context") == "use" for e in import_edges)


def test_fortran_finds_calls():
    r = extract_fortran(FIXTURES / "sample.f90")
    call_edges = [e for e in r["edges"] if e["relation"] == "calls"]
    assert len(call_edges) >= 1


def test_fortran_finds_function_call():
    """`y = f(x)` function invocations must emit a calls edge.

    Function calls are `call_expression` (not `subroutine_call`); that node was
    never handled, so every function-to-function call was dropped. The callee is
    resolved against defined procedures so array indexing (`arr(i)`) can't
    fabricate a spurious edge.
    """
    r = extract_fortran(FIXTURES / "sample.f90")
    labels = {n["id"]: n["label"] for n in r["nodes"]}
    found = any(
        "report" in labels.get(e["source"], "")
        and "double_val" in labels.get(e["target"], "")
        for e in r["edges"] if e["relation"] == "calls"
    )
    assert found, "report() should have a calls edge to double_val()"


def test_fortran_case_insensitive_names():
    r = extract_fortran(FIXTURES / "sample.f90")
    labels = [n["label"] for n in r["nodes"]]
    assert all(l == l.lower() or "(" in l for l in labels if l.endswith(("()", "")) and not "." in l)
    assert "geometry" in labels
    assert "main" in labels


def test_fortran_finds_derived_type():
    r = extract_fortran(FIXTURES / "sample.f90")
    labels = [n["label"] for n in r["nodes"]]
    assert "point" in labels


def test_fortran_parameter_and_return_type_contexts():
    r = extract_fortran(FIXTURES / "sample.f90")
    assert ("translate", "point") in _edge_labels(r, "references", "parameter_type")
    assert ("origin", "point") in _edge_labels(r, "references", "return_type")


def test_fortran_no_dangling_edges():
    r = extract_fortran(FIXTURES / "sample.f90")
    node_ids = {n["id"] for n in r["nodes"]}
    for e in r["edges"]:
        assert e["source"] in node_ids, f"Dangling source: {e}"


def test_fortran_capital_F_parses_preprocessed():
    r = extract_fortran(FIXTURES / "sample_preprocessed.F90")
    assert "error" not in r
    labels = [n["label"] for n in r["nodes"]]
    assert "shapes" in labels
    assert any("compute_volume" in l for l in labels)


def test_fortran_derived_type_extends_emits_inherits_edge(tmp_path):
    """`type, extends(base) :: derived` is Fortran's derived-type inheritance
    syntax. It was never handled — only the bare `type :: name` form was read —
    so every extends() clause was silently dropped and no inherits edge was
    ever emitted, unlike every other OOP language extractor in this codebase.
    """
    src = tmp_path / "geom.f90"
    src.write_text(
        "module geom\n"
        "  type :: shape\n"
        "    real :: area\n"
        "  end type shape\n"
        "  type, extends(shape) :: circle\n"
        "    real :: radius\n"
        "  end type circle\n"
        "end module geom\n",
        encoding="utf-8",
    )
    r = extract_fortran(src)
    assert "error" not in r
    assert ("circle", "shape") in _edge_labels(r, "inherits")


def test_fortran_abstract_extends_also_emits_inherits_edge(tmp_path):
    """`type, abstract, extends(base) :: derived` combines the abstract and
    extends specifiers; the inherits edge must still be emitted alongside the
    plain extends() case."""
    src = tmp_path / "shapes.f90"
    src.write_text(
        "module shapes\n"
        "  type, abstract :: shape\n"
        "    real :: area\n"
        "  end type shape\n"
        "  type, abstract, extends(shape) :: polygon\n"
        "    integer :: sides\n"
        "  end type polygon\n"
        "end module shapes\n",
        encoding="utf-8",
    )
    r = extract_fortran(src)
    assert "error" not in r
    assert ("polygon", "shape") in _edge_labels(r, "inherits")


def test_fortran_plain_derived_type_has_no_inherits_edge(tmp_path):
    """Control: a derived type with no extends() clause must not gain a
    spurious inherits edge from this fix."""
    src = tmp_path / "plain.f90"
    src.write_text(
        "module plain\n"
        "  type :: point\n"
        "    real :: x, y\n"
        "  end type point\n"
        "end module plain\n",
        encoding="utf-8",
    )
    r = extract_fortran(src)
    assert "error" not in r
    assert _edge_labels(r, "inherits") == set()


def test_fortran_type_bound_procedures_link_to_the_type(tmp_path):
    """A derived type's `contains` section binds procedures as its methods.

    Both the renaming form (`procedure :: area => circle_area`) and the plain
    form (`procedure :: scale`) must connect the type to the module procedure
    that implements it; before this the whole binding was dropped and the type
    had no link to its own methods.
    """
    src = tmp_path / "geom.f90"
    src.write_text(
        "module geom\n"
        "  type :: circle\n"
        "    real :: radius\n"
        "  contains\n"
        "    procedure :: area => circle_area\n"
        "    procedure :: scale\n"
        "  end type circle\n"
        "contains\n"
        "  real function circle_area(self)\n"
        "    class(circle), intent(in) :: self\n"
        "    circle_area = 3.14159 * self%radius**2\n"
        "  end function circle_area\n"
        "  subroutine scale(self, f)\n"
        "    class(circle), intent(inout) :: self\n"
        "    real, intent(in) :: f\n"
        "    self%radius = self%radius * f\n"
        "  end subroutine scale\n"
        "end module geom\n",
        encoding="utf-8",
    )
    r = extract_fortran(src)
    assert "error" not in r
    methods = _edge_labels(r, "method", "type_bound_procedure")
    assert ("circle", "circle_area") in methods
    assert ("circle", "scale") in methods


def test_fortran_generic_interface_is_a_callable_node(tmp_path):
    """A named generic interface (`interface area; module procedure …`) names a
    callable that dispatches to its specific procedures.

    The interface was never a node, so a call to the generic name dangled (a
    function call only resolves to an in-file node) and the dispatch set was
    invisible — even though the specific procedures were extracted. The generic
    name must be a node, linked to the procedures it groups, so `area(x)`
    resolves.
    """
    src = tmp_path / "shapes.f90"
    src.write_text(
        "module shapes\n"
        "  interface area\n"
        "    module procedure area_circle, area_square\n"
        "  end interface\n"
        "contains\n"
        "  real function area_circle(r)\n"
        "    real :: r\n"
        "    area_circle = r\n"
        "  end function\n"
        "  real function area_square(s)\n"
        "    real :: s\n"
        "    area_square = s\n"
        "  end function\n"
        "  subroutine report(x)\n"
        "    real :: x, a\n"
        "    a = area(x)\n"
        "  end subroutine\n"
        "end module\n",
        encoding="utf-8",
    )
    r = extract_fortran(src)
    assert "error" not in r
    assert "area()" in [n["label"] for n in r["nodes"]], "generic interface dropped"
    dispatch = _edge_labels(r, "dispatches_to", "generic_interface")
    assert ("area", "area_circle") in dispatch
    assert ("area", "area_square") in dispatch
    # A call to the generic name now resolves instead of dangling.
    assert ("report", "area") in _edge_labels(r, "calls")


def test_fortran_type_bound_procedure_from_other_module_is_sourceless(tmp_path):
    """A binding to a procedure implemented in another module resolves to a
    sourceless stub the corpus rewire can collapse, never a dangling edge."""
    src = tmp_path / "shape.f90"
    src.write_text(
        "module shape\n"
        "  use draw_mod\n"
        "  type :: widget\n"
        "  contains\n"
        "    procedure :: render => external_render\n"
        "  end type widget\n"
        "end module shape\n",
        encoding="utf-8",
    )
    r = extract_fortran(src)
    node_ids = {n["id"] for n in r["nodes"]}
    # the binding still produced an edge...
    assert ("widget", "external_render") in _edge_labels(r, "method", "type_bound_procedure")
    # ...with a resolvable target node and no dangling endpoints
    for e in r["edges"]:
        assert e["source"] in node_ids and e["target"] in node_ids, e
    stub = next(n for n in r["nodes"] if n["label"] == "external_render")
    assert stub["source_file"] == ""


def test_fortran_subroutine_call_to_another_module_is_sourceless(tmp_path):
    """A `call` to a subroutine implemented in another module resolves to a
    sourceless stub the corpus rewire can collapse, never a dangling edge.

    The target id used to be computed directly from this file's own stem
    (`_make_id(stem, callee)`), which never matched the callee's real node in
    its own file, so every cross-file `call` dangled permanently."""
    src = tmp_path / "caller.f90"
    src.write_text(
        "program caller\n"
        "  use greeter_mod\n"
        "  call greet()\n"
        "end program caller\n",
        encoding="utf-8",
    )
    r = extract_fortran(src)
    node_ids = {n["id"] for n in r["nodes"]}
    for e in r["edges"]:
        assert e["source"] in node_ids and e["target"] in node_ids, e
    stub = next(n for n in r["nodes"] if n["label"] == "greet")
    assert stub["source_file"] == ""
    assert ("caller", "greet") in _edge_labels(r, "calls")


def test_fortran_subroutine_call_resolves_across_files(tmp_path):
    """End to end: a cross-file `call` lands on the callee's real node, not a
    dangling stub, once the corpus rewire runs over both files together."""
    from graphify.extract import extract

    mod = tmp_path / "greeter_mod.f90"
    mod.write_text(
        "module greeter_mod\n"
        "contains\n"
        "  subroutine greet()\n"
        "    print *, \"hello\"\n"
        "  end subroutine greet\n"
        "end module greeter_mod\n",
        encoding="utf-8",
    )
    caller = tmp_path / "caller.f90"
    caller.write_text(
        "program caller\n"
        "  use greeter_mod\n"
        "  call greet()\n"
        "end program caller\n",
        encoding="utf-8",
    )
    result = extract([mod, caller], cache_root=tmp_path / "cache")
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    call_edges = [
        (labels.get(e["source"]), labels.get(e["target"]))
        for e in result["edges"] if e["relation"] == "calls"
    ]
    assert ("caller", "greet()") in call_edges, call_edges
    # the target really is the subroutine's own sourced node, not a leftover stub
    real_greet = next(n for n in result["nodes"] if n["label"] == "greet()")
    assert real_greet["source_file"].endswith("greeter_mod.f90")


def test_fortran_same_file_subroutine_call_is_unaffected(tmp_path):
    """Control: a same-file call must keep resolving to its own file's node."""
    src = tmp_path / "samefile.f90"
    src.write_text(
        "program samefile\n"
        "  call helper()\n"
        "contains\n"
        "  subroutine helper()\n"
        "    print *, \"hi\"\n"
        "  end subroutine helper\n"
        "end program samefile\n",
        encoding="utf-8",
    )
    r = extract_fortran(src)
    assert ("samefile", "helper") in _edge_labels(r, "calls")
    helper = next(n for n in r["nodes"] if n["label"] == "helper()")
    assert helper["source_file"] != ""


# ── PowerShell ───────────────────────────────────────────────────────────────

def test_powershell_no_error():
    r = extract_powershell(FIXTURES / "sample.ps1")
    assert "error" not in r


def test_powershell_psm1_dispatched_and_extracted(tmp_path):
    # #1315: .psm1 modules were never indexed — no dispatch entry, no CODE_EXTENSIONS.
    from graphify.extract import _get_extractor
    mod = tmp_path / "Utils.psm1"
    mod.write_text(
        "function Get-Greeting { param([string]$Name) return \"Hi $Name\" }\n",
        encoding="utf-8",
    )
    assert _get_extractor(mod) is extract_powershell
    r = extract_powershell(mod)
    assert "error" not in r
    assert any("Get-Greeting" in n["label"] for n in r["nodes"])


def test_powershell_finds_class_and_method():
    r = extract_powershell(FIXTURES / "sample.ps1")
    labels = [n["label"] for n in r["nodes"]]
    assert "DataProcessor" in labels
    assert any("Transform" in l for l in labels)


def test_powershell_this_method_call_resolves(tmp_path):
    """`$this.Square(3)` inside a class method is a call to a sibling method and
    must link the two. The invocation parses as an `invokation_expression`, but
    only the bare-command form was walked, so every method call was dropped from
    the call graph (#3992)."""
    f = tmp_path / "calc.ps1"
    f.write_text(
        "class Calc {\n"
        "    [int] Square([int]$x) { return $x * $x }\n"
        "    [int] Run() { return $this.Square(3) }\n"
        "}\n"
    )
    r = extract_powershell(f)
    assert "error" not in r
    assert ("Run", "Square") in _edge_labels(r, "calls")


def test_powershell_static_method_call_resolves(tmp_path):
    """The static `[Calc]::Make()` form is also an `invokation_expression` and
    must resolve to the method (#3992)."""
    f = tmp_path / "calc.ps1"
    f.write_text(
        "class Calc {\n"
        "    static [Calc] Make() { return [Calc]::new() }\n"
        "    [Calc] Run() { return [Calc]::Make() }\n"
        "}\n"
    )
    r = extract_powershell(f)
    assert ("Run", "Make") in _edge_labels(r, "calls")


def test_powershell_member_call_does_not_bind_to_free_function(tmp_path):
    """Fail-closed: a method call on an unknown receiver (`$obj.Process()`) must
    NOT bind to a free function that merely shares the name — member calls
    resolve only to methods (#3992)."""
    f = tmp_path / "calc.ps1"
    f.write_text(
        "function Process { return 1 }\n"
        "class Calc {\n"
        "    [int] Run() {\n"
        "        $obj = Get-Thing\n"
        "        return $obj.Process()\n"
        "    }\n"
        "}\n"
    )
    r = extract_powershell(f)
    assert ("Run", "Process") not in _edge_labels(r, "calls")


def test_powershell_command_call_still_resolves(tmp_path):
    """Positive control: the bare-command call path that already worked must
    keep working (#3992)."""
    f = tmp_path / "mod.ps1"
    f.write_text(
        "function Helper { return 1 }\n"
        "function Run { Helper }\n"
    )
    r = extract_powershell(f)
    assert ("Run", "Helper") in _edge_labels(r, "calls")


@pytest.mark.parametrize("reverse", [False, True])
def test_powershell_member_calls_keep_receiver_class(tmp_path, reverse):
    classes = [
        f"class {name} {{\n"
        " [int] Pick() { return 1 }\n"
        " static [int] Make() { return 1 }\n"
        " [int] Run() { $THIS.pIcK(); return 1 }\n"
        "}\n"
        for name in ("Alpha", "Beta")
    ]
    f = tmp_path / "owners.ps1"
    f.write_text("".join(reversed(classes) if reverse else classes)
                 + "function Start { [aLpHa]::mAkE(); [Beta]::Make() }\n")
    r = extract_powershell(f)
    assert "error" not in r
    classes_by_id = {n["id"]: n["label"] for n in r["nodes"] if n["label"] in ("Alpha", "Beta")}
    labels = {n["id"]: n["label"] for n in r["nodes"]}
    methods = {(classes_by_id[e["source"]], labels[e["target"]]): e["target"]
               for e in r["edges"] if e["relation"] == "method"}
    calls = {(e["source"], e["target"]) for e in r["edges"] if e["relation"] == "calls"}
    start = next(n["id"] for n in r["nodes"] if n["label"] == "Start()")
    assert calls == {
        (methods[(name, ".Run()")], methods[(name, ".Pick()")]) for name in ("Alpha", "Beta")
    } | {(start, methods[(name, ".Make()")]) for name in ("Alpha", "Beta")}


@pytest.mark.parametrize("call,callee", [
    ("$unknown.Pick()", "Pick"),
    ("$typed.Pick()", "Pick"),
    ("$local.Pick()", "Pick"),
    ("$this.child.Pick()", "Pick"),
    ("([Alpha]$this).Pick()", "Pick"),
    ("$this.$dynamic()", "$dynamic"),
    ("[External]::Pick()", "Pick"),
    ("[Alpha+Nested]::Pick()", "Pick"),
    ("[Alpha, MyAssembly]::Pick()", "Pick"),
    ("[Beta]::Pick()", "Pick"),
])
def test_powershell_uncertain_receivers_remain_raw(tmp_path, call, callee):
    f = tmp_path / "unknown.ps1"
    f.write_text(
        "function Pick { return 3 }\n"
        "class Alpha {\n"
        " [int] Pick() { return 1 }\n"
        " [int] Run([Alpha]$typed) {\n"
        "  $local = [Alpha]::new()\n"
        f"  {call}\n"
        "  return 1\n"
        " }\n"
        "}\n"
        "class Beta { [int] Other() { return 1 } }\n"
    )
    r = extract_powershell(f)
    assert "error" not in r
    assert not [e for e in r["edges"] if e["relation"] == "calls"]
    picked = [c for c in r["raw_calls"] if c["callee"] == callee]
    assert len(picked) == 1
    assert picked[0]["is_member_call"] is True
    assert picked[0]["source_file"] == str(f)
    assert picked[0]["source_location"].startswith("L")


@pytest.mark.parametrize("receiver", ["[Alpha]", "[aLpHa]", "[ Alpha ]"])
def test_powershell_complete_static_type_literal_resolves(tmp_path, receiver):
    f = tmp_path / "literal.ps1"
    f.write_text(
        "class Alpha { static [int] Pick() { return 1 } }\n"
        f"function Start {{ {receiver}::Pick() }}\n"
    )
    r = extract_powershell(f)
    assert "error" not in r
    caller = next(n["id"] for n in r["nodes"] if n["label"] == "Start()")
    target = next(n["id"] for n in r["nodes"] if n["label"] == ".Pick()")
    calls = [e for e in r["edges"] if e["relation"] == "calls"]
    assert [(e["source"], e["target"]) for e in calls] == [(caller, target)]
    assert not [c for c in r["raw_calls"] if c["callee"] == "Pick"]


@pytest.mark.parametrize("second_name", ["Alpha", "alpha"])
def test_powershell_duplicate_class_names_do_not_guess(tmp_path, second_name):
    f = tmp_path / "duplicate.ps1"
    f.write_text(
        "class Alpha { [int] Pick() { return 1 } [int] Run() { return $this.Pick() } }\n"
        f"class {second_name} {{ [int] Pick() {{ return 2 }} }}\n"
        "function Start { [Alpha]::Pick() }\n"
    )
    r = extract_powershell(f)
    assert "error" not in r
    assert not [e for e in r["edges"] if e["relation"] == "calls"]
    assert len([c for c in r["raw_calls"] if c["callee"] == "Pick" and c["is_member_call"]]) == 2


def test_powershell_property_reads_and_nested_calls(tmp_path):
    f = tmp_path / "nested.ps1"
    f.write_text(
        "class Alpha {\n"
        " static [int] Make() { return 1 }\n"
        " [int] Run() { $this.Make; [Alpha]::Make; $unknown.Pick([Alpha]::Make()); return 1 }\n"
        "}\n"
    )
    r = extract_powershell(f)
    assert _edge_labels(r, "calls") == {("Run", "Make")}
    assert [c["callee"] for c in r["raw_calls"]] == ["Pick"]


def test_powershell_unknown_member_stays_unresolved_in_cold_and_warm_corpus(tmp_path):
    from graphify.extract import extract
    f = tmp_path / "corpus.ps1"
    f.write_text(
        "function Pick { return 3 }\n"
        "class Alpha { [int] Pick() { return 1 } [int] Run() { return $this.Pick() } }\n"
        "class Beta { [int] Pick() { return 2 } }\n"
        "function Start { $unknown.Pick() }\n"
    )
    cold = extract([f], cache_root=tmp_path / "cache", root=tmp_path, parallel=False)
    warm = extract([f], cache_root=tmp_path / "cache", root=tmp_path, parallel=False)
    for r in (cold, warm):
        ids = {n["label"]: n["id"] for n in r["nodes"] if n["label"] in ("Alpha", "Beta", "Start()")}
        methods = {(e["source"], next(n["label"] for n in r["nodes"] if n["id"] == e["target"])): e["target"]
                   for e in r["edges"] if e["relation"] == "method"}
        assert {(e["source"], e["target"]) for e in r["edges"] if e["relation"] == "calls"} == {
            (methods[(ids["Alpha"], ".Run()")], methods[(ids["Alpha"], ".Pick()")])
        }


def test_powershell_class_base_type_emits_inherits_edge():
    # `class Circle : Shape` — the base type after ':' was previously dropped
    # because the handler only read the first simple_name (the class name).
    r = extract_powershell(FIXTURES / "sample.ps1")
    assert ("Circle", "Shape") in _edge_labels(r, "inherits")


def test_powershell_enum_is_extracted_and_reference_resolves(tmp_path):
    """A PowerShell enum must be a real definition, and `[Enum]` refs resolve to it.

    Enums were not extracted at all, so `[Color]$c` produced a `references` edge to
    a sourceless phantom stub instead of the enum, and the enum's members were lost.
    """
    f = tmp_path / "colors.ps1"
    f.write_text(
        "enum Color {\n    Red\n    Green = 5\n    Blue\n}\n\n"
        "class Widget {\n    [Color]$color\n}\n"
    )
    r = extract_powershell(f)
    assert "error" not in r
    color = next((n for n in r["nodes"] if n["label"] == "Color"), None)
    assert color is not None, "enum definition dropped"
    assert color["source_file"] != "", "enum must be a real sourced definition, not a phantom stub"
    # members are captured, hanging off the enum via case_of (not contains)
    cases = {
        n["label"] for n in r["nodes"]
        for e in r["edges"]
        if e["relation"] == "case_of" and e["source"] == color["id"] and e["target"] == n["id"]
    }
    assert {"Red", "Green", "Blue"} <= cases, f"enum members missing: {cases}"
    # the field type reference resolves to the real enum node
    ref_targets = {e["target"] for e in r["edges"]
                   if e["relation"] == "references" and e.get("context") == "field"}
    assert color["id"] in ref_targets, "[Color] field reference did not resolve to the enum"


def test_powershell_enum_members_emit_case_of_not_contains(tmp_path):
    """A PowerShell enum member is a discriminant case, so it must get a
    `case_of` edge like every other language with enums (Java #1719, C#, Swift,
    Rust, VB.NET), not the `contains` edge used for real class fields.
    PowerShell was routing enum members through the same `contains` path as a
    class property. The relation also matters to resolution: `case_of` targets
    are excluded from constructor binding, so an enum member named like a type
    can no longer be mistaken for one.
    """
    f = tmp_path / "status.ps1"
    f.write_text("enum Status {\n    Active\n    Paused\n    Closed\n}\n")
    r = extract_powershell(f)
    case_of = _edge_labels(r, "case_of")
    contains = _edge_labels(r, "contains")
    # Each enum member hangs off its enum via case_of, not contains.
    assert ("Status", "Active") in case_of
    assert ("Status", "Paused") in case_of
    assert ("Status", "Closed") in case_of
    assert ("Status", "Active") not in contains
    # Containment itself (the file owning the enum type) still uses `contains`;
    # only the member-to-enum relation changed.
    assert ("status.ps1", "Status") in contains
    assert ("status.ps1", "Status") not in case_of


def test_powershell_property_field_type_context():
    r = extract_powershell(FIXTURES / "sample.ps1")
    assert ("DataProcessor", "string") in _edge_labels(r, "references", "field")


def test_powershell_method_parameter_and_return_type_contexts():
    r = extract_powershell(FIXTURES / "sample.ps1")
    assert ("Transform", "string") in _edge_labels(r, "references", "parameter_type")
    assert ("Transform", "string") in _edge_labels(r, "references", "return_type")
    assert ("Save", "void") in _edge_labels(r, "references", "return_type")


# ── PowerShell: Import-Module + dot-source (#1331) ───────────────────────────

def test_powershell_import_module_emits_edge():
    """Import-Module Foo at top level emits an imports_from edge."""
    r = extract_powershell(FIXTURES / "sample_import.ps1")
    assert "error" not in r
    targets = {e["target"] for e in r["edges"] if e["relation"] == "imports_from"}
    assert any("foo" in t for t in targets), f"Missing Import-Module Foo edge; targets={targets}"


def test_powershell_import_module_with_name_param():
    """Import-Module -Name Bar.psm1 resolves to module stem 'bar'."""
    r = extract_powershell(FIXTURES / "sample_import.ps1")
    targets = {e["target"] for e in r["edges"] if e["relation"] == "imports_from"}
    assert any("bar" in t for t in targets), f"Missing Import-Module -Name Bar edge; targets={targets}"


def test_powershell_dot_source_forward_slash_emits_edge():
    """Dot-source `. ./Shared.psm1` emits an imports_from edge."""
    r = extract_powershell(FIXTURES / "sample_import.ps1")
    targets = {e["target"] for e in r["edges"] if e["relation"] == "imports_from"}
    assert any("shared" in t for t in targets), f"Missing dot-source Shared edge; targets={targets}"


def test_powershell_dot_source_backslash_emits_edge():
    """Dot-source `. .\\Utils.ps1` (backslash path) emits an imports_from edge."""
    r = extract_powershell(FIXTURES / "sample_import.ps1")
    targets = {e["target"] for e in r["edges"] if e["relation"] == "imports_from"}
    assert any("utils" in t for t in targets), f"Missing dot-source Utils edge; targets={targets}"


def test_powershell_import_module_inside_function_emits_edge():
    """Import-Module inside a function body still produces an imports_from edge."""
    r = extract_powershell(FIXTURES / "sample_import.ps1")
    targets = {e["target"] for e in r["edges"] if e["relation"] == "imports_from"}
    assert any("innermod" in t for t in targets), (
        f"Missing Import-Module InnerMod edge from function body; targets={targets}"
    )


def test_powershell_import_module_not_a_raw_call():
    """Import-Module must not appear in raw_calls (it is an import, not a function call)."""
    r = extract_powershell(FIXTURES / "sample_import.ps1")
    import_module_calls = [
        rc for rc in r.get("raw_calls", [])
        if rc.get("callee", "").lower() == "import-module"
    ]
    assert not import_module_calls, (
        f"Import-Module appeared in raw_calls but should be emitted as import edge: {import_module_calls}"
    )


def test_powershell_dot_source_inside_function_emits_edge():
    """Dot-source inside a function body still produces an imports_from edge."""
    r = extract_powershell(FIXTURES / "sample_import.ps1")
    targets = {e["target"] for e in r["edges"] if e["relation"] == "imports_from"}
    assert any("innershared" in t for t in targets), (
        f"Missing dot-source InnerShared edge from function body; targets={targets}"
    )



@pytest.mark.parametrize("line", [
    '. "$PSScriptRoot\\lib.ps1"',   # quoted path with variable (most common in real scripts)
    ". $PSScriptRoot\\lib.ps1",     # unquoted path with variable -> path_command_name
    ". '.\\lib.ps1'",               # single-quoted relative path -> string_literal
])
def test_powershell_dot_source_quoted_or_variable_path_emits_edge(tmp_path, line):
    """Dot-source with a quoted or $PSScriptRoot-based path emits imports_from (#4356)."""
    f = tmp_path / "main.ps1"
    f.write_text(line + "\n")
    r = extract_powershell(f)
    targets = {e["target"] for e in r["edges"] if e["relation"] == "imports_from"}
    assert any(t.endswith("lib") for t in targets), f"Missing dot-source lib edge; targets={targets}"


def test_powershell_script_scope_call_is_recorded(tmp_path):
    """A call at script scope (outside any function) is attributed to the file (#4356)."""
    f = tmp_path / "main.ps1"
    f.write_text(
        "function Helper { return 1 }\n"
        "Helper\n"
        "Get-External\n"
    )
    r = extract_powershell(f)
    calls = {e["target"] for e in r["edges"] if e["relation"] == "calls"}
    raw = {c["callee"] for c in r["raw_calls"]}
    assert any(t.endswith("helper") for t in calls), f"Missing script-scope call to Helper; calls={calls}"
    assert "Get-External" in raw, f"Missing script-scope raw call; raw={raw}"


def test_powershell_script_scope_walk_does_not_duplicate_function_calls(tmp_path):
    """Walking the file root must not re-attribute calls made inside function bodies."""
    f = tmp_path / "mod.ps1"
    f.write_text(
        "function Helper { return 1 }\n"
        "function Run { Helper }\n"
    )
    r = extract_powershell(f)
    file_nid = next(n["id"] for n in r["nodes"] if n["label"] == f.name)
    callers = {e["source"] for e in r["edges"] if e["relation"] == "calls"}
    callers |= {c["caller_nid"] for c in r["raw_calls"]}
    assert file_nid not in callers, f"File node became a caller; callers={callers}"


# ── PowerShell: using statement ──────────────────────────────────────────────

def test_powershell_using_module_with_extension_resolves_to_stem(tmp_path):
    """`using module Helpers.psm1` must resolve to 'helpers', not the extension.

    The value after `using module`/`using assembly` is a file or library name
    (an extension to strip), not a dotted namespace path (a hierarchy to
    descend) like `using namespace`. Splitting on the last '.' for every form
    alike takes the extension instead of the name.
    """
    f = tmp_path / "main.ps1"
    f.write_text("using module Helpers.psm1\n")
    r = extract_powershell(f)
    targets = {e["target"] for e in r["edges"] if e["relation"] == "imports_from"}
    assert any("helpers" in t for t in targets), f"Missing using-module Helpers edge; targets={targets}"
    assert not any(t.endswith("psm1") or t == "psm1" for t in targets), (
        f"using-module edge resolved to the file extension instead of the name; targets={targets}"
    )


def test_powershell_using_assembly_with_extension_resolves_to_stem(tmp_path):
    """`using assembly System.Data.dll` must resolve to the library name, not 'dll'."""
    f = tmp_path / "main.ps1"
    f.write_text("using assembly System.Data.dll\n")
    r = extract_powershell(f)
    targets = {e["target"] for e in r["edges"] if e["relation"] == "imports_from"}
    assert not any(t == "dll" for t in targets), (
        f"using-assembly edge resolved to the file extension instead of the name; targets={targets}"
    )


def test_powershell_using_namespace_keeps_last_segment(tmp_path):
    """Control: `using namespace` must keep taking the last dotted segment (unchanged)."""
    f = tmp_path / "main.ps1"
    f.write_text("using namespace System.Management.Automation\n")
    r = extract_powershell(f)
    targets = {e["target"] for e in r["edges"] if e["relation"] == "imports_from"}
    assert any("automation" in t for t in targets), (
        f"Missing using-namespace Automation edge; targets={targets}"
    )


def test_powershell_using_module_without_extension_keeps_full_name(tmp_path):
    """A dotted module name with no file extension must keep its full name.

    Only a real module/assembly extension (.psm1/.psd1/.ps1/.dll/.exe) is a file
    suffix; a dotted name like `Az.Accounts` is the module name itself, so the
    last segment must not be stripped (it would otherwise resolve to 'az')."""
    f = tmp_path / "main.ps1"
    f.write_text("using module Az.Accounts\n")
    r = extract_powershell(f)
    targets = {e["target"] for e in r["edges"] if e["relation"] == "imports_from"}
    assert not any(t == "az" for t in targets), (
        f"using-module dropped the dotted name's last segment; targets={targets}"
    )
    assert any("accounts" in t for t in targets), (
        f"using-module lost the Az.Accounts name; targets={targets}"
    )


# ── PowerShell manifest (.psd1) (#1331) ──────────────────────────────────────

def test_powershell_psd1_dispatched():
    """_get_extractor should route .psd1 to extract_powershell_manifest."""
    from graphify.extract import _get_extractor
    import tempfile, os
    with tempfile.NamedTemporaryFile(suffix=".psd1", delete=False) as f:
        f.write(b"@{ RootModule = 'X.psm1' }")
        path = f.name
    try:
        assert _get_extractor(Path(path)) is extract_powershell_manifest
    finally:
        os.unlink(path)


def test_powershell_psd1_no_error():
    r = extract_powershell_manifest(FIXTURES / "sample.psd1")
    assert "error" not in r


def test_powershell_psd1_has_file_node():
    r = extract_powershell_manifest(FIXTURES / "sample.psd1")
    assert any("sample.psd1" in n["label"] for n in r["nodes"]), (
        f"Missing file node for sample.psd1; nodes={[n['label'] for n in r['nodes']]}"
    )


def test_powershell_psd1_root_module():
    """RootModule = 'MyModule.psm1' produces an imports_from edge to 'mymodule'."""
    r = extract_powershell_manifest(FIXTURES / "sample.psd1")
    targets = {e["target"] for e in r["edges"] if e["relation"] == "imports_from"}
    assert any("mymodule" in t for t in targets), (
        f"Missing RootModule edge for MyModule; targets={targets}"
    )


def test_powershell_psd1_nested_modules():
    """NestedModules = @('Helpers.psm1', 'Logger.psm1') produces edges for both."""
    r = extract_powershell_manifest(FIXTURES / "sample.psd1")
    targets = {e["target"] for e in r["edges"] if e["relation"] == "imports_from"}
    assert any("helpers" in t for t in targets), f"Missing NestedModules Helpers edge; targets={targets}"
    assert any("logger" in t for t in targets), f"Missing NestedModules Logger edge; targets={targets}"


def test_powershell_psd1_required_modules_string():
    """RequiredModules string form 'PSReadLine' produces an imports_from edge."""
    r = extract_powershell_manifest(FIXTURES / "sample.psd1")
    targets = {e["target"] for e in r["edges"] if e["relation"] == "imports_from"}
    assert any("psreadline" in t for t in targets), (
        f"Missing RequiredModules PSReadLine edge; targets={targets}"
    )


def test_powershell_psd1_required_modules_hashtable():
    """RequiredModules hashtable form @{{ ModuleName='Pester' }} produces an imports_from edge."""
    r = extract_powershell_manifest(FIXTURES / "sample.psd1")
    targets = {e["target"] for e in r["edges"] if e["relation"] == "imports_from"}
    assert any("pester" in t for t in targets), (
        f"Missing RequiredModules Pester (hashtable form) edge; targets={targets}"
    )


def test_powershell_psd1_no_moduleversion_as_edge():
    """ModuleVersion values ('5.0', '1.0.0') must NOT appear as import targets."""
    r = extract_powershell_manifest(FIXTURES / "sample.psd1")
    targets = {e["target"] for e in r["edges"] if e["relation"] == "imports_from"}
    assert not any(t in targets for t in ("5_0", "1_0_0", "5.0", "1.0.0")), (
        f"ModuleVersion string leaked into import targets: {targets}"
    )


def test_powershell_psd1_no_dangling_edges():
    """All imports_from edge sources must exist in the node set."""
    r = extract_powershell_manifest(FIXTURES / "sample.psd1")
    node_ids = {n["id"] for n in r["nodes"]}
    for e in r["edges"]:
        assert e["source"] in node_ids, f"Dangling source in edge: {e}"


def test_powershell_functions_in_file_scope_begin_block_are_extracted(tmp_path):
    # File-scope begin/process/end blocks parse as pseudo-commands (command_name
    # 'begin'), not named_block, so functions defined inside them were dropped (#4270).
    f = tmp_path / "advanced.ps1"
    f.write_text(
        "[CmdletBinding()]\n"
        "param()\n"
        "begin {\n"
        "    function Get-Foo { Get-Bar }\n"
        "    function Get-Bar { 'bar' }\n"
        "}\n"
        "process {\n"
        "    Get-Foo\n"
        "}\n",
        encoding="utf-8",
    )
    r = extract_powershell(f)
    assert "error" not in r
    labels = {n["label"] for n in r["nodes"]}
    assert "Get-Foo()" in labels and "Get-Bar()" in labels
    # the call between the two helpers (inside Get-Foo's body) is recovered
    assert ("Get-Foo", "Get-Bar") in _edge_labels(r, "calls")


@pytest.mark.parametrize("scope", ["global:", "script:", "local:", "private:", "SCRIPT:"])
def test_powershell_scope_qualified_function_is_named_without_its_scope(tmp_path, scope):
    """`function script:Write-Log` declares `Write-Log`, so a bare call reaches it."""
    f = tmp_path / "mod.ps1"
    f.write_text(
        f"function {scope}Write-Log {{ param($m) $m }}\n"
        "function Start-Work { Write-Log 'hi' }\n"
    )
    r = extract_powershell(f)
    labels = {n["label"] for n in r["nodes"]}
    assert "Write-Log()" in labels, f"Scope modifier kept in the name; labels={labels}"
    assert ("Start-Work", "Write-Log") in _edge_labels(r, "calls")


def test_powershell_scope_qualified_call_resolves(tmp_path):
    """`script:Write-Log` calls the same function a bare `Write-Log` does."""
    f = tmp_path / "mod.ps1"
    f.write_text(
        "function Write-Log { param($m) $m }\n"
        "function Start-Work { script:Write-Log 'hi' }\n"
        "function Reset-Work { global:Write-Log 'hi' }\n"
        "function Stop-Work { global:Get-External }\n"
    )
    r = extract_powershell(f)
    assert ("Start-Work", "Write-Log") in _edge_labels(r, "calls")
    assert ("Reset-Work", "Write-Log") in _edge_labels(r, "calls")
    assert "Get-External" in {c["callee"] for c in r["raw_calls"]}


def test_powershell_scope_qualified_function_resolves_across_files(tmp_path):
    from graphify.extract import extract

    lib = tmp_path / "log.ps1"
    lib.write_text("function global:Write-Log { param($m) $m }\n")
    main = tmp_path / "main.ps1"
    main.write_text(". .\\log.ps1\nfunction Start-Work { Write-Log 'hi' }\n")
    r = extract([lib, main], cache_root=tmp_path, parallel=False)
    assert ("Start-Work", "Write-Log") in _edge_labels(r, "calls")


def test_powershell_non_scope_prefix_is_kept(tmp_path):
    """Only a scope modifier is dropped. `function env:Write-Log` and a
    module-qualified `Logger\\Write-Log` do not name the local `Write-Log`."""
    f = tmp_path / "mod.ps1"
    f.write_text(
        "function env:Write-Log { 1 }\n"
        "function Start-Work { Write-Log 'hi' }\n"
        "function Stop-Work { Logger\\Write-Log 'hi' }\n"
    )
    r = extract_powershell(f)
    assert "env:Write-Log()" in {n["label"] for n in r["nodes"]}
    assert not _edge_labels(r, "calls")


@pytest.mark.parametrize("global_first", [True, False])
def test_powershell_global_function_beside_a_same_named_one_stays_apart(tmp_path, global_first):
    """Run as a child script these are two functions, so neither declaration is lost.
    A bare call reaches the script-scope one, a `global:` call the global one."""
    decls = ["function global:Helper { 1 }\n", "function Helper { 2 }\n"]
    f = tmp_path / "mod.ps1"
    f.write_text(
        "".join(decls if global_first else decls[::-1])
        + "function Run { Helper }\n"
        "function RunGlobal { global:Helper }\n"
    )
    r = extract_powershell(f)
    assert {"global:Helper()", "Helper()"} <= {n["label"] for n in r["nodes"]}
    calls = _edge_labels(r, "calls")
    assert ("Run", "Helper") in calls and ("RunGlobal", "global:Helper") in calls
    assert ("Run", "global:Helper") not in calls


def test_powershell_global_function_beside_one_in_a_begin_block_stays_apart(tmp_path):
    """A file-scope begin block runs in the script scope, unlike a function body."""
    f = tmp_path / "mod.ps1"
    f.write_text("begin {\n    function global:Helper { 1 }\n    function Helper { 2 }\n}\n")
    labels = {n["label"] for n in extract_powershell(f)["nodes"]}
    assert {"global:Helper()", "Helper()"} <= labels


@pytest.mark.parametrize("other", [
    "function Wrapper { function Helper { 2 } }\n",
    "Invoke-Command { function Helper { 2 } }\n",
    "class C { [void] M() { function Helper { 2 } } }\n",
])
def test_powershell_inner_function_does_not_take_a_global_functions_calls(tmp_path, other):
    """A `Helper` declared inside a function, script block or method is not visible at
    file level, so a bare call there still reaches `function global:Helper`."""
    f = tmp_path / "mod.ps1"
    f.write_text("function global:Helper { 1 }\n" + other + "function Run { Helper }\n")
    r = extract_powershell(f)
    helper = next(n for n in r["nodes"] if n["source_location"] == "L1" and n["label"] != f.name)
    run = next(n for n in r["nodes"] if n["label"] == "Run()")
    assert (run["id"], helper["id"]) in {
        (e["source"], e["target"]) for e in r["edges"] if e["relation"] == "calls"
    }


def test_powershell_scope_modifier_without_a_name_is_kept(tmp_path):
    """`function script:` parses but names nothing, so it must not become `()`."""
    f = tmp_path / "mod.ps1"
    f.write_text("function script: { 1 }\n")
    assert "script:()" in {n["label"] for n in extract_powershell(f)["nodes"]}


# ── TypeScript dynamic imports ───────────────────────────────────────────────

def test_ts_dynamic_import_no_error():
    r = extract_js(FIXTURES / "dynamic_import.ts")
    assert "error" not in r

def test_ts_dynamic_import_extracts_edges():
    """Dynamic import() calls inside functions should produce imports_from edges."""
    r = extract_js(FIXTURES / "dynamic_import.ts")
    dyn_edges = [e for e in r["edges"] if e["relation"] == "imports_from"]
    targets = {e["target"] for e in dyn_edges}
    # Should find: static ./logger, dynamic ./mayaEngine.js, dynamic ./queue.js
    assert any("logger" in t for t in targets), f"Missing static import of logger: {targets}"
    assert any("mayaengine" in t.lower() for t in targets), f"Missing dynamic import of mayaEngine: {targets}"
    assert any("queue" in t.lower() for t in targets), f"Missing dynamic import of queue: {targets}"

def test_ts_dynamic_import_confidence():
    """Dynamic imports should have EXTRACTED confidence (they are deterministic string literals)."""
    r = extract_js(FIXTURES / "dynamic_import.ts")
    dyn_edges = [e for e in r["edges"]
                 if e["relation"] == "imports_from"
                 and "mayaengine" in e["target"].lower()]
    assert len(dyn_edges) >= 1
    assert dyn_edges[0]["confidence"] == "EXTRACTED"

def test_ts_dynamic_import_source_is_function():
    """Dynamic import edge source should be the enclosing function, not the file."""
    r = extract_js(FIXTURES / "dynamic_import.ts")
    node_labels = {n["id"]: n["label"] for n in r["nodes"]}
    dyn_edges = [e for e in r["edges"]
                 if e["relation"] == "imports_from"
                 and "mayaengine" in e["target"].lower()]
    assert len(dyn_edges) >= 1
    src_label = node_labels.get(dyn_edges[0]["source"], "")
    assert "processInbound" in src_label, f"Expected processInbound as source, got {src_label}"

def test_ts_no_dynamic_import_in_sync_fn():
    """Functions without dynamic imports should not get spurious imports_from edges."""
    r = extract_js(FIXTURES / "dynamic_import.ts")
    node_ids = {n["label"]: n["id"] for n in r["nodes"]}
    sync_nid = node_ids.get("syncOnly()")
    if sync_nid:
        sync_imports = [e for e in r["edges"]
                        if e["source"] == sync_nid and e["relation"] == "imports_from"]
        assert len(sync_imports) == 0

def test_ts_dynamic_template_literal_skipped():
    """Dynamic template literals (with ${}) must not produce an imports_from edge."""
    r = extract_js(FIXTURES / "dynamic_import.ts")
    targets = {e["target"] for e in r["edges"] if e["relation"] == "imports_from"}
    # loadHandler uses `./handlers/${handlerName}` — no static path, must be absent
    assert not any("handler" in t.lower() and "$" in t for t in targets), \
        f"Garbage edge from dynamic template literal found: {targets}"
    # More robust: no target should contain a brace character
    assert not any("{" in t or "}" in t for t in targets), \
        f"Target contains unresolved template expression: {targets}"

def test_ts_static_template_literal_resolved():
    """Static template literals (no ${}) should resolve the same as a plain string."""
    r = extract_js(FIXTURES / "dynamic_import.ts")
    targets = {e["target"] for e in r["edges"] if e["relation"] == "imports_from"}
    assert any("statichelper" in t.lower() for t in targets), \
        f"Static template literal import not resolved: {targets}"


def test_js_local_const_does_not_emit_phantom_node(tmp_path):
    """Local const/let/var inside an arrow callback must NOT emit a node (#1077).

    Previously `_js_extra_walk` recursed into arrow_function bodies and
    emitted a node for every `const x = ...` inside e.g. `describe(() => {})`,
    so bare names like `set`, `sorted` collided across unrelated test files.
    """
    src = (
        "describe('suite', () => {\n"
        "  const inner = new Set([1, 2, 3]);\n"
        "  let other = [1, 2];\n"
        "});\n"
        "\n"
        "const moduleConst = new Set([4, 5]);\n"
        "export const exportedConst = { a: 1 };\n"
    )
    f = tmp_path / "scope_guard.js"
    f.write_text(src)
    r = extract_js(f)
    labels = _labels(r)

    # Locals inside the arrow callback must not produce nodes.
    assert "inner" not in labels, f"phantom node for arrow-body local 'inner': {labels}"
    assert "other" not in labels, f"phantom node for arrow-body local 'other': {labels}"

    # Module-level consts should still produce nodes.
    assert "moduleConst" in labels, f"module-level const 'moduleConst' missing: {labels}"
    assert "exportedConst" in labels, f"exported const 'exportedConst' missing: {labels}"


def test_js_module_level_arrow_produces_node_and_call_edges(tmp_path):
    """Module-level arrow functions must still emit a node and capture their calls (#1077).

    The scope guard must not accidentally suppress top-level arrow functions.
    """
    src = (
        "function helper() { return 1; }\n"
        "const handler = () => {\n"
        "  helper();\n"
        "};\n"
    )
    f = tmp_path / "arrows.js"
    f.write_text(src)
    r = extract_js(f)
    labels = _labels(r)
    relations = _relations(r)

    assert any("handler" in l for l in labels), f"module-level arrow 'handler' missing: {labels}"
    assert "calls" in relations, f"expected 'calls' edge from handler->helper: {relations}"


def test_ts_local_const_does_not_emit_phantom_node(tmp_path):
    """Scope guard applies to TypeScript files too (shared _js_extra_walk path)."""
    src = (
        "describe('suite', () => {\n"
        "  const inner: Set<number> = new Set([1, 2]);\n"
        "});\n"
        "\n"
        "export const topLevel = { a: 1 };\n"
    )
    f = tmp_path / "scope_guard.ts"
    f.write_text(src)
    r = extract_js(f)
    labels = _labels(r)

    assert "inner" not in labels, f"phantom TS node for arrow-body local 'inner': {labels}"
    assert "topLevel" in labels, f"module-level TS const 'topLevel' missing: {labels}"


def test_ts_constructor_injection_calls_edge(tmp_path):
    """this.repo.findById() in a class with constructor(private repo: IUserRepository)
    must produce a calls edge from getUser() to findById() (#1316)."""
    from graphify.extract import extract
    repo_ts = tmp_path / "repo.ts"
    repo_ts.write_text(
        "export interface IUserRepository {\n"
        "  findById(id: string): Promise<any>;\n"
        "  save(user: any): Promise<void>;\n"
        "}\n"
    )
    svc_ts = tmp_path / "service.ts"
    svc_ts.write_text(
        "import { IUserRepository } from './repo';\n"
        "\n"
        "export class UserService {\n"
        "  constructor(private repo: IUserRepository) {}\n"
        "\n"
        "  getUser(id: string) {\n"
        "    return this.repo.findById(id);\n"
        "  }\n"
        "}\n"
    )
    r = extract([repo_ts, svc_ts], cache_root=tmp_path / "cache")
    edge_triples = {
        (e["source"], e["relation"], e["target"])
        for e in r["edges"]
    }
    labels_by_id = {n["id"]: n["label"] for n in r["nodes"]}
    label_triples = {
        (labels_by_id.get(s, s), rel, labels_by_id.get(t, t))
        for s, rel, t in edge_triples
    }
    calls_from_get_user = [
        (s, rel, t) for s, rel, t in label_triples
        if "getUser" in s and rel == "calls"
    ]
    assert any("findById" in t for _, _, t in calls_from_get_user), (
        f"expected getUser()->findById() calls edge, got: {calls_from_get_user}"
    )


def test_ts_this_field_receiver_not_same_file_collision(tmp_path):
    """this.db.query() should NOT match an unrelated query() in the same file (#1316)."""
    f = tmp_path / "collision.ts"
    f.write_text(
        "function query() { return 'global'; }\n"
        "\n"
        "export class Service {\n"
        "  constructor(private db: Database) {}\n"
        "\n"
        "  run() {\n"
        "    return this.db.query();\n"
        "  }\n"
        "}\n"
    )
    r = extract_js(f)
    calls_edges = [
        e for e in r["edges"]
        if e["relation"] == "calls"
    ]
    caller_labels = {n["id"]: n["label"] for n in r["nodes"]}
    run_to_query = [
        e for e in calls_edges
        if "run" in caller_labels.get(e["source"], "")
        and "query" in caller_labels.get(e["target"], "")
    ]
    assert len(run_to_query) == 0, (
        f"this.db.query() should NOT resolve to bare query() in same file: {run_to_query}"
    )


def _ts_label_calls(r, src_sub):
    labels = {n["id"]: n["label"] for n in r["nodes"]}
    return [
        labels.get(e["target"], e["target"])
        for e in r["edges"]
        if e["relation"] == "calls" and src_sub in labels.get(e["source"], e["source"])
    ]


def test_ts_injected_field_resolves_to_typed_class_not_same_named_collision(tmp_path):
    """The decisive #1316 guardrail: two classes each define `query`, but the
    injected field is typed `Database`, so `this.db.query()` must resolve to
    Database.query ONLY — never HttpClient.query (no global name-match fan-out)."""
    from graphify.extract import extract
    (tmp_path / "database.ts").write_text(
        "export class Database {\n  query(sql: string) { return sql; }\n}\n"
    )
    (tmp_path / "http.ts").write_text(
        "export class HttpClient {\n  query(url: string) { return url; }\n}\n"
    )
    (tmp_path / "service.ts").write_text(
        "import { Database } from './database';\n"
        "export class Service {\n"
        "  constructor(private db: Database) {}\n"
        "  run() { return this.db.query('x'); }\n"
        "}\n"
    )
    r = extract(
        [tmp_path / "database.ts", tmp_path / "http.ts", tmp_path / "service.ts"],
        cache_root=tmp_path / "cache",
    )
    labels = {n["id"]: n["label"] for n in r["nodes"]}
    # Find the run()->query calls edge and confirm its target is owned by Database.
    method_owner = {
        e["target"]: e["source"]
        for e in r["edges"] if e["relation"] == "method"
    }
    run_query_targets = [
        e["target"] for e in r["edges"]
        if e["relation"] == "calls"
        and "run" in labels.get(e["source"], "")
        and "query" in labels.get(e["target"], "")
    ]
    assert run_query_targets, "expected this.db.query() to resolve to a query method"
    for tgt in run_query_targets:
        owner = method_owner.get(tgt)
        assert owner is not None and labels.get(owner) == "Database", (
            f"this.db.query() must resolve to Database.query, got owner {labels.get(owner)}"
        )


def test_ts_injected_field_ambiguous_type_emits_no_edge(tmp_path):
    """If the injected field's type name is ambiguous (two classes named Database),
    the god-node guard bails — no calls edge rather than a guess (#1316)."""
    from graphify.extract import extract
    (tmp_path / "a" ).mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "a" / "database.ts").write_text(
        "export class Database {\n  query(sql: string) { return sql; }\n}\n"
    )
    (tmp_path / "b" / "database.ts").write_text(
        "export class Database {\n  query(sql: string) { return sql; }\n}\n"
    )
    (tmp_path / "service.ts").write_text(
        "export class Service {\n"
        "  constructor(private db: Database) {}\n"
        "  run() { return this.db.query('x'); }\n"
        "}\n"
    )
    r = extract(sorted(tmp_path.rglob("*.ts")), cache_root=tmp_path / "cache")
    # `query` resolution must bail (2 Database defs) -> no run()->query calls edge.
    assert not [t for t in _ts_label_calls(r, "run") if "query" in t], (
        "ambiguous Database type must not produce a this.db.query() edge"
    )


# ── Markdown ─────────────────────────────────────────────────────────────────

from graphify.extract import extract_markdown

def test_markdown_no_error():
    r = extract_markdown(FIXTURES / "deploy_guide.md")
    assert "error" not in r

def test_markdown_finds_headings():
    r = extract_markdown(FIXTURES / "deploy_guide.md")
    labels = _labels(r)
    assert any("Deploy Guide" in l for l in labels)
    assert any("Prerequisites" in l for l in labels)
    assert any("Full Deploy" in l for l in labels)
    assert any("Rollback" in l for l in labels)

def test_markdown_finds_nested_heading():
    """### Database Migration is nested under ## Full Deploy."""
    r = extract_markdown(FIXTURES / "deploy_guide.md")
    labels = _labels(r)
    assert any("Database Migration" in l for l in labels)

def test_markdown_skips_fenced_code_blocks():
    """Fenced code blocks should NOT emit nodes (#1077).

    They were always orphans (single contains edge to parent doc) and
    inflated the disconnected-component count. We still skip over their
    *contents* when parsing so the inside of a fence is not misread as a
    heading.
    """
    r = extract_markdown(FIXTURES / "deploy_guide.md")
    labels = _labels(r)
    assert not any(l.startswith("code:") for l in labels), \
        f"Expected no code:* nodes after #1077 fix, got: {[l for l in labels if l.startswith('code:')]}"

def test_markdown_contains_edges():
    """Headings should be connected via 'contains' edges (file->h, h->h)."""
    r = extract_markdown(FIXTURES / "deploy_guide.md")
    assert "contains" in _relations(r)
    contains_edges = [e for e in r["edges"] if e["relation"] == "contains"]
    # deploy_guide.md has: file->h1, h1->h2(Prerequisites), h1->h2(Full Deploy),
    # h2(Full Deploy)->h3(Database Migration), h1->h2(Rollback) = 5 edges
    assert len(contains_edges) >= 5, f"expected >= 5 contains edges, got {len(contains_edges)}"


def _atx_headings(tmp_path, src: str) -> list[tuple[str, str]]:
    path = tmp_path / "doc.md"
    path.write_text(src, encoding="utf-8")
    return [(n["label"], n["source_location"]) for n in extract_markdown(path)["nodes"]
            if n.get("node_kind") == "heading"]


def test_markdown_heading_closing_sequence_is_not_part_of_the_label(tmp_path):
    """CommonMark: `## Setup ##` is the heading "Setup". The closing run of `#`
    used to stay in the label (and so in GRAPH_REPORT.md, query and explain)."""
    src = "# Title #\n\n## Setup ##   \n\n### Deep ###########\n"
    assert _atx_headings(tmp_path, src) == [("Title", "L1"), ("Setup", "L3"), ("Deep", "L5")]


def test_markdown_heading_keeps_a_hash_that_is_part_of_the_text(tmp_path):
    """Only a whitespace-separated closing run is stripped: `C#` and an escaped
    `\\#` stay, and a heading made of nothing but hashes yields no node."""
    src = "## C# Guide\n\n## Uses C#\n\n## Trailing \\#\n\n## ##\n"
    assert _atx_headings(tmp_path, src) == [
        ("C# Guide", "L1"), ("Uses C#", "L3"), ("Trailing \\#", "L5"),
    ]


def test_markdown_heading_indented_up_to_three_spaces_is_a_heading(tmp_path):
    """CommonMark allows 0-3 spaces before an ATX heading; four make an indented
    code block. One to three spaces used to drop the heading entirely."""
    src = "# Top\n\n   ## Three Spaces\n\n ### One Space\n\n    #### Four Is Code\n"
    assert _atx_headings(tmp_path, src) == [
        ("Top", "L1"), ("Three Spaces", "L3"), ("One Space", "L5"),
    ]


def test_markdown_fenced_heading_not_parsed():
    """A '## heading' inside a fenced block must not produce a heading node (#1077).

    The fence-toggle skips over fenced contents so interior markdown syntax
    is not misread as document structure.
    """
    import tempfile, os
    src = (
        "# Real Heading\n"
        "\n"
        "```bash\n"
        "## Not A Heading\n"
        "echo hello\n"
        "```\n"
        "\n"
        "## Another Real Heading\n"
    )
    with tempfile.NamedTemporaryFile(suffix=".md", mode="w", delete=False) as fh:
        fh.write(src)
        fpath = fh.name
    try:
        r = extract_markdown(Path(fpath))
        labels = _labels(r)
    finally:
        os.unlink(fpath)

    assert any("Real Heading" in l for l in labels), f"'Real Heading' missing: {labels}"
    assert any("Another Real Heading" in l for l in labels), f"'Another Real Heading' missing: {labels}"
    assert not any("Not A Heading" in l for l in labels), \
        f"fenced '## Not A Heading' was incorrectly parsed as a node: {labels}"


def _md_heading_labels(tmp_path, src: str) -> list[str]:
    path = tmp_path / "doc.md"
    path.write_text(src, encoding="utf-8")
    r = extract_markdown(path)
    return [n["label"] for n in r["nodes"] if n.get("node_kind") == "heading"]


def test_markdown_tilde_fence_contents_are_not_headings(tmp_path):
    """CommonMark `~~~` fences are code blocks too; their `## ...` lines were
    parsed as headings because only ``` toggled the fence."""
    labels = _md_heading_labels(tmp_path, "# Top\n\n~~~\n## Not A Heading\n~~~\n\n## After\n")
    assert labels == ["Top", "After"]


def test_markdown_longer_fence_is_not_closed_by_a_shorter_inner_fence(tmp_path):
    """A doc showing a fenced example wraps it in a longer fence. The inner ```
    lines must not toggle the block: a closing run needs the opener's length."""
    src = (
        "# Guide\n\n"
        "````markdown\n"
        "```bash\n"
        "# Not A Heading\n"
        "```\n"
        "````\n\n"
        "## After\n"
    )
    assert _md_heading_labels(tmp_path, src) == ["Guide", "After"]


def test_markdown_backtick_run_inside_a_tilde_fence_is_content(tmp_path):
    """``` inside a ~~~ block neither opens nor closes anything; the ~~~ closes
    the block and the heading after it is real."""
    src = "# Top\n\n~~~\n```\n~~~\n\n## After\n"
    assert _md_heading_labels(tmp_path, src) == ["Top", "After"]


def test_markdown_fence_run_followed_by_text_does_not_close(tmp_path):
    """A closing fence carries no info string; ``` followed by text is content."""
    src = "# Top\n\n```js\n``` not a close\n# Still Code\n```\n\n## End\n"
    assert _md_heading_labels(tmp_path, src) == ["Top", "End"]


def test_markdown_inline_triple_backtick_span_does_not_open_a_fence(tmp_path):
    """A line that starts with an inline ```code``` span is prose: a backtick
    fence's info string cannot contain a backtick. Treating it as an opener hid
    every heading after it."""
    src = "# Top\n\n```x``` is inline code\n\n## Next\n"
    assert _md_heading_labels(tmp_path, src) == ["Top", "Next"]


def test_markdown_indented_fence_in_a_list_still_skips_its_contents(tmp_path):
    """Fences nested in list items are indented; they keep working."""
    src = "# Top\n\n1. Step\n\n    ```bash\n    # Not A Heading\n    ```\n\n## After\n"
    assert _md_heading_labels(tmp_path, src) == ["Top", "After"]

def test_markdown_no_dangling_edges():
    r = extract_markdown(FIXTURES / "deploy_guide.md")
    node_ids = {n["id"] for n in r["nodes"]}
    for e in r["edges"]:
        assert e["source"] in node_ids, f"Dangling source: {e}"


def _md_link_fixture(tmp_path):
    """A hub doc linking to sibling docs, plus those docs (#1376)."""
    pkg = tmp_path / "packages" / "coding-standards-csharp"
    pkg.mkdir(parents=True)
    (pkg / "index.md").write_text(
        "# C# Coding Standards\n\n"
        "| Topic | Doc |\n| --- | --- |\n"
        "| Repository | [C# Repository Standards](./repository.md) |\n"
        "| HTTP Client | [C# HTTP Client Standards](http-client.md) |\n"
        "| Unit Tests | [C# Unit Test Standards](unit-tests.md) |\n\n"
        "See also [external](https://example.com/x) and ![logo](./logo.png).\n"
        "Anchor: [section](./repository.md#setup).\n"
        "Wikilink: [[http-client]].\n"
    )
    (pkg / "repository.md").write_text("# C# Repository Standards\nContent.\n")
    (pkg / "http-client.md").write_text("# C# HTTP Client Standards\nContent.\n")
    (pkg / "unit-tests.md").write_text("# C# Unit Test Standards\nContent.\n")
    return pkg


def test_markdown_link_edges_emitted(tmp_path):
    """Inline/wikilink markdown links to sibling docs become references edges (#1376)."""
    pkg = _md_link_fixture(tmp_path)
    r = extract_markdown(pkg / "index.md")
    refs = [e for e in r["edges"] if e["relation"] == "references"]
    targets = {e["target"] for e in refs}
    # repository, http-client, unit-tests — each exactly once (deduped despite
    # the anchor link and wikilink pointing at repository/http-client again).
    assert len(refs) == 3, f"expected 3 reference edges, got {refs}"
    assert any("repository" in t for t in targets)
    assert any("http_client" in t for t in targets)
    assert any("unit_tests" in t for t in targets)


def test_markdown_link_skips_external_and_images(tmp_path):
    """External URLs, in-page anchors and images must not produce edges (#1376)."""
    pkg = _md_link_fixture(tmp_path)
    r = extract_markdown(pkg / "index.md")
    refs = [e for e in r["edges"] if e["relation"] == "references"]
    for e in refs:
        assert "example.com" not in e["target"]
        assert "logo" not in e["target"]


def test_markdown_link_edges_resolve_to_real_nodes(tmp_path):
    """End-to-end: after extract()'s ID remap, link targets are real doc nodes,
    so the hub doc gains edges into existing nodes instead of ghost nodes (#1376)."""
    from graphify.extract import extract
    pkg = _md_link_fixture(tmp_path)
    paths = sorted(pkg.glob("*.md"))
    res = extract(paths, cache_root=tmp_path, parallel=False)
    node_ids = {n["id"] for n in res["nodes"]}
    refs = [e for e in res["edges"] if e["relation"] == "references"]
    assert refs, "expected reference edges after full extract"
    for e in refs:
        assert e["target"] in node_ids, f"link target is a ghost node: {e}"
    # index.md must connect to all three sibling docs.
    index_id = next(n["id"] for n in res["nodes"] if n["label"] == "index.md")
    index_refs = {e["target"] for e in refs if e["source"] == index_id}
    assert len(index_refs) == 3, f"hub doc under-connected: {index_refs}"


def _vault_extract(vault, paths):
    """Serial extract() anchored at *vault*, returning (node_ids, ref_edges,
    page-id lookup keyed by vault-relative posix path)."""
    from graphify.extract import extract
    res = extract(sorted(paths), cache_root=vault, root=vault, parallel=False)
    node_ids = {n["id"] for n in res["nodes"]}
    refs = [e for e in res["edges"] if e["relation"] == "references"]
    by_sf = {n["source_file"]: n["id"] for n in res["nodes"]
             if n.get("node_kind") == "page"}

    def page_id(path):
        return by_sf[path.relative_to(vault).as_posix()]

    return node_ids, refs, page_id


def test_markdown_wikilink_vault_fallback(tmp_path):
    """A subfolder note's [[wikilink]] to a root-level doc resolves vault-wide
    when sibling resolution misses, instead of silently dropping at build."""
    vault = tmp_path / "vault"
    (vault / "log").mkdir(parents=True)
    (vault / "hub.md").write_text("# Hub\nContent.\n")
    (vault / "log" / "entry.md").write_text("# Entry\nSee [[hub]].\n")
    node_ids, refs, page_id = _vault_extract(
        vault, [vault / "hub.md", vault / "log" / "entry.md"])
    entry_id = page_id(vault / "log" / "entry.md")
    hub_id = page_id(vault / "hub.md")
    assert any(e["source"] == entry_id and e["target"] == hub_id
               for e in refs), f"vault link lost: {refs}"
    for e in refs:
        assert e["target"] in node_ids, f"link target is a ghost node: {e}"


@pytest.mark.parametrize("separator", ["|", "\\|"])
def test_markdown_wikilink_alias_separator(tmp_path, separator):
    r"""Obsidian table aliases escape the pipe as ``\|``."""
    target = tmp_path / "target.md"
    source = tmp_path / "source.md"
    target.write_text("# Target\n")
    source.write_text(f"| Link |\n| --- |\n| [[target{separator}Alias]] |\n")
    refs = [e for e in extract_markdown(source)["edges"]
            if e["relation"] == "references"]
    assert [e.get("target_file") for e in refs] == [str(target)]


def test_markdown_wikilink_fallback_path_qualified(tmp_path):
    """[[folder/name]] from a subfolder matches on the full segment suffix."""
    vault = tmp_path / "vault"
    (vault / "log").mkdir(parents=True)
    (vault / "Materials").mkdir()
    (vault / "Materials" / "ref.md").write_text("# Ref\n")
    (vault / "log" / "entry.md").write_text("See [[Materials/ref]].\n")
    _, refs, page_id = _vault_extract(
        vault, [vault / "Materials" / "ref.md", vault / "log" / "entry.md"])
    assert any(e["target"] == page_id(vault / "Materials" / "ref.md")
               for e in refs), f"path-qualified vault link lost: {refs}"


def test_markdown_wikilink_vault_relative_to_a_scan_root_below_the_vault(tmp_path):
    """Obsidian writes vault-relative paths, so scanning a folder below the
    vault meets links that start with that folder's own path (#4559)."""
    corp = tmp_path / "Vault" / "Projects" / "Corp"
    (corp / "wiki").mkdir(parents=True)
    for name in ("Charlie", "Delta", "Fox"):
        (corp / "wiki" / f"{name}.md").write_text(f"# {name}\n")
    (corp / "Alpha.md").write_text(
        "[[wiki/Charlie]] [[Corp/wiki/Delta|alias]] [[Projects/Corp/wiki/Fox]]\n")
    pages = [corp / "Alpha.md", *(corp / "wiki").iterdir()]
    _, refs, page_id = _vault_extract(corp, pages)
    alpha = page_id(corp / "Alpha.md")
    assert {e["target"] for e in refs if e["source"] == alpha} == {
        page_id(corp / "wiki" / f"{name}.md") for name in ("Charlie", "Delta", "Fox")}


def test_markdown_wikilink_scan_root_prefix_still_needs_the_exact_path(tmp_path):
    """Once the scan root's folder is dropped the rest is a path from the
    root, not a suffix: [[Corp/Fox]] does not reach Corp/wiki/Fox.md."""
    corp = tmp_path / "Corp"
    (corp / "wiki").mkdir(parents=True)
    (corp / "wiki" / "Fox.md").write_text("# Fox\n")
    (corp / "Alpha.md").write_text("[[Corp/Fox]]\n")
    _, refs, page_id = _vault_extract(corp, [corp / "Alpha.md", corp / "wiki" / "Fox.md"])
    alpha = page_id(corp / "Alpha.md")
    fox = page_id(corp / "wiki" / "Fox.md")
    assert fox not in {e["target"] for e in refs if e["source"] == alpha}


def test_markdown_wikilink_fallback_root_wins(tmp_path):
    """On a bare-name collision the shallowest match wins — Obsidian resolves
    a bare wikilink to the root-level file over a same-named subfolder file."""
    vault = tmp_path / "vault"
    (vault / "log").mkdir(parents=True)
    (vault / "sub").mkdir()
    (vault / "hub.md").write_text("# Root hub\n")
    (vault / "sub" / "hub.md").write_text("# Sub hub\n")
    (vault / "log" / "entry.md").write_text("See [[hub]].\n")
    _, refs, page_id = _vault_extract(
        vault, [vault / "hub.md", vault / "sub" / "hub.md",
                vault / "log" / "entry.md"])
    entry_id = page_id(vault / "log" / "entry.md")
    targets = {e["target"] for e in refs if e["source"] == entry_id}
    assert targets == {page_id(vault / "hub.md")}, (
        f"expected the root-level hub only, got {targets}")


def test_markdown_wikilink_sibling_still_wins(tmp_path):
    """An existing sibling target keeps lexical resolution — the fallback only
    fires when the resolved path is missing, so #1376 behavior is unchanged."""
    vault = tmp_path / "vault"
    (vault / "sub").mkdir(parents=True)
    (vault / "hub.md").write_text("# Root hub\n")
    (vault / "sub" / "hub.md").write_text("# Sub hub\n")
    (vault / "sub" / "entry.md").write_text("See [[hub]].\n")
    _, refs, page_id = _vault_extract(
        vault, [vault / "hub.md", vault / "sub" / "hub.md",
                vault / "sub" / "entry.md"])
    entry_id = page_id(vault / "sub" / "entry.md")
    targets = {e["target"] for e in refs if e["source"] == entry_id}
    assert targets == {page_id(vault / "sub" / "hub.md")}, (
        f"sibling must shadow the vault-wide match, got {targets}")


def test_markdown_inline_link_keeps_relative_semantics(tmp_path):
    """Inline [text](missing.md) links get no vault fallback: a missing
    relative target stays dangling exactly as before."""
    vault = tmp_path / "vault"
    (vault / "log").mkdir(parents=True)
    (vault / "hub.md").write_text("# Hub\n")
    (vault / "log" / "entry.md").write_text("See [hub](hub.md).\n")
    node_ids, refs, page_id = _vault_extract(
        vault, [vault / "hub.md", vault / "log" / "entry.md"])
    entry_id = page_id(vault / "log" / "entry.md")
    entry_refs = [e for e in refs if e["source"] == entry_id]
    for e in entry_refs:
        assert e["target"] != page_id(vault / "hub.md"), (
            f"inline link must not resolve vault-wide: {e}")


def test_markdown_wikilink_fallback_unicode_normalization(tmp_path):
    """A wikilink typed in NFD finds a file named in NFC (and spaces survive):
    filesystems disagree on Unicode normalization, the index must not."""
    import unicodedata
    vault = tmp_path / "vault"
    (vault / "log").mkdir(parents=True)
    name_nfc = unicodedata.normalize("NFC", "어휘 노트")
    (vault / f"{name_nfc}.md").write_text("# Term\n", encoding="utf-8")
    name_nfd = unicodedata.normalize("NFD", name_nfc)
    (vault / "log" / "entry.md").write_text(f"See [[{name_nfd}]].\n", encoding="utf-8")
    _, refs, page_id = _vault_extract(
        vault, [vault / f"{name_nfc}.md", vault / "log" / "entry.md"])
    entry_id = page_id(vault / "log" / "entry.md")
    target_id = page_id(vault / f"{name_nfc}.md")
    assert any(e["source"] == entry_id and e["target"] == target_id
               for e in refs), f"NFD wikilink missed the NFC file: {refs}"


def test_markdown_wikilink_index_prunes_ignored_directories(tmp_path, monkeypatch):
    """#3822: _build_link_index must prune directories and files matched by
    .graphifyignore/.gitignore, preventing both 50+ min directory walks on
    large ignored trees and wikilinks erroneously resolving into ignored files."""
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / ".graphifyignore").write_text("bigdata/\nsecret.md\n", encoding="utf-8")

    (vault / "notes").mkdir()
    (vault / "notes" / "hub.md").write_text("# Hub\nSee [[target]] and [[secret]].\n", encoding="utf-8")
    (vault / "notes" / "target.md").write_text("# Target\n", encoding="utf-8")

    (vault / "bigdata").mkdir()
    (vault / "bigdata" / "sub").mkdir()
    (vault / "bigdata" / "sub" / "secret.md").write_text("# Secret in bigdata\n", encoding="utf-8")

    import os
    visited = []
    real_walk = os.walk

    def spy_walk(top, *args, **kwargs):
        for dirpath, dirnames, filenames in real_walk(top, *args, **kwargs):
            visited.append(os.path.relpath(dirpath, str(vault)))
            yield dirpath, dirnames, filenames

    monkeypatch.setattr(os, "walk", spy_walk)

    node_ids, refs, page_id = _vault_extract(
        vault, [vault / "notes" / "hub.md", vault / "notes" / "target.md"]
    )

    bigdata_walked = [v for v in visited if v.startswith("bigdata")]
    assert not bigdata_walked, f"ignored directory descended during index walk: {bigdata_walked}"

    hub_id = page_id(vault / "notes" / "hub.md")
    target_id = page_id(vault / "notes" / "target.md")
    assert any(e["source"] == hub_id and e["target"] == target_id for e in refs), f"valid target link lost: {refs}"
    assert not any("bigdata" in e["target"] for e in refs), f"wikilink resolved into ignored path: {refs}"


def test_markdown_wikilink_dotted_note_name(tmp_path):
    """A dot inside a note name is not a file extension: [[note.en]] (sibling),
    [[v1.2 release]] (vault-wide) and [[sub/deep.fr|alias]] (path-qualified)
    resolve to the existing <name>.md like any extension-less wikilink."""
    vault = tmp_path / "vault"
    (vault / "log" / "sub").mkdir(parents=True)
    (vault / "log" / "note.en.md").write_text("# Note\n")
    (vault / "log" / "sub" / "deep.fr.md").write_text("# Deep\n")
    (vault / "v1.2 release.md").write_text("# Release\n")
    (vault / "log" / "entry.md").write_text(
        "See [[note.en]], [[v1.2 release]] and [[sub/deep.fr|deep]].\n")
    docs = [vault / "log" / "note.en.md", vault / "log" / "sub" / "deep.fr.md",
            vault / "v1.2 release.md"]
    node_ids, refs, page_id = _vault_extract(vault, docs + [vault / "log" / "entry.md"])
    entry_id = page_id(vault / "log" / "entry.md")
    targets = {e["target"] for e in refs if e["source"] == entry_id}
    assert targets == {page_id(d) for d in docs}, f"dotted wikilink lost: {refs}"
    for e in refs:
        assert e["target"] in node_ids, f"link target is a ghost node: {e}"


def test_markdown_dotted_link_without_note_stays_skipped(tmp_path):
    """The .md completion needs an existing note and a wikilink: [[missing.en]]
    with no missing.en.md, [[image.png]] (an asset) and the inline
    [text](note.en) produce no edge, exactly as before."""
    vault = tmp_path / "vault"
    (vault / "log").mkdir(parents=True)
    (vault / "log" / "image.png").write_bytes(b"\x89PNG\r\n")
    (vault / "log" / "note.en.md").write_text("# Note\n")
    (vault / "log" / "entry.md").write_text(
        "See [[missing.en]], [[image.png]] and [note](note.en).\n")
    _, refs, page_id = _vault_extract(
        vault, [vault / "log" / "note.en.md", vault / "log" / "entry.md"])
    entry_id = page_id(vault / "log" / "entry.md")
    assert [e for e in refs if e["source"] == entry_id] == [], (
        f"a dotted link without a matching note must stay skipped: {refs}")


def test_markdown_dotted_wikilink_literal_file_keeps_precedence(tmp_path):
    """A literal target graphify indexes itself wins over <name>.md:
    [[pic.png]] beside pic.png and pic.png.md stays skipped, while
    [[thirteen.en]] beside a raw thirteen.en (a format graphify does not
    index) still resolves to thirteen.en.md."""
    vault = tmp_path / "vault"
    (vault / "log").mkdir(parents=True)
    (vault / "log" / "pic.png").write_bytes(b"\x89PNG\r\n")
    (vault / "log" / "pic.png.md").write_text("# Pic\n")
    (vault / "log" / "thirteen.en").write_text("raw\n")
    (vault / "log" / "thirteen.en.md").write_text("# Thirteen\n")
    (vault / "log" / "entry.md").write_text("See [[pic.png]] and [[thirteen.en]].\n")
    notes = [vault / "log" / "pic.png.md", vault / "log" / "thirteen.en.md"]
    _, refs, page_id = _vault_extract(vault, notes + [vault / "log" / "entry.md"])
    entry_id = page_id(vault / "log" / "entry.md")
    targets = {e["target"] for e in refs if e["source"] == entry_id}
    assert targets == {page_id(vault / "log" / "thirteen.en.md")}, (
        f"an indexed literal file must keep precedence over its .md note: {refs}")


def test_markdown_link_destination_with_spaces(tmp_path):
    """A file name with a space is linked as <bracketed> or percent-encoded,
    the two CommonMark forms (and Obsidian's markdown-style output). Both
    resolve, in inline and reference-style links alike, instead of being cut
    at the space or kept encoded and dropped as a ghost."""
    vault = tmp_path / "vault"
    (vault / "sub").mkdir(parents=True)
    docs = [vault / "My Note.md", vault / "sub" / "Deep Note.md",
            vault / "Ref One.md", vault / "Ref Two.md"]
    for d in docs:
        d.write_text("# Note\n")
    entry = vault / "entry.md"
    entry.write_text(
        "See [a](My%20Note.md), [b](<sub/Deep Note.md> \"title\"), [c][r1] and [d][r2].\n"
        "\n"
        "[r1]: <Ref One.md>\n"
        "[r2]: Ref%20Two.md\n")
    node_ids, refs, page_id = _vault_extract(vault, docs + [entry])
    targets = {e["target"] for e in refs if e["source"] == page_id(entry)}
    assert targets == {page_id(d) for d in docs}, f"spaced link lost: {refs}"
    for e in refs:
        assert e["target"] in node_ids, f"link target is a ghost node: {e}"


def test_markdown_link_forms_keep_their_existing_targets(tmp_path):
    """Decoding and bracket parsing take no link away from the file it already
    reached: a file whose name literally contains the escape still wins, with
    or without the .md ([x](100%25) beside 100%25.md); a wikilink stays
    verbatim ([[My%20Note]] is not My Note.md); an unclosed < does not swallow
    the links after it on the line, even inside a parenthesised aside."""
    vault = tmp_path / "vault"
    vault.mkdir()
    literal = vault / "100%25.md"
    spaced = vault / "My Note.md"
    b, d, f, h = (vault / f"{n}.md" for n in "bdfh")
    for doc in (literal, spaced, b, d, f, h):
        doc.write_text("# Note\n")
    entry = vault / "entry.md"
    entry.write_text(
        "See [x](100%25.md) and [[My%20Note]].\n"
        "Then [a](<b.md) -> [c](d.md).\n"
        "And [e](<f.md) -> (see [g](h.md)).\n")
    bare = vault / "bare.md"
    bare.write_text("See [y](100%25).\n")
    node_ids, refs, page_id = _vault_extract(
        vault, [literal, spaced, b, d, f, h, entry, bare])
    targets = {e["target"] for e in refs if e["source"] == page_id(entry)}
    assert targets & node_ids == {page_id(p) for p in (literal, b, d, f, h)}, (
        f"a link lost the file it reached: {refs}")
    bare_targets = {e["target"] for e in refs if e["source"] == page_id(bare)}
    assert bare_targets == {page_id(literal)}, (
        f"an extension-less link lost its literal file: {refs}")


def test_markdown_decoded_link_stays_external(tmp_path):
    """An encoded scheme or protocol-relative prefix (a UNC path on Windows)
    is still an external link once decoded, never a local file lookup."""
    from graphify.extractors.markdown import _resolve_markdown_link
    for raw in ("%2F%2Fhost%2Fshare%2Fx.md", "https%3A%2F%2Fexample.com%2Fa.md"):
        assert _resolve_markdown_link(raw, tmp_path) is None, raw


# ── Groovy ───────────────────────────────────────────────────────────────────


def test_groovy_no_error():
    r = extract_groovy(FIXTURES / "sample.groovy")
    assert "error" not in r


def test_groovy_finds_class():
    r = extract_groovy(FIXTURES / "sample.groovy")
    assert any("SampleService" in l for l in _labels(r))


def test_groovy_finds_methods():
    r = extract_groovy(FIXTURES / "sample.groovy")
    labels = _labels(r)
    assert any("process" in l for l in labels)
    assert any("reset" in l for l in labels)


def test_groovy_finds_imports():
    r = extract_groovy(FIXTURES / "sample.groovy")
    assert "imports" in _relations(r)


def test_groovy_import_edges_have_import_context():
    r = extract_groovy(FIXTURES / "sample.groovy")
    import_edges = _edges_with_relation(r, "imports", "imports_from")
    assert import_edges
    assert all(e.get("context") == "import" for e in import_edges)


def test_groovy_no_dangling_edges():
    r = extract_groovy(FIXTURES / "sample.groovy")
    node_ids = {n["id"] for n in r["nodes"]}
    for e in r["edges"]:
        assert e["source"] in node_ids


def test_groovy_extends_edge():
    """`class X extends Base` must emit an inherits edge.

    tree-sitter-groovy exposes inheritance via the same `superclass` field as
    tree-sitter-java, but the inheritance handler was gated to Java only, so
    Groovy extends/implements were silently dropped.
    """
    r = extract_groovy(FIXTURES / "sample.groovy")
    node_by_id = {n["id"]: n["label"] for n in r["nodes"]}
    found = any(
        "ExtendedService" in node_by_id.get(e["source"], "")
        and "SampleService" in node_by_id.get(e["target"], "")
        for e in r["edges"] if e["relation"] == "inherits"
    )
    assert found, "ExtendedService should have inherits edge to SampleService"


def test_groovy_implements_edge():
    """`class X implements Iface` must emit an implements edge."""
    r = extract_groovy(FIXTURES / "sample.groovy")
    node_by_id = {n["id"]: n["label"] for n in r["nodes"]}
    found = any(
        "ExtendedService" in node_by_id.get(e["source"], "")
        and "Resettable" in node_by_id.get(e["target"], "")
        for e in r["edges"] if e["relation"] == "implements"
    )
    assert found, "ExtendedService should have implements edge to Resettable"


def test_groovy_enum_and_constants_are_extracted(tmp_path):
    """A Groovy `enum` must become a type node with a `case_of` edge per member.

    `enum_declaration` was absent from the Groovy config's class_types, so the
    enum type — and every constant it declared — was dropped entirely, leaving
    consumers with no way to see which value a branch selects.
    """
    src = tmp_path / "cards.groovy"
    src.write_text(
        "enum Suit { HEARTS, SPADES, CLUBS, DIAMONDS }\n"
        "class Deck {}\n"
    )
    r = extract_groovy(src)
    assert "error" not in r
    labels = _labels(r)
    assert "Suit" in labels, "enum type dropped"
    cases = {
        (node_id_label(r, e["source"]), node_id_label(r, e["target"]))
        for e in r["edges"] if e["relation"] == "case_of"
    }
    assert {("Suit", "HEARTS"), ("Suit", "SPADES"),
            ("Suit", "CLUBS"), ("Suit", "DIAMONDS")} <= cases
    # constants hang off the enum, not the file
    file_nid = next(n["id"] for n in r["nodes"] if n["label"] == "cards.groovy")
    lab = {n["id"]: n["label"] for n in r["nodes"]}
    assert not [
        e for e in r["edges"]
        if e["source"] == file_nid and lab.get(e["target"]) == "HEARTS"
    ]


def node_id_label(r, nid):
    for n in r["nodes"]:
        if n["id"] == nid:
            return n["label"]
    return nid


def test_groovy_spock_finds_class():
    r = extract_groovy(FIXTURES / "sample_spock.groovy")
    assert any("SampleSpec" in l for l in _labels(r))


def test_groovy_spock_finds_feature_methods():
    r = extract_groovy(FIXTURES / "sample_spock.groovy")
    feature_labels = [l for l in _labels(r) if l.startswith('"')]
    assert len(feature_labels) >= 2


def test_groovy_spock_finds_method_with_apostrophe():
    r = extract_groovy(FIXTURES / "sample_spock.groovy")
    assert any("it's" in l for l in _labels(r))


def test_groovy_spock_preserves_import_edges():
    r = extract_groovy(FIXTURES / "sample_spock.groovy")
    assert "imports" in _relations(r)


def test_groovy_spock_no_dangling_edges():
    r = extract_groovy(FIXTURES / "sample_spock.groovy")
    node_ids = {n["id"] for n in r["nodes"]}
    for e in r["edges"]:
        assert e["source"] in node_ids


# ── DM (BYOND DreamMaker) ────────────────────────────────────────────────────

@_needs_dm
def test_dm_no_error():
    r = extract_dm(FIXTURES / "sample.dm")
    assert "error" not in r

@_needs_dm
def test_dm_finds_global_proc():
    r = extract_dm(FIXTURES / "sample.dm")
    labels = _labels(r)
    assert any(l == "log_event()" for l in labels)
    assert any(l == "RunTest()" for l in labels)

@_needs_dm
def test_dm_finds_type_definition():
    r = extract_dm(FIXTURES / "sample.dm")
    labels = _labels(r)
    assert "/datum/weapon" in labels
    assert "/datum/weapon/sword" in labels

@_needs_dm
def test_dm_qualifies_proc_with_type_path():
    r = extract_dm(FIXTURES / "sample.dm")
    labels = _labels(r)
    assert "/datum/weapon/attack()" in labels
    assert "/datum/weapon/sword/attack()" in labels

@_needs_dm
def test_dm_finds_path_form_proc_definition():
    r = extract_dm(FIXTURES / "sample.dm")
    assert "/datum/weapon/sword/sharpen()" in _labels(r)

@_needs_dm
def test_dm_emits_include_edge():
    r = extract_dm(FIXTURES / "sample.dm")
    import_edges = _edges_with_relation(r, "imports", "imports_from")
    assert import_edges
    assert all(e.get("context") == "import" for e in import_edges)

@_needs_dm
def test_dm_unresolved_include_flagged_external():
    r = extract_dm(FIXTURES / "sample.dm")
    import_edges = _edges_with_relation(r, "imports", "imports_from")
    helpers = [e for e in import_edges if "helpers" in e["target"]]
    assert helpers
    assert all(e.get("external") is True for e in helpers)

@_needs_dm
def test_dm_resolves_in_file_calls():
    r = extract_dm(FIXTURES / "sample.dm")
    calls = _calls(r)
    assert any(callee == "log_event()" for _, callee in calls)
    assert ("/datum/weapon/sword/attack()", "/datum/weapon/sword/sharpen()") in calls

@_needs_dm
def test_dm_ambiguous_member_call_left_unresolved():
    r = extract_dm(FIXTURES / "sample.dm")
    calls = _calls(r)
    runtest_to_attack = [c for s, c in calls
                         if s == "RunTest()" and "attack" in c]
    assert not runtest_to_attack
    assert any(rc["callee"] == "attack" for rc in r.get("raw_calls", []))

@_needs_dm
def test_dm_emits_new_as_instantiates():
    r = extract_dm(FIXTURES / "sample.dm")
    node_by_id = {n["id"]: n["label"] for n in r["nodes"]}
    inst = [(node_by_id.get(e["source"]), node_by_id.get(e["target"]))
            for e in r["edges"] if e["relation"] == "instantiates"]
    assert ("RunTest()", "/datum/weapon/sword") in inst

@_needs_dm
def test_dm_call_edges_have_call_context():
    r = extract_dm(FIXTURES / "sample.dm")
    call_edges = _edges_with_relation(r, "calls", "instantiates")
    assert call_edges
    assert all(e.get("context") == "call" for e in call_edges)

@_needs_dm
def test_dm_no_dangling_edges():
    r = extract_dm(FIXTURES / "sample.dm")
    node_ids = {n["id"] for n in r["nodes"]}
    for e in r["edges"]:
        assert e["source"] in node_ids

@_needs_dm
def test_dm_super_call_not_emitted():
    r = extract_dm(FIXTURES / "sample.dm")
    calls = _calls(r)
    assert not any(callee.strip("()") == ".." for _, callee in calls)
    assert not any(rc["callee"] == ".." for rc in r.get("raw_calls", []))


# ── DMI (BYOND icon sheets) ──────────────────────────────────────────────────

def test_dmi_no_error():
    r = extract_dmi(FIXTURES / "sample.dmi")
    assert "error" not in r

def test_dmi_emits_state_nodes():
    r = extract_dmi(FIXTURES / "sample.dmi")
    labels = _labels(r)
    assert any(l == '"mob"' for l in labels)

def test_dmi_state_contained_by_file():
    r = extract_dmi(FIXTURES / "sample.dmi")
    node_by_id = {n["id"]: n["label"] for n in r["nodes"]}
    contains = [(node_by_id.get(e["source"]), node_by_id.get(e["target"]))
                for e in r["edges"] if e["relation"] == "contains"]
    assert ("sample.dmi", '"mob"') in contains


# ── DMM (BYOND map files) ────────────────────────────────────────────────────

def test_dmm_no_error():
    r = extract_dmm(FIXTURES / "sample.dmm")
    assert "error" not in r

def test_dmm_extracts_type_paths_as_uses_edges():
    r = extract_dmm(FIXTURES / "sample.dmm")
    targets = {e["target"] for e in r["edges"] if e["relation"] == "uses"}
    assert "turf_closed_wall" in targets
    assert "obj_structure_table" in targets
    assert "obj_item_weapon_sword" in targets

def test_dmm_strips_var_overrides():
    r = extract_dmm(FIXTURES / "sample.dmm")
    targets = {e["target"] for e in r["edges"] if e["relation"] == "uses"}
    assert not any("{" in t for t in targets)
    assert "obj_item_weapon_sword" in targets

def test_dmm_handles_multiline_tile_definition():
    r = extract_dmm(FIXTURES / "sample.dmm")
    targets = {e["target"] for e in r["edges"] if e["relation"] == "uses"}
    assert "area_station_maintenance" in targets

def test_dmm_skips_grid_section():
    r = extract_dmm(FIXTURES / "sample.dmm")
    targets = {e["target"] for e in r["edges"] if e["relation"] == "uses"}
    assert len(targets) == 5


# ── DMF (BYOND interface forms) ──────────────────────────────────────────────

def test_dmf_no_error():
    r = extract_dmf(FIXTURES / "sample.dmf")
    assert "error" not in r

def test_dmf_extracts_windows():
    r = extract_dmf(FIXTURES / "sample.dmf")
    labels = _labels(r)
    assert 'window "mapwindow"' in labels
    assert 'window "infowindow"' in labels

def test_dmf_elem_labels_carry_control_type():
    r = extract_dmf(FIXTURES / "sample.dmf")
    labels = _labels(r)
    assert 'elem "map" [MAP]' in labels

def test_dmf_elem_under_window():
    r = extract_dmf(FIXTURES / "sample.dmf")
    node_by_id = {n["id"]: n["label"] for n in r["nodes"]}
    contains = [(node_by_id.get(e["source"]), node_by_id.get(e["target"]))
                for e in r["edges"] if e["relation"] == "contains"]
    assert ('window "mapwindow"', 'elem "map" [MAP]') in contains

def test_dmf_no_dangling_edges():
    r = extract_dmf(FIXTURES / "sample.dmf")
    node_ids = {n["id"] for n in r["nodes"]}
    for e in r["edges"]:
        assert e["source"] in node_ids
        assert e["target"] in node_ids

def test_dmf_element_ids_do_not_depend_on_the_checkout_path(tmp_path):
    """An element id was minted from its window's node id, which embeds the
    absolute stem; extract()'s id-remap only rewrites the leading stem, so the
    checkout path (and OS username) survived inside every element id."""
    import shutil
    from graphify.extract import extract

    def ids_for(checkout):
        (checkout / "ui").mkdir(parents=True)
        shutil.copy(FIXTURES / "sample.dmf", checkout / "ui" / "skin.dmf")
        r = extract([checkout / "ui" / "skin.dmf"], root=checkout, cache_root=checkout)
        return {n["id"] for n in r["nodes"]}

    first = ids_for(tmp_path / "clone_one")
    second = ids_for(tmp_path / "elsewhere" / "clone_two")
    assert any("elem" in i for i in first)
    assert first == second
    assert not [i for i in first if "clone_one" in i or "elsewhere" in i]


# -- .NET project files (.sln, .csproj, .xaml, .razor) ------------------------

def test_sln_no_error():
    r = extract_sln(FIXTURES / "sample.sln")
    assert "error" not in r

def test_sln_finds_projects():
    r = extract_sln(FIXTURES / "sample.sln")
    labels = _labels(r)
    assert any("WebApi" in l for l in labels)
    assert any("Domain" in l for l in labels)

def test_sln_contains_edges():
    r = extract_sln(FIXTURES / "sample.sln")
    assert "contains" in _relations(r)

def test_sln_project_dependency_edges():
    r = extract_sln(FIXTURES / "sample.sln")
    assert "imports" in _relations(r)

def test_csproj_no_error():
    r = extract_csproj(FIXTURES / "sample.csproj")
    assert "error" not in r

def test_csproj_finds_packages():
    r = extract_csproj(FIXTURES / "sample.csproj")
    labels = _labels(r)
    assert any("MediatR" in l for l in labels)
    assert any("FluentValidation" in l for l in labels)

def test_csproj_finds_project_references():
    r = extract_csproj(FIXTURES / "sample.csproj")
    labels = _labels(r)
    assert any("Domain.csproj" in l for l in labels)

def test_csproj_finds_target_framework():
    r = extract_csproj(FIXTURES / "sample.csproj")
    assert any("net8.0" in l for l in _labels(r))

def test_csproj_finds_sdk():
    r = extract_csproj(FIXTURES / "sample.csproj")
    assert any("Microsoft.NET.Sdk.Web" in l for l in _labels(r))

def test_xaml_finds_class_and_event_references():
    r = extract_xaml(FIXTURES / "sample.xaml")
    assert "error" not in r
    assert "MainWindow" in _labels(r)
    assert any(e["relation"] == "references" and e.get("context") == "event" for e in r["edges"])

def test_razor_no_error():
    r = extract_razor(FIXTURES / "sample.razor")
    assert "error" not in r

def test_razor_finds_using_directives():
    r = extract_razor(FIXTURES / "sample.razor")
    assert "imports" in _relations(r)

def test_razor_finds_component_references():
    r = extract_razor(FIXTURES / "sample.razor")
    assert "calls" in _relations(r)

def test_razor_finds_inherits():
    r = extract_razor(FIXTURES / "sample.razor")
    assert "inherits" in _relations(r)

def test_razor_finds_code_block_methods():
    r = extract_razor(FIXTURES / "sample.razor")
    labels = _labels(r)
    assert any("IncrementCount" in l for l in labels)
    assert any("LoadData" in l for l in labels)

def test_razor_finds_functions_block_methods(tmp_path):
    # @functions is the Razor Pages / MVC (.cshtml) spelling of the Blazor
    # @code block. Both compile to class members and this extractor serves both
    # file types, but only @code was recognised, so .cshtml methods vanished.
    page = tmp_path / "Page.cshtml"
    page.write_text(
        "@functions {\n"
        "    public int Square(int x) { return x * x; }\n"
        "    public string Greet() { return \"hi\"; }\n"
        "}\n",
        encoding="utf-8",
    )
    r = extract_razor(page)
    labels = _labels(r)
    assert "Square" in labels
    assert "Greet" in labels

def test_razor_no_dangling_edges():
    r = extract_razor(FIXTURES / "sample.razor")
    node_ids = {n["id"] for n in r["nodes"]}
    for e in r["edges"]:
        assert e["source"] in node_ids


# ---------------Salesforce Apex (.cls / .trigger)----------------------

def test_apex_class_extraction():
    r = extract_apex(FIXTURES / "sample.cls")
    labels = _labels(r)
    assert "AccountService" in labels

def test_apex_enum_extraction():
    r = extract_apex(FIXTURES / "sample.cls")
    labels = _labels(r)
    assert "AccountStatus" in labels

def test_apex_interface_extraction():
    r = extract_apex(FIXTURES / "sample.cls")
    labels = _labels(r)
    assert "Notifiable" in labels

def test_apex_interface_extends(tmp_path):
    source = tmp_path / "PaymentProcessor.cls"
    source.write_text(
        "public interface PaymentProcessor extends Processor, Auditable { void process(); }\n"
    )
    result = extract_apex(source)
    inheritance = _edge_labels(result, "extends") | _edge_labels(result, "implements")
    assert ("PaymentProcessor", "Processor") in inheritance
    assert ("PaymentProcessor", "Auditable") in inheritance

def test_apex_method_extraction():
    r = extract_apex(FIXTURES / "sample.cls")
    labels = _labels(r)
    assert any("getAccounts" in l for l in labels)
    assert any("updateAccountsAsync" in l for l in labels)
    assert any("createAccounts" in l for l in labels)
    assert any("deleteOldAccounts" in l for l in labels)

def test_apex_method_return_type_with_comma_dot_or_nesting_is_not_dropped(tmp_path):
    """A bare `[\\w<>\\[\\]]+` return-type token cannot admit the comma/space in
    `Map<String, Object>` or the dot in `Database.QueryLocator`, so every such
    method vanished with no node, no edges, no warning (#3217)."""
    source = tmp_path / "Repro.cls"
    source.write_text(
        "public with sharing class Repro {\n"
        "    public static String simpleReturn() { return ''; }\n"
        "    public static Map<String, Object> commaGeneric() { return null; }\n"
        "    public Database.QueryLocator dottedReturn(Database.BatchableContext bc) { return null; }\n"
        "    private static List<Map<String, Id>> nestedGeneric() { return null; }\n"
        "}\n"
    )
    labels = {n["label"] for n in extract_apex(source)["nodes"]}
    assert labels == {
        "Repro.cls", "Repro",
        ".simpleReturn()", ".commaGeneric()", ".dottedReturn()", ".nestedGeneric()",
    }


def test_apex_method_return_type_fix_does_not_match_initializers_or_control_flow(tmp_path):
    """The widened return-type token must stay anchored to a real method
    signature: a generic local declared with an initializer, or a
    control-flow line reusing the same `<...>` shape, must not start
    matching just because the base token now admits dots too."""
    source = tmp_path / "Repro2.cls"
    source.write_text(
        "public with sharing class Repro2 {\n"
        "    public void run() {\n"
        "        Map<Id, Repro2> m = new Map<Id, Repro2>();\n"
        "        if (m != null) {\n"
        "            for (Id k : m.keySet()) {\n"
        "                System.debug(k);\n"
        "            }\n"
        "        }\n"
        "        List<String> names = new List<String>();\n"
        "    }\n"
        "    public static Map<String, List<Object>> deepGeneric() { return null; }\n"
        "}\n"
    )
    labels = {n["label"] for n in extract_apex(source)["nodes"]}
    assert labels == {"Repro2.cls", "Repro2", ".run()", ".deepGeneric()"}


def test_apex_contains_and_method_relations():
    r = extract_apex(FIXTURES / "sample.cls")
    relations = _relations(r)
    assert "contains" in relations
    assert "method" in relations

def test_apex_soql_uses_edge():
    r = extract_apex(FIXTURES / "sample.cls")
    relations = _relations(r)
    assert "uses" in relations
    labels = _labels(r)
    assert "Account" in labels

def test_apex_dml_uses_edge():
    r = extract_apex(FIXTURES / "sample.cls")
    dml_labels = {n["label"] for n in r["nodes"] if n["label"] in ("insert", "update", "delete", "upsert")}
    assert len(dml_labels) > 0

def test_apex_file_node_present():
    r = extract_apex(FIXTURES / "sample.cls")
    labels = _labels(r)
    assert "sample.cls" in labels

def test_apex_trigger_extraction():
    r = extract_apex(FIXTURES / "sample.trigger")
    labels = _labels(r)
    assert "sample.trigger" in labels
    assert "AccountTrigger" in labels

def test_apex_trigger_uses_sobject():
    r = extract_apex(FIXTURES / "sample.trigger")
    relations = _relations(r)
    assert "uses" in relations
    labels = _labels(r)
    assert "Account" in labels

def test_apex_missing_file_returns_empty():
    r = extract_apex(Path("nonexistent.cls"))
    assert r["nodes"] == []
    assert r["edges"] == []

def test_apex_no_dangling_edges():
    for fixture in ("sample.cls", "sample.trigger"):
        r = extract_apex(FIXTURES / fixture)
        node_ids = {n["id"] for n in r["nodes"]}
        for e in r["edges"]:
            assert e["source"] in node_ids, f"dangling source in {fixture}: {e}"
            assert e["target"] in node_ids, f"dangling target in {fixture}: {e}"


# --------------- AdvPL / TLPP (.prw / .tlpp / .ch / .th) -------------------

def test_advpl_extensions_are_code_and_dispatch_to_extractor():
    from graphify.detect import CODE_EXTENSIONS, FileType, classify_file
    from graphify.extract import _get_extractor

    for suffix in (".prw", ".prx", ".tlpp", ".ch", ".th"):
        path = Path(f"sample{suffix.upper()}")
        assert suffix in CODE_EXTENSIONS
        assert classify_file(path) == FileType.CODE
        assert _get_extractor(path) is extract_advpl


def test_advpl_extracts_functions_without_comment_or_string_false_positives():
    result = extract_advpl(FIXTURES / "advpl" / "main.prw")
    labels = set(_labels(result))

    assert {"StartProcess()", "LocalHelper()", "ProductFunction()"} <= labels
    assert "FakeFromDocumentation()" not in labels
    assert "FakeFromString()" not in labels
    assert ("StartProcess()", "LocalHelper()") in _calls(result)
    assert all(call.get("language") == "advpl" for call in result["raw_calls"])


def test_advpl_comment_markers_inside_strings_do_not_mask_code(tmp_path):
    source = tmp_path / "strings.prw"
    source.write_text(
        'Function Caller()\nLocal cText := "/*"\nReturn Callee()\n'
        'Function Callee()\nReturn 1\n/* real comment */\n',
        encoding="utf-8",
    )

    result = extract_advpl(source)

    assert {"Caller()", "Callee()"} <= set(_labels(result))
    assert ("Caller()", "Callee()") in _calls(result)


def test_advpl_extracts_include_as_import_to_real_header():
    result = extract_advpl(FIXTURES / "advpl" / "main.prw")
    node_by_id = {node["id"]: node["label"] for node in result["nodes"]}
    imports = {
        (node_by_id[edge["source"]], node_by_id[edge["target"]])
        for edge in result["edges"]
        if edge["relation"] == "imports"
    }

    assert ("main.prw", "common.ch") in imports


def test_advpl_extracts_external_include_without_dangling_edge(tmp_path):
    source = tmp_path / "main.prw"
    source.write_text('#include "Protheus.ch"\n', encoding="utf-8")

    result = extract_advpl(source)
    node_by_id = {node["id"]: node for node in result["nodes"]}
    imports = [edge for edge in result["edges"] if edge["relation"] == "imports"]

    assert len(imports) == 1
    assert node_by_id[imports[0]["target"]]["label"] == "Protheus.ch"
    assert all(
        edge[endpoint] in node_by_id
        for edge in result["edges"]
        for endpoint in ("source", "target")
    )


def test_advpl_resolves_nested_include_case_insensitively(tmp_path):
    include_dir = tmp_path / "Includes"
    include_dir.mkdir()
    header = include_dir / "Common.CH"
    header.write_text("Function Shared()\nReturn 1\n", encoding="utf-8")
    source = tmp_path / "main.prw"
    source.write_text('#include "includes/common.ch"\n', encoding="utf-8")

    result = extract_advpl(source)

    node_by_id = {node["id"]: node["label"] for node in result["nodes"]}
    assert ("main.prw", "Common.CH") in {
        (node_by_id[edge["source"]], node_by_id[edge["target"]])
        for edge in result["edges"]
        if edge["relation"] == "imports"
    }


def test_tlpp_extracts_class_methods_and_long_name_inheritance():
    result = extract_advpl(FIXTURES / "advpl" / "model.tlpp")
    labels = set(_labels(result))
    inheritance = _edge_labels(result, "inherits")

    assert {"SyntheticChild", ".New()", ".Validate()", ".Callback()"} <= labels
    assert ("SyntheticChild", "synthetic.base.Parent") in inheritance
    assert "IgnoredCall()" not in labels


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "cp1252"])
def test_advpl_reads_supported_encodings(tmp_path, encoding):
    source = tmp_path / "acentuacao.prw"
    source.write_bytes(
        'User Function Acao()\n    Local cDescricao := "ação válida"\nReturn\n'.encode(encoding)
    )

    result = extract_advpl(source)

    assert "Acao()" in _labels(result)


def test_advpl_cross_file_calls_respect_case_user_prefix_and_static_scope(tmp_path):
    from graphify.extract import extract

    public = tmp_path / "public.prw"
    caller = tmp_path / "caller.tlpp"
    private = tmp_path / "private.prw"
    outsider = tmp_path / "outsider.prw"
    public.write_text("User Function SharedHelper()\nReturn 1\n", encoding="utf-8")
    caller.write_text("Function Caller()\nReturn U_SHAREDHELPER()\n", encoding="utf-8")
    private.write_text("Static Function HiddenHelper()\nReturn 1\n", encoding="utf-8")
    outsider.write_text("Function Outsider()\nReturn HiddenHelper()\n", encoding="utf-8")

    result = extract(
        [public, caller, private, outsider], cache_root=tmp_path, parallel=False
    )
    calls = _calls(result)

    assert ("Caller()", "SharedHelper()") in calls
    assert ("Outsider()", "HiddenHelper()") not in calls


def test_advpl_include_disambiguates_same_named_cross_file_function(tmp_path):
    from graphify.extract import extract

    caller = tmp_path / "caller.prw"
    selected = tmp_path / "selected.ch"
    other = tmp_path / "other.ch"
    caller.write_text(
        '#include "selected.ch"\nFunction Caller()\nReturn Shared()\n',
        encoding="utf-8",
    )
    selected.write_text("Function Shared()\nReturn 1\n", encoding="utf-8")
    other.write_text("Function Shared()\nReturn 2\n", encoding="utf-8")

    result = extract(
        [caller, selected, other], cache_root=tmp_path, parallel=False
    )
    nodes = {node["id"]: node for node in result["nodes"]}
    call = next(
        edge for edge in result["edges"]
        if edge["relation"] == "calls"
        and nodes[edge["source"]]["label"] == "Caller()"
    )

    assert nodes[call["target"]]["source_file"] == "selected.ch"
    assert call["confidence"] == "EXTRACTED"


def _advpl_links(tmp_path, files):
    """(source label, relation, target label, target file, confidence) of a small corpus."""
    from graphify.extract import extract

    paths = []
    for name, text in files.items():
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        paths.append(path)
    result = extract(paths, cache_root=tmp_path, parallel=False)
    nodes = {node["id"]: node for node in result["nodes"]}
    return {
        (nodes[e["source"]]["label"], e["relation"], nodes[e["target"]]["label"],
         nodes[e["target"]]["source_file"], e["confidence"])
        for e in result["edges"]
    }


def test_advpl_bare_call_reaches_neither_a_method_nor_a_user_function(tmp_path):
    links = _advpl_links(tmp_path, {
        "env.prw": "Class Env\nMethod Date()\nEndClass\nMethod Date() Class Env\nReturn\n",
        "point.prw": "User Function TMSProfile()\nReturn\n",
        "main.prw": "Function Main()\nLocal dNow := Date()\nReturn TMSProfile()\n",
    })

    assert not [link for link in links if link[0] == "Main()"]


def test_advpl_resolves_method_calls_by_the_class_they_name(tmp_path):
    links = _advpl_links(tmp_path, {
        "base.prw": (
            "Class Base\nMethod New()\nMethod Send()\nEndClass\n"
            "Method New() Class Base\nReturn Self\nMethod Send() Class Base\nReturn\n"
        ),
        "child.prw": (
            "Class Child From Base\nMethod Run()\nMethod Log()\nEndClass\n"
            "Method Run() Class Child\n::Log()\nSelf:Send()\nReturn\n"
            "Method Log() Class Child\nReturn\n"
        ),
        "main.prw": (
            "Function Main(oOther)\nLocal oBase := Base():New()\n"
            "oBase:Send()\noOther:Log()\nReturn\n"
        ),
    })
    calls = {link for link in links if link[1] == "calls"}

    assert calls == {
        ("Main()", "calls", ".New()", "base.prw", "EXTRACTED"),
        ("Main()", "calls", ".Send()", "base.prw", "INFERRED"),
        (".Run()", "calls", ".Log()", "child.prw", "EXTRACTED"),
        (".Run()", "calls", ".Send()", "base.prw", "EXTRACTED"),
    }


def test_advpl_class_and_same_named_function_stay_apart(tmp_path):
    links = _advpl_links(tmp_path, {
        "sheet.prw": (
            "User Function Sheet()\nReturn\nClass Sheet\nMethod New()\nEndClass\n"
            "Method New() Class Sheet\nReturn Self\n"
        ),
        "main.prw": "Function Main()\nReturn Sheet():New()\n",
    })

    assert ("sheet.prw", "contains", "Sheet()", "sheet.prw", "EXTRACTED") in links
    assert ("Sheet", "method", ".New()", "sheet.prw", "EXTRACTED") in links
    assert ("Main()", "calls", ".New()", "sheet.prw", "EXTRACTED") in links


def test_advpl_web_service_method_owns_its_calls(tmp_path):
    links = _advpl_links(tmp_path, {
        "rest.prw": (
            "User Function Before()\nReturn\n"
            'WSRESTFUL Orders DESCRIPTION "x"\nWSMETHOD GET List DESCRIPTION "y"\nEND WSRESTFUL\n'
            "WSMETHOD GET List WSRECEIVE id WSSERVICE Orders\nReturn Load()\n"
            "Static Function Load()\nReturn\n"
        ),
    })
    calls = {link[:3] for link in links if link[1] == "calls"}

    assert ("Orders", "method", ".GET List()", "rest.prw", "EXTRACTED") in links
    assert calls == {(".GET List()", "calls", "Load()")}


def test_advpl_resolves_functions_named_in_strings(tmp_path):
    links = _advpl_links(tmp_path, {
        "target.prw": (
            "User Function Job()\nReturn\nUser Function Hook()\nReturn\n"
            "Static Function ViewDef()\nReturn\nStatic Function Hidden()\nReturn\n"
        ),
        "main.prw": (
            'Function Main()\nStartJob("U_Job", cEnv, .F.)\nExecBlock("Hook", .F., .F.)\n'
            'FWExecView("x", "VIEWDEF.TARGET", 1)\nStaticCall(TARGET, Hidden)\n'
            '// StartJob("U_Commented")\nReturn\n'
        ),
    })

    assert {link[1:3] for link in links if link[0] == "Main()"} == {
        ("indirect_call", "Job()"), ("indirect_call", "Hook()"),
        ("calls", "ViewDef()"), ("calls", "Hidden()"),
    }


def test_advpl_references_parameters_and_tables(tmp_path):
    links = _advpl_links(tmp_path, {
        "main.prw": (
            "Function Main()\n"
            'Local cUrl := SuperGetMV("es_url", .F., "")\n'
            'Local cKey := xFilial("SA1") + RetSqlName("SA1")\n'
            "// GetMV('MV_COMMENTED')\n"
            "BeginSql Alias cTmp\nSELECT SUM(X) FROM %table:SE1% SE1\nEndSql\nReturn\n"
        ),
    })

    assert {link[1:4] for link in links if link[0] == "Main()"} == {
        ("references", "ES_URL", ""), ("references", "SA1", ""), ("references", "SE1", ""),
    }


def test_advpl_scans_comments_and_strings_in_one_pass(tmp_path):
    source = tmp_path / "comments.prw"
    source.write_text(
        "/*/{Protheus.doc} One\nit's a \"doc\n*/\n"
        "Static Function One()\nReturn\n"
        "/*/{Protheus.doc} Two\n/*/\n"
        "Static Function Two()\n// don't stop here\n* One()\nIf .T..And.One()\nEndIf\nReturn\n",
        encoding="utf-8",
    )

    result = extract_advpl(source)

    assert {"One()", "Two()"} <= set(_labels(result))
    edge = next(e for e in result["edges"] if e["relation"] == "calls")
    assert _calls(result) == {("Two()", "One()")}
    assert edge["source_location"] == "L11"


def test_advpl_fixture_corpus_survives_build(tmp_path):
    from graphify.build import build_from_json
    from graphify.extract import extract

    files = list((FIXTURES / "advpl").iterdir())
    result = extract(files, cache_root=tmp_path, parallel=False)
    graph = build_from_json(result, root=FIXTURES / "advpl")

    assert graph.number_of_nodes() > 0
    assert any(data.get("relation") == "imports" for _, _, data in graph.edges(data=True))
    assert any(data.get("relation") == "calls" for _, _, data in graph.edges(data=True))


# -- SystemVerilog -------------------------------------------------------------

@pytest.mark.parametrize("suffix", [".v", ".sv", ".svh", ".vh"])
def test_verilog_family_dispatch(suffix):
    from graphify.extract import _get_extractor

    assert _get_extractor(Path(f"defs{suffix}")) is extract_verilog


@pytest.mark.parametrize("with_module", [False, True])
def test_verilog_header_collection_and_extraction(tmp_path, with_module):
    from graphify.extract import collect_files, extract

    header = tmp_path / "defs.vh"
    source = "`define WIDTH 8\n"
    if with_module:
        source += "module helper(input wire a, output wire b);\nassign b = a;\nendmodule\n"
    header.write_text(source, encoding="utf-8")

    paths = collect_files(tmp_path)
    assert header in paths
    result = extract(paths, root=tmp_path, cache_root=tmp_path, parallel=False)
    assert header.name in {node["label"] for node in result["nodes"]}
    if with_module:
        assert (header.name, "helper") in _edge_labels(result, "defines")
    else:
        assert {node["label"] for node in result["nodes"]} == {header.name}


def test_systemverilog_no_error():
    r = extract_verilog(FIXTURES / "sample.sv")
    assert "error" not in r


def test_systemverilog_splits_inherits_and_implements():
    r = extract_verilog(FIXTURES / "sample.sv")
    assert ("DataProcessor", "BaseProcessor") in _edge_labels(r, "inherits")
    assert ("DataProcessor", "Processor") in _edge_labels(r, "implements")


def test_systemverilog_field_parameter_return_and_generic_contexts():
    r = extract_verilog(FIXTURES / "sample.sv")
    assert ("DataProcessor", "Result") in _edge_labels(r, "references", "field")
    assert ("DataProcessor", "Payload") in _edge_labels(r, "references", "generic_arg")
    assert ("build", "Payload") in _edge_labels(r, "references", "parameter_type")
    assert ("build", "Result") in _edge_labels(r, "references", "return_type")
    assert ("build", "Payload") in _edge_labels(r, "references", "generic_arg")


def test_systemverilog_qualified_field_references():
    """Class properties with leading qualifiers (rand/local/protected/etc.) must
    still emit `references` field edges. The field regex only matched unqualified
    `<type> <name>;` declarations, so `rand Config x;` (three tokens) failed to
    match and its type reference was silently dropped.
    """
    r = extract_verilog(FIXTURES / "sample.sv")
    field_refs = _edge_labels(r, "references", "field")
    assert ("DataProcessor", "Config") in field_refs, "rand-qualified field dropped"
    assert ("DataProcessor", "BaseProcessor") in field_refs, "protected-qualified field dropped"


def test_systemverilog_does_not_emit_type_parameter_refs():
    r = extract_verilog(FIXTURES / "sample.sv")
    assert ("Result", "T") not in _edge_labels(r, "references", "field")


def test_systemverilog_preserves_existing_module_extraction():
    r = extract_verilog(FIXTURES / "sample.sv")
    labels = set(_labels(r))
    assert {"top", "leaf", "add()", "tick"}.issubset(labels)
    assert "imports_from" in _relations(r)
    assert "instantiates" in _relations(r)


def test_systemverilog_instantiation_resolves_to_local_module():
    """`top` instantiating same-file `leaf` links to leaf's definition, not a
    bare-id phantom duplicate. The instantiation target used an unscoped id
    (`_make_id(name)`) while the definition used `_make_id(stem, name)`, so
    they never matched: the module was split into a real definition node and a
    sourced phantom that also blocked the corpus-level rewire (#1402 shape)."""
    r = extract_verilog(FIXTURES / "sample.sv")
    leaf_nodes = [n for n in r["nodes"] if n["label"] == "leaf"]
    assert len(leaf_nodes) == 1, f"leaf split into duplicates: {leaf_nodes}"
    leaf_id = leaf_nodes[0]["id"]
    # The surviving node is the real, sourced definition.
    assert leaf_nodes[0].get("source_file")
    inst_targets = {e["target"] for e in r["edges"] if e["relation"] == "instantiates"}
    assert leaf_id in inst_targets, (
        f"instantiation did not link to the leaf definition {leaf_id}: {inst_targets}"
    )


def test_systemverilog_cross_file_instantiation_is_sourceless_stub(tmp_path):
    """A module defined in another file is a SOURCELESS stub so the corpus-level
    rewire can collapse it onto the real definition, rather than a sourced node
    whose id bakes in this file's path and blocks the rewire."""
    f = tmp_path / "wrapper.sv"
    f.write_text("module wrapper;\n  external_ip u_ip();\nendmodule\n")
    r = extract_verilog(f)
    stubs = [n for n in r["nodes"] if n["label"] == "external_ip"]
    assert len(stubs) == 1, stubs
    assert stubs[0].get("source_file") == "", (
        f"cross-file instantiation target must be sourceless: {stubs[0]}"
    )
    inst_targets = {e["target"] for e in r["edges"] if e["relation"] == "instantiates"}
    assert stubs[0]["id"] in inst_targets


def test_systemverilog_missing_file_returns_empty():
    r = extract_verilog(Path("nonexistent.sv"))
    assert r["nodes"] == []
    assert r["edges"] == []


def test_systemverilog_no_dangling_edges():
    r = extract_verilog(FIXTURES / "sample.sv")
    node_ids = {n["id"] for n in r["nodes"]}
    for e in r["edges"]:
        assert e["source"] in node_ids, f"dangling source: {e}"
        assert e["target"] in node_ids, f"dangling target: {e}"


def test_systemverilog_class_task_method_gets_a_node():
    """A class method declared `task` instead of `function` must get the same
    treatment a `function` method does: its own node and a `method` edge from
    the class. The function-only harvest silently dropped every task method.
    """
    r = extract_verilog(FIXTURES / "sample.sv")
    assert ("DataProcessor", "reset") in _edge_labels(r, "method")
    assert ("reset", "Config") in _edge_labels(r, "references", "parameter_type")


def test_systemverilog_task_locals_do_not_leak_into_class_fields():
    """A task method's own local declarations must not be scanned as class
    fields, exactly like a function's already aren't. Only `function...
    endfunction` bodies were stripped before the field regex ran, so a type
    declared purely as a task-local variable (`Flag`, never a real field)
    showed up as a false `references`/`field` edge from the class.
    """
    r = extract_verilog(FIXTURES / "sample.sv")
    assert ("DataProcessor", "Flag") not in _edge_labels(r, "references", "field")


def test_systemverilog_constructor_method_gets_a_node():
    """A `new` constructor has no return type, but the function-header regex
    always required one (`function TYPE NAME(...)`), so `function new(...)` -
    the single most common class method in SystemVerilog - matched nothing at
    all: no node, no `method` edge, and its parameter types vanished too.
    """
    r = extract_verilog(FIXTURES / "sample.sv")
    assert ("DataProcessor", "new") in _edge_labels(r, "method")
    assert ("new", "Config") in _edge_labels(r, "references", "parameter_type")


def test_systemverilog_explicit_return_type_function_still_works():
    """Control: a function with an explicit return type (the adjacent, already
    working case) must still separate its return type from its name correctly
    after the header regex's return type became optional."""
    r = extract_verilog(FIXTURES / "sample.sv")
    assert ("DataProcessor", "build") in _edge_labels(r, "method")
    assert ("build", "Result") in _edge_labels(r, "references", "return_type")
    assert ("build", "Payload") in _edge_labels(r, "references", "parameter_type")
    # The return type must not be swallowed as part of the method name.
    assert "Resultbuild" not in _labels(r)


# ── Header/impl class merge + .h routing (#1547 C++, #1556 ObjC/Swift) ─────────
from graphify.extract import (
    extract as _extract_corpus,
    _get_extractor,
    _is_cpp_header,
    _is_objc_header,
)


def _corpus(*relpaths):
    """Run the full extract() pipeline on fixture files (absolute, resolved
    paths so the per-file id-remap behaves like real usage), no shared cache."""
    import tempfile
    paths = [(FIXTURES / rp).resolve() for rp in relpaths]
    with tempfile.TemporaryDirectory() as td:
        return _extract_corpus(paths, cache_root=Path(td))


def _nodes_with_label(r, label):
    return [n for n in r["nodes"] if n["label"] == label]


def _assert_no_dangling(r):
    ids = {n["id"] for n in r["nodes"]}
    for e in r["edges"]:
        assert e["source"] in ids, f"dangling source: {e}"
        assert e["target"] in ids, f"dangling target: {e}"


# --- #1547: C++ paired header/impl --------------------------------------------

def test_cpp_header_routes_to_cpp_extractor():
    """A `.h` with a C++ class must route to extract_cpp, not extract_c (which has
    no class_specifier and would drop the class entirely)."""
    p = (FIXTURES / "cpp_paired" / "Foo.h").resolve()
    assert _get_extractor(p).__name__ == "extract_cpp"
    assert _is_cpp_header(p)


def test_plain_c_header_stays_on_c_extractor():
    """A plain C header (no C++ signal) must keep its extract_c routing."""
    p = (FIXTURES / "cpp_samedir" / "plain.h").resolve()
    assert not _is_cpp_header(p)
    assert _get_extractor(p).__name__ == "extract_c"


def test_extern_c_header_routes_to_cpp_extractor(tmp_path):
    """A C-API header wrapped in `#ifdef __cplusplus extern "C" {` must route to
    extract_cpp: the C grammar rejects the linkage block and extracts nothing."""
    p = tmp_path / "api.h"
    p.write_text(
        '#ifdef __cplusplus\nextern "C" {\n#endif\n\n'
        "struct api_ctx;\nstruct api_ctx * api_init(const char * path);\n"
        "void api_free(struct api_ctx * ctx);\n\n"
        "#ifdef __cplusplus\n}\n#endif\n",
        encoding="utf-8",
    )
    assert _is_cpp_header(p)
    assert _get_extractor(p).__name__ == "extract_cpp"
    labels = {n["label"] for n in _get_extractor(p)(p)["nodes"]}
    assert "api_ctx" in labels, labels


def test_cpp_paired_single_class_node():
    """Foo.h (class) + Foo.cpp (Foo::bar def) + Main.cpp must yield exactly ONE
    Foo class node — not a foo_h + foo_cpp pair, and no junk `class` stub."""
    r = _corpus("cpp_paired/Foo.h", "cpp_paired/Foo.cpp", "cpp_paired/Main.cpp")
    foos = _nodes_with_label(r, "Foo")
    assert len(foos) == 1, f"expected one Foo, got {[n['id'] for n in foos]}"
    assert not _nodes_with_label(r, "class"), "no sourceless `class` stub should exist"
    assert not _nodes_with_label(r, "foo_foo")


def test_cpp_paired_method_decl_and_def_are_one_node():
    """`void bar();` in Foo.h and `void Foo::bar() {}` in Foo.cpp must collapse to
    ONE method node owned by the single Foo class."""
    r = _corpus("cpp_paired/Foo.h", "cpp_paired/Foo.cpp", "cpp_paired/Main.cpp")
    foo = _nodes_with_label(r, "Foo")[0]["id"]
    method_targets = {
        e["target"] for e in r["edges"]
        if e["source"] == foo and e["relation"] in ("method", "defines", "contains")
    }
    bar_nodes = [n for n in r["nodes"] if n["id"] in method_targets and n["label"] in (".bar()", "Foo::bar()")]
    # There must be exactly one node representing bar (decl and def merged).
    bar_ids = {n["id"] for n in r["nodes"] if n["label"] in (".bar()", "Foo::bar()")}
    assert len(bar_ids) == 1, f"bar decl/def should be one node, got {bar_ids}"
    assert bar_nodes, "the merged bar node should be a member of Foo"


def test_cpp_paired_merged_node_records_definition_site():
    """The decl/def merge keeps the header node, so `source_file` names the
    DECLARATION. The survivor must still carry where the symbol is implemented,
    or the definition site is lost with the dropped impl node."""
    r = _corpus("cpp_paired/Foo.h", "cpp_paired/Foo.cpp", "cpp_paired/Main.cpp")
    bars = [n for n in r["nodes"] if n["label"] in (".bar()", "Foo::bar()")]
    assert len(bars) == 1, f"bar decl/def should be one node, got {bars}"
    bar = bars[0]
    assert str(bar["source_file"]).endswith("Foo.h"), bar
    assert str(bar.get("definition_file", "")).endswith("Foo.cpp"), bar
    assert not Path(bar["source_file"]).is_absolute(), bar
    assert not Path(bar["definition_file"]).is_absolute(), bar
    assert Path(bar["source_file"]).parent == Path(bar["definition_file"]).parent, bar
    assert bar.get("definition_location"), bar


def test_cpp_unpaired_symbol_has_no_definition_site():
    """A symbol that was never merged must not grow the new attributes — they mark
    a collapsed decl/def pair, not every node."""
    r = _corpus("cpp_paired/Foo.h", "cpp_paired/Foo.cpp", "cpp_paired/Main.cpp")
    for n in r["nodes"]:
        if str(n.get("source_file", "")).endswith("Main.cpp"):
            assert "definition_file" not in n, n


def test_cpp_paired_includes_resolve_to_real_header():
    """Foo.cpp and Main.cpp `#include "Foo.h"` must resolve to the real Foo.h file
    node (no dangling import)."""
    r = _corpus("cpp_paired/Foo.h", "cpp_paired/Foo.cpp", "cpp_paired/Main.cpp")
    ids = {n["id"] for n in r["nodes"]}
    foo_h = _nodes_with_label(r, "Foo.h")[0]["id"]
    imports = [e for e in r["edges"] if e["relation"] == "imports"]
    assert len(imports) >= 2
    for e in imports:
        assert e["target"] in ids, f"dangling import target: {e}"
    assert any(e["target"] == foo_h for e in imports), "includes should target Foo.h"


def test_cpp_paired_no_dangling_edges():
    r = _corpus("cpp_paired/Foo.h", "cpp_paired/Foo.cpp", "cpp_paired/Main.cpp")
    _assert_no_dangling(r)


# --- #1556: ObjC paired header/impl + bridging header -------------------------

def test_objc_header_with_import_routes_to_objc():
    """A bridging header that is only `#import "X.h"` (no @interface) must route to
    extract_objc; extract_c parses `#import` as preproc_call and drops the edge."""
    p = (FIXTURES / "objc_mixed" / "Bridging-Header.h").resolve()
    assert _is_objc_header(p)
    assert _get_extractor(p).__name__ == "extract_objc"


def test_objc_paired_single_class_methods_not_duplicated():
    """Widget.h (@interface) + Widget.m (@implementation) -> ONE Widget class node
    with its methods present once each."""
    r = _corpus("objc_mixed/Widget.h", "objc_mixed/Widget.m")
    widgets = _nodes_with_label(r, "Widget")
    assert len(widgets) == 1, f"expected one Widget, got {[n['id'] for n in widgets]}"
    render = _nodes_with_label(r, "-render")
    refresh = _nodes_with_label(r, "-refresh")
    assert len(render) == 1, f"-render duplicated: {render}"
    assert len(refresh) == 1, f"-refresh duplicated: {refresh}"


def test_objc_bridging_header_not_isolated():
    """A bridging header of only `#import "Widget.h"` must produce an imports edge
    to the real Widget.h node (not be an isolated node)."""
    r = _corpus("objc_mixed/Widget.h", "objc_mixed/Widget.m", "objc_mixed/Bridging-Header.h")
    bridge = _nodes_with_label(r, "Bridging-Header.h")[0]["id"]
    widget_h = _nodes_with_label(r, "Widget.h")[0]["id"]
    out = [e for e in r["edges"] if e["source"] == bridge and e["relation"] == "imports"]
    assert out, "bridging header should emit an imports edge"
    assert any(e["target"] == widget_h for e in out), "bridging import should target Widget.h"


def test_objc_paired_no_dangling_edges():
    r = _corpus("objc_mixed/Widget.h", "objc_mixed/Widget.m", "objc_mixed/Bridging-Header.h")
    _assert_no_dangling(r)


# --- #1556: Swift extension folds onto canonical ObjC class -------------------

def test_swift_extension_folds_onto_objc_class():
    """`extension Widget` in Swift over an ObjC `Widget` must fold onto the single
    canonical Widget node, with its members anchored there."""
    r = _corpus("objc_mixed/Widget.h", "objc_mixed/Widget.m", "objc_mixed/WidgetExtras.swift")
    widgets = _nodes_with_label(r, "Widget")
    assert len(widgets) == 1, f"expected one Widget, got {[n['id'] for n in widgets]}"
    wid = widgets[0]["id"]
    method_targets = {e["target"] for e in r["edges"] if e["relation"] == "method" and e["source"] == wid}
    labels = {n["label"] for n in r["nodes"] if n["id"] in method_targets}
    assert any("describe" in l for l in labels), f"Swift extension method should anchor on Widget, got {labels}"
    _assert_no_dangling(r)


# --- god-node guard negatives -------------------------------------------------

def test_decldef_merge_does_not_merge_across_directories():
    """Two unrelated `class Logger` in DIFFERENT directories (each its own .h/.cpp)
    must NOT merge — assert TWO distinct Logger nodes."""
    r = _corpus(
        "cpp_logger/a/Logger.h", "cpp_logger/a/Logger.cpp",
        "cpp_logger/b/Logger.h", "cpp_logger/b/Logger.cpp",
    )
    loggers = _nodes_with_label(r, "Logger")
    assert len(loggers) == 2, f"cross-dir Loggers must stay distinct, got {[n['id'] for n in loggers]}"
    assert len({n["id"] for n in loggers}) == 2


def test_decldef_merge_does_not_merge_same_name_same_dir_distinct_files():
    """Two same-named `class Dup` in the SAME dir but different base stems
    (Alpha.h, Beta.h) must stay distinct (no unique header/impl sibling pair)."""
    r = _corpus("cpp_samedir/Alpha.h", "cpp_samedir/Beta.h")
    dups = _nodes_with_label(r, "Dup")
    assert len(dups) == 2, f"same-dir distinct Dups must stay distinct, got {[n['id'] for n in dups]}"
# ── Common Lisp ──────────────────────────────────────────────────────────────

@_needs_commonlisp
def test_cl_finds_package():
    r = extract_commonlisp(FIXTURES / "sample.lisp")
    assert "error" not in r
    assert "http-server" in _labels(r)

@_needs_commonlisp
def test_cl_finds_class():
    r = extract_commonlisp(FIXTURES / "sample.lisp")
    assert "server" in _labels(r)
    assert "ssl-server" in _labels(r)

@_needs_commonlisp
def test_cl_finds_defun():
    r = extract_commonlisp(FIXTURES / "sample.lisp")
    labels = _labels(r)
    assert any("make-server" in l for l in labels)
    assert any("start" in l for l in labels)
    assert any("stop" in l for l in labels)

@_needs_commonlisp
def test_cl_finds_generic():
    r = extract_commonlisp(FIXTURES / "sample.lisp")
    assert any("process-request" in l for l in _labels(r))

@_needs_commonlisp
def test_cl_finds_macro():
    r = extract_commonlisp(FIXTURES / "sample.lisp")
    assert any("with-server" in l and "macro" in l for l in _labels(r))

@_needs_commonlisp
def test_cl_emits_calls():
    r = extract_commonlisp(FIXTURES / "sample.lisp")
    calls = _calls(r)
    # start() calls process-request
    assert any("start" in src and "process-request" in tgt for src, tgt in calls)
    # with-server macro calls make-server and start
    assert any("with-server" in src and "make-server" in tgt for src, tgt in calls)
    assert any("with-server" in src and "start" in tgt for src, tgt in calls)

@_needs_commonlisp
def test_cl_calls_are_extracted():
    r = extract_commonlisp(FIXTURES / "sample.lisp")
    for e in r["edges"]:
        if e["relation"] == "calls":
            assert e["confidence"] == "EXTRACTED"

@_needs_commonlisp
def test_cl_no_dangling_edges():
    r = extract_commonlisp(FIXTURES / "sample.lisp")
    node_ids = {n["id"] for n in r["nodes"]}
    for e in r["edges"]:
        if e["relation"] in ("contains", "method", "calls"):
            assert e["source"] in node_ids

@_needs_commonlisp
def test_cl_docstrings():
    r = extract_commonlisp(FIXTURES / "sample.lisp")
    rationale_edges = [e for e in r["edges"] if e["relation"] == "rationale_for"]
    assert len(rationale_edges) >= 3  # make-server, start, process-request have docstrings
    labels = _labels(r)
    assert any("Process an incoming" in l for l in labels)

@_needs_commonlisp
def test_cl_method_specializers():
    r = extract_commonlisp(FIXTURES / "sample.lisp")
    spec_edges = [e for e in r["edges"] if e["relation"] == "specializes"]
    assert len(spec_edges) >= 1
    # process-request specializes on server
    assert any("process_request" in e["source"] and "server" in e["target"] for e in spec_edges)

@_needs_commonlisp
def test_cl_inherits():
    r = extract_commonlisp(FIXTURES / "sample.lisp")
    inherit_edges = [e for e in r["edges"] if e["relation"] == "inherits"]
    assert len(inherit_edges) >= 1
    assert any("ssl_server" in e["source"] and "server" in e["target"] for e in inherit_edges)

@_needs_commonlisp
def test_cl_crossfile_superclass_inherits_edge_survives(tmp_path):
    """A superclass defined in another file must still yield an inherits edge.

    The edge target was a file-scoped id with no backing node, so when the
    parent class lived in a different file the dangling-edge filter pruned the
    inherits edge entirely. Cross-file references must resolve to a sourceless
    stub (like imports do) so the corpus rewire can collapse it onto the real
    defclass — while a same-file parent still binds to its local node.
    """
    f = tmp_path / "dogs.lisp"
    f.write_text(
        "(defclass animal () ())\n"
        "(defclass dog (animal) ())\n"
        "(defclass service-dog (base-animal) ())\n"
    )
    r = extract_commonlisp(f)
    assert "error" not in r
    id_to_node = {n["id"]: n for n in r["nodes"]}
    inherits = {
        (id_to_node[e["source"]]["label"], id_to_node[e["target"]]["label"])
        for e in r["edges"]
        if e["relation"] == "inherits"
        and e["source"] in id_to_node and e["target"] in id_to_node
    }
    # same-file parent binds locally
    assert ("dog", "animal") in inherits
    # cross-file parent survives via a sourceless stub instead of being dropped
    assert ("service-dog", "base-animal") in inherits
    base = next(n for n in r["nodes"] if n["label"] == "base-animal")
    assert base["source_file"] == "", "cross-file superclass must be a sourceless stub"


@_needs_commonlisp
def test_cl_forward_referenced_superclass_binds_to_local_node(tmp_path):
    """A superclass listed before its own defclass form, in the same file,
    must still bind to that file's local node instead of a sourceless stub.

    ensure_class_ref used to check only seen_ids, which is populated in file
    order as _walk_forms reaches each form. A subclass appearing above its
    parent asked before the parent's node existed, so it got the external-stub
    treatment meant for a genuinely different file, splitting "parent" into
    two unconnected nodes in the same file.
    """
    f = tmp_path / "fwd.lisp"
    f.write_text(
        "(defclass child (parent) ())\n"
        "(defclass parent () ())\n"
    )
    r = extract_commonlisp(f)
    assert "error" not in r
    parent_nodes = [n for n in r["nodes"] if n["label"] == "parent"]
    assert len(parent_nodes) == 1, "forward-referenced parent must not split into two nodes"
    assert parent_nodes[0]["source_file"] == str(f)

    id_to_node = {n["id"]: n for n in r["nodes"]}
    inherits = {
        (id_to_node[e["source"]]["label"], id_to_node[e["target"]]["label"])
        for e in r["edges"]
        if e["relation"] == "inherits"
        and e["source"] in id_to_node and e["target"] in id_to_node
    }
    assert ("child", "parent") in inherits
    assert id_to_node[
        next(e["target"] for e in r["edges"] if e["relation"] == "inherits")
    ]["source_file"] == str(f), "inherits edge must target the local parent node, not a stub"


@_needs_commonlisp
def test_cl_imports():
    r = extract_commonlisp(FIXTURES / "sample.lisp")
    import_edges = [e for e in r["edges"] if e["relation"] == "imports"]
    targets = {e["target"] for e in import_edges}
    assert "cl" in targets
    assert "alexandria" in targets

@_needs_commonlisp
def test_cl_finds_deftype():
    r = extract_commonlisp(FIXTURES / "sample.lisp")
    assert "port-number" in _labels(r)

@_needs_commonlisp
def test_cl_finds_defstruct():
    r = extract_commonlisp(FIXTURES / "sample.lisp")
    labels = _labels(r)
    assert "request-stats" in labels
    # defstruct with options form: (defstruct (name ...) ...)
    assert "connection" in labels

@_needs_commonlisp
def test_cl_finds_defvar_defparameter_defconstant():
    r = extract_commonlisp(FIXTURES / "sample.lisp")
    labels = _labels(r)
    assert "*active-connections*" in labels
    assert "*default-port*" in labels
    assert "+max-headers+" in labels

@_needs_commonlisp
def test_cl_finds_define_condition():
    r = extract_commonlisp(FIXTURES / "sample.lisp")
    assert "server-error" in _labels(r)

@_needs_commonlisp
def test_cl_finds_custom_definer():
    """The def-prefix heuristic should catch definline / definline-maybe."""
    r = extract_commonlisp(FIXTURES / "sample.lisp")
    labels = _labels(r)
    # definline-maybe and definline should produce function-style nodes
    assert "header=()" in labels
    assert "header<()" in labels

@_needs_commonlisp
def test_cl_custom_definer_in_call_graph():
    """Functions defined via custom definers should appear in the call graph."""
    r = extract_commonlisp(FIXTURES / "sample.lisp")
    calls = _calls(r)
    # compare-headers calls header= and header< (defined via definline-maybe / definline)
    assert any("compare-headers" in src and "header=" in tgt for src, tgt in calls)
    assert any("compare-headers" in src and "header<" in tgt for src, tgt in calls)

@_needs_commonlisp
def test_cl_operator_names_disambiguated():
    """upi=, upi<, upi> must produce distinct ids (operator chars matter)."""
    r = extract_commonlisp(FIXTURES / "sample.lisp")
    # header= and header< must have different ids
    eq_ids = [n["id"] for n in r["nodes"] if n["label"] == "header=()"]
    lt_ids = [n["id"] for n in r["nodes"] if n["label"] == "header<()"]
    assert len(eq_ids) == 1
    assert len(lt_ids) == 1
    assert eq_ids[0] != lt_ids[0]

@_needs_commonlisp
def test_cl_default_value_not_treated_as_definition():
    """The def-prefix heuristic must not match denylisted symbols."""
    import tempfile
    code = "(in-package :cl-user)\n(default-value foo)\n"
    with tempfile.NamedTemporaryFile(mode='w', suffix='.lisp', delete=False) as f:
        f.write(code)
        path = Path(f.name)
    try:
        r = extract_commonlisp(path)
        labels = _labels(r)
        # default-value is denylisted, shouldn't create a "foo" node
        assert "foo" not in labels
        assert "foo()" not in labels
    finally:
        path.unlink()

@_needs_commonlisp
def test_cl_defs_inside_wrapper_macro():
    """Definitions nested inside wrapper macros like (optimizing ...) or
    (eval-when ...) must be extracted. Many CL codebases wrap hot-path
    inline functions in application-specific macros."""
    import tempfile
    code = """(in-package :cl-user)
(optimizing
 (definline-maybe packet-type (p) (aref p 0))
 (definline-maybe set-packet-type (p v) (setf (aref p 0) v)))
(eval-when (:compile-toplevel :load-toplevel :execute)
  (defun helper () 42))
(progn
  (defun progn-def () 'ok))
"""
    with tempfile.NamedTemporaryFile(mode='w', suffix='.lisp', delete=False) as f:
        f.write(code)
        path = Path(f.name)
    try:
        r = extract_commonlisp(path)
        labels = _labels(r)
        assert "packet-type()" in labels
        assert "set-packet-type()" in labels
        assert "helper()" in labels
        assert "progn-def()" in labels
    finally:
        path.unlink()

@_needs_commonlisp
def test_cl_defs_inside_reader_conditional():
    """#+feature / #-feature reader conditionals wrap their guarded form
    in an include_reader_macro AST node, which the walker must descend
    into to find the nested definition."""
    import tempfile
    code = """(in-package :cl-user)
#+little-endian
(definline-maybe byte-hash= (a b) (eq a b))
#-sbcl
(defun only-on-non-sbcl () 1)
"""
    with tempfile.NamedTemporaryFile(mode='w', suffix='.lisp', delete=False) as f:
        f.write(code)
        path = Path(f.name)
    try:
        r = extract_commonlisp(path)
        labels = _labels(r)
        assert "byte-hash=()" in labels
        assert "only-on-non-sbcl()" in labels
    finally:
        path.unlink()

@_needs_commonlisp
def test_cl_defparameter_string_value_not_docstring():
    """For defvar/defparameter/defconstant, a string literal in the VALUE
    position must not be wrongly captured as a docstring node."""
    import tempfile
    code = '''(in-package :cl-user)
(defparameter *config-path* "/etc/app/config")
(defvar *greeting* "hello world")
'''
    with tempfile.NamedTemporaryFile(mode='w', suffix='.lisp', delete=False) as f:
        f.write(code)
        path = Path(f.name)
    try:
        r = extract_commonlisp(path)
        labels = _labels(r)
        assert "*config-path*" in labels
        assert "*greeting*" in labels
        # The string VALUES must not show up as rationale nodes
        assert not any("/etc/app/config" in l for l in labels)
        assert not any("hello world" in l for l in labels)
    finally:
        path.unlink()



@_needs_commonlisp
def test_cl_import_edges_are_not_dangling():
    """Every `imports` edge must target a real node (a sourceless stub the corpus
    rewire can collapse), not a nodeless id — otherwise the edge dangles."""
    r = extract_commonlisp(FIXTURES / "sample.lisp")
    ids = {n["id"] for n in r["nodes"]}
    dangling = [e for e in r["edges"] if e["source"] not in ids or e["target"] not in ids]
    assert not dangling, f"dangling edges: {dangling}"
    import_targets = [e["target"] for e in r["edges"] if e["relation"] == "imports"]
    assert import_targets, "sample.lisp uses packages, so it must emit imports edges"
    assert all(t in ids for t in import_targets)
    # the import-target stubs are sourceless so the corpus rewire can collapse them
    stub_labels = {n["label"] for n in r["nodes"] if n.get("source_file") == ""}
    assert "cl" in stub_labels


# ── Markdown: node_kind + frontmatter ────────────────────────────────────────

def _md_extract(src: str):
    """Write *src* to a temp .md file and extract it."""
    import tempfile, os
    with tempfile.NamedTemporaryFile(suffix=".md", mode="w", delete=False) as fh:
        fh.write(src)
        fpath = fh.name
    try:
        return extract_markdown(Path(fpath))
    finally:
        os.unlink(fpath)


def test_markdown_node_kind_separates_pages_from_headings():
    """Headings must be filterable. file_type is 'document' for both, so a
    consumer needs node_kind to tell a page from a heading."""
    r = _md_extract("# Title\n\n## Section\n\n### Deeper\n")
    kinds = [n["node_kind"] for n in r["nodes"]]
    assert kinds.count("page") == 1, f"expected exactly one page node, got {kinds}"
    assert kinds.count("heading") == 3, f"expected three heading nodes, got {kinds}"
    # file_type stays 'document' on both — build.py's twin-merge depends on it.
    assert {n["file_type"] for n in r["nodes"]} == {"document"}


def test_markdown_frontmatter_lands_on_page_node():
    r = _md_extract(
        "---\n"
        "title: Two Tier Model\n"
        "type: decision\n"
        "review_status: reviewed\n"
        "---\n"
        "\n"
        "# Body Heading\n"
    )
    page = [n for n in r["nodes"] if n["node_kind"] == "page"][0]
    assert page["frontmatter"]["type"] == "decision"
    assert page["frontmatter"]["review_status"] == "reviewed"
    heading = [n for n in r["nodes"] if n["node_kind"] == "heading"][0]
    assert "frontmatter" not in heading


def test_markdown_no_frontmatter_key_when_absent():
    """A plain document must not grow an empty frontmatter dict."""
    r = _md_extract("# Just A Heading\n")
    page = [n for n in r["nodes"] if n["node_kind"] == "page"][0]
    assert "frontmatter" not in page


def test_markdown_yaml_comment_is_not_a_heading():
    """`#` inside frontmatter is a YAML comment, not an H1."""
    r = _md_extract(
        "---\n"
        "# this is a yaml comment\n"
        "title: Real Title\n"
        "---\n"
        "\n"
        "# Actual Heading\n"
    )
    labels = _labels(r)
    assert not any("yaml comment" in l for l in labels), \
        f"YAML comment parsed as heading: {labels}"
    assert any("Actual Heading" in l for l in labels)


def test_markdown_horizontal_rule_is_not_frontmatter():
    """A `---` that is not on line 1 is a horizontal rule."""
    r = _md_extract("# Title\n\n---\n\nsome text\n")
    page = [n for n in r["nodes"] if n["node_kind"] == "page"][0]
    assert "frontmatter" not in page
    assert any("Title" in l for l in _labels(r))


def test_markdown_unterminated_frontmatter_fence_is_content():
    """An opening `---` with no closing fence must not swallow the document."""
    r = _md_extract("---\ntitle: Dangling\n\n# Still A Heading\n")
    assert any("Still A Heading" in l for l in _labels(r))


def test_markdown_frontmatter_wikilinks_still_produce_edges():
    """Review workflows keep wikilinks in frontmatter (a `consulted:` list);
    those are genuine references and must not be dropped."""
    import tempfile, os
    d = tempfile.mkdtemp()
    try:
        (Path(d) / "target.md").write_text("# Target\n")
        src = Path(d) / "source.md"
        src.write_text("---\nconsulted: [[target]]\n---\n\n# Source\n")
        r = extract_markdown(src)
        refs = [e for e in r["edges"] if e["relation"] == "references"]
        assert refs, "wikilink in frontmatter produced no reference edge"
    finally:
        import shutil; shutil.rmtree(d)


def test_markdown_nested_frontmatter_survives():
    """Nested blocks (a coherence_check: record) must not be flattened away."""
    r = _md_extract(
        "---\n"
        "title: Nested\n"
        "coherence_check:\n"
        "  verdict: extends\n"
        "---\n"
        "\n"
        "# Body\n"
    )
    page = [n for n in r["nodes"] if n["node_kind"] == "page"][0]
    assert page["frontmatter"]["coherence_check"]["verdict"] == "extends"


def test_markdown_malformed_frontmatter_does_not_raise():
    r = _md_extract("---\n: : : not valid yaml : :\n---\n\n# Body\n")
    assert "error" not in r
    assert any("Body" in l for l in _labels(r))


def test_markdown_frontmatter_fallback_parses_flat_keys():
    """The PyYAML-absent fallback must still parse flat `key: value` frontmatter
    (it is used verbatim when PyYAML is missing or the YAML is malformed)."""
    from graphify.extractors.markdown import _parse_frontmatter_fallback
    out = _parse_frontmatter_fallback(
        ["title: Hello World", 'status: "draft"', "  indented: skip", "empty:"]
    )
    assert out == {"title": "Hello World", "status": "draft"}


def test_markdown_heading_id_is_stable_regardless_of_frontmatter():
    """node_kind/frontmatter are additive: a heading's id stays _make_id(stem, title),
    so existing markdown graphs and incremental caches are not re-keyed."""
    from graphify.extractors.base import _make_id, _file_stem
    r = _md_extract("---\ntitle: Doc\ntags: [a, b]\n---\n\n# Overview\n\n## Details\n")
    heading_ids = {n["id"] for n in r["nodes"] if n.get("node_kind") == "heading"}
    # recompute against the file the fixture wrote (single .md temp file)
    src_file = {n["source_file"] for n in r["nodes"]}.pop()
    stem = _file_stem(Path(src_file))
    assert _make_id(stem, "Overview") in heading_ids
    assert _make_id(stem, "Details") in heading_ids


# ── Zig ───────────────────────────────────────────────────────────────────────
from graphify.extract import extract_zig

_needs_zig = pytest.mark.skipif(
    _ilu.find_spec("tree_sitter_zig") is None,
    reason="tree-sitter-zig not installed",
)


@_needs_zig
def test_zig_enum_and_union_methods_are_extracted(tmp_path):
    """Methods declared inside a Zig enum or tagged union must be captured.

    Only `struct` containers recursed into their members, so `pub fn` methods on
    an `enum`/`union` — and every call made from those method bodies — were
    dropped along with the whole method layer of the type.
    """
    src = (
        "const Color = enum {\n"
        "    red,\n"
        "    green,\n"
        "    pub fn isRed(self: Color) bool {\n"
        "        return self == .red;\n"
        "    }\n"
        "};\n"
        "\n"
        "const Shape = union(enum) {\n"
        "    circle: f32,\n"
        "    pub fn area(self: Shape) f32 {\n"
        "        return helper();\n"
        "    }\n"
        "};\n"
        "\n"
        "fn helper() f32 {\n"
        "    return 1.0;\n"
        "}\n"
    )
    f = tmp_path / "shapes.zig"
    f.write_text(src)
    r = extract_zig(f)
    assert "error" not in r

    method_targets = {
        e["target"] for e in r["edges"] if e["relation"] == "method"
    }
    id_to_label = {n["id"]: n["label"] for n in r["nodes"]}
    method_labels = {id_to_label[t] for t in method_targets}
    assert ".isRed()" in method_labels, "enum method dropped"
    assert ".area()" in method_labels, "union method dropped"

    # A call made from an enum/union method body must resolve too.
    calls = {
        (id_to_label.get(e["source"], e["source"]),
         id_to_label.get(e["target"], e["target"]))
        for e in r["edges"] if e["relation"] == "calls"
    }
    assert (".area()", "helper()") in calls, "call from union method body dropped"


@_needs_zig
def test_zig_enum_members_emit_case_of_nodes(tmp_path):
    """Each enum member must become a node with a `case_of` edge to its enum.

    The enum body walk only emitted the enum's methods; its members (the
    `container_field` nodes `red`, `north = 0`) were dropped, leaving the enum a
    memberless leaf. Every other language with enums (Java #1719, Swift, Scala,
    Rust) emits a node per member with a `case_of` edge; this brings Zig to
    parity. Struct fields share the container_field shape and must stay untouched.
    """
    src = (
        "const Color = enum { red, green, blue };\n"
        "const Dir = enum(u8) { north = 0, south };\n"
        "const Point = struct { x: i32, y: i32 };\n"
    )
    f = tmp_path / "colors.zig"
    f.write_text(src)
    r = extract_zig(f)
    assert "error" not in r
    id_to_label = {n["id"]: n["label"] for n in r["nodes"]}
    labels = set(id_to_label.values())
    assert {"red", "green", "blue", "north", "south"} <= labels
    case_of = {
        (id_to_label.get(e["source"], e["source"]),
         id_to_label.get(e["target"], e["target"]))
        for e in r["edges"] if e["relation"] == "case_of"
    }
    assert ("Color", "red") in case_of
    assert ("Color", "green") in case_of
    assert ("Color", "blue") in case_of
    assert ("Dir", "north") in case_of
    assert ("Dir", "south") in case_of
    # A struct field is a container_field too, but is not an enum member and must
    # not be emitted as a node or gain a case_of edge.
    assert "x" not in labels
    assert not any(src_lbl == "Point" for src_lbl, _ in case_of)


@_needs_zig
def test_zig_error_set_members_emit_case_of_nodes(tmp_path):
    """A Zig error set must become a type node with a `case_of` edge per member.

    `const E = error{ A, B };` parses as a `variable_declaration` whose value is
    an `error_set_declaration`. That value node type was not recognised, so the
    whole declaration fell through and BOTH the error type and its members were
    dropped. An error set is a named enumeration of error values — the direct
    parallel of a Zig enum — so emit the type plus a node + `case_of` edge per
    member identifier, matching the enum handling (and Java #1719 / Swift / Scala).
    """
    src = (
        "const FileError = error{ NotFound, PermissionDenied };\n"
        "fn open() FileError!void { return error.NotFound; }\n"
    )
    f = tmp_path / "errors.zig"
    f.write_text(src)
    r = extract_zig(f)
    assert "error" not in r
    id_to_label = {n["id"]: n["label"] for n in r["nodes"]}
    labels = set(id_to_label.values())
    # Pre-fix the whole `const FileError = error{...}` declaration vanished.
    assert "FileError" in labels
    assert {"NotFound", "PermissionDenied"} <= labels
    case_of = {
        (id_to_label.get(e["source"], e["source"]),
         id_to_label.get(e["target"], e["target"]))
        for e in r["edges"] if e["relation"] == "case_of"
    }
    assert ("FileError", "NotFound") in case_of
    assert ("FileError", "PermissionDenied") in case_of


@_needs_zig
def test_zig_tagged_union_variants_emit_case_of_nodes(tmp_path):
    """A tagged union's variants must become nodes with a `case_of` edge each.

    The `container_field` branch only fired for an `enum_declaration` parent, so a
    tagged union (`union(enum) { circle: f64, point }`) kept its methods but
    dropped every variant, leaving the union a near-memberless leaf. A tagged
    union's fields are its discriminant cases — the same shape as enum members —
    so they get the same node + `case_of` edge (Java #1719 / Swift / Scala
    parity). A bare `union { ... }` has typed data fields, not cases, so — like a
    struct's fields — it stays untouched.
    """
    src = (
        "const Shape = union(enum) {\n"
        "    circle: f64,\n"
        "    rectangle: struct { w: f64, h: f64 },\n"
        "    point,\n"
        "};\n"
        "const Payload = union(Tag) { int: i64, text: []const u8 };\n"
        "const Bare = union { int: i64, float: f64 };\n"
    )
    f = tmp_path / "shapes.zig"
    f.write_text(src)
    r = extract_zig(f)
    assert "error" not in r
    id_to_label = {n["id"]: n["label"] for n in r["nodes"]}
    labels = set(id_to_label.values())
    # Pre-fix every tagged-union variant was dropped.
    assert {"circle", "rectangle", "point", "int", "text"} <= labels
    case_of = {
        (id_to_label.get(e["source"], e["source"]),
         id_to_label.get(e["target"], e["target"]))
        for e in r["edges"] if e["relation"] == "case_of"
    }
    assert ("Shape", "circle") in case_of
    assert ("Shape", "rectangle") in case_of
    assert ("Shape", "point") in case_of
    assert ("Payload", "int") in case_of
    assert ("Payload", "text") in case_of
    # A bare (untagged) union's fields are typed data, not cases: no case_of, and
    # the data fields must not be minted as member nodes.
    assert not any(src_lbl == "Bare" for src_lbl, _ in case_of)
    assert "float" not in labels
    # A variant's nested-struct payload is not recursed into (#4074): `rectangle`
    # is minted as a variant, but its `w`/`h` fields are not, and `rectangle`
    # owns no `case_of` edges of its own.
    assert "w" not in labels
    assert "h" not in labels
    assert not any(src_lbl == "rectangle" for src_lbl, _ in case_of)


@_needs_zig
def test_zig_bare_call_does_not_cross_resolve_to_a_same_named_method(tmp_path):
    """A bare call (`helper()`) must bind to the free function of that name,
    never to an unrelated struct's method sharing the name.

    `is_member_call` was computed but never consulted: the lookup matched
    either `f"{callee}()"` or `f".{callee}()"` for every call regardless of
    whether it was written with a receiver, so a bare call landed on whichever
    of the two happened to come first in the file's own node list.
    """
    src = (
        "const Box = struct {\n"
        "    pub fn helper(self: Box) i32 {\n"
        "        return 1;\n"
        "    }\n"
        "};\n"
        "\n"
        "fn helper() i32 {\n"
        "    return 2;\n"
        "}\n"
        "\n"
        "fn caller() i32 {\n"
        "    return helper();\n"
        "}\n"
    )
    f = tmp_path / "zigtest.zig"
    f.write_text(src)
    r = extract_zig(f)
    assert "error" not in r
    id_to_label = {n["id"]: n["label"] for n in r["nodes"]}
    calls = {
        (id_to_label.get(e["source"], e["source"]),
         id_to_label.get(e["target"], e["target"]))
        for e in r["edges"] if e["relation"] == "calls"
    }
    assert ("caller()", "helper()") in calls
    assert ("caller()", ".helper()") not in calls


@_needs_zig
def test_zig_member_call_does_not_cross_resolve_to_a_same_named_free_function(tmp_path):
    """The reverse control: a member call (`b.helper()`) must bind to the
    receiver's own method, never to an unrelated free function of the same
    name."""
    src = (
        "const Box = struct {\n"
        "    pub fn helper(self: Box) i32 {\n"
        "        return 1;\n"
        "    }\n"
        "};\n"
        "\n"
        "fn helper() i32 {\n"
        "    return 2;\n"
        "}\n"
        "\n"
        "fn caller(b: Box) i32 {\n"
        "    return b.helper();\n"
        "}\n"
    )
    f = tmp_path / "zigtest.zig"
    f.write_text(src)
    r = extract_zig(f)
    assert "error" not in r
    id_to_label = {n["id"]: n["label"] for n in r["nodes"]}
    calls = {
        (id_to_label.get(e["source"], e["source"]),
         id_to_label.get(e["target"], e["target"]))
        for e in r["edges"] if e["relation"] == "calls"
    }
    assert ("caller()", ".helper()") in calls
    assert ("caller()", "helper()") not in calls


_ZIG_TWO_TYPES = """
const std = @import("std");
const other = @import("other.zig");
const Arena = std.heap.ArenaAllocator;

const Parser = struct {
    pub fn init() Parser { return .{}; }
    pub fn deinit(self: *Parser) void { _ = self; }
    pub fn next(self: *Parser) void { _ = self; }
};

const Lexer = struct {
    const Self = @This();
    pub fn init() !Self { return .{}; }
    pub fn deinit(self: *Self) void { _ = self; }
    pub fn reset(self: *Self) void { self.deinit(); }
};
"""


@_needs_zig
@pytest.mark.parametrize("body, expected", [
    # The receiver names or holds a type declared in this file.
    ("fn caller() void { _ = Lexer.init(); }", {"lexer_init"}),
    ("fn caller() void { var l = try Lexer.init(); defer l.deinit(); }",
     {"lexer_init", "lexer_deinit"}),
    ("fn caller() void { var l: Lexer = .init(); l.deinit(); }", {"lexer_init", "lexer_deinit"}),
    ("fn caller() void { var l: Lexer = try .init(); }", {"lexer_init"}),
    ("fn caller() void { var l = Lexer{}; l.deinit(); }", {"lexer_deinit"}),
    ("fn caller(l: ?*Lexer) void { l.?.deinit(); }", {"lexer_deinit"}),
    ("const L = Lexer;\nfn caller() void { _ = L.init(); }", {"lexer_init"}),
    ("fn make() Lexer { return .{}; }\nfn caller() void { var l = make(); l.deinit(); }",
     {"make", "lexer_deinit"}),
    ("fn get() ?Lexer { return null; }\nfn caller() void { var l = get() orelse return; l.deinit(); }",
     {"get", "lexer_deinit"}),
    ("const Pair = struct { p: Parser, l: ?*Lexer };\nfn caller(x: *Pair) void { x.l.?.deinit(); }",
     {"lexer_deinit"}),
    ("const Mode = enum { on, off, fn deinit(m: Mode) void { _ = m; } };\n"
     "fn caller() void { Mode.on.deinit(); }", {"mode_deinit"}),
    # The same name in sibling blocks is two variables, each with its own type.
    ("fn caller() void { { var a = Parser{}; a.deinit(); } { var a = Lexer{}; a.deinit(); } }",
     {"parser_deinit", "lexer_deinit"}),
    ("fn caller(x: anytype) void { { var a = Lexer{}; a.deinit(); } if (x) |a| { a.deinit(); } }",
     {"lexer_deinit"}),
    ("fn caller(x: anytype) void { if (x) |a| { _ = a; } else { var a = Lexer{}; a.deinit(); } }",
     {"lexer_deinit"}),
    ("fn caller(f: *const fn (l: Parser) void, l: *Lexer) void { l.deinit(); }", {"lexer_deinit"}),
    # The receiver lives in std or another module: nothing here is the target.
    ("fn caller() void { var a = std.heap.ArenaAllocator.init(x); a.deinit(); }", set()),
    ("fn caller() void { var a = Arena.init(x); a.deinit(); }", set()),
    ("fn caller(it: *std.mem.TokenIterator) void { it.next(); }", set()),
    ("fn caller() void { _ = other.Thing.init(); }", set()),
    ("fn caller() void { other.sub.Thing.next(); }", set()),
    ("const up = @import(\"../std.zig\");\n"
     "fn caller() void { var it = up.mem.split(x); it.next(); }", set()),
    ("const Own = struct { it: std.mem.TokenIterator };\nfn caller(o: *Own) void { o.it.next(); }",
     set()),
    ("const Own = struct { gpa: std.mem.Allocator };\n"
     "fn caller(o: *Own) void { var it = std.io.lines(o.gpa); it.next(); }", set()),
    ("fn caller() void { const S = struct {}; S.next(); }", set()),
    # The receiver is unknown: only a method one type declares is a safe match.
    ("fn caller(x: anytype) void { x.next(); x.deinit(); }", {"parser_next"}),
    ("fn helper() void {}\nfn caller(x: anytype) void { x.helper(); }", set()),
    ("fn caller(h: *other.Handle) void { h.parser.next(); }", {"parser_next"}),
    ("fn caller(a: std.mem.Allocator) void { const p = a.create(Parser); p.next(); }",
     {"parser_next"}),
    ("fn caller(x: anytype) void { if (x) |v| { v.next(); } else { const v = std.a; } }",
     {"parser_next"}),
    ("fn caller() void { const x = .{}; x.next(); }", {"parser_next"}),
    ("fn caller(f: *const fn (Lexer) void) void { _ = Lexer.init(); }", {"lexer_init"}),
])
def test_zig_member_call_binds_to_its_receivers_type(tmp_path, body, expected):
    """`Lexer.init()` and `std...init()` both used to bind to `Parser.init`, the
    first `.init()` in the file, because the receiver was never looked at."""
    f = tmp_path / "z.zig"
    f.write_text(_ZIG_TWO_TYPES + body + "\n", encoding="utf-8")
    r = extract_zig(f)
    assert "error" not in r
    assert len({n["id"] for n in r["nodes"] if n["label"] == ".init()"}) == 2
    caller = next(n["id"] for n in r["nodes"] if n["label"] == "caller()")
    prefix = caller.removesuffix("caller")
    calls = {e["target"].removeprefix(prefix) for e in r["edges"]
             if e["relation"] == "calls" and e["source"] == caller}
    assert calls == expected


@_needs_zig
def test_zig_unknown_receiver_guess_is_inferred_not_extracted(tmp_path):
    """A dotted call whose receiver type is resolved is EXTRACTED; a call on an
    unknown receiver bound only because a single type declares the name is a
    guess, so it is INFERRED (on the rubric), not a full-confidence edge."""
    f = tmp_path / "z.zig"
    f.write_text(
        _ZIG_TWO_TYPES
        + "fn exact() void { var l: Lexer = undefined; l.reset(); }\n"
        + "fn guess(x: anytype) void { x.next(); }\n",
        encoding="utf-8")
    r = extract_zig(f)
    assert "error" not in r
    conf = {e["target"].rsplit("_", 1)[1]: e["confidence"]
            for e in r["edges"] if e["relation"] == "calls"}
    assert conf.get("reset") == "EXTRACTED"   # receiver type known
    assert conf.get("next") == "INFERRED"     # receiver unknown, sole-declarer guess


@_needs_zig
def test_zig_self_call_binds_to_the_enclosing_type(tmp_path):
    f = tmp_path / "z.zig"
    f.write_text(_ZIG_TWO_TYPES, encoding="utf-8")
    calls = [(e["source"], e["target"]) for e in extract_zig(f)["edges"]
             if e["relation"] == "calls"]
    assert len(calls) == 1
    assert calls[0][0].endswith("lexer_reset") and calls[0][1].endswith("lexer_deinit")


@_needs_zig
def test_zig_file_that_is_a_struct_resolves_self_calls(tmp_path):
    """A Zig file is itself a struct, usually named with `const Self = @This()`, so
    `self.x()` reaches the file's own function -- not a nested type's `x`."""
    f = tmp_path / "Queue.zig"
    f.write_text(
        "const Self = @This();\nlexer: Lexer,\n"
        "const Lexer = struct { pub fn flush(self: *Lexer) void { _ = self; } };\n"
        "pub fn flush(self: *Self) void { _ = self; }\n"
        "pub fn a(self: *Self) void { self.flush(); }\n"
        "pub fn b(self: *Self) void { self.lexer.flush(); }\n", encoding="utf-8")
    calls = {(e["source"].rsplit("_", 1)[1], e["target"].endswith("lexer_flush"))
             for e in extract_zig(f)["edges"] if e["relation"] == "calls"}
    assert calls == {("a", False), ("b", True)}


@_needs_zig
@pytest.mark.parametrize("top_level", [False, True])
def test_zig_same_named_nested_types_stay_apart(tmp_path, top_level):
    """`A.Inner` and `B.Inner` shared one node, merging their methods. A top-level
    type keeps the plain id even when a nested one is declared before it."""
    inner = "const Inner = struct { pub fn init() Inner { return .{}; } };\n"
    f = tmp_path / "z.zig"
    f.write_text(
        f"const A = struct {{ {inner} pub fn go() void {{ _ = Inner.init(); }} }};\n"
        f"const B = struct {{ {inner} pub fn go() void {{ _ = Inner.init(); }} }};\n"
        + (inner if top_level else "")
        + "fn both() void { _ = A.Inner.init(); _ = B.Inner.init(); }\n", encoding="utf-8")
    r = extract_zig(f)
    prefix = next(n["id"] for n in r["nodes"] if n["label"] == "A").removesuffix("a")
    ids = {n["id"].removeprefix(prefix) for n in r["nodes"] if n["label"] == "Inner"}
    a = "a_inner" if top_level else "inner"
    assert ids == {a, "b_inner"} | ({"inner"} if top_level else set())
    calls = {(e["source"].removeprefix(prefix), e["target"].removeprefix(prefix))
             for e in r["edges"] if e["relation"] == "calls"}
    assert calls == {("a_go", f"{a}_init"), ("b_go", "b_inner_init"),
                     ("both", f"{a}_init"), ("both", "b_inner_init")}


@_needs_zig
def test_zig_very_long_receiver_chain_keeps_the_rest_of_the_file(tmp_path):
    f = tmp_path / "z.zig"
    chain = "".join(f"const v{i} = v{i - 1}.x;" for i in range(1, 1500))
    f.write_text(_ZIG_TWO_TYPES + "fn caller(v0: Lexer) void { " + chain +
                 " v1499.deinit(); _ = Lexer.init(); }\n", encoding="utf-8")
    calls = {e["target"] for e in extract_zig(f)["edges"]
             if e["relation"] == "calls" and e["source"].endswith("caller")}
    assert len(calls) == 1 and calls.pop().endswith("lexer_init")


@_needs_zig
def test_zig_self_referential_bindings_terminate(tmp_path):
    f = tmp_path / "z.zig"
    chain = "".join(f"const v{i} = std.f(v{i + 1}, v{i + 1}, v{i + 1});" for i in range(60))
    f.write_text(
        _ZIG_TWO_TYPES + "const A = B;\nconst B = A;\n"
        "fn caller() void { A.next(); " + chain + " v0.next(); }\n", encoding="utf-8")
    assert "error" not in extract_zig(f)


@_needs_commonlisp
def test_cl_ids_are_path_qualified_across_directories(tmp_path):
    """Two same-named .lisp files in DIFFERENT directories must mint distinct
    ids (#1504). The prefix was derived from the bare `path.stem`, so both
    `a/sample.lisp` and `b/sample.lisp` minted `sample` / `sample_init`; when
    they land in separate extract batches (what `graphify update` does) build()
    merges them and one file's nodes are dropped."""
    a = tmp_path / "a" / "sample.lisp"
    b = tmp_path / "b" / "sample.lisp"
    for p in (a, b):
        p.parent.mkdir(parents=True)
        p.write_text("(defun init (x) (+ x 1))\n")

    ids_a = {n["id"] for n in extract_commonlisp(a)["nodes"]}
    ids_b = {n["id"] for n in extract_commonlisp(b)["nodes"]}

    assert not (ids_a & ids_b), (
        f"same-named .lisp files in different dirs must not share ids, "
        f"got overlap {sorted(ids_a & ids_b)}"
    )


# ---------------------------------------------------------------------------
# Robot Framework (.robot / .resource) - official robot.api parser (#3192)
# ---------------------------------------------------------------------------

@_needs_robot
def test_robot_suite_tests_and_keywords_become_nodes():
    r = extract_robot(FIXTURES / "sample.robot")
    assert r.get("error") is None
    labels = set(_labels(r))
    assert "sample.robot" in labels  # file node
    for expected in ("Login Works", "Retry Loop Case", "Data Driven Case",
                     "Prepare Environment"):
        assert expected in labels, f"missing node {expected!r}"
    assert "contains" in _relations(r)


@_needs_robot
def test_robot_keyword_call_edges_incl_fixtures_and_loops():
    from graphify.extractors.robot import _kw_id
    r = extract_robot(FIXTURES / "sample.robot")
    call_targets = {e["target"] for e in r["edges"] if e["relation"] == "calls"}
    # body call, [Setup]/[Teardown], [Template], suite fixtures - all keyed by
    # bare keyword name so they land on the defining resource's node
    for kw in ("Login As Admin", "Open Session", "Close All Sessions",
               "Login As User", "Prepare Environment"):
        assert _kw_id(kw) in call_targets, f"missing call target {kw!r}"
    # a call nested inside a FOR block is still extracted
    retry_nid = next(n["id"] for n in r["nodes"] if n["label"] == "Retry Loop Case")
    assert any(e["source"] == retry_nid and e["target"] == _kw_id("Open Session")
               for e in r["edges"] if e["relation"] == "calls")
    # BuiltIn keyword calls emit edges too (dropped later as external refs)
    assert _kw_id("Should Be Equal") in call_targets


@_needs_robot
def test_robot_imports_resource_library_and_stdlib_filter():
    from graphify.extract import _make_id
    r = extract_robot(FIXTURES / "sample.robot")
    labels = set(_labels(r))
    import_targets = {e["target"] for e in r["edges"] if e["relation"] == "imports"}
    # Resource and path-form Library imports (plain relative and ${CURDIR})
    # resolve onto the imported file's own node id
    assert _make_id(str(FIXTURES / "robot_keywords.resource")) in import_targets
    assert _make_id(str(FIXTURES / "sample.py")) in import_targets
    # third-party named library gets a stub node; an RF stdlib does not
    assert "SeleniumLibrary" in labels
    assert "Collections" not in labels
    # an import with an unresolvable ${VARIABLE} path emits no edge at all
    assert not any("vars_py" in t for t in import_targets)


@_needs_robot
def test_robot_resource_keywords_and_cross_file_ids():
    res = extract_robot(FIXTURES / "robot_keywords.resource")
    assert res.get("error") is None
    labels = set(_labels(res))
    for kw in ("Open Session", "Close All Sessions", "Login As Admin",
               "Login As User"):
        assert kw in labels, f"missing keyword node {kw!r}"
    # resource-internal call
    assert ("Login As Admin", "Open Session") in _calls(res)
    # cross-file guarantee: the suite's call-edge target id equals the
    # resource's definition node id, so the merged graph connects them
    suite = extract_robot(FIXTURES / "sample.robot")
    suite_call_targets = {e["target"] for e in suite["edges"]
                          if e["relation"] == "calls"}
    open_session_id = next(n["id"] for n in res["nodes"]
                           if n["label"] == "Open Session")
    assert open_session_id in suite_call_targets


@_needs_robot
def test_robot_suite_level_test_template(tmp_path):
    from graphify.extractors.robot import _kw_id
    suite = tmp_path / "templated.robot"
    suite.write_text(
        "*** Settings ***\n"
        "Test Template     Login As User\n"
        "\n"
        "*** Test Cases ***\n"
        "All Users\n"
        "    alice\n"
        "    bob\n",
        encoding="utf-8",
    )
    r = extract_robot(suite)
    assert r.get("error") is None
    file_nid = next(n["id"] for n in r["nodes"] if n["label"] == "templated.robot")
    assert any(e["source"] == file_nid and e["target"] == _kw_id("Login As User")
               for e in r["edges"] if e["relation"] == "calls")


def test_robot_curdir_and_execdir_imports_resolve_without_double_prefix():
    # ${CURDIR}/${EXECDIR} already anchor the path; re-joining the source dir
    # would double it for relative scan paths (bot finding on PR #3211).
    # Pure path logic - needs no robotframework install.
    from pathlib import Path as P
    from graphify.extractors.robot import _resolve_robot_import

    rel_src = P("Tests/Sub/suite.robot")
    resolved = _resolve_robot_import("${CURDIR}/../Library/lib.py", rel_src)
    assert resolved == P("Tests/Library/lib.py"), resolved

    # absolute sources must come back normalized too (no leftover '..')
    abs_src = P(r"C:\repo\Tests\Sub\suite.robot") if P("C:/").exists() else P("/repo/Tests/Sub/suite.robot")
    resolved_abs = _resolve_robot_import("${CURDIR}/../Library/lib.py", abs_src)
    assert ".." not in resolved_abs.parts, resolved_abs

    # ${EXECDIR} anchors to the execution root, not the suite dir - resolvable
    # only for a relative scan where '.' aligns with the scan root
    assert _resolve_robot_import("${EXECDIR}/Resource/common.robot", rel_src) == P("Resource/common.robot")
    # for an absolute source the execution root is unknowable: no edge beats a
    # guaranteed-dangling relative id in an absolute-id scan
    assert _resolve_robot_import("${EXECDIR}/Resource/common.robot", abs_src) is None

    # plain relative imports still join against the suite dir
    assert _resolve_robot_import("../Resource/common.robot", rel_src) == P("Tests/Resource/common.robot")

    # unresolvable variables still yield None
    assert _resolve_robot_import("${ROOT}/x.robot", rel_src) is None


@_needs_robot
def test_robot_keyword_matching_is_case_space_underscore_insensitive(tmp_path):
    # Robot resolves 'Open Session', 'open_session', and 'OpenSession' to the
    # same keyword; all call styles must land on the definition's node id.
    suite = tmp_path / "styles.robot"
    suite.write_text(
        "*** Test Cases ***\n"
        "Mixed Style Calls\n"
        "    OpenSession\n"
        "    open_session\n"
        "    OPEN SESSION\n"
        "\n"
        "*** Keywords ***\n"
        "Open Session\n"
        "    Log    opening\n",
        encoding="utf-8",
    )
    r = extract_robot(suite)
    assert r.get("error") is None
    def_id = next(n["id"] for n in r["nodes"] if n["label"] == "Open Session")
    tc_id = next(n["id"] for n in r["nodes"] if n["label"] == "Mixed Style Calls")
    styled_calls = [e for e in r["edges"]
                    if e["relation"] == "calls" and e["source"] == tc_id]
    assert styled_calls, "no call edges extracted"
    assert all(e["target"] == def_id for e in styled_calls), styled_calls


@_needs_robot
def test_robot_duplicate_test_case_names_get_separate_nodes(tmp_path):
    # Robot only WARNS on a duplicate test case name in one suite, it still
    # runs both - unlike a duplicate keyword definition, which Robot itself
    # rejects. Stem-qualifying by name alone collapsed both onto one node, so
    # the second test's own calls landed on the first test's id and line.
    suite = tmp_path / "dupe.robot"
    suite.write_text(
        "*** Test Cases ***\n"
        "Login Test\n"
        "    Click Button\n"
        "\n"
        "Login Test\n"
        "    Open Browser\n",
        encoding="utf-8",
    )
    r = extract_robot(suite)
    assert r.get("error") is None
    from graphify.extractors.robot import _kw_id
    tc_nodes = [n for n in r["nodes"] if n["label"] == "Login Test"]
    assert len(tc_nodes) == 2, tc_nodes
    assert {n["source_location"] for n in tc_nodes} == {"L2", "L5"}
    by_loc = {n["source_location"]: n["id"] for n in tc_nodes}
    first_calls = {e["target"] for e in r["edges"]
                   if e["relation"] == "calls" and e["source"] == by_loc["L2"]}
    second_calls = {e["target"] for e in r["edges"]
                    if e["relation"] == "calls" and e["source"] == by_loc["L5"]}
    assert first_calls == {_kw_id("Click Button")}
    assert second_calls == {_kw_id("Open Browser")}


@_needs_robot
def test_robot_unique_test_case_name_keeps_the_plain_id(tmp_path):
    # Control: a file with no duplicate test case name is completely
    # unaffected by the duplicate-name salting above.
    suite = tmp_path / "plain.robot"
    suite.write_text(
        "*** Test Cases ***\n"
        "Login Test\n"
        "    Click Button\n"
        "\n"
        "Logout Test\n"
        "    Open Browser\n",
        encoding="utf-8",
    )
    r = extract_robot(suite)
    from graphify.extractors.base import _make_id, _file_stem
    stem = _file_stem(suite)
    tc_id = next(n["id"] for n in r["nodes"] if n["label"] == "Login Test")
    assert tc_id == _make_id(stem, "Login Test")


def test_robot_extractor_degrades_gracefully_without_robotframework():
    # The robot.api import is lazy inside extract_robot(): importing
    # graphify.extract must work and the extractor must return the
    # install-hint error dict when robotframework is absent (answers the
    # 'optional robot extra is imported unconditionally' review finding).
    import subprocess
    import sys
    from pathlib import Path as P
    script = (
        "import sys\n"
        "class BlockRobot:\n"
        "    def find_spec(self, name, path=None, target=None):\n"
        "        if name == 'robot' or name.startswith('robot.'):\n"
        "            raise ImportError('robotframework blocked for test')\n"
        "        return None\n"
        "sys.meta_path.insert(0, BlockRobot())\n"
        "from pathlib import Path\n"
        "from graphify.extract import extract_robot\n"
        "r = extract_robot(Path('x.robot'))\n"
        "assert r['nodes'] == [] and r['edges'] == [], r\n"
        "assert 'not installed' in r.get('error', ''), r\n"
        "print('ok')\n"
    )
    repo_root = P(__file__).resolve().parent.parent
    out = subprocess.run([sys.executable, "-c", script], capture_output=True,
                         text=True, cwd=str(repo_root))
    assert out.returncode == 0 and "ok" in out.stdout, (out.stdout, out.stderr)


@_needs_robot
def test_robot_bdd_style_calls_reach_their_definitions(tmp_path):
    # Robot resolves 'Given Open Session' by trying the full name, then the
    # name with one BDD prefix stripped; the extractor emits both candidate
    # edges so whichever definition exists receives the call.
    suite = tmp_path / "bdd.robot"
    suite.write_text(
        "*** Test Cases ***\n"
        "Login Flow\n"
        "    Given Open Session\n"
        "    When user logs in\n"
        "    Then Given Special\n"
        "\n"
        "*** Keywords ***\n"
        "Open Session\n"
        "    Log    x\n"
        "User Logs In\n"
        "    Log    y\n"
        "Given Special\n"
        "    Log    z\n",
        encoding="utf-8",
    )
    r = extract_robot(suite)
    assert r.get("error") is None
    def_ids = {n["label"]: n["id"] for n in r["nodes"]}
    call_targets = {e["target"] for e in r["edges"] if e["relation"] == "calls"}
    # prefix-stripped candidates land on the definitions
    assert def_ids["Open Session"] in call_targets
    assert def_ids["User Logs In"] in call_targets
    # a keyword literally named with a BDD prefix is reached via the
    # full-name candidate ('Then Given Special' -> strip one prefix only)
    assert def_ids["Given Special"] in call_targets


def test_robot_path_variables_match_case_space_underscore_insensitively():
    # Robot matches variable names case-, space-, and underscore-insensitively:
    # ${curdir} / ${Cur_Dir} / ${EXEC DIR} all resolve like their canonical forms.
    from pathlib import Path as P
    from graphify.extractors.robot import _resolve_robot_import

    rel_src = P("Tests/Sub/suite.robot")
    expected = P("Tests/Library/lib.py")
    for var in ("${curdir}", "${Cur_Dir}", "${CUR DIR}"):
        assert _resolve_robot_import(f"{var}/../Library/lib.py", rel_src) == expected, var
    assert _resolve_robot_import("${execdir}/Resource/common.robot", rel_src) == P("Resource/common.robot")
    # ${/} separator variant still works alongside the variable matching
    assert _resolve_robot_import("..${/}Resource${/}common.robot", rel_src) == P("Tests/Resource/common.robot")
    # any other variable, in any casing, still yields no edge
    assert _resolve_robot_import("${Root_Dir}/x.robot", rel_src) is None


def test_kotlin_class_annotation_emits_attribute_edge(tmp_path):
    from graphify.extract import extract_kotlin
    source = tmp_path / "ClassAnnotation.kt"
    source.write_text("@Entity class User")
    result = extract_kotlin(source)
    refs = _edge_labels(result, "references", "attribute")
    assert ("User", "Entity") in refs

def test_kotlin_parameterized_annotation_emits_attribute_edge(tmp_path):
    from graphify.extract import extract_kotlin
    source = tmp_path / "ParamAnnotation.kt"
    source.write_text('@Table(name="users") class User')
    result = extract_kotlin(source)
    refs = _edge_labels(result, "references", "attribute")
    assert ("User", "Table") in refs

def test_kotlin_use_site_target_annotation_emits_edge(tmp_path):
    from graphify.extract import extract_kotlin
    source = tmp_path / "UseSite.kt"
    source.write_text('class User(@field:NotNull val name: String)')
    result = extract_kotlin(source)
    refs = _edge_labels(result, "references", "attribute")
    assert ("User", "NotNull") in refs

def test_kotlin_function_annotation_emits_attribute_edge(tmp_path):
    from graphify.extract import extract_kotlin
    source = tmp_path / "FuncAnnotation.kt"
    source.write_text('class Controller { @GetMapping fun foo() {} }')
    result = extract_kotlin(source)
    refs = _edge_labels(result, "references", "attribute")
    assert ("foo", "GetMapping") in refs

def test_kotlin_primary_constructor_val_emits_field_type_edge(tmp_path):
    from graphify.extract import extract_kotlin
    source = tmp_path / "ConstructorField.kt"
    source.write_text('class Order(val user: User)')
    result = extract_kotlin(source)
    refs = _edge_labels(result, "references", "field")
    assert ("Order", "User") in refs

def test_kotlin_primary_constructor_plain_param_is_not_a_field(tmp_path):
    # Only `val`/`var` constructor params are properties; a bare param is not.
    from graphify.extract import extract_kotlin
    source = tmp_path / "PlainParam.kt"
    source.write_text('class Order(val user: User, note: Note)')
    result = extract_kotlin(source)
    refs = _edge_labels(result, "references", "field")
    assert ("Order", "User") in refs
    assert ("Order", "Note") not in refs

def test_kotlin_primary_constructor_annotations_emits_attribute_edge(tmp_path):
    from graphify.extract import extract_kotlin
    source = tmp_path / "ConstructorAnnotations.kt"
    source.write_text('class User(@Id val id: Long)')
    result = extract_kotlin(source)
    refs = _edge_labels(result, "references", "attribute")
    assert ("User", "Id") in refs

def test_kotlin_primary_constructor_generic_field_emits_generic_arg(tmp_path):
    from graphify.extract import extract_kotlin
    source = tmp_path / "ConstructorGeneric.kt"
    source.write_text('class User(@OneToMany val orders: List<Order>)')
    result = extract_kotlin(source)
    refs = _edge_labels(result, "references", "generic_arg")
    assert ("User", "Order") in refs

def test_kotlin_body_property_annotation_emits_attribute_edge(tmp_path):
    from graphify.extract import extract_kotlin
    source = tmp_path / "BodyProperty.kt"
    source.write_text('class Foo { @Transient var x: String = "" }')
    result = extract_kotlin(source)
    refs = _edge_labels(result, "references", "attribute")
    assert ("Foo", "Transient") in refs

def test_kotlin_bracketed_annotations_emits_multiple_attribute_edges(tmp_path):
    from graphify.extract import extract_kotlin
    source = tmp_path / "BracketedAnnotations.kt"
    source.write_text('class Foo { @set:[Inject VisibleForTesting] var x: String = "" }')
    result = extract_kotlin(source)
    refs = _edge_labels(result, "references", "attribute")
    assert ("Foo", "Inject") in refs
    assert ("Foo", "VisibleForTesting") in refs


_JULIA_DISPATCH_SRC = '''
module Demo
abstract type Shape end
struct Circle{T<:Real} <: Shape
    r::T
end
helper(x) = 2x
function param(x::T) where {T<:Real}
    helper(x)
end
function rettype(x)::Float64
    param(x)
end
function Base.show(io::IO, c::Circle)
    print(io, c.r)
end
Base.length(c::Circle) = 1
area(c::Circle{T}) where T = pi * c.r^2
(c::Circle)(x) = area(c) * x
Base.:+(a::Circle, b::Circle) = Circle(a.r + b.r)
@inline function fast(x)
    x |> helper
end
bcast(xs) = helper.(xs)
end
'''


def _julia_dispatch(tmp_path):
    f = tmp_path / "dispatch.jl"
    f.write_text(_JULIA_DISPATCH_SRC)
    r = extract_julia(f)
    labels = {n["id"]: n["label"] for n in r["nodes"]}
    return r, labels


def test_julia_where_rettype_qualified_operator_functor_defs(tmp_path):
    _, labels = _julia_dispatch(tmp_path)
    got = set(labels.values())
    for want in ("param()", "rettype()", "Base.show()", "Base.length()",
                 "area()", "(Circle)()", "Base.:+()", "fast()", "bcast()"):
        assert want in got, want


def test_julia_parametric_struct_and_no_typeparam_nodes(tmp_path):
    r, labels = _julia_dispatch(tmp_path)
    assert "Circle" in labels.values()
    assert "T" not in labels.values()
    inh = [(labels[e["source"]], labels.get(e["target"])) for e in r["edges"]
           if e["relation"] == "inherits"]
    assert ("Circle", "Shape") in inh


def test_julia_broadcast_and_pipe_calls(tmp_path):
    r, labels = _julia_dispatch(tmp_path)
    calls = {(labels.get(e["source"]), labels.get(e["target"])) for e in r["edges"]
             if e["relation"] == "calls"}
    assert ("fast()", "helper()") in calls
    assert ("bcast()", "helper()") in calls
    assert ("param()", "helper()") in calls
    assert ("rettype()", "param()") in calls


def test_julia_parametric_functor_uses_type_not_variable(tmp_path):
    f = tmp_path / "functor.jl"
    f.write_text(
        "struct Box{T}\n    v::T\nend\n"
        "(b::Box{T})(x) where T = x\n"
        "(b::Box)(x, y) = x\n"
        "(::Box{T})(x, y, z) where T = x\n"
    )
    r = extract_julia(f)
    call_nodes = [n for n in r["nodes"] if n["id"].endswith("_call")]
    # All three methods of the Box functor share one node labelled by the type.
    assert [n["label"] for n in call_nodes] == ["(Box)()"]


def test_julia_qualified_functor_uses_type_not_variable(tmp_path):
    f = tmp_path / "functor.jl"
    f.write_text(
        "(b::Mod.Box)(x) = x\n"
        "(b::Mod.Box{T})(x, y) where T = x\n"
        "(::Mod.Box)(x, y, z) = x\n"
        "(b::A.B.Box)(x, y, z, w) = x\n"
    )
    r = extract_julia(f)
    call_nodes = [n for n in r["nodes"] if n["id"].endswith("_call")]
    # Module-qualified receiver types resolve to the bare type, never the variable.
    assert [n["label"] for n in call_nodes] == ["(Box)()"]
