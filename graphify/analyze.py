"""Graph analysis: god nodes (most connected), surprising connections (cross-community), suggested questions."""
from __future__ import annotations
import itertools
import math
import random
import re
from pathlib import Path
import networkx as nx

from graphify.build import edge_datas

# Builtin/mock names that can appear as annotation-derived nodes in pre-existing
# graphs. Excluded from god-node ranking so they don't displace real abstractions
# even if they weren't filtered at extraction time (#1147).
_BUILTIN_NOISE_LABELS = frozenset({
    "str", "int", "float", "bool", "bytes", "bytearray", "complex", "object",
    "True", "False",
    "MagicMock", "Mock", "AsyncMock", "NonCallableMock",
    "NonCallableMagicMock", "PropertyMock", "patch", "sentinel",
    # Python stdlib types commonly confused for project symbols
    "Path", "Any", "Optional", "List", "Dict", "Set", "Tuple", "Union",
    "Callable", "Type", "ClassVar", "Final", "Literal", "Protocol",
    "Counter", "defaultdict", "OrderedDict", "datetime", "Enum",
    "os", "sys", "re", "json", "io", "abc", "typing",
    # Swift / Foundation / SwiftUI framework symbols and module imports that
    # otherwise dominate god-node rankings on Swift codebases (#2147)
    "Foundation", "SwiftUI", "UIKit", "AppKit", "Combine",
    "String", "Int", "Double", "Float", "Bool", "Data", "URL", "Date", "UUID",
    "Sendable", "Codable", "Decodable", "Encodable", "Equatable", "Hashable",
    "Identifiable", "Comparable", "AnyObject", "Error", "LocalizedError",
    "NSObject", "NSString", "NSError", "NSLock",
    "View", "Color", "Font", "DispatchQueue",
})

# Language families — extensions sharing a runtime can legitimately call each other
_LANG_FAMILY: dict[str, str] = {
    **{e: "python" for e in (".py", ".pyw")},
    **{e: "js" for e in (".js", ".jsx", ".mjs", ".cjs", ".ejs", ".ts", ".tsx", ".mts", ".cts", ".vue", ".svelte")},
    **{e: "go" for e in (".go",)},
    **{e: "rust" for e in (".rs",)},
    **{e: "jvm" for e in (".java", ".kt", ".kts", ".scala")},
    **{e: "c" for e in (".c", ".h", ".cpp", ".cc", ".cxx", ".hpp", ".ino")},
    **{e: "ruby" for e in (".rb", ".rake")},
    **{e: "swift" for e in (".swift",)},
    **{e: "dotnet" for e in (".cs", ".vb")},
    **{e: "php" for e in (".php",)},
    **{e: "r" for e in (".r",)},
    **{e: "cobol" for e in (".cbl", ".cob", ".cobol", ".cpy")},
    **{e: "liquid" for e in (".liquid",)},
    **{e: "solidity" for e in (".sol",)},
    **{e: "erlang" for e in (".erl", ".hrl", ".escript")},
}


def _cross_language(src_a: str, src_b: str) -> bool:
    """Return True if two source files belong to different language families."""
    ext_a = Path(src_a).suffix.lower()
    ext_b = Path(src_b).suffix.lower()
    fam_a = _LANG_FAMILY.get(ext_a)
    fam_b = _LANG_FAMILY.get(ext_b)
    if fam_a is None or fam_b is None:
        return False
    return fam_a != fam_b


def _node_community_map(communities: dict[int, list[str]]) -> dict[str, int]:
    """Invert communities dict: node_id -> community_id."""
    return {n: cid for cid, nodes in communities.items() for n in nodes}


def _is_file_node(G: nx.Graph, node_id: str) -> bool:
    """
    Return True if this node is a file-level hub node (e.g. 'client', 'models')
    or an AST method stub (e.g. '.auth_flow()', '.__init__()').

    These are synthetic nodes created by the AST extractor and should be excluded
    from god nodes, surprising connections, and knowledge gap reporting.
    """
    attrs = G.nodes[node_id]
    label = attrs.get("label", "")
    if not isinstance(label, str) or not label:
        return False
    # File-level hub: label matches the actual source filename — bare basename OR
    # the directory-qualified form the #2032 disambiguation pass may assign.
    source_file = attrs.get("source_file", "")
    if isinstance(source_file, str) and source_file:
        from graphify.build import _is_file_node_label
        if _is_file_node_label(label, source_file):
            return True
    # Method stub: AST extractor labels methods as '.method_name()'; C# methods
    # carry their owner for display ('Owner.method_name()', #4883).
    if label.startswith(".") and label.endswith("()"):
        return True
    from graphify.extractors.csharp import bare_csharp_method_label
    if bare_csharp_method_label(label, source_file) is not None:
        return True
    # Module-level function stub: labeled 'function_name()' - only has a contains edge
    # These are real functions but structurally isolated by definition; not a gap worth flagging
    if label.endswith("()") and G.degree(node_id) <= 1:
        return True
    return False


_JSON_NOISE_LABELS: frozenset[str] = frozenset({
    "start", "end", "name", "id", "type", "properties",
    "value", "key", "data", "items", "title", "description", "version",
    "dependencies", "devdependencies", "peerdependencies",
    "optionaldependencies", "bundleddependencies", "bundledependencies",
})


def _is_json_key_node(G: nx.Graph, node_id: str) -> bool:
    attrs = G.nodes[node_id]
    raw_src = attrs.get("source_file")
    if not isinstance(raw_src, str) or not raw_src.lower().endswith(".json"):
        return False
    raw_label = attrs.get("label")
    if not isinstance(raw_label, str):
        return False
    return raw_label.strip().lower() in _JSON_NOISE_LABELS


def god_nodes(G: nx.Graph, top_n: int = 10,
              exclude_hubs_percentile: float | None = None) -> list[dict]:
    """Return the top_n most-connected real entities - the core abstractions.

    File-level hub nodes are excluded: they accumulate import/contains edges
    mechanically and don't represent meaningful architectural abstractions.

    ``exclude_hubs_percentile`` (0-100) suppresses nodes whose degree exceeds
    that percentile of the graph's degree distribution, using the same
    threshold computation ``cluster()`` applies (#3205) - so the one setting
    suppresses utility hubs in the ranking AND in community resolution,
    instead of only the latter. ``None`` keeps the historical ranking.
    """
    if top_n <= 0:
        return []
    degree = dict(G.degree())
    hub_threshold: float | None = None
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
        degrees = sorted(degree.values())
        if degrees:
            idx = min(len(degrees) - 1, max(0, int(len(degrees) * exclude_hubs_percentile / 100) - 1))
            hub_threshold = degrees[idx]
    sorted_nodes = sorted(degree.items(), key=lambda x: x[1], reverse=True)
    result = []
    for node_id, deg in sorted_nodes:
        if hub_threshold is not None and deg > hub_threshold:
            continue
        if _is_file_node(G, node_id) or _is_concept_node(G, node_id) or _is_json_key_node(G, node_id):
            continue
        # Prose and media nodes are not code abstractions: a Markdown
        # heading with many backlinks (a changelog's title node) otherwise
        # outranks the domain model in an architecture ranking. Same
        # file_type exclusion the rest of this module applies.
        if G.nodes[node_id].get("file_type") in ("document", "paper", "image"):
            continue
        if G.nodes[node_id].get("label", "") in _BUILTIN_NOISE_LABELS:
            continue
        result.append({
            "id": node_id,
            "label": G.nodes[node_id].get("label", node_id),
            "degree": deg,
        })
        if len(result) >= top_n:
            break
    return result


def surprising_connections(
    G: nx.Graph,
    communities: dict[int, list[str]] | None = None,
    top_n: int = 5,
) -> list[dict]:
    """
    Find connections that are genuinely surprising - not obvious from file structure.

    Strategy:
    - Multi-file corpora: cross-file edges between real entities (not concept nodes).
      Sorted AMBIGUOUS → INFERRED → EXTRACTED.
    - Single-file / single-source corpora: cross-community edges that bridge
      distant parts of the graph (betweenness centrality on edges).
      These reveal non-obvious structural couplings.

    Concept nodes (empty source_file, or injected semantic annotations) are excluded
    from surprising connections because they are intentional, not discovered.
    """
    if top_n <= 0:
        return []
    # Identify unique source files (ignore empty/null source_file)
    source_files = {
        data.get("source_file", "")
        for _, data in G.nodes(data=True)
        if data.get("source_file", "")
    }
    is_multi_source = len(source_files) > 1

    if is_multi_source:
        return _cross_file_surprises(G, communities or {}, top_n)
    else:
        return _cross_community_surprises(G, communities or {}, top_n)


def _is_concept_node(G: nx.Graph, node_id: str) -> bool:
    """
    Return True if this node is a manually-injected semantic concept node
    rather than a real entity found in source code.

    Signals:
    - Empty source_file
    - source_file doesn't look like a real file path (no extension)
    """
    data = G.nodes[node_id]
    source = data.get("source_file", "")
    if not isinstance(source, str) or not source:
        return True
    # Has no file extension → probably a concept label, not a real file
    if "." not in source.split("/")[-1]:
        return True
    return False


def _is_contains_only_ast_node(G: nx.Graph, node_id: str) -> bool:
    """AST declarations (type aliases, enum members, local consts, JSON keys)
    whose only edge is the structural `contains` from their declaring file are
    working as designed, not documentation gaps (#4205)."""
    from graphify.build import _is_ast_tier
    attrs = G.nodes[node_id]
    if not _is_ast_tier(attrs):
        return False
    if G.degree(node_id) != 1:
        return False
    edges = list(G.edges(node_id, data=True))
    return len(edges) == 1 and edges[0][2].get("relation") == "contains"


from graphify.detect import CODE_EXTENSIONS, DOC_EXTENSIONS, PAPER_EXTENSIONS, IMAGE_EXTENSIONS


def _file_category(path: str) -> str:
    ext = ("." + path.rsplit(".", 1)[-1].lower()) if "." in path else ""
    if ext in CODE_EXTENSIONS:
        return "code"
    if ext in PAPER_EXTENSIONS:
        return "paper"
    if ext in IMAGE_EXTENSIONS:
        return "image"
    return "doc"


def _top_level_dir(path: str) -> str:
    """Return the first path component - used to detect cross-repo edges.

    A path with no "/" is a file at the scan root, so its top-level directory
    is the root itself ("."), not the filename: otherwise every pair of
    root-level files would look like it crosses repos/directories. "." keeps
    root files distinct from an absolute path outside the root, whose first
    component is "". Backslashes and a leading "./" are normalised first,
    since a graph.json loaded without build_from_json can still carry them.
    """
    path = path.replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path.split("/")[0] if "/" in path else "."


def _surprise_score(
    G: nx.Graph,
    u: str,
    v: str,
    data: dict,
    node_community: dict[str, int],
    u_source: str,
    v_source: str,
    degrees: dict[str, int] | None = None,
) -> tuple[int, list[str]]:
    """Score how surprising a cross-file edge is. Returns (score, reasons)."""
    score = 0
    reasons: list[str] = []

    # 1. Confidence weight - uncertain connections are more noteworthy
    conf = data.get("confidence", "EXTRACTED")
    relation = data.get("relation", "")
    conf_bonus = {"AMBIGUOUS": 3, "INFERRED": 2, "EXTRACTED": 1}.get(conf, 1)

    cat_u = _file_category(u_source)
    cat_v = _file_category(v_source)

    # Suppress all structural bonuses for INFERRED calls/uses that cross language
    # boundaries or connect code to a doc file.  Both cases are resolver pollution:
    # label-matching fires across language families in monorepos, and code→doc
    # "calls" edges are extraction artefacts, not real architecture.
    # Excludes `semantically_similar_to` (genuine cross-boundary insight) and all
    # AMBIGUOUS/EXTRACTED edges (not from the resolver path).
    _suppress_structural = (
        conf == "INFERRED"
        and relation in ("calls", "uses")
        and (_cross_language(u_source, v_source) or {cat_u, cat_v} == {"code", "doc"})
    )
    if _suppress_structural:
        conf_bonus = 0

    score += conf_bonus
    if conf in ("AMBIGUOUS", "INFERRED"):
        reasons.append(f"{conf.lower()} connection - not explicitly stated in source")

    # 2. Cross file-type bonus - code↔paper or code↔image is non-obvious
    if cat_u != cat_v and not _suppress_structural:
        score += 2
        reasons.append(f"crosses file types ({cat_u} ↔ {cat_v})")

    # 3. Cross-repo bonus - different top-level directory. merge-graphs /
    # global add keep source_file repo-relative and tag nodes with `repo`, so
    # the repo is part of the key (absent on a single-repo graph).
    top_u = (G.nodes[u].get("repo"), _top_level_dir(u_source))
    top_v = (G.nodes[v].get("repo"), _top_level_dir(v_source))
    if top_u != top_v and not _suppress_structural:
        score += 2
        reasons.append("connects across different repos/directories")

    # 4. Cross-community bonus - Leiden says these are structurally distant
    cid_u = node_community.get(u)
    cid_v = node_community.get(v)
    if cid_u is not None and cid_v is not None and cid_u != cid_v and not _suppress_structural:
        score += 1
        reasons.append("bridges separate communities")

    # 4b. Semantic similarity bonus - non-obvious conceptual links score higher
    if data.get("relation") == "semantically_similar_to":
        score = int(score * 1.5)
        reasons.append("semantically similar concepts with no structural link")

    # 5. Peripheral→hub: a low-degree node connecting to a high-degree one
    deg_u = degrees[u] if degrees is not None else G.degree(u)
    deg_v = degrees[v] if degrees is not None else G.degree(v)
    if min(deg_u, deg_v) <= 2 and max(deg_u, deg_v) >= 5:
        score += 1
        peripheral = G.nodes[u].get("label", u) if deg_u <= 2 else G.nodes[v].get("label", v)
        hub = G.nodes[v].get("label", v) if deg_u <= 2 else G.nodes[u].get("label", u)
        reasons.append(f"peripheral node `{peripheral}` unexpectedly reaches hub `{hub}`")

    return score, reasons


def _cross_file_surprises(G: nx.Graph, communities: dict[int, list[str]], top_n: int) -> list[dict]:
    """
    Cross-file edges between real code/doc entities, ranked by a composite
    surprise score rather than confidence alone.

    Surprise score accounts for:
    - Confidence (AMBIGUOUS > INFERRED > EXTRACTED)
    - Cross file-type (code↔paper is more surprising than code↔code)
    - Cross-repo (different top-level directory)
    - Cross-community (Leiden says structurally distant)
    - Peripheral→hub (low-degree node reaching a god node)

    Each result includes a 'why' field explaining what makes it non-obvious.
    """
    node_community = _node_community_map(communities)
    degrees = dict(G.degree())
    candidates = []

    for u, v, data in G.edges(data=True):
        relation = data.get("relation", "")
        if relation in ("imports", "imports_from", "contains", "method"):
            continue
        if _is_concept_node(G, u) or _is_concept_node(G, v):
            continue
        if _is_file_node(G, u) or _is_file_node(G, v):
            continue

        u_source = G.nodes[u].get("source_file", "")
        v_source = G.nodes[v].get("source_file", "")

        if not u_source or not v_source or u_source == v_source:
            continue

        score, reasons = _surprise_score(G, u, v, data, node_community, u_source, v_source, degrees)
        src_id = data.get("_src", u)
        if src_id not in G.nodes:
            src_id = u
        tgt_id = data.get("_tgt", v)
        if tgt_id not in G.nodes:
            tgt_id = v
        candidates.append({
            "_score": score,
            "source": G.nodes[src_id].get("label", src_id),
            "target": G.nodes[tgt_id].get("label", tgt_id),
            "source_files": [
                G.nodes[src_id].get("source_file", ""),
                G.nodes[tgt_id].get("source_file", ""),
            ],
            "confidence": data.get("confidence", "EXTRACTED"),
            "relation": relation,
            "why": "; ".join(reasons) if reasons else "cross-file semantic connection",
        })

    candidates.sort(key=lambda x: x["_score"], reverse=True)
    for c in candidates:
        c.pop("_score")

    if candidates:
        return candidates[:top_n]

    return _cross_community_surprises(G, communities, top_n)


def _cross_community_surprises(
    G: nx.Graph,
    communities: dict[int, list[str]],
    top_n: int,
) -> list[dict]:
    """
    For single-source corpora: find edges that bridge different communities.
    These are surprising because Leiden grouped everything else tightly -
    these edges cut across the natural structure.

    Falls back to high-betweenness edges if no community info is provided.
    """
    if top_n <= 0:
        return []
    if not communities:
        # No community info - use edge betweenness centrality
        if G.number_of_edges() == 0:
            return []
        if G.number_of_nodes() > 5000:
            return []
        betweenness = nx.edge_betweenness_centrality(G)
        top_edges = sorted(betweenness.items(), key=lambda x: x[1], reverse=True)[:top_n]
        result = []
        for (u, v), score in top_edges:
            for data in edge_datas(G, u, v):
                result.append({
                    "source": G.nodes[u].get("label", u),
                    "target": G.nodes[v].get("label", v),
                    "source_files": [
                        G.nodes[u].get("source_file", ""),
                        G.nodes[v].get("source_file", ""),
                    ],
                    "confidence": data.get("confidence", "EXTRACTED"),
                    "relation": data.get("relation", ""),
                    "note": f"Bridges graph structure (betweenness={score:.3f})",
                })
                if len(result) >= top_n:
                    break
            if len(result) >= top_n:
                break
        return result

    # Build node → community map
    node_community = _node_community_map(communities)

    surprises = []
    for u, v, data in G.edges(data=True):
        cid_u = node_community.get(u)
        cid_v = node_community.get(v)
        if cid_u is None or cid_v is None or cid_u == cid_v:
            continue
        # Skip file hub nodes and plain structural edges
        if _is_file_node(G, u) or _is_file_node(G, v):
            continue
        relation = data.get("relation", "")
        if relation in ("imports", "imports_from", "contains", "method"):
            continue
        # This edge crosses community boundaries - interesting
        confidence = data.get("confidence", "EXTRACTED")
        src_id = data.get("_src", u)
        if src_id not in G.nodes:
            src_id = u
        tgt_id = data.get("_tgt", v)
        if tgt_id not in G.nodes:
            tgt_id = v
        surprises.append({
            "source": G.nodes[src_id].get("label", src_id),
            "target": G.nodes[tgt_id].get("label", tgt_id),
            "source_files": [
                G.nodes[src_id].get("source_file", ""),
                G.nodes[tgt_id].get("source_file", ""),
            ],
            "confidence": confidence,
            "relation": relation,
            "note": f"Bridges community {cid_u} → community {cid_v}",
            "_pair": tuple(sorted([cid_u, cid_v])),
        })

    # Sort: AMBIGUOUS first, then INFERRED, then EXTRACTED
    order = {"AMBIGUOUS": 0, "INFERRED": 1, "EXTRACTED": 2}
    surprises.sort(key=lambda x: order.get(x["confidence"], 3))

    # Deduplicate by community pair - one representative edge per (A→B) boundary.
    # Without this, a single high-betweenness god node dominates all results.
    seen_pairs: set[tuple] = set()
    deduped = []
    for s in surprises:
        pair = s.pop("_pair")
        if pair not in seen_pairs:
            seen_pairs.add(pair)
            deduped.append(s)
    return deduped[:top_n]


# networkx 3.5 changed how sampled betweenness scores are rescaled.
_NETWORKX_RESCALES_SAMPLES_BY_SOURCE = tuple(int(p) for p in re.findall(r"\d+", nx.__version__)[:2]) >= (3, 5)

# Each breadth-first level costs the array search a few dozen numpy calls however
# small it is, so it only beats the scalar loop on levels that scan more neighbor
# entries than this. Long chains, tiny graphs and deep trees fall below it.
_MIN_ENTRIES_PER_LEVEL = 128
# Levels seen before that average is trusted, so one source in a small component
# cannot decide for the whole graph.
_PROBE_LEVELS = 32


def _betweenness_centrality(G: nx.Graph, k: int | None, seed: int) -> dict[str, float]:
    """The scores of ``nx.betweenness_centrality(G, k=k, seed=seed)``, bit for bit.

    Unweighted, normalized and without endpoints, the only form used here. networkx
    keeps the search state in dicts keyed by node id and rebuilds the path counts and
    predecessor lists over the whole graph for each source. This numbers the nodes
    once and runs each source's search one breadth-first level at a time with numpy
    (see ``_accumulate_by_level``), falling back to a scalar loop over the same state
    when the levels are too narrow for numpy to pay off. Both give the same bits.
    The search order, the accumulation order and the rescale for sampled sources
    follow networkx 3.5 and later. Older networkx rescaled sampled scores differently,
    so there this returns networkx's own result.
    """
    if not _NETWORKX_RESCALES_SAMPLES_BY_SOURCE:
        return nx.betweenness_centrality(G, k=k, seed=seed)
    if k is not None and k <= 1:
        # A single sampled source can't be rescaled (the per-source factor divides
        # by k-1). Defer to networkx, which handles it. suggest_questions never
        # passes k <= 1; this only guards direct callers of the helper.
        return nx.betweenness_centrality(G, k=k, seed=seed)
    import numpy as np

    nodes = list(G)
    n = len(nodes)
    if k == n:
        k = None
    index = dict(zip(nodes, range(n)))
    # networkx searches ``for w in G[v]``; adjacency() yields those same dicts.
    adjacency = dict(G.adjacency())
    rows = [adjacency[v] for v in nodes]
    # The neighbor lists as one array (CSR): v's neighbors are
    # indices[indptr[v]:indptr[v + 1]], in G[v] order.
    deg = np.fromiter(map(len, rows), dtype=np.intp, count=n)
    indptr = np.zeros(n + 1, dtype=np.intp)
    np.cumsum(deg, out=indptr[1:])
    indices = np.fromiter(map(index.__getitem__, itertools.chain.from_iterable(rows)),
                          dtype=np.intp, count=int(indptr[-1]))
    sources = list(range(n)) if k is None else [index[v] for v in random.Random(seed).sample(nodes, k)]
    level_scores, done = _accumulate_by_level(deg, indptr, indices, sources)
    scores = level_scores.tolist()
    if done < len(sources):
        flat = indices.tolist()
        bounds = indptr.tolist()
        neighbors = [flat[bounds[v]:bounds[v + 1]] for v in range(n)]
        _accumulate_by_node(neighbors, sources[done:], scores)
    targets = n - 1  # a path through a node cannot end at that node
    if targets >= 2:
        if k is None:
            scale = 1 / (targets * (targets - 1))
            scores = [score * scale for score in scores]
        else:
            # A sampled source cannot lie on a path from itself.
            source_scale = 1 / ((k - 1) * (targets - 1)) if k > 1 else math.nan
            other_scale = 1 / (k * (targets - 1))
            sampled = set(sources)
            scores = [score * (source_scale if i in sampled else other_scale)
                      for i, score in enumerate(scores)]
    return dict(zip(nodes, scores))


def _descending_order(key, size: int):
    """The stable order of ``key`` (ints in ``[0, size)``) from largest to smallest.

    numpy sorts 16-bit keys stably by radix, several times faster than its stable
    sort of wider ints, so wider keys are sorted as two 16-bit digits, low first.
    """
    import numpy as np

    rank = size - 1 - key
    if size <= 1 << 16:
        return np.argsort(rank.astype(np.uint16), kind="stable")
    order = np.argsort((rank & 0xFFFF).astype(np.uint16), kind="stable")
    return order[np.argsort((rank[order] >> 16).astype(np.uint16), kind="stable")]


def _accumulate_by_level(deg, indptr, indices, sources: list[int]):
    """Add each source's dependencies to the scores, one search level at a time.

    Returns the scores and how many sources were done; it stops early once the
    levels prove too narrow, leaving the rest to ``_accumulate_by_node``.

    Each sum is taken in the order networkx takes it, so every float matches.
    networkx visits a level's nodes in queue order and, for each, its neighbors in
    ``G[v]`` order. Expanding the level's rows of the CSR in that order and keeping
    each node's first appearance gives the next level in networkx's queue order.
    The unvisited entries of that expansion are exactly the arcs into the next level
    (a node at that depth can only be reached from this level), in the order
    networkx adds ``sigma[v]`` into ``sigma[w]`` and appends ``v`` to ``P[w]``, and
    ``np.bincount`` sums its weights in input order, from 0.0 as networkx does.
    networkx then pops nodes in reverse queue order and adds ``sigma[v] * coeff[w]``
    into ``delta[v]`` for each ``v`` in ``P[w]``. Only the order within each ``v``'s
    sum matters, and as each ``w`` adds into a given ``v`` once, sorting the arcs by
    descending position of ``w`` gives it. A node's delta is final once the level
    after it is done, so it is added to the scores then, once per source in source
    order, as networkx adds it.
    """
    import numpy as np

    n = deg.size
    scores = np.zeros(n)
    dist = np.full(n, -1, dtype=np.intp)
    pos = np.zeros(n, dtype=np.intp)  # a node's position in its level
    unset = np.iinfo(np.intp).max
    first = np.full(n, unset, dtype=np.intp)
    one = np.ones(1)
    scanned = depth = 0
    for done, s in enumerate(sources):
        dist[s] = 0
        levels = [np.array([s], dtype=np.intp)]
        sigmas: list[np.ndarray] = [one]  # path counts, per level, in level order
        arcs = []  # per level after the first: (pred position, node position, pred sigma)
        while True:
            level = levels[-1]
            counts = np.take(deg, level)
            ends = np.cumsum(counts)
            total = int(ends[-1])
            scanned += total
            depth += 1
            if depth >= _PROBE_LEVELS and scanned < _MIN_ENTRIES_PER_LEVEL * depth:
                dist[np.concatenate(levels)] = -1
                return scores, done
            if not total:
                break
            # Positions in ``indices`` of the level's rows, concatenated in order.
            starts = np.take(indptr, level)
            if level.size == 1:
                entries = np.arange(starts[0], starts[0] + total, dtype=np.intp)
            else:
                nonempty = counts > 0
                starts, row_ends, row_counts = starts[nonempty], ends[nonempty], counts[nonempty]
                entries = np.ones(total, dtype=np.intp)
                entries[0] = starts[0]
                entries[row_ends[:-1]] = starts[1:] - (starts[:-1] + row_counts[:-1]) + 1
                np.cumsum(entries, out=entries)
            heads = np.take(indices, entries)
            unseen = np.take(dist, heads) < 0
            reached = heads[unseen]
            if not reached.size:
                break
            # Keep each node's first appearance: the smallest index it appears at.
            seq = np.arange(reached.size, dtype=np.intp)
            np.minimum.at(first, reached, seq)
            nxt = reached[np.take(first, reached) == seq]
            first[nxt] = unset
            dist[nxt] = len(levels)
            pos[nxt] = np.arange(nxt.size, dtype=np.intp)
            head_pos = np.take(pos, reached)
            tail_pos = np.repeat(np.arange(level.size, dtype=np.intp), counts)[unseen]
            tail_sigma = np.take(sigmas[-1], tail_pos)
            sigmas.append(np.bincount(head_pos, weights=tail_sigma, minlength=nxt.size))
            arcs.append((tail_pos, head_pos, tail_sigma))
            levels.append(nxt)
        delta = None
        for li in range(len(levels) - 1, 0, -1):
            if delta is None:
                coeff = 1.0 / sigmas[li]
            else:
                scores[levels[li]] += delta
                coeff = (1.0 + delta) / sigmas[li]
            if li == 1:
                break
            tail_pos, head_pos, tail_sigma = arcs[li - 1]
            order = _descending_order(head_pos, levels[li].size)
            delta = np.bincount(np.take(tail_pos, order),
                                weights=np.take(tail_sigma, order) * np.take(coeff, np.take(head_pos, order)),
                                minlength=levels[li - 1].size)
        dist[np.concatenate(levels)] = -1
    return scores, len(sources)


def _accumulate_by_node(neighbors: list[list[int]], sources: list[int], scores: list[float]) -> None:
    """Add each source's dependencies to ``scores`` in place, node by node as networkx does."""
    n = len(neighbors)
    dist = [-1] * n
    sigma = [0.0] * n  # number of shortest paths from the source
    delta = [0.0] * n
    preds: list[list[int]] = [[] for _ in range(n)]
    for s in sources:
        dist[s] = 0
        sigma[s] = 1.0
        order = [s]  # the breadth-first queue, which is also the visit order
        i = 0
        while i < len(order):
            v = order[i]
            i += 1
            next_dist = dist[v] + 1
            sigma_v = sigma[v]
            for w in neighbors[v]:
                if dist[w] < 0:
                    dist[w] = next_dist
                    order.append(w)
                elif dist[w] != next_dist:
                    continue
                sigma[w] += sigma_v
                preds[w].append(v)
        for w in reversed(order):
            coeff = (1 + delta[w]) / sigma[w]
            for v in preds[w]:
                delta[v] += sigma[v] * coeff
            if w != s:
                scores[w] += delta[w]
        for v in order:
            dist[v] = -1
            sigma[v] = delta[v] = 0.0
            preds[v] = []


def suggest_questions(
    G: nx.Graph,
    communities: dict[int, list[str]],
    community_labels: dict[int, str],
    top_n: int = 7,
) -> list[dict]:
    """
    Generate questions the graph is uniquely positioned to answer.
    Based on: AMBIGUOUS edges, bridge nodes, underexplored god nodes, isolated nodes.
    Each question has a 'type', 'question', and 'why' field.
    Interleave question types before applying top_n so an abundant early type
    cannot crowd out later signals. Preserve the existing order within each type
    and category generation order when the limit is smaller than the type count.
    """
    if community_labels:
        community_labels = {int(k) if isinstance(k, str) else k: v for k, v in community_labels.items()}

    questions = []
    node_community = _node_community_map(communities)

    # 1. AMBIGUOUS edges → unresolved relationship questions.
    # Tagged ``low_confidence=True`` (#4199): the audit trail stays
    # intact but downstream renderers (report.py) move these into a
    # separate "Low-confidence Hints" section so they do not compete
    # with EXTRACTED/INFERRED bridges in the main list.
    for u, v, data in G.edges(data=True):
        if data.get("confidence") == "AMBIGUOUS":
            ul = G.nodes[u].get("label", u)
            vl = G.nodes[v].get("label", v)
            relation = data.get("relation", "related to")
            questions.append({
                "type": "ambiguous_edge",
                "question": f"What is the exact relationship between `{ul}` and `{vl}`?",
                "why": f"Edge tagged AMBIGUOUS (relation: {relation}) - confidence is low.",
                "low_confidence": True,
            })

    # 2. Bridge nodes (high betweenness) → cross-cutting concern questions
    if G.number_of_edges() > 0:
        k = min(100, G.number_of_nodes()) if G.number_of_nodes() > 1000 else None
        betweenness = _betweenness_centrality(G, k, seed=42)
        # Top bridge nodes that are NOT file-level hubs
        bridges = sorted(
            [(n, s) for n, s in betweenness.items()
             if not _is_file_node(G, n) and not _is_concept_node(G, n) and s > 0],
            key=lambda x: x[1],
            reverse=True,
        )[:3]
        for node_id, score in bridges:
            label = G.nodes[node_id].get("label", node_id)
            cid = node_community.get(node_id)
            comm_label = community_labels.get(cid, f"Community {cid}") if cid is not None else "unknown"
            neighbors = list(G.neighbors(node_id))
            neighbor_comms = sorted(
                {
                    c
                    for n in neighbors
                    if (c := node_community.get(n)) is not None and c != cid
                }
            )
            if neighbor_comms:
                other_labels = [community_labels.get(c, f"Community {c}") for c in neighbor_comms]
                questions.append({
                    "type": "bridge_node",
                    "question": f"Why does `{label}` connect `{comm_label}` to {', '.join(f'`{l}`' for l in other_labels)}?",
                    "why": f"High betweenness centrality ({score:.3f}) - this node is a cross-community bridge.",
                })

    # 3. God nodes with many INFERRED edges → verification questions
    degree = dict(G.degree())
    top_nodes = sorted(
        [(n, d) for n, d in degree.items() if not _is_file_node(G, n)],
        key=lambda x: x[1],
        reverse=True,
    )[:5]
    for node_id, _ in top_nodes:
        inferred = [
            (u, v, d) for u, v, d in G.edges(node_id, data=True)
            if d.get("confidence") == "INFERRED"
        ]
        if len(inferred) >= 2:
            label = G.nodes[node_id].get("label", node_id)
            # Use _src/_tgt to get the correct direction; fall back to v (the other node)
            others = []
            for u, v, d in inferred[:2]:
                src_id = d.get("_src", u)
                if src_id not in G.nodes:
                    src_id = u
                tgt_id = d.get("_tgt", v)
                if tgt_id not in G.nodes:
                    tgt_id = v
                other_id = tgt_id if src_id == node_id else src_id
                others.append(G.nodes[other_id].get("label", other_id))
            questions.append({
                "type": "verify_inferred",
                "question": f"Are the {len(inferred)} inferred relationships involving `{label}` (e.g. with `{others[0]}` and `{others[1]}`) actually correct?",
                "why": f"`{label}` has {len(inferred)} INFERRED edges - model-reasoned connections that need verification.",
            })

    # 4. Isolated or weakly-connected nodes → exploration questions
    isolated = [
        n for n in G.nodes()
        if G.degree(n) <= 1
        and not _is_file_node(G, n)
        and not _is_concept_node(G, n)
        and not _is_contains_only_ast_node(G, n)
        and G.nodes[n].get("file_type") != "rationale"
    ]
    if isolated:
        has_semantic_layer = any(
            G.nodes[n].get("file_type") in ("document", "paper", "image")
            for n in G.nodes()
        )
        reason = (
            "possible documentation gaps or missing edges" if has_semantic_layer
            else "possible missing edges"
        )
        labels = [G.nodes[n].get("label", n) for n in isolated[:3]]
        questions.append({
            "type": "isolated_nodes",
            "question": f"What connects {', '.join(f'`{l}`' for l in labels)} to the rest of the system?",
            "why": f"{len(isolated)} weakly-connected nodes found - {reason}.",
        })

    # 5. Low-cohesion communities → structural questions
    from .cluster import cohesion_score
    for cid, nodes in communities.items():
        score = cohesion_score(G, nodes)
        if score < 0.15 and len(nodes) >= 5:
            label = community_labels.get(cid, f"Community {cid}")
            questions.append({
                "type": "low_cohesion",
                "question": f"Should `{label}` be split into smaller, more focused modules?",
                "why": f"Cohesion score {score} - nodes in this community are weakly interconnected.",
            })

    if not questions:
        return [{
            "type": "no_signal",
            "question": None,
            "why": (
                "Not enough signal to generate questions. "
                "This usually means the corpus has no AMBIGUOUS edges, no bridge nodes, "
                "no INFERRED relationships, and all communities are tightly cohesive. "
                "Add more files or run with --mode deep to extract richer edges."
            ),
        }]

    from itertools import zip_longest

    by_type: dict[str, list[dict]] = {}
    for question in questions:
        by_type.setdefault(question["type"], []).append(question)
    diversified = [
        question for row in zip_longest(*by_type.values())
        for question in row if question is not None
    ]
    return diversified[:top_n]


def graph_diff(G_old: nx.Graph, G_new: nx.Graph) -> dict:
    """Compare two graph snapshots and return what changed.

    Returns:
        {
          "new_nodes": [{"id": ..., "label": ...}],
          "removed_nodes": [{"id": ..., "label": ...}],
          "new_edges": [{"source": ..., "target": ..., "relation": ..., "confidence": ...}],
          "removed_edges": [...],
          "summary": "3 new nodes, 5 new edges, 1 node removed"
        }
    """
    old_nodes = set(G_old.nodes())
    new_nodes = set(G_new.nodes())

    added_node_ids = new_nodes - old_nodes
    removed_node_ids = old_nodes - new_nodes

    new_nodes_list = [
        {"id": nid, "label": G_new.nodes[nid].get("label", nid)}
        for nid in sorted(added_node_ids, key=lambda node: (type(node).__name__, str(node)))
    ]
    removed_nodes_list = [
        {"id": nid, "label": G_old.nodes[nid].get("label", nid)}
        for nid in sorted(removed_node_ids, key=lambda node: (type(node).__name__, str(node)))
    ]

    def edge_key(G: nx.Graph, u, v, data: dict) -> tuple:
        rel = data.get("relation", "")
        if G.is_directed():
            return (u, v, rel)
        if isinstance(u, str) and isinstance(v, str):
            return (u, v, rel) if u <= v else (v, u, rel)
        if (type(u).__name__, str(u)) <= (type(v).__name__, str(v)):
            return (u, v, rel)
        return (v, u, rel)

    def _edge_endpoints(u, v, data: dict) -> tuple:
        raw_src = data.get("_src")
        raw_tgt = data.get("_tgt")
        src = u if raw_src is None or raw_src == "" else raw_src
        tgt = v if raw_tgt is None or raw_tgt == "" else raw_tgt
        return src, tgt

    def edge_dir(data: dict) -> tuple | None:
        # Stored direction of an undirected edge (build_from_json, load_node_link_graph).
        src = data.get("_src")
        tgt = data.get("_tgt")
        if src is not None and src != "" and tgt is not None and tgt != "":
            return (src, tgt)
        return None

    def _collect_edges(G: nx.Graph) -> tuple[dict[tuple, tuple | None], dict[tuple, list[tuple]]]:
        dirs: dict[tuple, tuple | None] = {}
        raw: dict[tuple, list[tuple]] = {}
        for u, v, d in G.edges(data=True):
            k = edge_key(G, u, v, d)
            dirs[k] = edge_dir(d)
            raw.setdefault(k, []).append((u, v, d))
        return dirs, raw

    old_edge_dirs, old_raw_edges = _collect_edges(G_old)
    new_edge_dirs, new_raw_edges = _collect_edges(G_new)
    old_edge_keys = set(old_edge_dirs)
    new_edge_keys = set(new_edge_dirs)

    # A reversed edge (a->b became b->a) keeps its undirected key. Report it as
    # removed + added only when both snapshots carry _src/_tgt and they differ,
    # so graphs without the markers diff exactly as before (#4067).
    reversed_edge_keys = {
        k for k in old_edge_keys & new_edge_keys
        if old_edge_dirs[k] and new_edge_dirs[k] and old_edge_dirs[k] != new_edge_dirs[k]
    }
    added_edge_keys = (new_edge_keys - old_edge_keys) | reversed_edge_keys
    removed_edge_keys = (old_edge_keys - new_edge_keys) | reversed_edge_keys

    new_edges_list = sorted(
        [
            {
                "source": _edge_endpoints(u, v, d)[0],
                "target": _edge_endpoints(u, v, d)[1],
                "relation": d.get("relation", ""),
                "confidence": d.get("confidence", ""),
            }
            for key in added_edge_keys
            for u, v, d in new_raw_edges[key]
        ],
        key=lambda edge: tuple(
            (type(value).__name__, str(value))
            for value in (edge["source"], edge["target"], edge["relation"], edge["confidence"])
        ),
    )

    removed_edges_list = sorted(
        [
            {
                "source": _edge_endpoints(u, v, d)[0],
                "target": _edge_endpoints(u, v, d)[1],
                "relation": d.get("relation", ""),
                "confidence": d.get("confidence", ""),
            }
            for key in removed_edge_keys
            for u, v, d in old_raw_edges[key]
        ],
        key=lambda edge: tuple(
            (type(value).__name__, str(value))
            for value in (edge["source"], edge["target"], edge["relation"], edge["confidence"])
        ),
    )

    parts = []
    if new_nodes_list:
        parts.append(f"{len(new_nodes_list)} new node{'s' if len(new_nodes_list) != 1 else ''}")
    if new_edges_list:
        parts.append(f"{len(new_edges_list)} new edge{'s' if len(new_edges_list) != 1 else ''}")
    if removed_nodes_list:
        parts.append(f"{len(removed_nodes_list)} node{'s' if len(removed_nodes_list) != 1 else ''} removed")
    if removed_edges_list:
        parts.append(f"{len(removed_edges_list)} edge{'s' if len(removed_edges_list) != 1 else ''} removed")
    summary = ", ".join(parts) if parts else "no changes"

    return {
        "new_nodes": new_nodes_list,
        "removed_nodes": removed_nodes_list,
        "new_edges": new_edges_list,
        "removed_edges": removed_edges_list,
        "summary": summary,
    }


def file_level_graph(G: nx.DiGraph) -> nx.MultiDiGraph:
    """Project source-backed nodes onto files and count cross-file edges."""
    from graphify.build import _evidence, _evidence_sort_key, edge_evidence

    projected = nx.MultiDiGraph(granularity="file")
    node_files = {}
    for nid, attrs in G.nodes(data=True):
        source_file = attrs.get("source_file")
        if not source_file or attrs.get("external"):
            continue
        node_files[nid] = source_file
        if source_file not in projected:
            projected.add_node(
                source_file, label=source_file, source_file=source_file,
                file_type=attrs.get("file_type", "code"),
            )

    # Keep relations and import timing distinct so dependency queries can still
    # distinguish runtime imports from deferred and type-only imports.
    groups = {}
    for source, target, attrs in G.edges(data=True):
        src_file = node_files.get(source)
        tgt_file = node_files.get(target)
        if not src_file or not tgt_file or src_file == tgt_file:
            continue
        group = (src_file, tgt_file, attrs["relation"],
                 bool(attrs.get("deferred")), bool(attrs.get("type_only")))
        groups.setdefault(group, []).append(attrs)

    for (source, target, relation, deferred, type_only), edges in groups.items():
        records = {}
        for edge in edges:
            for entry in edge_evidence(edge):
                if record := _evidence(entry):
                    records[tuple(record.items())] = record
        evidence = sorted(records.values(), key=_evidence_sort_key)
        # Use the least certain contributing record as the primary evidence.
        primary = evidence[0] if evidence else {"source_file": source}
        attrs = {"relation": relation, "weight": len(edges), **primary}
        if len(evidence) > 1:
            attrs["also_seen"] = evidence[1:]
        if deferred:
            attrs["deferred"] = True
        if type_only:
            attrs["type_only"] = True
        projected.add_edge(source, target, **attrs)
    return projected


def find_import_cycles(
    G: nx.Graph,
    max_cycle_length: int = 5,
    top_n: int = 20,
) -> list[dict]:
    """Detect circular import dependencies at the file level.

    Collapses symbol-level nodes to their source files, builds a directed
    graph from import and re-export edges, then finds simple cycles.

    Args:
        G: The full knowledge graph (may be undirected or directed).
        max_cycle_length: Only report cycles with at most this many files.
        top_n: Maximum number of cycles to return (shortest first).

    Returns:
        List of cycle records with stable structure:
        {
          "cycle": ["a.ts", "b.ts"],
          "length": 2,
          "why": "circular dependency"
        }
    """
    if max_cycle_length < 1 or top_n < 1:
        return []

    def _endpoint_source_file(node_id: str) -> str:
        attrs = G.nodes.get(node_id, {})
        src_file = attrs.get("source_file", "")
        return src_file if isinstance(src_file, str) else ""

    if top_n <= 0 or max_cycle_length < 1:
        return []

    # Step 1: Build a directed file-level graph from import/re-export edges.
    # IMPORTANT: resolve endpoints using source_file only; never infer from label/id.
    file_graph = nx.DiGraph()

    for u, v, data in G.edges(data=True):
        rel = data.get("relation", "")
        if rel not in ("imports_from", "re_exports"):
            continue

        # Deferred `import(...)` edges are real dependencies but do not form a
        # hard file-level cycle, so they are excluded from cycle detection (#1241).
        # Type-only imports/re-exports (`import type` / `export type ... from`)
        # are erased at compile time - a cycle that closes through one cannot
        # exist at runtime (#3123). The edge itself stays in the graph.
        forward = not data.get("deferred") and not data.get("type_only")
        # An undirected build keeps one edge per file pair, so the other file's
        # runtime import back is only a stamp on this edge (#4839).
        reverse = bool(data.get("reverse_import"))
        if not forward and not reverse:
            continue

        src_file_attr = data.get("source_file", "")
        if not isinstance(src_file_attr, str) or not src_file_attr:
            continue

        u_file = _endpoint_source_file(u)
        v_file = _endpoint_source_file(v)

        # Works for both DiGraph and Graph inputs:
        # orient edge from edge.source_file endpoint to the opposite endpoint.
        if u_file == src_file_attr:
            tgt_file = v_file
        elif v_file == src_file_attr:
            tgt_file = u_file
        else:
            # Fallback: if source endpoint cannot be matched exactly,
            # still treat edge.source_file as source and pick the opposite endpoint
            # only if one endpoint has a real source_file.
            tgt_file = v_file if v_file and v_file != src_file_attr else u_file

        if not tgt_file:
            continue

        if forward:
            file_graph.add_edge(src_file_attr, tgt_file)
        if reverse:
            file_graph.add_edge(tgt_file, src_file_attr)

    from itertools import islice

    def cycles_by_length():
        for node in nx.nodes_with_selfloops(file_graph):
            yield [node]
        if max_cycle_length >= 2:
            for u, v in file_graph.edges():
                if u < v and file_graph.has_edge(v, u):
                    yield [u, v]
        if max_cycle_length < 3:
            return

        # NetworkX emits cycles in traversal order. Bound each pass by the
        # requested length so no longer cycle consumes the output limit.
        components = [file_graph.subgraph(nodes) for nodes in
                      nx.strongly_connected_components(file_graph) if len(nodes) >= 3]
        longest = min(max_cycle_length, max(map(len, components), default=0))
        for length in range(3, longest + 1):
            for component in components:
                if len(component) >= length:
                    for cycle in nx.simple_cycles(component, length_bound=length):
                        if len(cycle) == length:
                            yield cycle

    result: list[dict] = []
    for cycle in islice(cycles_by_length(), top_n):
        # NetworkX emits each cycle once up to rotation. Start with its
        # smallest filename for a stable display of the same cycle.
        start = cycle.index(min(cycle))
        result.append({
            "cycle": cycle[start:] + cycle[:start],
            "length": len(cycle),
            "why": "circular dependency",
        })

    return result


def format_import_cycles_text(cycles: list[dict]) -> str:
    """Format find_import_cycles() output into a human-readable summary."""
    if not cycles:
        return "No circular import dependencies detected."
    from .security import sanitize_label

    lines = [f"Import cycles ({len(cycles)} found):"]
    for rank, entry in enumerate(cycles, 1):
        chain = [sanitize_label(str(f)) for f in entry["cycle"]]
        chain_str = " -> ".join([*chain, chain[0]])
        lines.append(f"  {rank}. {chain_str} (length {entry['length']})")
    return "\n".join(lines)
