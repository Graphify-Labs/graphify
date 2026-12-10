"""MATLAB provenance never enters shared/native name resolution candidates."""
from copy import deepcopy

import pytest

from graphify.extract import (
    _merge_swift_extensions,
    _resolve_cpp_member_calls,
    _resolve_objc_member_calls,
    _resolve_swift_member_calls,
    _rewire_unique_stub_nodes,
    extract,
)
from graphify.build import build_from_json, finalize_raw_graph_endpoints


def _node(nid, label, source_file, *, matlab=False, **flags):
    node = {
        "id": nid, "label": label, "source_file": source_file,
        "file_type": "code", "source_location": "L1", **flags,
    }
    if matlab:
        node["metadata"] = {"language": "matlab"}
    return node


@pytest.mark.parametrize("label", ["Widget", "helper()"])
@pytest.mark.parametrize("native_present", [False, True])
def test_stub_rewiring_excludes_matlab_before_uniqueness(label, native_present):
    nodes = [
        _node("caller", "caller()", "caller.cpp"),
        _node("stub", label.strip("()"), ""),
        _node("matlab", label, "symbol.m", matlab=True),
    ]
    if native_present:
        nodes.append(_node("native", label, "symbol.cpp"))
    edges = [{"source": "caller", "target": "stub", "relation": "references",
              "source_file": "caller.cpp"}]

    _rewire_unique_stub_nodes(nodes, edges)

    assert edges[0]["target"] == ("native" if native_present else "stub")
    assert any(n["id"] == "matlab" for n in nodes)


def test_stub_rewiring_preserves_matlab_source_edges():
    nodes = [
        _node("matlab", "caller()", "caller.m", matlab=True),
        _node("native", "Widget", "widget.cpp"),
        _node("stub", "Widget", ""),
        _node("caller", "caller()", "caller.cpp"),
    ]
    edges = [
        {"source": "matlab", "target": "stub", "relation": "references",
         "source_file": "caller.m"},
        {"source": "caller", "target": "stub", "relation": "references",
         "source_file": "caller.cpp"},
    ]
    matlab_edge = deepcopy(edges[0])

    _rewire_unique_stub_nodes(nodes, edges)

    assert edges[0] == matlab_edge
    assert edges[1]["target"] == "native"


@pytest.mark.parametrize("language,resolver,suffix", [
    ("cpp", _resolve_cpp_member_calls, ".cpp"),
    ("objc", _resolve_objc_member_calls, ".m"),
    ("swift", _resolve_swift_member_calls, ".swift"),
])
@pytest.mark.parametrize("native_present", [False, True])
def test_native_member_candidates_exclude_matlab(language, resolver, suffix, native_present):
    caller_file = "caller" + suffix
    nodes = [
        _node("caller", "caller()", caller_file),
        _node("matlab_class", "Widget", "Widget.m", matlab=True, _callable_class=True),
        _node("matlab_method", ".work()", "Widget.m", matlab=True, _callable=True),
    ]
    edges = [
        {"source": "matlab_file", "target": "matlab_class", "relation": "contains"},
        {"source": "matlab_class", "target": "matlab_method", "relation": "method"},
    ]
    if native_present:
        nodes.extend([
            _node("native_class", "Widget", "native" + suffix, _callable_class=True),
            _node("native_method", ".work()", "native" + suffix, _callable=True),
        ])
        edges.extend([
            {"source": "native_file", "target": "native_class", "relation": "contains"},
            {"source": "native_class", "target": "native_method", "relation": "method"},
        ])
    original_edges = deepcopy(edges)
    per_file = [{
        "raw_calls": [{"caller_nid": "caller", "callee": "work", "receiver": "Widget",
                       "is_member_call": True, "lang": language, "source_file": caller_file}],
        language + "_type_table": {"path": caller_file, "table": {}},
    }]

    resolver(per_file, nodes, edges)

    assert edges[:len(original_edges)] == original_edges
    calls = [e for e in edges if e.get("source") == "caller"]
    assert [(e["relation"], e["target"]) for e in calls] == (
        [("calls", "native_method")] if native_present else []
    )


@pytest.mark.parametrize("matlab_as_context", [False, True])
def test_java_member_call_ignores_matlab_type_candidate(tmp_path, matlab_as_context):
    services = tmp_path / "Services.java"
    services.write_text("class PaymentGateway { static void ping() {} }\n")
    checkout = tmp_path / "Checkout.java"
    checkout.write_text(
        "class Checkout { void run() { PaymentGateway.ping(); } }\n"
    )
    matlab = tmp_path / "PaymentGateway.m"
    matlab.write_text("classdef PaymentGateway\nend\n")

    context_nodes = []
    context_edges = []
    paths = [services, checkout, matlab]
    if matlab_as_context:
        matlab_result = extract(
            [matlab], root=tmp_path, cache_root=tmp_path, parallel=False
        )
        context_nodes = matlab_result["nodes"]
        context_edges = matlab_result["edges"]
        paths = [services, checkout]

    result = extract(
        paths,
        root=tmp_path,
        cache_root=tmp_path,
        parallel=False,
        resolution_context_nodes=context_nodes,
        resolution_context_edges=context_edges,
    )
    nodes = result["nodes"] + context_nodes

    run = next(
        node["id"] for node in nodes
        if node.get("label") == ".run()"
        and str(node.get("source_file", "")).endswith("Checkout.java")
    )
    ping = next(
        node["id"] for node in nodes
        if node.get("label") == ".ping()"
        and str(node.get("source_file", "")).endswith("Services.java")
    )
    assert any(
        node.get("label") == "PaymentGateway"
        and (node.get("metadata") or {}).get("language") == "matlab"
        for node in nodes
    )
    calls = {
        (edge.get("source"), edge.get("target"))
        for edge in result["edges"]
        if edge.get("relation") == "calls"
    }
    assert (run, ping) in calls


@pytest.mark.parametrize("native_present", [False, True])
def test_swift_extensions_do_not_merge_into_matlab(native_present):
    nodes = [
        _node("extension", "Widget", "extension.swift"),
        _node("matlab", "Widget", "Widget.m", matlab=True),
    ]
    edges = [{"source": "matlab_file", "target": "matlab", "relation": "contains"},
             {"source": "extension", "target": "method", "relation": "method"}]
    if native_present:
        nodes.append(_node("native", "Widget", "Widget.swift"))
        edges.append({"source": "native_file", "target": "native", "relation": "contains"})
    per_file = [{"swift_extensions": [{"nid": "extension", "label": "Widget"}]}]

    _merge_swift_extensions(per_file, nodes, edges)

    assert next(e for e in edges if e["relation"] == "method")["source"] == (
        "native" if native_present else "extension"
    )
    assert any(n["id"] == "matlab" for n in nodes)


@pytest.mark.parametrize("native_location", ["absent", "fresh", "unchanged"])
@pytest.mark.parametrize("suffix,caller_body,native_body,matlab_label", [
    (".c", "void caller() { helper(); }", "void helper() {}", "helper()"),
    (".php", "<?php function caller() { helper(); }",
     "<?php function Helper() {}", "helper()"),
])
def test_direct_calls_ignore_matlab_context_before_selection(
    tmp_path, native_location, suffix, caller_body, native_body, matlab_label,
):
    caller = tmp_path / ("caller" + suffix)
    caller.write_text(caller_body)
    paths = [caller]
    context = [_node("matlab", matlab_label, "helper.m", matlab=True, _callable=True)]
    context_edges = []
    if native_location != "absent":
        native = tmp_path / ("native" + suffix)
        native.write_text(native_body)
        if native_location == "fresh":
            paths.append(native)
        else:
            unchanged = extract([native], root=tmp_path, cache_root=tmp_path, parallel=False)
            context.extend(unchanged["nodes"])
            context_edges.extend(unchanged["edges"])
    original_context = deepcopy(context)

    result = extract(paths, root=tmp_path, cache_root=tmp_path, parallel=False,
                     resolution_context_nodes=context, resolution_context_edges=context_edges)

    labels = {n["id"]: n["label"] for n in result["nodes"] + context}
    calls = [e for e in result["edges"] if e["relation"] == "calls"
             and labels.get(e["source"]) == "caller()"]
    assert all(e["target"] != "matlab" for e in calls)
    assert [labels[e["target"]] for e in calls] == (
        [] if native_location == "absent" else ["Helper()" if suffix == ".php" else "helper()"]
    )
    assert context == original_context
    assert not any(n["id"] == "matlab" for n in result["nodes"])


@pytest.mark.parametrize("native_location", ["absent", "fresh", "unchanged"])
def test_indirect_calls_ignore_matlab_callable_before_selection(tmp_path, native_location):
    caller = tmp_path / "caller.py"
    caller.write_text("def schedule(pool):\n    pool.submit(helper)\n")
    paths = [caller]
    context = [_node("matlab", "helper()", "helper.m", matlab=True, _callable=True)]
    context_edges = []
    if native_location != "absent":
        native = tmp_path / "helper.py"
        native.write_text("def helper(value):\n    return value\n")
        if native_location == "fresh":
            paths.append(native)
        else:
            unchanged = extract([native], root=tmp_path, cache_root=tmp_path, parallel=False)
            context.extend(unchanged["nodes"])
            context_edges.extend(unchanged["edges"])

    result = extract(
        paths, root=tmp_path, cache_root=tmp_path, parallel=False,
        resolution_context_nodes=context, resolution_context_edges=context_edges,
    )
    labels = {n["id"]: n["label"] for n in result["nodes"] + context}
    calls = [e for e in result["edges"] if e["relation"] == "indirect_call"
             and labels.get(e["source"]) == "schedule()"]

    assert [labels[e["target"]] for e in calls] == (
        [] if native_location == "absent" else ["helper()"]
    )
    assert not any(e["target"] == "matlab" for e in calls)


def _toolkit_case(source_matlab=False, target="matlab"):
    caller = _node("caller", "Caller.m", "Caller.m", matlab=source_matlab)
    if target == "matlab":
        target_node = _node("matlab_toolkit_m", "ToolKit.m", "matlab/ToolKit.m",
                            matlab=True)
    else:
        target_node = _node("toolkit_toolkit_h", "ToolKit.h", "ToolKit/ToolKit.h")
    nodes = [
        caller,
        target_node,
        _node("matlab_toolkit_fn", "ToolKit()", "matlab/ToolKit.m", matlab=True),
    ]
    edge = {"source": "caller", "target": "toolkit", "relation": "imports",
            "source_file": "Caller.m", "confidence": "EXTRACTED",
            "confidence_score": 1.0, "weight": 1.0}
    return nodes, edge


def test_native_import_not_alias_bound_to_matlab_file_clustered():
    nodes, edge = _toolkit_case()
    G = build_from_json({"nodes": nodes, "edges": [edge]})
    assert G.has_edge("caller", "toolkit")
    assert not G.has_edge("caller", "matlab_toolkit_m")


def test_native_import_not_alias_bound_to_matlab_file_raw():
    nodes, edge = _toolkit_case()
    data = {"nodes": nodes, "edges": [edge]}
    finalize_raw_graph_endpoints(data)
    assert data["edges"][0]["target"] == "toolkit"
    assert "toolkit" in {n["id"] for n in data["nodes"]}
    assert "matlab_toolkit_m" in {n["id"] for n in data["nodes"]}


@pytest.mark.parametrize("writer", ["clustered", "raw"])
def test_native_import_still_alias_bound_to_native_header(writer):
    nodes, edge = _toolkit_case(target="native")
    if writer == "clustered":
        G = build_from_json({"nodes": nodes, "edges": [edge]})
        assert G.has_edge("caller", "toolkit_toolkit_h")
    else:
        data = {"nodes": nodes, "edges": [edge]}
        finalize_raw_graph_endpoints(data)
        assert data["edges"][0]["target"] == "toolkit_toolkit_h"


@pytest.mark.parametrize("writer", ["clustered", "raw"])
def test_matlab_import_still_alias_bound_to_matlab_file(writer):
    nodes, edge = _toolkit_case(source_matlab=True)
    if writer == "clustered":
        G = build_from_json({"nodes": nodes, "edges": [edge]})
        assert G.has_edge("caller", "matlab_toolkit_m")
    else:
        data = {"nodes": nodes, "edges": [edge]}
        finalize_raw_graph_endpoints(data)
        assert data["edges"][0]["target"] == "matlab_toolkit_m"

def _alias_source_case(source_matlab=False, target_matlab=True):
    if source_matlab:
        source_node = _node("matlab_caller_m", "Caller.m", "matlab/Caller.m", matlab=True)
    else:
        source_node = _node("native_caller_h", "Caller.h", "native/Caller.h")
    if target_matlab:
        target_node = _node("matlab_toolkit_m", "ToolKit.m", "matlab/ToolKit.m", matlab=True)
    else:
        target_node = _node("toolkit_toolkit_h", "ToolKit.h", "ToolKit/ToolKit.h")
    edge = {"source": "caller", "target": "toolkit", "relation": "imports",
            "source_file": source_node["source_file"], "confidence": "EXTRACTED",
            "confidence_score": 1.0, "weight": 1.0}
    return [source_node, target_node], edge


@pytest.mark.parametrize("source_matlab,target_matlab", [(False, True), (True, False)])
def test_alias_source_matlab_mismatch_not_bound_raw(source_matlab, target_matlab):
    nodes, edge = _alias_source_case(source_matlab, target_matlab)
    data = {"nodes": nodes, "edges": [edge]}
    finalize_raw_graph_endpoints(data)
    assert data["edges"][0]["source"] == nodes[0]["id"]
    assert data["edges"][0]["target"] == "toolkit"
    assert "toolkit" in {n["id"] for n in data["nodes"]}


@pytest.mark.parametrize("source_matlab,target_matlab", [(False, True), (True, False)])
def test_alias_source_matlab_mismatch_not_bound_clustered(source_matlab, target_matlab):
    nodes, edge = _alias_source_case(source_matlab, target_matlab)
    G = build_from_json({"nodes": nodes, "edges": [edge]})
    assert "toolkit" in G.nodes
    assert not G.has_edge(nodes[0]["id"], nodes[1]["id"])
    if not source_matlab:
        assert G.has_edge(nodes[0]["id"], "toolkit")


@pytest.mark.parametrize("writer", ["clustered", "raw"])
@pytest.mark.parametrize("source_matlab", [False, True])
def test_alias_source_same_language_still_resolves(writer, source_matlab):
    nodes, edge = _alias_source_case(source_matlab, source_matlab)
    if writer == "clustered":
        G = build_from_json({"nodes": nodes, "edges": [edge]})
        assert G.has_edge(nodes[0]["id"], nodes[1]["id"])
    else:
        data = {"nodes": nodes, "edges": [edge]}
        finalize_raw_graph_endpoints(data)
        assert data["edges"][0]["source"] == nodes[0]["id"]
        assert data["edges"][0]["target"] == nodes[1]["id"]


def _alias_source_declared_target_case(source_matlab, target_matlab):
    # Both files share the .m extension, so only MATLAB provenance separates
    # them; the extension-family check cannot reject a cross-family bind.
    source_node = _node(
        "matlab_caller_m" if source_matlab else "objc_caller_m",
        "Caller.m", "matlab/Caller.m" if source_matlab else "native/Caller.m",
        matlab=source_matlab,
    )
    target_node = _node(
        "matlab_toolkit_m" if target_matlab else "objc_toolkit_m",
        "ToolKit.m", "matlab/ToolKit.m" if target_matlab else "native/ToolKit.m",
        matlab=target_matlab,
    )
    edge = {"source": "caller", "target": target_node["id"], "relation": "imports",
            "source_file": source_node["source_file"], "confidence": "EXTRACTED",
            "confidence_score": 1.0, "weight": 1.0}
    return [source_node, target_node], edge


@pytest.mark.parametrize("writer", ["clustered", "raw"])
@pytest.mark.parametrize("source_matlab,target_matlab", [(False, True), (True, False)])
def test_alias_source_not_bound_to_declared_cross_matlab_target(writer, source_matlab, target_matlab):
    nodes, edge = _alias_source_declared_target_case(source_matlab, target_matlab)
    if writer == "clustered":
        G = build_from_json({"nodes": nodes, "edges": [edge]})
        assert not G.has_edge(nodes[0]["id"], nodes[1]["id"])
    else:
        data = {"nodes": nodes, "edges": [edge]}
        finalize_raw_graph_endpoints(data)
        assert not any(
            e.get("source") == nodes[0]["id"] and e.get("target") == nodes[1]["id"]
            for e in data["edges"] if isinstance(e, dict)
        )


@pytest.mark.parametrize("writer", ["clustered", "raw"])
@pytest.mark.parametrize("matlab", [False, True])
def test_alias_source_still_bound_to_declared_same_matlab_target(writer, matlab):
    nodes, edge = _alias_source_declared_target_case(matlab, matlab)
    if writer == "clustered":
        G = build_from_json({"nodes": nodes, "edges": [edge]})
        assert G.has_edge(nodes[0]["id"], nodes[1]["id"])
    else:
        data = {"nodes": nodes, "edges": [edge]}
        finalize_raw_graph_endpoints(data)
        assert data["edges"][0]["source"] == nodes[0]["id"]
        assert data["edges"][0]["target"] == nodes[1]["id"]
