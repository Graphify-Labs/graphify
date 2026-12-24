"""Standalone MATLAB extraction contract; normal dispatch is tested separately."""

from pathlib import Path

import pytest

from graphify.build import build
from graphify.extract import extract
from graphify.extractors.base import set_active_scan_root
from graphify.extractors.matlab import extract_matlab


def extract_source(tmp_path, source, name="main.m"):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source)
    previous = set_active_scan_root(tmp_path)
    try:
        return extract_matlab(path)
    finally:
        set_active_scan_root(previous)


def extract_fixture(tmp_path, filename, name):
    fixture = Path(__file__).parent / "fixtures" / "matlab" / "frontend" / filename
    return extract_source(tmp_path, fixture.read_text(), name)


def definitions(result):
    return [node for node in result["nodes"] if node["metadata"]["kind"] != "matlab_file"]


def call_sites(result):
    labels = {node["id"]: node["label"] for node in result["nodes"]}
    return [(labels[edge["source"]], labels[edge["target"]], edge["source_location"])
            for edge in result["edges"] if edge["relation"] == "calls"]


def test_structure_owns_methods_and_nested_functions(tmp_path):
    result = extract_fixture(tmp_path, "structure.m", "+pkg/C.m")
    found = {node["label"]: node for node in definitions(result)}
    assert set(found) == {"C", "declared", "run", "nested", "helper"}
    assert found["C"]["metadata"]["matlab_superclasses"] == [
        {"name": "pkg.Base", "source_location": "L1"},
        {"name": "handle", "source_location": "L1"},
    ]
    assert found["declared"]["metadata"]["matlab_declaration_only"] is True
    assert found["nested"]["metadata"]["scope_chain"] == ["C", "run"]
    assert found["helper"]["metadata"]["scope_chain"] == []
    assert all(node["metadata"]["language"] == "matlab" for node in result["nodes"])
    assert result["nodes"][0]["metadata"]["matlab_file_kind"] == "class"
    assert result["nodes"][0]["metadata"]["matlab_primary_name"] == "C"
    assert found["C"]["metadata"]["namespace"] == "pkg"
    ownership = {(edge["source"], edge["target"], edge["relation"])
                 for edge in result["edges"] if edge["relation"] in {"contains", "method"}}
    assert (found["C"]["id"], found["run"]["id"], "method") in ownership
    assert (found["C"]["id"], found["run"]["id"], "contains") not in ownership
    assert (found["run"]["id"], found["nested"]["id"], "contains") in ownership
    assert not result.get("raw_calls")


def test_identities_include_owner_and_declaration_location(tmp_path):
    source = """function main()
 function Foo()
 end
 function foo()
 end
 function left()
  function same()
  end
 end
 function right()
  function same()
  end
 end
end
"""
    first = extract_source(tmp_path / "one", source)
    second = extract_source(tmp_path / "two", source)
    assert len({node["id"] for node in definitions(first)}) == 7
    assert [node["id"] for node in first["nodes"]] == [node["id"] for node in second["nodes"]]


@pytest.mark.parametrize(("name", "namespace"), [
    ("src/+tools/+io/main.m", "tools.io"),
    ("+outer/plain/+inner/main.m", "inner"),
    ("+outer/plain/main.m", ""),
])
def test_namespace_is_contiguous_directory_context(tmp_path, name, namespace):
    result = extract_source(tmp_path, "function main()\nend\n", name)
    assert definitions(result)[0]["metadata"].get("namespace", "") == namespace

def test_package_namespace_survives_scan_root_at_package_dir(tmp_path):
    pkg = tmp_path / "+pkg"
    pkg.mkdir()
    path = pkg / "Base.m"
    path.write_text("classdef Base\nend\n")
    previous = set_active_scan_root(pkg)
    try:
        at_package = extract_matlab(path)
    finally:
        set_active_scan_root(previous)
    assert definitions(at_package)[0]["metadata"]["namespace"] == "pkg"
    assert {node["metadata"]["namespace"] for node in at_package["nodes"]} == {"pkg"}
    # Repo-root scan keeps the same namespace (unchanged behaviour).
    previous = set_active_scan_root(tmp_path)
    try:
        at_repo = extract_matlab(path)
    finally:
        set_active_scan_root(previous)
    assert definitions(at_repo)[0]["metadata"]["namespace"] == "pkg"


def test_nearest_lexical_tiers_and_recursion(tmp_path):
    result = extract_source(tmp_path, """function main()
 helper();
 main();
 function helper()
  helper();
  sibling();
 end
 function sibling()
  function deeper()
   helper();
  end
 end
end
function helper()
 helper();
end
function independent()
 sibling();
 helper();
end
""")
    assert call_sites(result) == [
        ("main", "helper", "L2"), ("main", "main", "L3"),
        ("helper", "helper", "L5"), ("helper", "sibling", "L6"),
        ("deeper", "helper", "L10"), ("helper", "helper", "L15"),
        ("independent", "helper", "L19"),
    ]
    calls = [edge for edge in result["edges"] if edge["relation"] == "calls"]
    assert calls[0]["target"] != calls[-1]["target"]
    assert all(edge["confidence"] == "EXTRACTED" and edge["weight"] == 1.0 for edge in calls)


def test_duplicate_tier_vetoes_instead_of_falling_back(tmp_path):
    result = extract_source(tmp_path, """function main()
 helper();
 function helper()
 end
 function helper()
 end
end
function helper()
end
""")
    assert len(definitions(result)) == 4
    assert call_sites(result) == []


def test_case_sensitive_lookup_and_primary_identity(tmp_path):
    result = extract_source(tmp_path, """function wrong()
 wrong();
 helper();
 Helper();
 HELPER();
end
function helper()
end
function Helper()
end
""")
    assert call_sites(result) == [("wrong", "helper", "L3"), ("wrong", "Helper", "L4")]
    assert result["nodes"][0]["metadata"]["matlab_file_kind"] == "function"
    assert result["nodes"][0]["metadata"]["matlab_primary_name"] == "wrong"


def test_methods_call_functions_but_not_methods_or_constructors(tmp_path):
    result = extract_source(tmp_path, """classdef C
 methods
  function run(obj)
   other(); C(); helper();
  end
  function other(obj)
  end
 end
end
function helper()
end
function other()
end
""", "C.m")
    assert call_sites(result) == [("run", "helper", "L4")]


def test_plain_caller_resolves_to_plain_helper_despite_unrelated_method(tmp_path):
    result = extract_source(tmp_path, """classdef C
 methods
  function run(obj)
   helper();
  end
  function helper(obj)
  end
 end
end
function caller()
 helper();
end
function helper()
end
""", "C.m")
    # run() resolves to C's own method (suppressed); caller() is outside
    # C, so its helper() resolves to the plain file function.
    assert call_sites(result) == [("caller", "helper", "L11")]


def test_repeated_call_sites_remain_distinct(tmp_path):
    result = extract_source(tmp_path, "function main()\n helper();\n helper();\nend\nfunction helper()\nend\n")
    assert call_sites(result) == [("main", "helper", "L2"), ("main", "helper", "L3")]


def test_fixture_lexical_visibility_and_local_function_scope(tmp_path):
    result = extract_fixture(tmp_path, "scopes.m", "scopes.m")
    assert call_sites(result) == [
        ("entry", "local", "L2"),
        ("local", "sibling", "L4"),
        ("sibling", "local", "L7"),
        ("public", "local", "L12"),
    ]
    assert not result.get("raw_calls")


@pytest.mark.parametrize(("header", "prefix", "body"), [
    ("function caller(helper)", "", ""),
    ("function [helper, output] = caller()", "", ""),
    ("function caller()", "arguments\n helper (1, 1) double\nend\n", ""),
    ("function caller()", "", "helper = 1;"),
    ("function caller()", "", "[helper, other] = deal(1, 2);"),
    ("function caller()", "", "helper(1) = 1;"),
    ("function caller()", "", "helper{1} = 1;"),
    ("function caller()", "", "helper.field = 1;"),
    ("function caller()", "", "for helper = 1:2\n end"),
    ("function caller()", "", "parfor helper = 1:2\n end"),
    ("function caller()", "", "try\n catch helper\n end"),
    ("function caller()", "", "global helper;"),
    ("function caller()", "", "persistent helper;"),
    ("function caller()", "", "if true\n helper = 1;\n end"),
])
def test_whole_scope_bindings_veto_calls(tmp_path, header, prefix, body):
    source = (
        f"{header}\n{prefix} helper();\n{body}\nend\n"
        "function helper()\nend\n"
    )
    assert call_sites(extract_source(tmp_path, source)) == []


def test_field_name_is_not_a_variable_binding(tmp_path):
    result = extract_source(tmp_path, """function caller()
 object.helper = 1;
 helper();
end
function helper()
end
""")
    assert call_sites(result) == [("caller", "helper", "L3")]


def test_ancestor_bindings_apply_but_sibling_bindings_do_not_leak(tmp_path):
    result = extract_source(tmp_path, """function main()
 helper = 1;
 function nested()
  helper();
 end
 function sibling()
  helper();
 end
end
function assigned()
 helper();
 helper = 1;
end
function independent()
 helper();
end
function clean()
 helper();
end
function helper()
end
""")
    assert call_sites(result) == [
        ("independent", "helper", "L15"),
        ("clean", "helper", "L18"),
    ]


def test_script_workspace_is_not_a_calling_scope(tmp_path):
    result = extract_source(tmp_path, """helper();
helper = 1;
function local()
 helper();
end
function helper()
end
""")
    assert result["nodes"][0]["metadata"]["matlab_file_kind"] == "script"
    assert call_sites(result) == [("local", "helper", "L4")]


@pytest.mark.parametrize("barrier", [
    "import pkg.helper",
    "run_script arg",
    "eval('x');",
    "evalc('x=1;');",
    "evalin('base', 'x');",
    "assignin('base', 'x', 1);",
    "load('data.mat');",
    "clear helper",
])
def test_workspace_barriers_suppress_the_entire_callable_scope(tmp_path, barrier):
    result = extract_source(tmp_path, f"""function caller()
 helper();
 {barrier}
 helper();
end
function helper()
end
""")
    assert call_sites(result) == []


def test_workspace_barrier_flows_to_nested_functions_only(tmp_path):
    result = extract_source(tmp_path, """function main()
 evalc('helper = [1 2];');
 function child()
  helper();
 end
end
function independent()
 helper();
end
function helper()
end
""")
    assert call_sites(result) == [("independent", "helper", "L8")]


def test_evalc_dynamic_binding_does_not_become_graph_call(tmp_path):
    path = tmp_path / "main.m"
    path.write_text("""function main()
 evalc('helper = [1 2];');
 helper(1);
end
function helper(x)
end
""")
    extraction = extract(
        [path], root=tmp_path, cache_root=tmp_path / "cache", parallel=False,
    )
    graph = build([extraction], dedup=False, root=tmp_path)
    file_node = next(node for node in extraction["nodes"]
                     if node["metadata"]["kind"] == "matlab_file")
    main = next(node["id"] for node in extraction["nodes"] if node["label"] == "main")
    helper = next(node["id"] for node in extraction["nodes"] if node["label"] == "helper")

    assert graph.edges[file_node["id"], main]["relation"] == "contains"
    assert graph.edges[file_node["id"], helper]["relation"] == "contains"
    assert not graph.has_edge(main, helper)


def test_unqualified_call_argument_inside_member_call_survives_build(tmp_path):
    path = tmp_path / "main.m"
    path.write_text(
        "function main(obj)\nobj.run(helper());\nend\nfunction helper()\nend\n"
    )
    extraction = extract(
        [path], root=tmp_path, cache_root=tmp_path / "cache", parallel=False,
    )
    assert call_sites(extraction) == [("main", "helper", "L2")]

    graph = build([extraction], dedup=False, root=tmp_path)
    main = next(node["id"] for node in extraction["nodes"] if node["label"] == "main")
    helper = next(node["id"] for node in extraction["nodes"] if node["label"] == "helper")
    assert graph.edges[main, helper]["relation"] == "calls"


def test_indexing_qualified_dynamic_and_handle_forms_are_not_calls(tmp_path):
    result = extract_source(tmp_path, """function caller()
 A = [1, 2];
 A(1);
 A{1};
 indexed(1) = 2;
 pkg.helper();
 obj.helper();
 feval('helper');
 callback = @helper;
 anonymous = @(x) helper(x);
 helper();
end
function A()
end
function indexed()
end
function helper()
end
""")
    assert call_sites(result) == [("caller", "helper", "L11")]

def test_call_inside_assignment_index_is_emitted(tmp_path):
    result = extract_source(tmp_path, """function main(a)
 a(idx()) = 42;
end
function i = idx()
 i = 1;
end
""")
    assert call_sites(result) == [("main", "idx", "L2")]


def test_parser_error_is_contained_to_its_callable_scope(tmp_path):
    result = extract_source(tmp_path, """function broken()
 helper();
 value = ;
end
function clean()
 helper();
end
function helper()
end
""")
    assert {node["label"] for node in definitions(result)} == {"broken", "clean", "helper"}
    assert call_sites(result) == [("clean", "helper", "L6")]


def test_file_paths_keep_same_named_definitions_distinct(tmp_path):
    source = "function main()\n helper();\nend\nfunction helper()\nend\n"
    left = extract_source(tmp_path, source, "left/main.m")
    right = extract_source(tmp_path, source, "right/main.m")
    left_ids = {node["id"] for node in definitions(left)}
    right_ids = {node["id"] for node in definitions(right)}
    assert left_ids.isdisjoint(right_ids)
    assert call_sites(left) == [("main", "helper", "L2")]
    assert call_sites(right) == [("main", "helper", "L2")]


def test_cell_indexing_is_never_a_call_even_without_a_local_binding(tmp_path):
    result = extract_source(tmp_path, """function caller()
 A{1};
end
function A()
end
""")
    assert call_sites(result) == []


def test_deep_binary_chain_does_not_crash_and_later_call_survives(tmp_path):
    chain = "x = " + " + ".join(["x"] + ["1"] * 1500)
    source = f"function main()\n{chain}\nhelper();\nend\nfunction helper()\nend\n"
    result = extract_source(tmp_path, source)
    assert call_sites(result) == [("main", "helper", "L3")]


def test_valid_method_of_malformed_class_is_file_contained_without_fabricated_owner(tmp_path):
    result = extract_source(tmp_path, """classdef < Base
 methods
  function m(obj)
  end
 end
end
""")
    assert [node["metadata"]["kind"] for node in definitions(result)] == ["matlab_method"]
    file_id = next(
        node["id"] for node in result["nodes"] if node["metadata"]["kind"] == "matlab_file"
    )
    method_id = definitions(result)[0]["id"]
    assert [
        (edge["relation"], edge["source"], edge["target"])
        for edge in result["edges"]
    ] == [("contains", file_id, method_id)]


def test_large_m_with_late_objc_marker_is_not_matlab(tmp_path):
    from graphify.extract import _SNIFF_BYTES, _get_extractor, extract_matlab, extract_objc

    padding = ("// padding\n" * ((_SNIFF_BYTES // 11) + 1)).encode()
    assert len(padding) > _SNIFF_BYTES
    path = tmp_path / "Foo.m"
    # Marker sits mid-file, past the 256 KiB head window and far from the tail,
    # so a head/tail sample cannot see it.
    path.write_bytes(
        padding + b'#import "Foo.h"\n@implementation Foo\n- (void)bar {}\n@end\n' + padding
    )
    assert _get_extractor(path) is extract_objc
    assert _get_extractor(path) is not extract_matlab


def test_m_marker_only_in_string_or_comment_stays_matlab(tmp_path):
    # Head window too: markers in a MATLAB string/comment are not ObjC code.
    from graphify.extract import _get_extractor, extract_matlab

    for name, source in (
        ("a.m", "s = '#import \"Foo.h\" @implementation Foo';\n"),
        ("b.m", "% #import @implementation Foo\nx = 1;\n"),
        ("c.m", "%{\n#import @implementation Foo\n%}\nx = 1;\n"),
    ):
        path = tmp_path / name
        path.write_text(source)
        assert _get_extractor(path) is extract_matlab, name


def test_m_function_handles_named_like_objc_directives_stay_matlab(tmp_path):
    # MATLAB handles to functions named interface/protocol/... are not ObjC
    # declarations: no identifier follows the @, or the name continues past it.
    from graphify.extract import _get_extractor, extract_matlab, extract_objc

    cases = (
        ("a.m", "f = @interface;\ny = f();\n"),
        ("b.m", "h = {@interface, @protocol, @implementation, @import};\n"),
        ("c.m", "g = @interface(1);\n"),
        ("d.m", "k = @interfaceFoo;\n"),
        ("e.m", "function y = solver(x)\n  f = @interface;\n  y = x + 1;\nend\n"),
        ("f.m", "f = @interface\nFoo();\n"),
        ("g.m", "f = @interface\nFoo = 1;\n"),
    )
    for name, source in cases:
        path = tmp_path / name
        path.write_text(source)
        assert _get_extractor(path) is extract_matlab, name
        assert _get_extractor(path) is not extract_objc, name

    # A genuine directive (identifier follower) still routes to ObjC.
    path = tmp_path / "Foo.m"
    path.write_text("@interface Foo : NSObject\n@end\n")
    assert _get_extractor(path) is extract_objc


def test_objc_directives_split_across_lines_are_objc(tmp_path):
    # `@interface\nFoo` is a declaration split across lines, not a MATLAB
    # handle: the identifier follower may sit after line breaks.
    from graphify.extract import _get_extractor, extract_matlab, extract_objc

    for name, source in (
        ("a.m", "@interface\nFoo\n@end\n@implementation\nFoo\n@end\n"),
        ("b.m", "@interface\r\nFoo\r\n@end\r\n"),
        ("c.m", "@implementation\n\nFoo\n@end\n"),
        ("d.m", "@interface\nFoo(Category)\n@end\n"),
        ("e.m", "@interface\nFoo (Category)\n@end\n"),
    ):
        path = tmp_path / name
        path.write_text(source)
        assert _get_extractor(path) is extract_objc, name
        assert _get_extractor(path) is not extract_matlab, name


def test_large_m_late_function_handle_stays_matlab(tmp_path):
    from graphify.extract import _SNIFF_BYTES, _get_extractor, extract_matlab

    padding = "% padding\n" * ((_SNIFF_BYTES // 10) + 1)
    path = tmp_path / "solver.m"
    path.write_text(
        "function y = solver(x)\n" + padding + "  f = @interface;\n  y = x + 1;\nend\n"
    )
    assert _get_extractor(path) is extract_matlab


def test_large_m_marker_only_in_late_string_stays_matlab(tmp_path):
    from graphify.extract import _SNIFF_BYTES, _get_extractor, extract_matlab

    padding = "% padding\n" * ((_SNIFF_BYTES // 10) + 1)
    path = tmp_path / "solver.m"
    path.write_text(
        "function y = solver(x)\n"
        + padding
        + "  s = '#import \"Foo.h\" @implementation Foo';\n"
        + "  t = 'don''t #import';\n"
        + '  u = "see @interface";\n'
        + "  y = x + 1;\nend\n"
    )
    assert _get_extractor(path) is extract_matlab


def test_large_m_marker_only_in_late_comment_stays_matlab(tmp_path):
    from graphify.extract import _SNIFF_BYTES, _get_extractor, extract_matlab

    padding = "% padding\n" * ((_SNIFF_BYTES // 10) + 1)
    path = tmp_path / "solver.m"
    path.write_text(
        "function y = solver(x)\n"
        + padding
        + "  % #import @implementation Foo\n"
        + "%{\n#import @interface Foo\n%}\n"
        + "  y = x + 1;\nend\n"
    )
    assert _get_extractor(path) is extract_matlab


def test_large_m_marker_split_across_chunk_boundary_is_objc(tmp_path):
    from graphify.extract import _SNIFF_BYTES, _get_extractor, extract_objc

    # Marker starts 3 bytes before the 256 KiB chunk boundary: #im|port...
    offset = _SNIFF_BYTES - 3
    filler = b"%" + b"a" * (offset - 2) + b"\n"
    assert len(filler) == offset
    path = tmp_path / "Foo.m"
    path.write_bytes(filler + b'#import "Foo.h"\n@implementation Foo\n@end\n')
    assert _get_extractor(path) is extract_objc


def test_large_genuine_matlab_m_stays_matlab(tmp_path):
    from graphify.extract import _get_extractor, extract_matlab

    padding = "% padding\n" * (300 * 1024 // 10 + 1)
    path = tmp_path / "solver.m"
    path.write_text(
        "function y = solver(x)\n" + padding + "  y = x + 1;\nend\n"
    )
    assert _get_extractor(path) is extract_matlab


def test_objc_modulo_before_marker_on_same_line_is_objc(tmp_path):
    from graphify.extract import _get_extractor, extract_matlab, extract_objc

    for name, source in (
        ("a.m", "int r = a % b; @implementation X\n@end\n"),
        ("b.m", "int r = a; r %= b; @implementation X\n@end\n"),
    ):
        path = tmp_path / name
        path.write_text(source)
        assert _get_extractor(path) is extract_objc, name
        assert _get_extractor(path) is not extract_matlab, name


def test_large_matlab_comment_marker_after_operand_stays_matlab(tmp_path):
    from graphify.extract import _SNIFF_BYTES, _get_extractor, extract_matlab

    padding = "% padding\n" * ((_SNIFF_BYTES // 10) + 1)
    path = tmp_path / "solver.m"
    path.write_text(
        "function y = solver(x)\n"
        + padding
        + "  y = x + 1 % @implementation in comment\n"
        + "  z = x + 2 % trailing words @implementation in comment\n"
        + "end\n"
    )
    assert _get_extractor(path) is extract_matlab


def test_large_m_command_form_string_marker_stays_matlab(tmp_path):
    from graphify.extract import _SNIFF_BYTES, _get_extractor, extract_matlab

    padding = "% padding\n" * ((_SNIFF_BYTES // 10) + 1)
    path = tmp_path / "solver.m"
    path.write_text(
        "function y = solver(x)\n"
        + padding
        + "  disp '#import <X>'\n"
        + "  disp '@implementation Foo'\n"
        + "  y = x + 1;\nend\n"
    )
    assert _get_extractor(path) is extract_matlab


def test_large_m_command_quote_at_chunk_boundary_stays_matlab(tmp_path):
    from graphify.extract import _OC_KEEP, _SNIFF_BYTES, _get_extractor, extract_matlab

    # The space before the quote is the last consumed byte of a chunk and
    # the quote is the first held-back byte: whitespace-before-quote state
    # must survive the chunk boundary.
    quote_at = _SNIFF_BYTES - _OC_KEEP
    disp_at = quote_at - 5
    filler = b"%" + b"a" * (disp_at - 2) + b"\n"
    assert len(filler) == disp_at
    path = tmp_path / "solver.m"
    path.write_bytes(filler + b"disp '#import <X>'\ny = x + 1;\nend\n")
    assert _get_extractor(path) is extract_matlab


def test_large_m_transpose_then_genuine_marker_is_objc(tmp_path):
    from graphify.extract import _SNIFF_BYTES, _get_extractor, extract_matlab, extract_objc

    padding = "% padding\n" * ((_SNIFF_BYTES // 10) + 1)
    path = tmp_path / "Foo.m"
    path.write_text(
        "function y = solver(x)\n"
        + padding
        + "  y = x'; % see notes\n"
        + "@implementation Foo\n- (void)bar {}\n@end\n"
    )
    assert _get_extractor(path) is extract_objc
    assert _get_extractor(path) is not extract_matlab


def test_objc_escaped_apostrophe_char_literal_before_marker_is_objc(tmp_path):
    from graphify.extract import _get_extractor, extract_matlab, extract_objc

    path = tmp_path / "Foo.m"
    path.write_bytes(b"char c = '\\'';\n@implementation Foo\n@end\n")
    assert _get_extractor(path) is extract_objc
    assert _get_extractor(path) is not extract_matlab


def test_large_matlab_doubled_quote_string_and_comment_marker_stays_matlab(tmp_path):
    from graphify.extract import _SNIFF_BYTES, _get_extractor, extract_matlab

    padding = "% padding\n" * ((_SNIFF_BYTES // 10) + 1)
    path = tmp_path / "solver.m"
    path.write_text(
        "function y = solver(x)\n"
        + padding
        + "  s = 'it''s fine';\n"
        + "  % @implementation Foo\n"
        + "  y = x + 1;\nend\n"
    )
    assert _get_extractor(path) is extract_matlab


@pytest.mark.parametrize(
    ("source", "is_objc"),
    [
        # Transpose (no space before '), then a marker in code on the line.
        ("x = a'; disp @implementation Foo\n@end\n", True),
        ("y = x' @implementation Foo\n@end\n", True),
        # Command-form strings after a transpose line stay MATLAB strings.
        ("x = a';\ndisp '@implementation Foo'\n", False),
        ("disp '#import <X>'\n", False),
    ],
)
def test_m_transpose_and_command_form_variants(tmp_path, source, is_objc):
    from graphify.extract import _get_extractor, extract_matlab, extract_objc

    path = tmp_path / "main.m"
    path.write_text(source)
    expected = extract_objc if is_objc else extract_matlab
    assert _get_extractor(path) is expected


def test_m_lone_cr_line_endings(tmp_path):
    from graphify.extract import _get_extractor, extract_matlab, extract_objc

    cases = (
        # Lone CR ends an ObjC // comment: the marker after it is code.
        ("cr_objc.m", b"// comment\r@implementation Foo\n@end\n", extract_objc),
        ("crlf_objc.m", b"// comment\r\n@implementation Foo\n@end\n", extract_objc),
        # Lone CR ends a MATLAB % comment, but the following command-form
        # string still hides its marker.
        ("cr_matlab.m", b"x = 1; % comment\rdisp '@implementation'\n", extract_matlab),
        ("crlf_matlab.m", b"x = 1; % comment\r\ndisp '@implementation'\n", extract_matlab),
    )
    for name, source, expected in cases:
        path = tmp_path / name
        path.write_bytes(source)
        assert _get_extractor(path) is expected, name


def test_m_lone_cr_at_chunk_boundary_is_objc(tmp_path):
    from graphify.extract import _OC_KEEP, _SNIFF_BYTES, _get_extractor, extract_objc

    # CR is the first held-back byte of the first chunk (position
    # _SNIFF_BYTES - _OC_KEEP): the line-comment state and the CR must
    # survive the re-scan of the pending tail on the next chunk.
    cr_at = _SNIFF_BYTES - _OC_KEEP
    filler = b"//" + b"a" * (cr_at - 2) + b"\r"
    assert len(filler) == cr_at + 1
    path = tmp_path / "Foo.m"
    path.write_bytes(filler + b"@implementation Foo\n@end\n")
    assert _get_extractor(path) is extract_objc


@pytest.mark.parametrize("bad_metadata", ["bad", ["bad"]])
def test_non_dict_metadata_does_not_crash_stub_rewiring(bad_metadata):
    from graphify.extract import _rewire_unique_stub_nodes

    nodes = [
        {"id": "ctx", "label": "Widget", "file_type": "code",
         "source_file": "ctx.m", "metadata": bad_metadata},
    ]
    _rewire_unique_stub_nodes(nodes, [])
    assert nodes[0]["id"] == "ctx"


def test_pinned_grammar_rejects_unicode_identifiers():
    # tree-sitter-matlab 1.3.1 tokenizes identifiers as ASCII only, so the
    # extractor can never emit a Unicode class/superclass name for the
    # resolver to match. Revisit the resolver contract if the pin changes.
    import tree_sitter_matlab
    from tree_sitter import Language, Parser

    parser = Parser(Language(tree_sitter_matlab.language()))
    for source in ("classdef Café\nend\n", "classdef Ω\nend\n", "x = Café;\n"):
        assert parser.parse(source.encode()).root_node.has_error
