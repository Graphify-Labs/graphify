"""Louvain community detection that returns exactly what networkx returns.

``louvain_communities(G, ...)`` gives the same communities, in the same order,
as ``nx.community.louvain_communities(G, weight="weight", ...)`` with an int
seed, for an undirected, non-multigraph ``nx.Graph``. It mirrors the networkx
>= 3.7 algorithm step for step (the gh-8739 modularity-gain formula), on
integer node indices and plain dicts instead of building a networkx graph per
level. networkx 3.4-3.6 use the older, algebraically-equivalent-but-
differently-rounding gain formula, so on those versions this module defers to
stock ``nx.community.louvain_communities`` to stay byte-identical with what
that install produces:

- the same ``random.Random(seed)`` shuffle per level (a shuffle's permutation
  depends only on the list length, so shuffling indices matches shuffling nodes);
- every neighbour, degree and community-weight dict filled in the order networkx
  fills it, so ties (``gain > best_gain`` keeps the first best) break the same way
  and every float sum is accumulated in the same order;
- modularity, which decides when to stop, summed over the same Python sets in the
  same iteration order (they are built and edited with the same operations).

Only community membership and community order are promised. The member sets
come back as new sets, so their own iteration order may differ from networkx's.
"""
from __future__ import annotations

import random
from typing import Any, Sequence


def _nx_version_tuple(version: str) -> "tuple[int, int]":
    """``(major, minor)`` from a networkx version string, leading digits only."""
    parts: list[int] = []
    for comp in version.split(".")[:2]:
        digits = ""
        for ch in comp:
            if ch.isdigit():
                digits += ch
            else:
                break
        parts.append(int(digits) if digits else 0)
    while len(parts) < 2:
        parts.append(0)
    return parts[0], parts[1]


def _nx_matches_port(version: str) -> bool:
    """True when the installed networkx uses the gain formula this port mirrors.

    The integer-index port reproduces networkx >= 3.7's modularity-gain
    arithmetic (gh-8739). On an unrecognizable version string, return False so
    the caller falls back to stock networkx rather than risk a divergence.
    """
    try:
        return _nx_version_tuple(version) >= (3, 7)
    except Exception:
        return False


def louvain_communities(
    G,
    *,
    resolution: float = 1,
    threshold: float = 0.0000001,
    max_level: "int | None" = None,
    seed: "int | None" = None,
) -> list[set[Any]]:
    """Drop-in for ``nx.community.louvain_communities`` on an undirected nx.Graph.

    ``seed`` must be an int (or None, which falls back to networkx). Directed
    graphs, multigraphs, and installs whose networkx predates the gain formula
    this port mirrors (< 3.7) also go to networkx.
    """
    import networkx as nx

    if (
        not isinstance(seed, int)
        or isinstance(seed, bool)
        or G.is_directed()
        or G.is_multigraph()
        or not _nx_matches_port(nx.__version__)
    ):
        return nx.community.louvain_communities(
            G, weight="weight", resolution=resolution, threshold=threshold,
            max_level=max_level, seed=seed,
        )
    if max_level is not None and max_level <= 0:
        raise ValueError("max_level argument must be a positive integer or None")

    nodes = list(G)
    if not any(G._adj.values()):  # nx.is_empty
        return [{u} for u in nodes]

    rng = random.Random(seed)
    index = {u: i for i, u in enumerate(nodes)}
    g_adj = G._adj

    # The level-0 graph networkx builds: add_nodes_from(G) then
    # add_weighted_edges_from(G.edges(data="weight", default=1)). Its adjacency
    # order is the order edges arrive from that traversal, not G's own order.
    adj: list[dict[int, object]] = [{} for _ in nodes]
    seen: set = set()
    for u in nodes:
        iu = index[u]
        au = adj[iu]
        for v, dd in g_adj[u].items():
            if v not in seen:
                w = dd.get("weight", 1)
                iv = index[v]
                au[iv] = w
                adj[iv][iu] = w
        seen.add(u)
    del seen

    # m = G.size(weight="weight") and the singletons' modularity, both from G's
    # own weighted degrees (summed in G's adjacency order).
    deg0 = []
    for u in nodes:
        nb = g_adj[u]
        d = sum(dd.get("weight", 1) for dd in nb.values())
        deg0.append(d + (u in nb and nb[u].get("weight", 1)))
    m = sum(deg0) / 2
    mod = _singleton_modularity(adj, deg0, resolution)

    labels: Sequence[Any] = nodes  # node labels of the current level's graph
    # orig[i]: the current-level node that original node i sits in.
    orig = list(range(len(nodes)))

    # networkx ignores the first level's improvement flag: it always yields it.
    com, inner, _ = _one_level(adj, labels, m, resolution, rng)
    improvement = True
    last = None
    yielded = 0
    while improvement:
        orig = [com[c] for c in orig]
        last = (orig, len(inner))
        yielded += 1
        if max_level is not None and yielded >= max_level:
            break
        new_mod = _modularity(adj, labels, inner, resolution)
        if new_mod - mod <= threshold:
            break
        mod = new_mod
        adj = _aggregate(adj, com, len(inner))
        labels = range(len(inner))
        com, inner, improvement = _one_level(adj, labels, m, resolution, rng)
    assert last is not None  # the first level always yields
    final, count = last
    out: list[set] = [set() for _ in range(count)]
    for i, c in enumerate(final):
        out[c].add(nodes[i])
    return out


def _degrees(adj):
    # G.degree(weight="weight"): the adjacency sum, plus a self-loop once more.
    degs = []
    for i, nb in enumerate(adj):
        d = sum(nb.values())
        degs.append(d + (i in nb and nb[i]))
    return degs


def _singleton_modularity(adj, deg, resolution):
    deg_sum = sum(deg)
    m = deg_sum / 2
    if m == 0:
        return 0
    norm = 1 / deg_sum**2
    total = 0
    for i, nb in enumerate(adj):
        L_c = sum([nb[i]]) if i in nb else 0
        d = deg[i]
        total = total + (L_c / m - resolution * d * d * norm)
    return total


def _one_level(adj, labels, m, resolution, rng):
    """networkx ``_one_level`` on one level's graph.

    Returns (com, inner, improvement): ``com[i]`` is node i's community renumbered
    to its position among the non-empty communities, and ``inner`` is the list of
    non-empty communities as sets of node labels, built and edited exactly as
    networkx builds its ``inner_partition``.
    """
    n = len(adj)
    gamma = resolution / 2
    degrees = _degrees(adj)
    Stot = list(degrees)
    nbrs = [[(v, w) for v, w in nb.items() if v != i] for i, nb in enumerate(adj)]
    node2com = list(range(n))
    inner = [{labels[i]} for i in range(n)]
    rand_nodes = list(range(n))
    rng.shuffle(rand_nodes)
    improvement = False
    # acc[c] is u's edge weight into community c, None when untouched; touched
    # lists the communities in first-seen order, the order networkx's
    # defaultdict(float) would iterate them (it starts each sum at 0.0).
    acc: list = [None] * n
    nb_moves = 1
    while nb_moves > 0:
        nb_moves = 0
        for u in rand_nodes:
            u_com = node2com[u]
            touched = []
            for v, wt in nbrs[u]:
                c = node2com[v]
                a = acc[c]
                if a is None:
                    touched.append(c)
                    acc[c] = 0.0 + wt
                else:
                    acc[c] = a + wt
            degree = degrees[u]
            Stot[u_com] -= degree
            x = Stot[u_com] * degree
            w_own = acc[u_com]
            if w_own is None:
                # networkx's u_deg_by_com[u_com] lookup inserts it last.
                w_own = acc[u_com] = 0.0
                touched.append(u_com)
            remove_cost = w_own * m - gamma * x
            best_gain = remove_cost
            best_com = u_com
            for nbr_com in touched:
                x = Stot[nbr_com] * degree
                gain = acc[nbr_com] * m - gamma * x
                acc[nbr_com] = None
                if gain > best_gain:
                    best_gain = gain
                    best_com = nbr_com
            Stot[best_com] += degree
            if best_com != u_com:
                lab = labels[u]
                inner[u_com].remove(lab)
                inner[best_com].add(lab)
                improvement = True
                nb_moves += 1
                node2com[u] = best_com
    renum = [-1] * n
    kept = []
    for c, part in enumerate(inner):
        if part:
            renum[c] = len(kept)
            kept.append(part)
    return [renum[c] for c in node2com], kept, improvement


def _modularity(adj, labels, inner, resolution):
    """nx.community.modularity(level graph, inner, weight="weight"), same float order."""
    deg = _degrees(adj)
    deg_sum = sum(deg)
    m = deg_sum / 2
    if m == 0:
        return 0
    norm = 1 / deg_sum**2
    if isinstance(labels, range):
        idx = None
    else:
        idx = {lab: i for i, lab in enumerate(labels)}
    total = 0
    for community in inner:
        comm = set(community)
        members = list(comm)
        ids = members if idx is None else [idx[u] for u in members]
        member_ids = set(ids)
        L_c = 0
        seen: set = set()
        for i in ids:
            for v, w in adj[i].items():
                if v not in seen and v in member_ids:
                    L_c = L_c + w
            seen.add(i)
        ods = 0
        for i in ids:
            ods = ods + deg[i]
        total = total + (L_c / m - resolution * ods * ods * norm)
    return total


def _aggregate(adj, com, k):
    """networkx ``_aggregate_graph``: one node per community, weights summed in edge order."""
    H: list[dict[int, object]] = [{} for _ in range(k)]
    seen: set = set()
    for i, nb in enumerate(adj):
        ci = com[i]
        hi = H[ci]
        for j, w in nb.items():
            if j in seen:
                continue
            cj = com[j]
            if cj in hi:
                nw = w + hi[cj]
                hi[cj] = nw
                H[cj][ci] = nw
            else:
                hi[cj] = w
                H[cj][ci] = w
        seen.add(i)
    return H
