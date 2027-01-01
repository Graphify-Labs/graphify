"""Repeated calls on a known Ruby receiver retain all distinct source lines."""

from pathlib import Path

import pytest

from graphify.build import build_from_json, edge_lines
from graphify.extract import _redirect_construction_calls_to_constructors, extract, extract_ruby
from graphify.ruby_resolution import resolve_ruby_member_calls


def test_ruby_constructor_and_method_call_lines(tmp_path: Path):
    path = tmp_path / "demo.rb"
    path.write_text(
        "class Service\n"
        "  def initialize(v)\n    @v = v\n  end\n"
        "  def post(v)\n    v\n  end\n"
        "end\n"
        "def run\n"
        "  s = Service.new(1)\n"
        "  s.post(1)\n"
        "  s.post(2); s.post(3)\n"
        "  t = Service.new(2)\n"
        "end\n",
        encoding="utf-8",
    )
    for _ in range(2):
        raw = extract([path], root=tmp_path, cache_root=tmp_path / "out", parallel=False)
        graph = build_from_json(raw, directed=True, root=tmp_path)
        calls = {
            graph.nodes[v]["label"]: edge_lines(edge)
            for u, v, edge in graph.edges(data=True)
            if graph.nodes[u]["label"] == "run()" and edge["relation"] == "calls"
        }
        assert calls == {".initialize()": [10, 13], ".post()": [11, 12]}
        # Two calls on line 12 are one site at the graph's line granularity.
        assert sum(e["relation"] == "calls" for e in raw["edges"]) == 4


@pytest.mark.parametrize("has_file", [True, False])
def test_unlocated_ruby_calls_survive_without_multiplying_on_replay(has_file: bool):
    nodes = [
        {"id": "run", "label": "run()", "source_file": "demo.rb"},
        {"id": "service", "label": "Service", "source_file": "demo.rb"},
        {"id": "post", "label": ".post()", "source_file": "demo.rb"},
    ]
    edges = [{"source": "service", "target": "post", "relation": "method"}]
    call = {
        "caller_nid": "run",
        "callee": "post",
        "receiver_type": "Service",
        "is_member_call": True,
    }
    if has_file:
        call["source_file"] = "demo.rb"
    foreign = dict(call, source_file="other.py")
    records = [{"raw_calls": [call, dict(call), foreign]}]

    for _ in range(2):
        resolve_ruby_member_calls(records, nodes, edges)
        posts = [e for e in edges if e["relation"] == "calls"]
        assert [e["target"] for e in posts] == ["post", "post"]
        assert all(e["source_file"] == "demo.rb" and e["source_location"] is None for e in posts)
    assert ("source_file" in call) == has_file


def test_ruby_same_site_preserves_constructor_and_call_contexts(tmp_path: Path):
    path = tmp_path / "service.rb"
    path.write_text(
        "class Service\nend\n"
        "def run\n  Service.new; Service.lookup; Service.lookup\nend\n",
        encoding="utf-8",
    )
    result = extract_ruby(path)
    edges = result["edges"]
    service_id = next(n["id"] for n in result["nodes"] if n["label"] == "Service")
    for _ in range(2):
        resolve_ruby_member_calls([result], result["nodes"], edges)
        calls = [e for e in edges if e["relation"] == "calls"]
        assert {(e["target"], e["source_location"]) for e in calls} == {(service_id, "L4")}
        assert sorted(e["context"] for e in calls) == ["call", "constructor"]


@pytest.mark.parametrize("located", [False, True])
def test_ruby_redirect_keeps_distinct_evidence(tmp_path: Path, located: bool):
    path = tmp_path / "demo.rb"
    path.write_text(
        "class Service\n  def initialize\n  end\nend\n"
        "def run\n  Service.new\n  Service.new\nend\n",
        encoding="utf-8",
    )
    result = extract_ruby(path)
    nodes, edges = result["nodes"], result["edges"]
    init = next(n["id"] for n in nodes if n["label"] == ".initialize()")
    if located:
        # A call to the method already exists at the first construction site.
        first = result["raw_calls"][0]
        edges.append({
            "source": first["caller_nid"], "target": init, "relation": "calls",
            "context": "call", "source_file": first["source_file"],
            "source_location": first["source_location"],
        })
    else:
        for call in result["raw_calls"]:
            call.pop("source_location", None)
    resolve_ruby_member_calls([result], nodes, edges)
    _redirect_construction_calls_to_constructors(nodes, edges)
    calls = [e for e in edges if e["relation"] == "calls"]
    assert {e["target"] for e in calls} == {init}
    expected = ["call"] if located else []
    assert [e["context"] for e in calls] == expected + ["constructor", "constructor"]


def test_nested_module_can_be_both_contained_and_included(tmp_path: Path):
    path = tmp_path / "service.rb"
    path.write_text(
        "class Service\n  module Logging\n  end\n"
        "  include Logging\n  include Logging\nend\n",
        encoding="utf-8",
    )
    result = extract([path], root=tmp_path, cache_root=tmp_path / "out", parallel=False)
    labels = {node["id"]: node["label"] for node in result["nodes"]}
    relations = [
        edge["relation"] for edge in result["edges"]
        if labels[edge["source"]] == "Service" and labels[edge["target"]] == "Service::Logging"
    ]
    assert sorted(relations) == ["contains", "mixes_in"]
