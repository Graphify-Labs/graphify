"""Community detection on NetworkX graphs. Uses Leiden (graspologic) if available, falls back to Louvain (networkx). Splits oversized communities. Returns cohesion scores."""
from __future__ import annotations
import collections.abc
import contextlib
import hashlib
import inspect
import io
import json
import math
import os
import sys
from collections import Counter
from pathlib import Path
import networkx as nx


# Sidecar that caches the last computed community assignment next to graph.json,
# keyed by a hash of the graph topology that produced it (see _topology_hash).
_PARTITION_CACHE_NAME = ".graphify_partition_cache.json"


def _coerce_weight_with_flag(raw: object) -> tuple[float, bool]:
    """Return ``(finite_non_negative_weight, was_invalid)``, defaulting to ``1.0``."""
    if raw is None or isinstance(raw, bool):
        return 1.0, True
    try:
        w = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return 1.0, True
    if not math.isfinite(w) or w < 0.0:
        return 1.0, True
    return w, False


def _safe_edge_weight(raw: object) -> float:
    """Coerce an edge weight to a finite non-negative float, defaulting to ``1.0``."""
    return _coerce_weight_with_flag(raw)[0]


def _topology_hash(
    G: nx.Graph,
    *,
    resolution: float,
    exclude_hubs_percentile: float | None,
    ambiguous_scale: float,
) -> str:
    """Cheap, order-independent fingerprint of everything that affects the
    partition: the node set, the weighted + confidence-tagged edge set, and the
    clustering parameters.

    Node and edge contributions are folded in by 128-bit modular addition
    of each element's SHA-256, so the result is independent of NetworkX's
    (hash-seed-dependent) iteration order without paying for a global sort
    of nodes or edges - the whole point is to be dramatically cheaper than
    the community detection it guards. For undirected graphs, edge endpoints
    are canonicalised as an unordered pair; for directed graphs the orientation
    is preserved so reciprocal edges (A,B) and (B,A) contribute separately.
    Raw ``weight`` and ``confidence`` are hashed (not the post-scaling effective
    weight) together with ``ambiguous_scale``; since the reweight in cluster() is
    a deterministic function of exactly those, equal inputs here mean an
    identical effective graph, hence an identical partition.

    Note: cluster() converts directed graphs to undirected before calling
    _topology_hash, so this function only preserves edge orientation when a
    DiGraph is passed directly to _topology_hash without prior conversion.
    The boolean G.is_directed() is included in the hash to distinguish
    topologically identical graphs that differ only in directedness.

    -0.0 is normalised to 0.0 before hashing so weight sign variations don't
    produce spurious topology changes.
    """
    MOD = (1 << 128) - 1  # 128-bit modular addition, no cancellation
    acc_nodes = 0
    for n in G.nodes():
        d = hashlib.sha256(b"n\x00" + str(n).encode("utf-8", "replace")).digest()
        acc_nodes = (acc_nodes + int.from_bytes(d, "big")) & MOD
    acc_edges = 0
    for u, v, attrs in G.edges(data=True):
        # Preserve orientation for directed graphs; canonicalise for undirected.
        if G.is_directed():
            a, b = str(u), str(v)
        else:
            a, b = sorted((str(u), str(v)))
        w_raw = _safe_edge_weight(attrs.get("weight", 1.0))
        # Normalise -0.0 to 0.0 before repr so the topology hash doesn't
        # change on a weight sign that has no effect on partitioning.
        w = repr(0.0 if w_raw == 0.0 else w_raw)
        c = str(attrs.get("confidence", ""))
        payload = ("e\x00" + a + "\x01" + b + "\x01" + w + "\x01" + c).encode(
            "utf-8", "replace"
        )
        acc_edges = (acc_edges + int.from_bytes(hashlib.sha256(payload).digest(), "big")) & MOD
    h = hashlib.sha256()
    h.update(
        repr(
            (
                "topology-v2",
                float(resolution),
                None if exclude_hubs_percentile is None else float(exclude_hubs_percentile),
                float(ambiguous_scale),
                bool(G.is_directed()),
                G.number_of_nodes(),
                G.number_of_edges(),
            )
        ).encode("utf-8")
    )
    h.update(acc_nodes.to_bytes(32, "big"))
    h.update(acc_edges.to_bytes(32, "big"))
    return "v2:" + h.hexdigest()


def _load_cached_partition(
    cache_path: "str | Path", topo_hash: str
) -> dict[int, list[str]] | None:
    """Return the cached community assignment iff it was computed for exactly this
    topology hash, else None. Any read/parse problem returns None (fail open)."""
    try:
        raw = json.loads(Path(cache_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict) or raw.get("topology_hash") != topo_hash:
        return None
    comms = raw.get("communities")
    if not isinstance(comms, dict):
        return None
    try:
        result: dict[int, list[str]] = {}
        for cid, nodes in comms.items():
            # Guard against corrupted cache entries where `nodes` is a string
            # (e.g., "abc") instead of a list. `list("abc")` would produce
            # ["a", "b", "c"], silently corrupting the partition. Require list.
            if not isinstance(nodes, list):
                return None
            result[int(cid)] = [str(n) for n in nodes]
        return result
    except (TypeError, ValueError):
        return None


def _store_cached_partition(
    cache_path: "str | Path", topo_hash: str, communities: dict[int, list[str]]
) -> None:
    """Persist ``communities`` keyed by ``topo_hash`` beside the graph, atomically."""
    from graphify.paths import write_json_atomic

    write_json_atomic(
        cache_path,
        {
            "version": 1,
            "topology_hash": topo_hash,
            "communities": {str(cid): nodes for cid, nodes in communities.items()},
        },
        ensure_ascii=False,
    )


def _suppress_output():
    """Context manager to suppress stdout/stderr during library calls.

    graspologic's leiden() emits ANSI escape sequences (progress bars,
    colored warnings) that corrupt PowerShell 5.1's scroll buffer on
    Windows (see issue #19). Redirecting stdout/stderr to devnull during
    the call prevents this without losing any graphify output.
    """
    return contextlib.redirect_stdout(io.StringIO())


def _sorted_native_edges(
    G: nx.Graph,
    ambiguous_scale: float = 1.0,
) -> list[tuple[str, str, float]] | None:
    # A simple graph has one edge per unordered pair. The stable graph inserts
    # nodes and edges in lexical order, so its edge iterator emits precisely
    # these canonical pairs in the same order, including self-loops.
    edges: list[tuple[str, str, float]] = []
    for u, v, attrs in G.edges(data=True):
        # Preserve the stable graph's argument validation and any custom
        # conversions by leaving unusual attributes on the existing path.
        if type(attrs) is not dict:
            return None
        weight = attrs.get("weight", 1.0)
        if weight is not None and type(weight) not in (float, int, str, bool):
            return None
        if (
            "self" in attrs
            or "u_of_edge" in attrs
            or "v_of_edge" in attrs
            or any(type(key) is not str for key in attrs)
        ):
            return None
        if v < u:
            u, v = v, u
        w = _safe_edge_weight(weight)
        if ambiguous_scale != 1.0 and attrs.get("confidence") == "AMBIGUOUS":
            w *= ambiguous_scale
        edges.append((u, v, w))
    edges.sort()
    return edges


def _native_leiden(
    G: nx.Graph,
    resolution: float,
    *,
    stable_graph: collections.abc.Callable[[], nx.Graph] | None = None,
    ambiguous_scale: float = 1.0,
) -> dict[str, int] | None:
    """Call graspologic_native.leiden() directly, bypassing graspologic's own
    package import.

    graspologic.partition.leiden() is a thin wrapper around exactly this
    native (Rust) call. Importing the *package* — as opposed to the native
    extension module it depends on — pulls in graspologic.layouts, which
    imports umap, which imports pynndescent, which numba-JIT-compiles at
    import time for a layout algorithm this function never calls: measured
    at 7-19s of one-time import cost against a ~1s native call and a ~1.4s
    full round trip (conversion + call + map-back) — see the "third update"
    in GRAPHIFY_BUILD_PERF.md for the measurements this is based on.

    Returns None (the caller falls through to the graspologic.partition.leiden
    path, then to the networkx Louvain fallback) if graspologic_native isn't
    installed, or if the graph used for Leiden isn't undirected and simple,
    the input Leiden actually supports — the same shape check
    graspologic.partition.leiden itself makes before calling the same native
    function. If provided, `stable_graph` supplies the canonically ordered
    graph only when the direct edge preparation cannot be used.
    """
    try:
        import graspologic_native as gn
    except ImportError:
        return None

    edges = None
    if (
        stable_graph is not None
        and not G.is_directed()
        and not G.is_multigraph()
        and all(type(node) is str for node in G)
    ):
        try:
            edges = _sorted_native_edges(G, ambiguous_scale=ambiguous_scale)
        except (ValueError, OverflowError):
            pass  # Retry with the stable graph's original conversion and validation order.
    id_to_node: dict[str, object] = {}
    if edges is not None:
        nodes = sorted(G)
        id_to_node = {node: node for node in nodes}
    else:
        # When a stable_graph is supplied, _stable_partition_graph() has ALREADY
        # multiplied AMBIGUOUS edge weights by ambiguous_scale, so the fallback
        # edge build must take those weights as-is. Only when no stable_graph is
        # supplied (G is the raw graph) does this path apply the scale itself.
        pre_scaled = stable_graph is not None
        if stable_graph is not None:
            G = stable_graph()
        if G.is_directed() or G.is_multigraph():
            return None

        # graspologic_native identifies nodes by their string form; two DISTINCT
        # node objects that happen to stringify the same way would silently merge
        # under it (this is exactly what graspologic.partition.leiden's own
        # _IdentityMapper guards against). Graphify's own node IDs are already
        # unique strings by construction — extractors/resolution.py's
        # _disambiguate_colliding_node_ids salts any two distinct nodes that would
        # otherwise share a string id before the graph is ever built — so this is
        # a defensive check on an assumption that should never actually trip, not
        # an expected path. One pass over the nodes, cheaper than an
        # _IdentityMapper-style dict-store-per-edge-endpoint.
        nodes = G.nodes()
        for node in nodes:
            key = str(node)
            existing = id_to_node.get(key)
            if existing is not None and existing != node:
                return None  # let graspologic.partition.leiden's own check handle/raise on this
            id_to_node[key] = node

        edges = [
            (
                str(u),
                str(v),
                _safe_edge_weight(attrs.get("weight", 1.0))
                if pre_scaled
                else _effective_weight(attrs, ambiguous_scale),
            )
            for u, v, attrs in G.edges(data=True)
        ]

    try:
        old_stderr = sys.stderr
        try:
            sys.stderr = io.StringIO()
            with _suppress_output():
                _quality, native_partitions = gn.leiden(
                    edges=edges,
                    starting_communities=None,
                    resolution=resolution,
                    randomness=0.001,
                    iterations=1,
                    use_modularity=True,
                    seed=42,
                    trials=1,
                )
        finally:
            sys.stderr = old_stderr
    except Exception:
        return None

    partition = {
        id_to_node[node_id]: community
        for node_id, community in native_partitions.items()
    }
    next_community = max(partition.values(), default=-1) + 1
    for node in nodes:
        if node not in partition:
            partition[node] = next_community
            next_community += 1
    return partition


def _effective_weight(attrs: dict, ambiguous_scale: float) -> float:
    w = _safe_edge_weight(attrs.get("weight", 1.0))
    if ambiguous_scale != 1.0 and attrs.get("confidence") == "AMBIGUOUS":
        w *= ambiguous_scale
    return w


def _induced_rows(G: nx.Graph, nodes) -> "tuple[list, list] | None":
    """Nodes and edge rows of ``G.subgraph(nodes)``, read straight off ``G._adj``.

    The same nodes and the same (u, v, attrs) edges the subgraph view yields,
    each edge once, without the view's per-neighbour filter calls. Orientation
    and order may differ from the view's; _stable_partition_graph sorts both
    away. Only for a plain ``nx.Graph`` (not a view, directed graph or
    multigraph); None otherwise.
    """
    if type(G) is not nx.Graph:
        return None
    adj = G._adj  # pyright: ignore[reportAttributeAccessIssue]
    keep = {n for n in nodes if n in adj}
    rows = []
    done: set = set()
    for u in keep:
        for v, attrs in adj[u].items():
            if v in keep and v not in done:
                rows.append((u, v, attrs))
        done.add(u)
    return list(keep), rows


def _stable_partition_graph(
    G: nx.Graph, ambiguous_scale: float = 1.0, induced: "tuple[list, list] | None" = None
) -> nx.Graph:
    # ``induced``: G's nodes and edge rows already read off the base graph's
    # adjacency (see _induced_rows); used instead of iterating G's edge view.
    node_list, all_rows = induced if induced is not None else (G.nodes(), G.edges(data=True))
    stable = nx.Graph()
    stable.add_nodes_from(sorted(node_list, key=str))
    # Canonicalise the endpoint pair before sorting. On an undirected graph the
    # (u, v) orientation each edge is yielded with comes from adjacency
    # iteration, which follows CPython's per-process string-hash order - so the
    # SAME edge appears as (A, B) in one run and (B, A) in the next. Sorting on
    # the raw pair therefore does not canonicalise anything: the edge lands in a
    # different position, `stable` is built in a different insertion order, and
    # Louvain - order-sensitive even with a fixed seed - can return a different
    # grouping. Measured on a 914-node graph: identical input, identical
    # first-pass partition, but the cohesion-split pass produced 70 communities
    # under PYTHONHASHSEED=1 and 69 under =2. Sorting the pair itself removes
    # the dependency; for nx.Graph the orientation carries no meaning anyway.
    edge_rows = sorted(
        all_rows,
        key=lambda row: (
            *sorted((str(row[0]), str(row[1]))),
            # Tie-break only. On a non-multigraph nx.Graph the unordered endpoint
            # pair above is already unique per edge, so this third element never
            # actually decides the order between two distinct edges - it exists
            # purely for determinism. A cheap float therefore produces the exact
            # same ordering as the former json.dumps(row[2], sort_keys=True) of
            # the whole attr dict, without re-serialising every edge in pure
            # Python ahead of the fast native Leiden call.
            _effective_weight(row[2], ambiguous_scale),
        ),
    )
    for src, tgt, attrs in edge_rows:
        clean_w, was_invalid = _coerce_weight_with_flag(attrs.get("weight", 1.0))
        needs_scale = ambiguous_scale != 1.0 and attrs.get("confidence") == "AMBIGUOUS"
        if was_invalid or needs_scale:
            scaled_attrs = dict(attrs)
            scaled_attrs["weight"] = clean_w * ambiguous_scale if needs_scale else clean_w
            stable.add_edge(src, tgt, **scaled_attrs)
        else:
            stable.add_edge(src, tgt, **attrs)
    return stable


def _partition(
    G: nx.Graph,
    resolution: float = 1.0,
    ambiguous_scale: float = 1.0,
    *,
    nodes=None,
    _induced: "tuple[list, list] | None" = None,
) -> dict[str, int]:
    """Run community detection. Returns {node_id: community_id}.

    Tries Leiden (graspologic_native directly, then graspologic) first — best
    quality. Falls back to Louvain (built into networkx) if neither is
    installed.

    resolution > 1.0 → more, smaller communities.
    resolution < 1.0 → fewer, larger communities.

    Output from graspologic is suppressed to prevent ANSI escape codes
    from corrupting terminal scroll buffers on Windows PowerShell 5.1.
    """
    # ``nodes``: partition G.subgraph(nodes). The partition graph is then read
    # straight off G's adjacency when G is a plain nx.Graph; anything that needs
    # the subgraph itself (native Leiden) still gets the view.
    induced = _induced
    if nodes is not None:
        if induced is None:
            induced = _induced_rows(G, nodes)
        G = G.subgraph(nodes)
    stable = None

    def get_stable_graph() -> nx.Graph:
        nonlocal stable
        if stable is None:
            stable = _stable_partition_graph(
                G, ambiguous_scale=ambiguous_scale, induced=induced
            )
        return stable

    native_result = _native_leiden(
        G,
        resolution,
        stable_graph=get_stable_graph,
        ambiguous_scale=ambiguous_scale,
    )
    if native_result is not None:
        return native_result

    stable = get_stable_graph()
    try:
        from graspologic.partition import leiden
        lsig = inspect.signature(leiden).parameters
        kwargs: dict = {}
        if "random_seed" in lsig:
            kwargs["random_seed"] = 42
        if "trials" in lsig:
            kwargs["trials"] = 1
        if "resolution" in lsig:
            kwargs["resolution"] = resolution
        # Suppress graspologic output to prevent ANSI escape codes from
        # corrupting PowerShell 5.1 scroll buffer (issue #19)
        old_stderr = sys.stderr
        try:
            sys.stderr = io.StringIO()
            with _suppress_output():
                result = leiden(stable, **kwargs)
        finally:
            sys.stderr = old_stderr
        return result
    except ImportError:
        pass

    # Fallback: Louvain. graphify._louvain is networkx's louvain_communities
    # step for step on integer indices, about twice as fast, and returns the
    # same communities in the same order (tests/test_louvain_exact.py checks it
    # against the installed networkx).
    from graphify._louvain import louvain_communities

    # networkx's louvain reads edge ``weight`` straight into modularity()'s
    # G.degree(weight="weight") sum. A numeric STRING weight (e.g. "2.5") is
    # preserved on the stable graph because graspologic / native Leiden coerce
    # their own edge list and tolerate it — but networkx would do ``int + "2.5"``
    # and crash. Coerce only the non-(int/float) weights here, on the fallback
    # path, so the graspologic path still sees the raw attrs unchanged.
    for _u, _v, _attrs in stable.edges(data=True):
        _w = _attrs.get("weight", 1.0)
        if type(_w) is not int and type(_w) is not float:
            _attrs["weight"] = _safe_edge_weight(_w)
    communities = louvain_communities(
        stable, seed=42, threshold=1e-4, resolution=resolution, max_level=10
    )
    return {node: cid for cid, nodes in enumerate(communities) for node in nodes}


_MAX_COMMUNITY_FRACTION = 0.25   # communities larger than 25% of graph get split
_MIN_SPLIT_SIZE = 10             # only split if community has at least this many nodes
_COHESION_SPLIT_THRESHOLD = 0.05 # re-split communities with cohesion below this
_COHESION_SPLIT_MIN_SIZE = 50    # only cohesion-split if community has at least this many nodes


def label_communities_by_hub(
    G: nx.Graph, communities: dict[int, list[str]]
) -> dict[int, str]:
    """Deterministic, LLM-free community labels: name each community after its
    highest-degree member — the structural hub — so a report reads ``auth`` /
    ``log_action`` instead of ``Community 70``. Degree is measured on the full graph
    ``G``; ties break by node id for run-to-run stability. A community whose members
    are all absent from ``G`` falls back to ``Community {cid}``.

    Used as the default (no-backend) labeler; an LLM naming pass, when configured,
    overrides these with richer names.
    """
    labels: dict[int, str] = {}
    for cid, members in communities.items():
        present = [n for n in members if n in G]
        if not present:
            labels[cid] = f"Community {cid}"
            continue
        # highest degree wins; ties broken by node id (ascending) for determinism
        hub = min(present, key=lambda n: (-G.degree(n), str(n)))
        name = str(G.nodes[hub].get("label") or hub).strip()
        if name.endswith("()"):
            name = name[:-2]
        labels[cid] = name or f"Community {cid}"
    return labels


def community_member_sigs(communities: dict[int, list[str]]) -> dict[int, str]:
    """Per-community membership fingerprints: ``{cid: sha256(sorted member ids)}``.

    Persisted next to ``.graphify_labels.json`` so a later ``cluster-only`` can tell
    which communities actually changed since labeling. A cid whose members no longer
    hash the same is a different community — reusing its old (LLM) label there is the
    "stale label after re-scoping" bug this guards against. Deterministic; independent
    of cid index, node order, and machine.
    """
    import hashlib

    sigs: dict[int, str] = {}
    for cid, members in communities.items():
        h = hashlib.sha256()
        for nid in sorted(str(n) for n in members):
            h.update(nid.encode("utf-8", "replace"))
            h.update(b"\x00")
        sigs[cid] = h.hexdigest()[:16]
    return sigs


def _has_conflicting_reciprocal_edges(G: nx.DiGraph) -> bool:
    """Return True if reciprocal (u, v)/(v, u) edges could differ under a view."""
    adj = G._adj
    pred = G._pred
    if G.is_multigraph():
        return any(v in pred[u] for u, nbrs in adj.items() for v in nbrs)
    for u, nbrs in adj.items():
        pu = pred[u]
        for v, data in nbrs.items():
            if v not in pu:
                continue
            rev = adj[v][u]
            if data is rev:
                continue
            try:
                if (
                    data.get("weight", 1.0) != rev.get("weight", 1.0)
                    or data.get("confidence") != rev.get("confidence")
                ):
                    return True
            except (TypeError, ValueError):
                return True
    return False


def cluster(
    G: nx.Graph,
    resolution: float = 1.0,
    exclude_hubs_percentile: float | None = None,
    ambiguous_scale: float = 0.5,
    cache_dir: "str | Path | None" = None,
) -> dict[int, list[str]]:
    """Run Leiden community detection. Returns {community_id: [node_ids]}.

    Community IDs are stable across runs: 0 = largest community after splitting.
    Oversized communities (> 25% of graph nodes, min 10) are split by running
    a second Leiden pass on the subgraph.

    Accepts directed or undirected graphs. DiGraphs are converted to undirected
    internally since Louvain/Leiden require undirected input.

    resolution: passed to Leiden/Louvain. >1.0 = more smaller communities,
        <1.0 = fewer larger communities. Default 1.0.
    exclude_hubs_percentile: if set (0-100), nodes whose degree exceeds this
        percentile are excluded from partitioning and reattached to their
        majority-vote neighbour community afterwards. Nodes whose only
        neighbours are excluded hubs follow them, by the same vote. Useful for
        staging/utility super-hubs that inflate god-node rankings (#919).
    ambiguous_scale: multiplier applied to the ``weight`` attribute of
        ``AMBIGUOUS`` edges before partitioning. Default 0.5 — halves the
        modularity contribution of low-confidence edges so they do not
        glue otherwise-independent clusters together. Set to 1.0 to disable
        (treat AMBIGUOUS edges identically to EXTRACTED/INFERRED), or 0.0
        to drop them from clustering entirely (they still appear in the
        graph and in `/graphify path`/`explain` output — only partitioning
        is affected). Overridden by ``GRAPHIFY_AMBIGUOUS_SCALE`` env var
        when that is set to a parseable float. See #4199.
    cache_dir: if set, a directory (normally the graphify-out/ beside
        graph.json) where the computed partition is persisted keyed by a hash
        of the graph topology. When ``cluster()`` is next called with a graph
        whose topology hash matches the cached one, the cached assignment is
        reused instead of re-running community detection — it is exactly what a
        recompute would produce for the same graph. Any cache miss, missing or
        corrupt sidecar, or unwritable directory falls through to a normal
        recompute (fail open). Omit (``None``) to disable caching entirely.
    """
    if G.number_of_nodes() == 0:
        return {}
    if G.is_directed():
        G = G.to_undirected(as_view=not _has_conflicting_reciprocal_edges(G))
    if G.number_of_edges() == 0:
        return {i: [n] for i, n in enumerate(sorted(G.nodes))}

    # PRINTS_LOG edges should not act as artificial coupling hubs between
    # otherwise independent communities. Strip them from the partition graph
    # and re-attach log nodes to their caller's community afterwards.
    log_callers: dict[str, str] = {}
    has_prints_log = any(d.get("relation") == "PRINTS_LOG" for _, _, d in G.edges(data=True))
    if has_prints_log:
        G = G.copy()
        prints_log_edges = []
        for u, v, d in G.edges(data=True):
            if d.get("relation") == "PRINTS_LOG":
                prints_log_edges.append((u, v))
                log_node = v if G.nodes[v].get("type") == "log" else u
                caller = u if log_node == v else v
                if log_node not in log_callers:
                    log_callers[log_node] = caller
        G.remove_edges_from(prints_log_edges)

    # #4199 — scale AMBIGUOUS edge weights so they do not warp partitioning.
    # Env override lets `GRAPHIFY_AMBIGUOUS_SCALE=1.0 graphify ...` restore the
    # pre-fix behavior without a code change. Malformed values are ignored.
    # Resolved here, BEFORE the partition-cache key is computed, so the cache is
    # keyed on the scale actually applied below.
    env_scale = os.environ.get("GRAPHIFY_AMBIGUOUS_SCALE")
    if env_scale is not None:
        try:
            val = float(env_scale)
            if math.isfinite(val) and val >= 0.0:
                ambiguous_scale = val
        except ValueError:
            pass

    # Partition cache: cluster() is deterministic for a fixed graph + params +
    # hash seed, so a topology-hash match means the persisted assignment is
    # exactly what community detection would recompute — reuse it and skip the
    # whole (full-graph) partition + split + re-index pipeline. Fail open on any
    # problem (compute normally). The hash is cheap next to clustering.
    _cache_path = None
    _topo_hash = None
    if cache_dir is not None:
        try:
            _cache_path = Path(cache_dir) / _PARTITION_CACHE_NAME
            _topo_hash = _topology_hash(
                G,
                resolution=resolution,
                exclude_hubs_percentile=exclude_hubs_percentile,
                ambiguous_scale=ambiguous_scale,
            )
            _cached = _load_cached_partition(_cache_path, _topo_hash)
            if _cached is not None:
                return _cached
        except Exception:
            _cache_path = None

    # Compute hub exclusion set before removing anything so degree is based on full graph
    hub_nodes: set[str] = set()
    if exclude_hubs_percentile is not None:
        if (
            isinstance(exclude_hubs_percentile, bool)
            or not math.isfinite(exclude_hubs_percentile)
            or exclude_hubs_percentile < 0
            or exclude_hubs_percentile > 100
        ):
            raise ValueError(
                f"exclude_hubs_percentile must be between 0 and 100, got {exclude_hubs_percentile!r}"
            )
        degrees = sorted(d for _, d in G.degree())
        if degrees:
            # Percentile is validated to [0, 100] above; clamp the index too.
            idx = max(0, min(len(degrees) - 1, int(len(degrees) * exclude_hubs_percentile / 100) - 1))
            threshold = degrees[idx]
            hub_nodes = {n for n, d in G.degree() if d > threshold}

    # Leiden warns and drops isolates - handle them separately
    # Also exclude hub nodes from partitioning so they don't pull unrelated
    # subsystems into the same community
    excluded = hub_nodes
    isolates = [n for n in G.nodes() if G.degree(n) == 0 and n not in excluded]
    connected_nodes = [n for n in G.nodes() if G.degree(n) > 0 and n not in excluded]
    # A node whose only neighbours are excluded hubs is isolated in the
    # partitioned subgraph purely because of the exclusion. Hold it out of the
    # partition and place it with its hub(s) below, instead of letting it come
    # back as a singleton cut off from the only node it connects to.
    stranded: list[str] = []
    if hub_nodes:
        # A self-loop is not a neighbour: judge a node by its other neighbours.
        stranded = [
            n for n in connected_nodes
            if (nbs := [nb for nb in G.neighbors(n) if nb != n])
            and all(nb in hub_nodes for nb in nbs)
        ]
        if stranded:
            _stranded = set(stranded)
            connected_nodes = [n for n in connected_nodes if n not in _stranded]

    raw: dict[int, list[str]] = {}
    if connected_nodes:
        partition = _partition(
            G, resolution=resolution, ambiguous_scale=ambiguous_scale, nodes=connected_nodes
        )
        for node, cid in partition.items():
            raw.setdefault(cid, []).append(node)

    # Each isolate becomes its own single-node community
    next_cid = max(raw.keys(), default=-1) + 1
    for node in isolates:
        raw[next_cid] = [node]
        next_cid += 1

    # Reattach excluded hubs by majority-vote neighbour community
    if hub_nodes:
        node_community: dict[str, int] = {n: cid for cid, nodes in raw.items() for n in nodes}
        for hub in sorted(hub_nodes):
            votes: dict[int, int] = {}
            for nb in G.neighbors(hub):
                cid = node_community.get(nb)
                if cid is not None:
                    votes[cid] = votes.get(cid, 0) + 1
            if votes:
                best = min(votes, key=lambda c: (-votes[c], c))
                raw.setdefault(best, []).append(hub)
                node_community[hub] = best
            else:
                raw[next_cid] = [hub]
                node_community[hub] = next_cid
                next_cid += 1
        # Every neighbour of a stranded node is a hub, and every hub is placed
        # by now, so the same majority vote always has a winner.
        for node in sorted(stranded, key=str):
            votes = {}
            for nb in G.neighbors(node):
                if nb == node:
                    continue
                cid = node_community[nb]
                votes[cid] = votes.get(cid, 0) + 1
            best = min(votes, key=lambda c: (-votes[c], c))
            raw[best].append(node)
            node_community[node] = best

    # Reattach log nodes to their caller's community
    if log_callers:
        node_community = {n: cid for cid, nodes in raw.items() for n in nodes}
        for log_node, caller in sorted(log_callers.items(), key=lambda x: str(x[0])):
            caller_cid = node_community.get(caller)
            curr_cid = node_community.get(log_node)
            if caller_cid is not None and curr_cid is not None and curr_cid != caller_cid:
                if log_node in raw.get(curr_cid, []):
                    raw[curr_cid].remove(log_node)
                    if not raw[curr_cid]:
                        del raw[curr_cid]
                raw.setdefault(caller_cid, []).append(log_node)
                node_community[log_node] = caller_cid

    # Split oversized communities
    max_size = max(_MIN_SPLIT_SIZE, int(G.number_of_nodes() * _MAX_COMMUNITY_FRACTION))
    final_communities: list[list[str]] = []
    for nodes in raw.values():
        if len(nodes) > max_size:
            final_communities.extend(_split_community(G, nodes, ambiguous_scale=ambiguous_scale))
        else:
            final_communities.append(nodes)

    # Second pass: re-split low-cohesion communities caused by doc-hub nodes
    # that bridge otherwise-unrelated subsystems (e.g. CLAUDE.md connected to everything).
    second_pass: list[list[str]] = []
    for nodes in final_communities:
        if len(nodes) >= _COHESION_SPLIT_MIN_SIZE and cohesion_score(G, nodes) < _COHESION_SPLIT_THRESHOLD:
            splits = _split_community(G, nodes, ambiguous_scale=ambiguous_scale)
            second_pass.extend(splits if len(splits) > 1 else [nodes])
        else:
            second_pass.append(nodes)
    final_communities = second_pass

    # Re-index by size descending. The tuple(sorted(nodes)) tiebreak makes this a
    # TOTAL order, so an identical grouping always gets identical community IDs.
    # Without it, the hundreds of equal-sized small communities are ordered by the
    # partitioner's (not seed-stable) enumeration order, so their integer IDs
    # permute run-to-run - which reads as massive "community churn" in a per-node
    # cid diff even though the actual grouping is reproducible (#1090 follow-up).
    final_communities.sort(key=lambda nodes: (-len(nodes), tuple(sorted(map(str, nodes)))))
    result = {i: sorted(nodes) for i, nodes in enumerate(final_communities)}

    # Persist the assignment keyed by this run's topology hash so an unchanged
    # graph reuses it next time. Fail open: a write problem must never fail the
    # build — the cache is a pure optimization.
    if _cache_path is not None and _topo_hash is not None:
        try:
            _store_cached_partition(_cache_path, _topo_hash, result)
        except Exception:
            pass
    return result


def _split_community(
    G: nx.Graph,
    nodes: list[str],
    ambiguous_scale: float = 1.0,
) -> list[list[str]]:
    """Run a second Leiden pass on a community subgraph to split it further."""
    induced = _induced_rows(G, nodes)
    if induced is None:
        has_edges = G.subgraph(nodes).number_of_edges() > 0
    else:
        has_edges = bool(induced[1])
    if not has_edges:
        # No edges - split into individual nodes
        return [[n] for n in sorted(nodes)]
    try:
        sub_partition = _partition(
            G, ambiguous_scale=ambiguous_scale, nodes=nodes, _induced=induced
        )
        sub_communities: dict[int, list[str]] = {}
        for node, cid in sub_partition.items():
            sub_communities.setdefault(cid, []).append(node)
        if len(sub_communities) <= 1:
            return [sorted(nodes)]
        return [sorted(v) for v in sub_communities.values()]
    except Exception:
        return [sorted(nodes)]


def cohesion_score(G: nx.Graph, community_nodes: list[str]) -> float:
    """Ratio of actual intra-community edges to maximum possible."""
    n = len(community_nodes)
    if n <= 1:
        return 1.0
    node_set = set(community_nodes)
    adj = G.adj
    # Exclude self-loops (#3558) and avoid allocating a SubGraphView.
    # Similarly, on a MultiGraph (parallel edges between same endpoints) or a
    # DiGraph (reciprocal u->v and v->u edges), multiple edges joining the
    # same pair must not inflate the numerator beyond 1 connection per pair.
    if G.is_multigraph() or G.is_directed():
        pairs: set[tuple[str, str]] = set()
        for u in node_set:
            if u not in adj:
                continue
            su = str(u)
            for v in adj[u]:
                if v in node_set and v != u:
                    sv = str(v)
                    pairs.add((su, sv) if su <= sv else (sv, su))
        actual = len(pairs)
    else:
        edge_endpoints = 0
        for u in node_set:
            if u in adj:
                for v in adj[u]:
                    if v in node_set and v != u:
                        edge_endpoints += 1
        actual = edge_endpoints // 2
    possible = n * (n - 1) / 2
    return min(1.0, actual / possible) if possible > 0 else 0.0


def score_all(G: nx.Graph, communities: dict[int, list[str]]) -> dict[int, float]:
    """Compute cohesion_score for all communities in a single O(|E|) pass."""
    if not communities:
        return {}
    node_comm: dict[str, int] = {}
    for cid, nodes in communities.items():
        if len(nodes) <= 1:
            continue
        for node in nodes:
            if node in node_comm:
                # Overlapping communities passed by a custom caller: fall back per-community.
                return {c: cohesion_score(G, ns) for c, ns in communities.items()}
            node_comm[node] = cid

    if G.is_multigraph() or G.is_directed():
        seen_pairs: dict[int, set[tuple[str, str]]] = {
            cid: set() for cid, nodes in communities.items() if len(nodes) > 1
        }
        for u, v in G.edges():
            if u == v:
                continue
            cu = node_comm.get(u)
            if cu is not None and cu == node_comm.get(v):
                su, sv = str(u), str(v)
                seen_pairs[cu].add((su, sv) if su <= sv else (sv, su))
        counts = {cid: len(pairs) for cid, pairs in seen_pairs.items()}
    else:
        counts = {cid: 0 for cid, nodes in communities.items() if len(nodes) > 1}
        for u, v in G.edges():
            if u == v:
                continue
            cu = node_comm.get(u)
            if cu is not None and cu == node_comm.get(v):
                counts[cu] += 1

    result: dict[int, float] = {}
    for cid, nodes in communities.items():
        n = len(nodes)
        if n <= 1:
            result[cid] = 1.0
        else:
            possible = n * (n - 1) / 2
            result[cid] = min(1.0, counts[cid] / possible) if possible > 0 else 0.0
    return result


def remap_communities_to_previous(
    communities: dict[int, list[str]],
    previous_node_community: dict[str, int],
) -> dict[int, list[str]]:
    """Remap community IDs to maximize overlap with a previous assignment.

    Uses greedy one-to-one matching by intersection size, then assigns fresh IDs
    to unmatched communities in deterministic order (size desc, lexical tie-break).
    """
    if not communities:
        return {}

    # Count only community pairs that share a node. Deduplicate members
    # for the overlap count to preserve the original set semantics.
    overlaps: list[tuple[int, int, int]] = []
    for new_cid, nodes in communities.items():
        counts = Counter(
            previous_node_community[node]
            for node in set(nodes)
            if node in previous_node_community
        )
        overlaps.extend((count, old_cid, new_cid) for old_cid, count in counts.items())
    overlaps.sort(key=lambda x: (-x[0], x[1], x[2]))

    new_to_final: dict[int, int] = {}
    used_old_ids: set[int] = set()
    matched_new_ids: set[int] = set()
    for _overlap, old_cid, new_cid in overlaps:
        if old_cid in used_old_ids or new_cid in matched_new_ids:
            continue
        new_to_final[new_cid] = old_cid
        used_old_ids.add(old_cid)
        matched_new_ids.add(new_cid)

    unmatched = [cid for cid in communities if cid not in matched_new_ids]
    unmatched.sort(key=lambda cid: (-len(communities[cid]), tuple(sorted(communities[cid]))))
    next_id = 0
    for new_cid in unmatched:
        while next_id in used_old_ids:
            next_id += 1
        new_to_final[new_cid] = next_id
        used_old_ids.add(next_id)
        next_id += 1

    remapped: dict[int, list[str]] = {}
    for new_cid, nodes in communities.items():
        remapped[new_to_final[new_cid]] = sorted(nodes)
    return dict(sorted(remapped.items(), key=lambda kv: kv[0]))


def members_by_community(node_community: dict[str, int]) -> dict[int, set[str]]:
    """Invert ``{node: cid}`` into ``{cid: {node, ...}}``."""
    members: dict[int, set[str]] = {}
    for node, cid in node_community.items():
        members.setdefault(cid, set()).add(str(node))
    return members


def label_still_applies(
    cid: int,
    current_members: list[str],
    previous_node_community: dict[str, int],
    saved_sig: str | None,
    current_sig: str | None,
    previous_members: dict[int, set[str]] | None = None,
) -> bool:
    """Whether a saved label still names this community (#2298).

    An equal membership signature keeps the label. Otherwise the label stays
    only when the nodes shared with the previous assignment are a strict
    majority of both the previous set and the current set. A one-node fragment
    of a large community fails that test, so remap reusing the old id is not
    enough to keep the name.

    ``previous_members`` is ``members_by_community(previous_node_community)``.
    A caller checking many communities passes it so each check reads one
    community instead of scanning every node.
    """
    if saved_sig is not None and current_sig is not None and saved_sig == current_sig:
        return True
    if previous_members is not None:
        saved = previous_members.get(cid, set())
    else:
        saved = {str(node) for node, old in previous_node_community.items() if old == cid}
    current = {str(node) for node in current_members}
    if not saved or not current:
        return False
    overlap = len(saved & current)
    return overlap * 2 > len(saved) and overlap * 2 > len(current)
