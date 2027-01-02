"""A C# overload can change ID without changing the call site (#6512)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import graphify.extract as extractor
from graphify.affected import affected_nodes, load_graph
from graphify.paths import GRAPHIFY_OUT
from graphify.watch import _rebuild_code

_ONE = "public static int Quote(int units) => units;"
_TWO = "public static int Quote(int units, int premium) => units + premium;"
_OPTIONAL = "public static int Quote(int units, int premium = 0) => units + premium;"
_TEXT = "public static int Quote(string s) => s.Length;"
_INVOICE = """namespace Demo {
    public class Invoice {
        public int Total() => Pricing.Quote(4);
        public int Extra() => Pricing.Quote(4, 7);
    }
}
"""


def _provider(methods):
    return "namespace Demo { public static class Pricing {\n" + "\n".join(methods) + "\n} }\n"


def _graph(root: Path) -> dict:
    return json.loads((root / GRAPHIFY_OUT / "graph.json").read_text(encoding="utf-8"))


def _calls(graph: dict):
    return {
        (e["source"], e["target"], e["source_file"], e["source_location"], e["confidence"])
        for e in graph["links"]
        if e["relation"] == "calls"
    }


@pytest.fixture
def batches(monkeypatch):
    batches = []
    original = extractor.extract

    def observe(paths, **kwargs):
        batches.append([Path(p).name for p in paths])
        return original(paths, **kwargs)

    monkeypatch.setattr(extractor, "extract", observe)
    return batches


@pytest.mark.parametrize("no_cluster", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
def test_reordered_overloads_match_clean_build(tmp_path, batches, no_cluster, reverse):
    inc, clean = tmp_path / "inc", tmp_path / "clean"
    order = [_TWO, _ONE] if reverse else [_ONE, _TWO]
    for root in (inc, clean):
        root.mkdir()
        (root / "Invoice.cs").write_text(_INVOICE, encoding="utf-8")
        (root / "Pricing.cs").write_text(_provider(order), encoding="utf-8")
    assert _rebuild_code(inc, no_cluster=no_cluster, acquire_lock=False)
    for root in (inc, clean):
        (root / "Pricing.cs").write_text(_provider(order[::-1]), encoding="utf-8")
    assert _rebuild_code(clean, no_cluster=no_cluster, acquire_lock=False)
    expected = _calls(_graph(clean))
    assert len(expected) == 2

    batches.clear()
    assert _rebuild_code(inc, incremental=True, no_cluster=no_cluster, acquire_lock=False)
    assert _calls(_graph(inc)) == expected
    assert batches == [["Pricing.cs"]]

    graph = load_graph(inc / GRAPHIFY_OUT / "graph.json")
    for caller, callee, *_ in expected:
        assert {h.node_id for h in affected_nodes(graph, callee, depth=1)} == {caller}


@pytest.mark.parametrize(
    "before, after",
    [
        ([_ONE], [_TWO, _ONE]),
        ([_TWO, _ONE], [_ONE]),
        ([_ONE, _OPTIONAL], [_OPTIONAL, _ONE]),
        ([_ONE, _TEXT], [_TEXT, _ONE]),
    ],
)
def test_recheck_calls_when_signatures_change_or_overlap(tmp_path, batches, before, after):
    inc, clean = tmp_path / "inc", tmp_path / "clean"
    for root in (inc, clean):
        root.mkdir()
        (root / "Invoice.cs").write_text(
            "public class Invoice { public int Total() => Demo.Pricing.Quote(4); }",
            encoding="utf-8",
        )
        (root / "Pricing.cs").write_text(_provider(after), encoding="utf-8")
    path = inc / "Pricing.cs"
    path.write_text(_provider(before), encoding="utf-8")
    assert _rebuild_code(inc, no_cluster=True, acquire_lock=False)
    path.write_text(_provider(after), encoding="utf-8")
    assert _rebuild_code(clean, no_cluster=True, acquire_lock=False)
    expected = _calls(_graph(clean))
    assert len(expected) == 1

    batches.clear()
    assert _rebuild_code(inc, changed_paths=[path], no_cluster=True, acquire_lock=False)
    assert _calls(_graph(inc)) == expected
    assert "Invoice.cs" in batches[-1]


def test_reorder_is_scoped_to_owner_and_ast_calls():
    from graphify.watch import _csharp_overload_targets

    def group(owner, arg_counts):
        return [
            {
                "id": owner + "_quote" + suffix,
                "label": ".Quote()",
                "source_file": "Prices.cs",
                "_origin": "ast",
                "metadata": {"signature": ",".join(["int"] * n), "arity": n},
            }
            for suffix, n in arg_counts
        ]

    def snapshot(first):
        nodes = first + group("Other", [("", 1), ("_two", 2)])
        methods = [
            {
                "source": n["id"].split("_")[0],
                "target": n["id"],
                "relation": "method",
                "_origin": "ast",
            }
            for n in nodes
        ]
        return {"nodes": nodes, "edges": methods}

    old = snapshot(group("Pricing", [("", 1), ("_two", 2)]))
    new = snapshot(group("Pricing", [("", 2), ("_one", 1)]))
    assert _csharp_overload_targets(old, new) == {
        "Pricing_quote": "Pricing_quote_one",
        "Pricing_quote_two": "Pricing_quote",
    }
    old["edges"].append(
        {
            "relation": "calls",
            "target": "Pricing_quote",
            "source_file": "Client.cs",
            "reverse_call": True,
            "_origin": "semantic",
        }
    )
    assert _csharp_overload_targets(old, new) is not None
    old["edges"][-1]["_origin"] = "ast"
    assert _csharp_overload_targets(old, new) is None
