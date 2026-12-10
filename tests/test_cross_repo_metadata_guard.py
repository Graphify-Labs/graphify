"""A malformed `metadata` on a declaration must not abort the cross-repo pass."""
from __future__ import annotations

import networkx as nx
import pytest

from graphify.cross_repo_calls import CROSS_REPO_CALL_MARKER, link_cross_repo_member_calls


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
