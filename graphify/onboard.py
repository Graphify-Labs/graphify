"""Render a reading order from the directed dependencies in a clustered graph."""

from __future__ import annotations

import networkx as nx

from graphify.cluster import label_communities_by_hub


def walkthrough(G: nx.Graph, communities: dict, labels: dict, cohesion: dict) -> str:
    owner = {str(n): cid for cid, nodes in communities.items() for n in nodes}
    members = {}
    for n in G:
        if str(n) in owner:
            members.setdefault(owner[str(n)], []).append(n)

    hubs = label_communities_by_hub(G, members)

    def describe(n):
        node = G.nodes[n]
        label = node.get("label") or n
        location = str(node.get("source_file") or "")
        if location and node.get("source_location"):
            location += ":" + str(node["source_location"])
        return f"`{label}` (`{n}`{', ' + str(location) if location else ''})"

    # Keep one real witness per community hop, preferring extracted edges.
    deps = nx.DiGraph()
    deps.add_nodes_from(members)
    for u, v, edge in G.edges(data=True):
        relation = edge.get("relation")
        if relation not in ("calls", "imports", "imports_from", "uses"):
            continue
        src, dst = edge.get("_src", u), edge.get("_tgt", v)
        if {src, dst} != {u, v} or (not G.is_directed() and "_src" not in edge):
            continue
        a, b = owner.get(str(src)), owner.get(str(dst))
        if a is None or b is None or a == b:
            continue
        confidence = edge.get("confidence") or "UNKNOWN"
        rank = (
            {"EXTRACTED": 0, "INFERRED": 1}.get(confidence, 2),
            not G.nodes[dst].get("source_file"),
            relation != "calls",
            str(src),
            str(dst),
            relation,
            str(confidence),
        )
        if not deps.has_edge(a, b) or rank < deps[a][b]["rank"]:
            deps.add_edge(
                a, b, rank=rank, src=src, dst=dst, relation=relation, confidence=confidence
            )

    def evidence(a, b):
        edge = deps[a][b]
        relation = edge["relation"].replace("_", " ")
        return f"{describe(edge['src'])} {relation} {describe(edge['dst'])} [{edge['confidence']}]"

    lines = [
        "# Codebase walkthrough",
        "",
        "Start with likely entry points, then follow calls, imports and uses. "
        "These are graph relationships, not a runtime trace.",
        "",
    ]
    # Order components first so shared dependencies follow all their callers.
    # Within a cycle, start at the incoming edge and follow its actual direction.
    dag = nx.condensation(deps)
    steps = {}

    def section(cid, text):
        steps[cid] = len(steps) + 1
        title = labels.get(cid) or f"Community {cid} — {hubs[cid]}"
        count = len(members[cid])
        size = "1 node" if count == 1 else f"{count} nodes"
        score = f" · cohesion {cohesion[cid]:.2f}" if cid in cohesion else ""
        lines.extend([f"## {steps[cid]}. {title}", "", f"{size}{score}", "", text, ""])

    def priority(component):
        group = dag.nodes[component]["members"]
        return (
            not dag.degree(component) and len(group) == 1,
            bool(dag.in_degree(component)),
            min(group),
        )

    for component in nx.lexicographical_topological_sort(dag, key=priority):
        group = dag.nodes[component]["members"]
        incoming = [
            (deps[a][b]["rank"], a, b)
            for b in group
            for a in deps.predecessors(b)
            if a not in group
        ]
        if incoming:
            _, parent, start = min(incoming)
            reason = f"Continue from step {steps[parent]} to see what it depends on: {evidence(parent, start)}."
        else:
            start = min(group)
            if deps.out_degree(start):
                candidates = (b for b in deps[start] if len(group) == 1 or b in group)
                target = min(candidates, key=lambda b: deps[start][b]["rank"])
                kind = "Cycle — one possible start" if len(group) > 1 else "Entry candidate"
                reason = f"{kind}: {evidence(start, target)}."
            else:
                node = min(members[start], key=str)
                reason = f"No cross-community dependency recorded for these relations. Inspect {describe(node)}."

        section(start, reason)
        if len(group) > 1:
            for a, b in nx.bfs_edges(deps.subgraph(group), start, sort_neighbors=sorted):
                section(b, f"Within the cycle, follow step {steps[a]}: {evidence(a, b)}.")
    return "\n".join(lines)
