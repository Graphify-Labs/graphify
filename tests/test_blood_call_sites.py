"""Distinct qualified Blood calls must retain their own evidence."""

from pathlib import Path

import pytest

from graphify.blood_dispatch import resolve_blood_dispatch_calls
from graphify.build import build_from_json, edge_lines
from graphify.extract import extract


def test_qualified_call_lines(tmp_path: Path):
    pytest.importorskip("tree_sitter_blood")
    path = tmp_path / "shop.blood"
    path.write_text(
        "namespace shop\n"
        "struct Cart { total: u64 }\n"
        "fn Cart.new(n: u64) -> Cart { Cart { total: n } }\n"
        "fn by_key(x: u64) -> u64 { x }\n"
        "fn run() -> u64 {\n"
        "  let a = Cart.new(2)\n"
        "  let b = Cart.new(3)\n"
        "  let c = shop.by_key(5)\n"
        "  let d = shop.by_key(7)\n"
        "  d\n}\n", encoding="utf-8",
    )
    result = extract([path], root=tmp_path, cache_root=tmp_path / "out", parallel=False)
    graph = build_from_json(result, root=tmp_path, directed=True)
    calls = {
        graph.nodes[v]["label"]: edge_lines(data)
        for u, v, data in graph.edges(data=True)
        if graph.nodes[u]["label"] == "run()" and data["relation"] == "calls"
    }
    assert calls == {".new()": [6, 7], "by_key()": [8, 9]}


def test_dispatch_is_idempotent_and_preserves_existing_site():
    nodes = [{"id": i, "label": label, "source_file": "shop.blood"}
             for i, label in [("cart", "Cart"), ("new", ".new()"), ("run", "run()")]]
    edges = [
        {"source": "cart", "target": "new", "relation": "method"},
        {"source": "run", "target": "new", "relation": "calls", "confidence": "EXTRACTED",
         "source_file": "shop.blood", "source_location": "L1"},
    ]
    per_file = [{"raw_calls": [
        {"caller_nid": "run", "is_member_call": True, "blood_path": ["Cart", "new"],
         "callee": "new", "source_file": "shop.blood", "source_location": line}
        for line in ["L1", "L2", "L2"]
    ]}]
    for _ in range(2):
        resolve_blood_dispatch_calls(per_file, nodes, edges)
    assert [(e["source_location"], e["confidence"]) for e in edges if e["relation"] == "calls"] == [
        ("L1", "EXTRACTED"), ("L2", "INFERRED"),
    ]
