import networkx as nx

from graphify.onboard import walkthrough


def test_dependency_order_and_evidence_are_stable():
    edges = [
        ("handler", "store", "calls", "INFERRED"),
        ("handler", "db", "imports", "EXTRACTED"),
        ("main", "handler", "calls", "EXTRACTED"),
        ("job", "db", "uses", "INFERRED"),
    ]
    groups = {0: ["store", "db"], 1: ["handler"], 2: ["main"], 3: ["job"], 4: ["other"]}

    def render(rows):
        graph = nx.MultiDiGraph()
        graph.add_node("other")
        for a, b, relation, confidence in rows:
            graph.add_edge(a, b, relation=relation, confidence=confidence)
        return walkthrough(graph, groups, {0: "Storage"}, {0: 0.75})

    text = render(edges)
    assert text == render(reversed(edges))
    assert text.count("## ") == 5
    assert text.index("Community 2") < text.index("Community 1") < text.index("Storage")
    assert text.index("Community 3") < text.index("Storage") < text.index("Community 4")
    assert "imports `db`" in text and "[EXTRACTED]" in text
    assert "[INFERRED]" in text and "cohesion 0.75" in text
    assert "No cross-community dependency" in text


def test_cycles_follow_real_edges_without_repeating_communities():
    graph = nx.DiGraph()
    for a, b in [("b", "a"), ("a", "b"), ("c", "b"), ("d", "e"), ("e", "d")]:
        graph.add_edge(a, b, relation="calls")
    text = walkthrough(graph, {i: [n] for i, n in enumerate("abcde")}, {}, {})
    assert text.count("## ") == 5
    assert text.index("Community 2") < text.index("Community 1") < text.index("Community 0")
    assert "Within the cycle" in text and "one possible start" in text
    assert "[UNKNOWN]" in text and "EXTRACTED" not in text


def test_entry_prefers_a_local_call_over_an_external_import():
    graph = nx.DiGraph()
    graph.add_node("main", label="run()", source_file="main.py")
    graph.add_node("worker", source_file="worker.py")
    graph.add_edge("main", "abc", relation="imports", confidence="EXTRACTED")
    graph.add_edge("main", "worker", relation="calls", confidence="EXTRACTED")
    text = walkthrough(graph, {1: ["main"], 2: ["abc", "worker"]}, {}, {})
    assert "Community 1 — run" in text
    assert "calls `worker`" in text
    assert "1 node\n" in text


def test_cycle_start_stays_inside_cycle_even_when_exit_ranks_higher():
    graph = nx.DiGraph()
    graph.add_edge("a", "b", relation="calls", confidence="INFERRED")
    graph.add_edge("b", "a", relation="calls", confidence="EXTRACTED")
    graph.add_edge("a", "exit", relation="calls", confidence="EXTRACTED")

    text = walkthrough(graph, {0: ["a"], 1: ["b"], 2: ["exit"]}, {}, {})

    start = next(line for line in text.splitlines() if line.startswith("Cycle"))
    assert "calls `b`" in start and "[INFERRED]" in start
    assert "calls `exit`" in text.split("## 3.")[1]
