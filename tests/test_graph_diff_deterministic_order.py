"""Regression tests for deterministic graph_diff ordering."""
from __future__ import annotations

import json
import os
import subprocess
import sys

import networkx as nx

from graphify.analyze import graph_diff


def test_graph_diff_sorts_node_changes_by_id() -> None:
    old = nx.Graph()
    new = nx.Graph()
    for node in ("zeta", "alpha", "gamma"):
        new.add_node(node, label=node)

    diff = graph_diff(old, new)

    assert [row["id"] for row in diff["new_nodes"]] == ["alpha", "gamma", "zeta"]


def test_graph_diff_node_order_does_not_depend_on_hash_seed() -> None:
    script = """
import json
import networkx as nx
from graphify.analyze import graph_diff
old, new = nx.Graph(), nx.Graph()
for node in (\"alpha\", \"beta\", \"gamma\", \"delta\", \"epsilon\", \"zeta\", \"eta\"):
    new.add_node(node, label=node)
print(json.dumps([row[\"id\"] for row in graph_diff(old, new)[\"new_nodes\"]]))
"""
    orders = set()
    for seed in ("1", "2", "3", "4", "5"):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        result = subprocess.run(
            [sys.executable, "-c", script], check=True, capture_output=True,
            text=True, env=env,
        )
        orders.add(result.stdout)

    assert len(orders) == 1
    assert json.loads(orders.pop()) == sorted(
        ("alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta")
    )
