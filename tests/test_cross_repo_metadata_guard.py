"""A malformed `metadata` on a declaration must not abort the cross-repo pass."""
from __future__ import annotations

import networkx as nx
import pytest

from graphify.cross_repo_calls import CROSS_REPO_CALL_MARKER, link_cross_repo_member_calls
from graphify.cross_repo_types import link_shared_type_declarations


@pytest.mark.parametrize("bad_metadata", ["bad", ["bad"]])
def test_non_dict_metadata_on_a_declaration_does_not_abort_the_pass(bad_metadata):
    G = nx.Graph()
    G.add_node(
        "a::app_run",
        label=".run()", source_file="src/App.java", repo="a",
        metadata={"unresolved_calls": [
            {"callee": "greet", "receiver_type": "Greeter", "lang": "java", "line": "L10"},
        ]},
    )
    # The malformed declaration is inserted first, so indexing reaches it
    # before the valid one.
    G.add_node(
        "b::odd", label="OddType", source_file="src/Odd.java", repo="b",
        _callable_class=True, _callable=True, metadata=bad_metadata,
    )
    G.add_node(
        "b::greeter", label="Greeter", source_file="src/Greeter.java", repo="b",
        _callable_class=True, _callable=True,
    )
    G.add_node(
        "b::greeter_greet", label=".greet()", source_file="src/Greeter.java",
        repo="b", _callable=True,
    )
    G.add_edge("b::greeter", "b::greeter_greet", relation="method")

    assert link_cross_repo_member_calls(G) == 1
    added = {(data.get("_src"), data.get("_tgt"))
             for _, _, data in G.edges(data=True) if data.get(CROSS_REPO_CALL_MARKER)}
    assert added == {("a::app_run", "b::greeter_greet")}

@pytest.mark.parametrize("bad_metadata", ["bad", ["bad"]])
def test_non_dict_metadata_on_a_shared_type_declaration_does_not_abort_the_pass(bad_metadata):
    G = nx.Graph()
    # The malformed declaration is inserted first, so the pass reaches it
    # before the valid ones. Non-dict metadata reads as {}: empty namespace,
    # so the node is skipped without raising.
    G.add_node(
        "b::odd", label="OddType", source_file="src/Odd.cs", repo="b",
        _callable_class=True, metadata=bad_metadata,
    )
    G.add_node(
        "a::evt", label="OrderPlaced", source_file="src/OrderPlaced.cs", repo="a",
        _callable_class=True,
        metadata={"namespace": "Svc.Events", "language": "csharp"},
    )
    G.add_node(
        "b::evt", label="OrderPlaced", source_file="src/OrderPlaced.cs", repo="b",
        _callable_class=True,
        metadata={"namespace": "Svc.Events", "language": "csharp"},
    )
    # Valid MATLAB dict metadata is still skipped, so it adds no edges.
    G.add_node(
        "m::evt", label="OrderPlaced", source_file="src/OrderPlaced.m", repo="m",
        _callable_class=True,
        metadata={"namespace": "Svc.Events", "language": "matlab"},
    )

    assert link_shared_type_declarations(G) == 1
    edges = {(u, v) for u, v in G.edges if G[u][v].get("relation") == "same_type_as"}
    assert {frozenset(edge) for edge in edges} == {frozenset(("a::evt", "b::evt"))}
