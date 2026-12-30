"""Regression coverage for qualified Blood type dispatch (`std.a.Cart.new()`)."""

from __future__ import annotations

from graphify.blood_dispatch import resolve_blood_dispatch_calls


def _base_graph() -> tuple[list[dict], list[dict]]:
    nodes = [
        {"id": "ns_a", "label": "std.a", "source_file": "a.blood"},
        {"id": "a_cart", "label": "Cart", "source_file": "a.blood"},
        {"id": "a_cart_new", "label": ".new()", "source_file": "a.blood"},
        {"id": "ns_b", "label": "std.b", "source_file": "b.blood"},
        {"id": "b_cart", "label": "Cart", "source_file": "b.blood"},
        {"id": "b_cart_new", "label": ".new()", "source_file": "b.blood"},
        {"id": "main_caller", "label": "main()", "source_file": "main.blood"},
        {"id": "b_caller", "label": "helper()", "source_file": "b.blood"},
    ]
    edges = [
        {"source": "ns_a", "target": "a_cart", "relation": "contains"},
        {"source": "a_cart", "target": "a_cart_new", "relation": "method"},
        {"source": "ns_b", "target": "b_cart", "relation": "contains"},
        {"source": "b_cart", "target": "b_cart_new", "relation": "method"},
    ]
    return nodes, edges


def test_qualified_blood_type_call_uses_leading_namespace() -> None:
    nodes, edges = _base_graph()
    per_file = [{
        "raw_calls": [
            {
                "is_member_call": True,
                "blood_path": ["std", "a", "Cart", "new"],
                "callee": "new",
                "caller_nid": "main_caller",
                "source_file": "main.blood",
                "source_location": "L2",
            },
            {
                "is_member_call": True,
                "blood_path": ["std", "a", "Cart", "new"],
                "callee": "new",
                "caller_nid": "b_caller",
                "source_file": "b.blood",
                "source_location": "L5",
            },
        ]
    }]
    resolve_blood_dispatch_calls(per_file, nodes, edges)
    calls = {(e["source"], e["target"]) for e in edges if e["relation"] == "calls"}
    assert ("main_caller", "a_cart_new") in calls
    assert ("b_caller", "a_cart_new") in calls
    assert ("b_caller", "b_cart_new") not in calls


def test_qualified_blood_type_call_missing_namespace_fails_closed() -> None:
    nodes, edges = _base_graph()
    per_file = [{
        "raw_calls": [{
            "is_member_call": True,
            "blood_path": ["std", "missing", "Cart", "new"],
            "callee": "new",
            "caller_nid": "b_caller",
            "source_file": "b.blood",
            "source_location": "L7",
        }]
    }]
    resolve_blood_dispatch_calls(per_file, nodes, edges)
    calls = {(e["source"], e["target"]) for e in edges if e["relation"] == "calls"}
    assert calls == set()


def test_unqualified_blood_type_call_prefers_caller_file() -> None:
    nodes, edges = _base_graph()
    per_file = [{
        "raw_calls": [{
            "is_member_call": True,
            "blood_path": ["Cart", "new"],
            "callee": "new",
            "caller_nid": "b_caller",
            "source_file": "b.blood",
            "source_location": "L9",
        }]
    }]
    resolve_blood_dispatch_calls(per_file, nodes, edges)
    calls = {(e["source"], e["target"]) for e in edges if e["relation"] == "calls"}
    assert calls == {("b_caller", "b_cart_new")}
