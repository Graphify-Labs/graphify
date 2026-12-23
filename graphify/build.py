# assemble node+edge dicts into a NetworkX graph, preserving edge direction
#
# Node deduplication — three layers:
#
# 1. Within a file (AST): each extractor tracks a `seen_ids` set. A node ID is
#    emitted at most once per file, so duplicate class/function definitions in
#    the same source file are collapsed to the first occurrence.
#
# 2. Between files (build): NetworkX G.add_node() is idempotent — calling it
#    twice with the same ID overwrites the attributes with the second call's
#    values. Nodes are added in extraction order (AST first, then semantic),
#    so if the same entity is extracted by both passes the semantic node
#    silently overwrites the AST node. This is intentional: semantic nodes
#    carry richer labels and cross-file context, while AST nodes have precise
#    source_location. If you need to change the priority, reorder extractions
#    passed to build().
#
# 3. Semantic merge (skill): before calling build(), the skill merges cached
#    and new semantic results using an explicit `seen` set keyed on node["id"],
#    so duplicates across cache hits and new extractions are resolved there
#    before any graph construction happens.
#
from __future__ import annotations
import json
import math
import os
import re
import sys
import unicodedata
from collections.abc import Iterable
from pathlib import Path
import networkx as nx
from .ids import STYLESHEET_REFERENCE_PREFIX
from .ids import make_id, normalize_id as _normalize_id
from .paths import default_graph_json as _default_graph_json
from .paths import is_absolute_any_platform as _is_abs
from .validate import VALID_CONFIDENCES, validate_extraction


# Deterministic (AST) extractors emit source_location "L<line>"; the semantic
# extraction spec emits null. Used by _is_ast_tier as a shape fallback for
# legacy items that predate the _origin marker (#2334).
_AST_LOC_RE = re.compile(r"^L\d")


def _is_ast_tier(item: dict) -> bool:
    """AST vs semantic tier. _origin wins when present; unstamped legacy items
    (pre-0.9.16) fall back to shape: deterministic extractors emit
    source_location 'L<line>', the semantic spec emits null (#2334)."""
    o = item.get("_origin")
    if o is not None:
        return o == "ast"
    loc = item.get("source_location")
    return isinstance(loc, str) and bool(_AST_LOC_RE.match(loc))


def _backfill_origin(item: dict) -> None:
    """Stamp a loaded legacy item's tier via the _is_ast_tier shape fallback (#2334).

    External import stubs are skipped, and a stamp an earlier run gave one is
    removed: a stub is re-minted from its edges on every write, so a stamped
    copy differed from a fresh build and, read as ``semantic``, was kept after
    its last import edge was gone. Unstamped, every tier decision reads it
    exactly as before (the shape fallback says non-AST).
    """
    if _is_external_stub(item):
        item.pop("_origin", None)
        return
    item.setdefault("_origin", "ast" if _is_ast_tier(item) else "semantic")
def _lost_saved_semantic_nodes(
    saved_nodes: list,
    new_nodes: list,
    deleted_sources: set[str] | None = None,
    folded: dict[str, str] | None = None,
    dedup_remap: dict[str, str] | None = None,
) -> list[dict]:
    """Saved semantic nodes whose ids are absent from the new graph.

    A node created in this run is not in ``saved_nodes``, so a sourceless stub
    cannot stand in for a missing id. ``deleted_sources`` is the files the user
    removed. A code rebuild is not a deletion: do not pass the rebuilt set.

    An auto-minted import stub (``external`` true, or ``type`` ``external``) is
    rebuilt from the import edges of this run. Dropping one is not a lost
    rationale or document node.

    ``folded`` (when given) maps each saved node id that build_from_json merged
    into an AST twin to that twin's id, so a caller comparing node counts can
    discount it.

    ``dedup_remap`` is the ``{merged-away id: survivor id}`` map entity dedup
    produced this run (#4940). A saved id it folded into a survivor that is in
    the new graph is one node, not a lost one. A survivor that is itself gone
    excuses nothing: the content went with it.
    """
    deleted = {
        norm
        for source in (deleted_sources or ())
        if (norm := _norm_source_file(source))
    }
    new_ids = {node.get("id") for node in new_nodes if isinstance(node, dict)}
    # A semantic ghost deduplicated into its AST twin (#1145) loses its id but
    # the symbol survives at the same (source_file, label).
    new_ast_loc_nodes: dict[tuple[str, str], str] = {}
    ast_loc_collisions: set[tuple[str, str]] = set()
    # AST file nodes, for the label-only fold of build_from_json Pass 2b (#3344).
    new_ast_file_nodes: list[tuple[str, str]] = []
    for node in new_nodes:
        # Match build_from_json's strict canonical-AST check (#2334).
        if not isinstance(node, dict) or node.get("_origin") != "ast":
            continue
        sf = node.get("source_file")
        if not isinstance(sf, str) or not sf:
            continue
        lbl = str(node.get("label", "")).strip()
        if not lbl:
            continue
        if _is_file_node_label(lbl, sf):
            new_ast_file_nodes.append((str(node.get("id")), sf))
        norm_sf = _norm_source_file(sf)
        if not norm_sf:
            continue
        key = (norm_sf, lbl)
        if key in new_ast_loc_nodes:
            ast_loc_collisions.add(key)
        new_ast_loc_nodes[key] = str(node.get("id"))
    file_nodes_by_label = _file_node_label_index(new_ast_file_nodes)
    file_nodes_by_source: dict[str, set[str]] = {}
    for nid, sf in new_ast_file_nodes:
        if (normalized := _norm_source_file(sf)) is not None:
            file_nodes_by_source.setdefault(normalized, set()).add(nid)

    # cluster-only and build_from_json rewrite a legacy semantic id to its
    # canonical stem, then fold a bare doc id into its `_doc` twin. That id
    # is the same node. A missing rationale id has no such successor.
    stem_remap = _semantic_id_remap(saved_nodes, None)
    rewritten = [
        {**node, "id": stem_remap[node["id"]]}
        if isinstance(node, dict) and node.get("id") in stem_remap
        else node
        for node in saved_nodes
    ]
    doc_remap = _doc_twin_remap(rewritten)

    def _renamed_present(node_id: str) -> bool:
        renamed = stem_remap.get(node_id, node_id)
        renamed = doc_remap.get(renamed, renamed)
        return renamed in new_ids

    lost: list[dict] = []
    for node in saved_nodes:
        if not isinstance(node, dict) or _is_ast_tier(node):
            continue
        if node.get("external") is True or node.get("type") == "external":
            continue
        node_id = node.get("id")
        if node_id in new_ids:
            continue
        if isinstance(node_id, str) and _renamed_present(node_id):
            continue
        if dedup_remap:
            survivor = dedup_remap.get(node_id)
            if isinstance(survivor, str) and _renamed_present(survivor):
                continue
        sf_val = node.get("source_file")
        source = _norm_source_file(sf_val) if isinstance(sf_val, str) else None
        lbl = str(node.get("label", "")).strip()
        if source and lbl:
            loc_key = (source, lbl)
            if (
                not _has_independent_semantic_evidence(node)
                and loc_key in new_ast_loc_nodes
                and loc_key not in ast_loc_collisions
            ):
                if folded is not None:
                    folded[str(node_id)] = new_ast_loc_nodes[loc_key]
                continue
        # Full-code rebuilds can relabel an AST file node with a path-qualified
        # suffix when several files share a basename. The exact (source_file,
        # label) key then disappears even though Pass 2 legitimately folded
        # an evidence-free same-source file mention. Match by exact source
        # identity, not bare filename, to avoid either silent data loss or a
        # spurious fail-closed refusal on an unrelated identically named file.
        if source and lbl and not _has_independent_semantic_evidence(node):
            same_source_twins = (
                file_nodes_by_source.get(source, set())
                if _is_file_node_label(lbl, source) else set()
            )
            if len(same_source_twins) == 1:
                if folded is not None:
                    folded[str(node_id)] = next(iter(same_source_twins))
                continue
        # Only a mention of SOME OTHER file is eligible for label-only
        # folding. If the semantic node's label names its OWN source file,
        # it is a file-self record; it must not fold into a different source's
        # AST file just because the basename happens to match.
        # Only an evidence-free mention is eligible for Pass 2b's label-only
        # fold. Rich semantic records from unrelated source files are distinct
        # provenance, even if their label happens to be a real file name.
        # Mirror build_from_json exactly; otherwise the shrink guard would
        # silently exempt a lost record that the builder no longer folds.
        file_twins = (
            file_nodes_by_label.get(lbl, [])
            if (
                lbl
                and not _has_independent_semantic_evidence(node)
                and not _is_file_node_label(lbl, source)
            ) else []
        )
        if len(file_twins) == 1:
            if folded is not None:
                folded[str(node_id)] = file_twins[0]
            continue
        if source and source in deleted:
            continue
        lost.append(node)
    return lost


def _dedup_shrink_allowance(saved_ids: set, new_ids: set, dedup_remap: dict[str, str]) -> int:
    """How many fewer nodes the graph may have because dedup merged saved ids (#4940).

    Merging N saved ids into one survivor removes N - 1 nodes when the survivor
    is new this run, and N when it is itself a saved id (that one stays in the
    count of the old graph). Only merges whose survivor is in the new graph
    count: a missing survivor is a loss, not a merge.
    """
    losers_by_survivor: dict[str, int] = {}
    for loser, survivor in dedup_remap.items():
        if loser in saved_ids and survivor in new_ids:
            losers_by_survivor[survivor] = losers_by_survivor.get(survivor, 0) + 1
    return sum(
        count if survivor in saved_ids else count - 1
        for survivor, count in losers_by_survivor.items()
    )


# Relations that say only "these two symbols appear together", with no claim about
# HOW. An extractor that finds a specific fact for a pair — a call, an import, an
# inheritance — routinely emits one of these for the same pair as well, so when the
# simple graph collapses the pair to one edge, the generic one must never be the
# survivor. Deliberately a small denylist rather than a full precedence order over
# every relation: ranking `contains` against `calls` along the SAME direction would
# be inventing a cross-axis judgement, whereas "specific beats generic" is the only
# same-direction comparison this collapse needs. The one opposite-direction
# exception is _STRUCTURAL_MEMBER_RELATIONS.
_GENERIC_RELATIONS: frozenset[str] = frozenset({"references", "uses", "mentions"})
# Membership of a type or file. On an undirected graph these share a node pair
# with a usage edge in the opposite direction when a member uses its owner: it
# calls or constructs it (`static Report Fault() { return new Report(); }`), or
# reads its static property or constant (`return Counter::$limit;`, #2391, #2791).
# Last-write kept the usage edge whenever the member id sorted after the owner
# id, so the membership edge never reached graph.json and the member disappeared
# from type walks (member lookup, explain, call resolution into the type). The
# membership edge wins; the usage edge is what this collapse drops. Only the
# usage relations below lose: any other relation (`inherits` for a nested
# subclass of its owner, an unknown one) keeps the plain last-write rule.
# Directed graphs keep both, because the two directions are different arcs.
# Same-direction `contains`/`method` vs `calls` is not ranked here.
_STRUCTURAL_MEMBER_RELATIONS: frozenset[str] = frozenset({"method", "contains"})
_MEMBER_USAGE_RELATIONS: frozenset[str] = frozenset({
    "calls", "indirect_call", "instantiates", "uses_static_prop", "references_constant",
})
_CONFIDENCE_RANK: dict[str, int] = {"EXTRACTED": 3, "INFERRED": 2, "AMBIGUOUS": 1}
# The fields that say how sure the graph is of an edge and where that came from.
# A same-relation collision keeps one edge; the loser's copy of these fields is
# folded into the winner's `also_seen` list instead of being discarded (#4881).
_EVIDENCE_KEYS: tuple[str, ...] = ("confidence", "confidence_score", "source_file", "source_location")


def _evidence(attrs: dict) -> dict:
    """The provenance fields of one edge (or ``also_seen`` entry), scalars only."""
    out: dict = {}
    for key in _EVIDENCE_KEYS:
        val = attrs.get(key)
        if isinstance(val, bool) or val is None or val == "":
            continue
        if key == "confidence_score":
            try:
                val = float(val)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(val):
                continue
        elif not isinstance(val, (str, int, float)):
            continue
        out[key] = val
    return out


def _evidence_sort_key(ev: dict) -> tuple:
    # Weakest first: lowest confidence tier, then lowest score.
    score = ev.get("confidence_score")
    return (
        _CONFIDENCE_RANK.get(str(ev.get("confidence", "")), 0),
        score is None,
        score if score is not None else 0.0,
        str(ev.get("source_file", "")),
        str(ev.get("source_location", "")),
    )


def edge_evidence(d: dict) -> list[dict]:
    """Every provenance record an edge carries: its own, then each ``also_seen``."""
    also = d.get("also_seen")
    return [d, *(a for a in also if isinstance(a, dict))] if isinstance(also, list) else [d]


def edge_lines(d: dict) -> list[int]:
    """Every line of an edge's own file where it was seen, ascending: ``source_location`` plus ``also_seen``."""
    own = d.get("source_file")
    lines: set[int] = set()
    for ev in edge_evidence(d):
        if ev is not d and ev.get("source_file") not in (None, "", own):
            continue
        m = re.fullmatch(r"L(\d+)", str(ev.get("source_location") or ""))
        if m:
            lines.add(int(m.group(1)))
    return sorted(lines)


def _fold_also_seen(winner: dict, loser: dict) -> None:
    """Record ``loser``'s provenance on ``winner`` when the two collapse (#4881).

    Entries that repeat the winner's own provenance, or each other, are dropped,
    so re-feeding a written graph.json through the build is idempotent.
    """
    own = _evidence(winner)
    kept: list[dict] = []
    for raw in (*edge_evidence(winner)[1:], loser, *edge_evidence(loser)[1:]):
        ev = _evidence(raw)
        if ev and not ev.items() <= own.items() and ev not in kept:
            kept.append(ev)
    if kept:
        winner["also_seen"] = sorted(kept, key=_evidence_sort_key)
    else:
        winner.pop("also_seen", None)

# Import-family relations whose target may legitimately be a module OUTSIDE the
# graph (stdlib, a third-party dependency, another repo). Historically the edge
# to such a target was dropped, which left the in-memory graph clean but let the
# on-disk graph.json (written by the incremental update path) keep the edge with
# no matching node — an undeclared endpoint every loader materialises as an
# attribute-less phantom (#2873). For these relations we instead mint a typed
# external stub node so every edge endpoint resolves. `calls` is intentionally
# NOT in this set: a `calls` edge to an external target only survives when the
# module was also imported (its import edge pre-mints the stub, see the Python
# external-call resolution in #3793); a `calls` edge to a never-imported target
# is still dropped as a phantom (#3156). External stubs stay out of god-node
# ranking regardless (analyze._is_concept_node filters source_file="").
_EXTERNAL_STUB_RELATIONS: frozenset[str] = frozenset(
    {"imports", "imports_from", "re_exports"}
)


def _mint_external_stub(G: "nx.Graph", node_set: set, nid: str) -> None:
    """Add a leaf node for an external import target so the edge is not dangling.

    The node is tagged ``external`` (and ``file_type='concept'`` so the schema
    validator and community/report code treat it as a non-source concept rather
    than warning on a missing ``file_type``). ``merge-graphs`` reads the
    ``external`` flag to keep these ids global instead of namespacing them per
    repo, so the same stdlib/dependency module unifies across repos (#2873).
    """
    if nid in node_set:
        return
    G.add_node(
        nid,
        label=nid,
        file_type="concept",
        type="external",
        external=True,
        source_file="",
    )
    node_set.add(nid)


def _is_external_stub(item: dict) -> bool:
    """True for a node minted by :func:`_mint_external_stub` / :func:`mint_external_stubs_in_data`.

    A stub is derived from the import edges that point at it and is minted again
    on every write, so it belongs to no extraction tier: the tier backfill must
    not stamp it (a ``semantic`` stamp made it outlive its last import edge), and
    a rebuild drops it once no edge references it.
    """
    return (
        item.get("external") is True
        and item.get("type") == "external"
        and not item.get("source_file")
    )


def mint_external_stubs_in_data(data: dict) -> None:
    """Mint external stub nodes for import-family links with an undeclared target.

    The ``--no-cluster`` / incremental write path serializes the raw merged
    extraction directly rather than going through :func:`build_from_json`, so it
    needs the same stubbing to keep the on-disk graph.json free of undeclared
    edge endpoints (#2873). Idempotent: a graph already carrying its stubs (from
    a prior run or the clustered path) is left unchanged.
    """
    nodes = data.get("nodes")
    links = data.get("links")
    if not isinstance(links, list):
        links = data.get("edges")
    if not isinstance(nodes, list) or not isinstance(links, list):
        return
    declared = {n.get("id") for n in nodes if isinstance(n, dict)}
    minted: set[str] = set()
    for e in links:
        if not isinstance(e, dict) or e.get("relation") not in _EXTERNAL_STUB_RELATIONS:
            continue
        src, tgt = e.get("source"), e.get("target")
        if (
            src in declared
            and isinstance(tgt, str)
            and tgt not in declared
            and tgt not in minted
        ):
            nodes.append({
                "id": tgt,
                "label": tgt,
                "file_type": "concept",
                "type": "external",
                "external": True,
                "source_file": "",
            })
            minted.add(tgt)


def finalize_raw_graph_endpoints(data: dict) -> None:
    """Apply build_from_json's endpoint rules to a raw (``--no-cluster``) graph.

    The clustered path builds the graph with :func:`build_from_json`, which mints
    a typed stub for an import of an external module (#2873) and drops every
    other edge it cannot attach to two declared nodes, after re-pointing an
    endpoint that differs from a declared id only by normalization. The raw
    write paths skip build_from_json, so graph.json kept those edges: a loader
    turns each missing endpoint into an attribute-less phantom node, and a link
    to a missing markdown document kept the target id the extractor built from
    the absolute checkout path.

    A stub is derived from the import edges that point at it, so a stub carried
    over from an earlier graph that no edge references any more is dropped too;
    a fresh build of the same tree would not have it.

    Re-pointing an endpoint also needs the alias index, not just
    normalization: a framework-style ``#import <Kit/ToolEvent.h>`` resolves to
    a real header whose file node is ``kit_event_toolevent``, but the edge the
    extractor emitted names the header by its bare basename (``toolevent``).
    Normalization alone cannot bridge those two ids, so the raw path used to
    mint an external stub for the import and leave the edge on it while the
    clustered path re-pointed it at the real file (#4670). Resolving against the
    shared alias index makes both write paths agree, and only a genuinely
    external import (e.g. ``<Foundation/Foundation.h>``) is left to mint a stub.
    """
    nodes = data.get("nodes")
    key = "links" if isinstance(data.get("links"), list) else "edges"
    links = data.get(key)
    if not isinstance(nodes, list) or not isinstance(links, list):
        return
    # Match build_from_json's pre-validation alias folding before applying the
    # raw-path persistence rules. An edge that still has no relation afterwards
    # has no trustworthy semantic default and must not reach graph.json (#4809).
    for edge in links:
        if isinstance(edge, dict):
            _fold_edge_aliases(edge)
    declared = {n.get("id") for n in nodes if isinstance(n, dict)}
    # A carried-over external stub is the last resort, as in build_from_json
    # (#5723): a cold build has no such node and resolves through the aliases.
    stub_ids = {
        n.get("id") for n in nodes
        if isinstance(n, dict) and isinstance(n.get("id"), str) and _is_external_stub(n)
    }
    stub_norm = {_normalize_id(nid): nid for nid in stub_ids}
    norm_to_id = {
        _normalize_id(nid): nid for nid in declared
        if isinstance(nid, str) and not nid.startswith(STYLESHEET_REFERENCE_PREFIX) and nid not in stub_ids
    }
    node_by_id = {
        n.get("id"): n for n in nodes
        if isinstance(n, dict) and isinstance(n.get("id"), str)
    }
    # Alias index (#4670): the same old-stem spellings build_from_json resolves
    # against, so an endpoint written in a pre-migration spelling still lands on
    # the node it names. Only fills gaps — never overrides a real node id.
    #
    # Kept apart from norm_to_id, gated below, for the same reason
    # build_from_json keeps it apart: the alias uniqueness check only
    # protects against two same-stem files in one language, never a
    # same-named node whose real identity is in another language (#4941).
    alias_to_id = _alias_index(
        (n.get("id"), n) for n in nodes
        if isinstance(n, dict) and isinstance(n.get("id"), str)
    )
    # MATLAB provenance of an edge's own source_file, by exact node match.
    _sf_matlab_raw: dict[str, bool] = {}
    for _n in nodes:
        if (
            isinstance(_n, dict) and isinstance(_n.get("id"), str)
            and _n.get("id") not in stub_ids and _n.get("source_file")
        ):
            _sf_matlab_raw[str(_n["source_file"])] = _node_is_matlab(_n)

    # Re-point every endpoint that has a canonical form BEFORE stubbing, so an
    # import that names a real file is not frozen onto a stub minted for its
    # unresolved spelling. build_from_json resolves first and mints only for
    # what is still missing; minting first is what left the raw path's import
    # edges on a stub for a file that was in the corpus all along (#4670).
    for e in links:
        if not isinstance(e, dict):
            continue
        # Source provenance once per edge, via its alias target when the
        # source id itself is undeclared: the target-alias guard below must
        # not depend on the source endpoint having been rewritten already.
        _src_ep0 = e.get("source", e.get("from"))
        _src_attrs0 = node_by_id.get(_src_ep0) if isinstance(_src_ep0, str) else None
        if _src_attrs0 is None and isinstance(_src_ep0, str):
            _src_alias0 = alias_to_id.get(_normalize_id(_src_ep0))
            if _src_alias0 is not None:
                _src_attrs0 = node_by_id.get(_src_alias0)
        # Declared-target provenance, for the mirror guard when the source
        # endpoint is the one arriving via an alias (source-primary pass).
        _tgt_ep0 = e.get("target", e.get("to"))
        _tgt_attrs0 = (
            node_by_id.get(_tgt_ep0)
            if isinstance(_tgt_ep0, str) and _tgt_ep0 in declared and _tgt_ep0 not in stub_ids
            else None
        )
        # Both endpoints' alias-target provenance, peeked before either
        # resolution (declared target above, alias candidates here), plus
        # the edge file's own provenance. Declared other-endpoint keeps
        # precedence; unknown stays permissive (None).
        _src_declared0 = (
            node_by_id.get(_src_ep0)
            if isinstance(_src_ep0, str) and _src_ep0 in declared and _src_ep0 not in stub_ids
            else None
        )
        _tgt_cand_attrs0 = _tgt_attrs0
        if _tgt_cand_attrs0 is None and isinstance(_tgt_ep0, str):
            _tc0 = alias_to_id.get(_normalize_id(_tgt_ep0))
            if _tc0 is not None:
                _tgt_cand_attrs0 = node_by_id.get(_tc0)
        _edge_file_matlab_raw: bool | None = None
        if e.get("source_file"):
            _edge_file_matlab_raw = _sf_matlab_raw.get(str(e.get("source_file")))
            if _edge_file_matlab_raw is None:
                _eext_raw = Path(str(e.get("source_file"))).suffix.lower()
                if _eext_raw in _EDGE_LANG_FAMILY and _eext_raw not in (".m", ".mm"):
                    _edge_file_matlab_raw = False
        for primary, alias in (("source", "from"), ("target", "to")):
            field = primary if primary in e else alias
            endpoint = e.get(field)
            if isinstance(endpoint, str) and endpoint in declared and endpoint not in stub_ids:
                continue
            if not isinstance(endpoint, str):
                continue
            if primary == "target" and endpoint.startswith(STYLESHEET_REFERENCE_PREFIX):
                continue  # preserve the asset identity for external stubbing
            norm = _normalize_id(endpoint)
            canonical = norm_to_id.get(norm)
            if canonical is None and not (primary == "target" and _is_std_angle_include(e)):
                alias_target = alias_to_id.get(norm)
                # Other endpoint's provenance: the source's for a target
                # alias, the declared target's for a source alias. Without
                # the mirror, a source-primary alias bound cross-family
                # against a declared target on the shared .m extension.
                # Declared other-endpoint wins, then the edge file's own
                # provenance, then the other endpoint's alias candidate
                # (peeked above, before either resolution is accepted).
                if primary == "target":
                    if _src_declared0 is not None:
                        _gate_raw: bool | None = _node_is_matlab(_src_declared0)
                    elif _edge_file_matlab_raw is not None:
                        _gate_raw = _edge_file_matlab_raw
                    elif _src_attrs0 is not None:
                        _gate_raw = _node_is_matlab(_src_attrs0)
                    else:
                        _gate_raw = None
                else:
                    if _tgt_attrs0 is not None:
                        _gate_raw = _node_is_matlab(_tgt_attrs0)
                    elif _edge_file_matlab_raw is not None:
                        _gate_raw = _edge_file_matlab_raw
                    elif _tgt_cand_attrs0 is not None:
                        _gate_raw = _node_is_matlab(_tgt_cand_attrs0)
                    else:
                        _gate_raw = None
                if alias_target is not None and _alias_lang_compatible(
                    e.get("source_file"),
                    (node_by_id.get(alias_target) or {}).get("source_file"),
                    edge_is_matlab=_gate_raw,
                    alias_is_matlab=_node_is_matlab(node_by_id.get(alias_target)),
                ):
                    target_attrs = node_by_id.get(alias_target) or {}
                    target_sf = target_attrs.get("source_file", "")
                    is_file_node = (
                        target_attrs.get("label") == Path(target_sf).name
                        if target_sf else False
                    )
                    if not (e.get("relation") in ("calls", "indirect_call") and is_file_node):
                        canonical = alias_target
            if canonical is None:
                canonical = stub_norm.get(norm)
            if canonical is not None:
                e[field] = canonical

    # Whatever still names an undeclared node is genuinely external: mint the
    # typed stub for it so the on-disk graph.json has no undeclared endpoint
    # (#2873), then drop the edges that still cannot attach to two declared
    # nodes.
    mint_external_stubs_in_data(data)
    declared = {n.get("id") for n in nodes if isinstance(n, dict)}
    kept: list = []
    referenced: set = set()
    dropped_schema_edges = 0
    for e in links:
        if not isinstance(e, dict):
            kept.append(e)
            continue
        if "relation" not in e:
            dropped_schema_edges += 1
            continue
        attached = True
        for primary, alias in (("source", "from"), ("target", "to")):
            field = primary if primary in e else alias
            endpoint = e.get(field)
            if isinstance(endpoint, str) and endpoint in declared:
                continue
            canonical = norm_to_id.get(_normalize_id(endpoint)) if isinstance(endpoint, str) else None
            if canonical is None:
                attached = False
                break
            e[field] = canonical
        if attached:
            kept.append(e)
            referenced.add(e.get("source", e.get("from")))
            referenced.add(e.get("target", e.get("to")))
    links[:] = kept
    if dropped_schema_edges:
        print(
            f"[graphify] WARNING: dropped {dropped_schema_edges} schema-invalid edge(s) "
            "missing required field 'relation'.",
            file=sys.stderr,
        )
    for hyperedge in data.get("hyperedges", []) or []:
        if isinstance(hyperedge, dict):
            members = hyperedge.get("nodes", hyperedge.get("members", hyperedge.get("node_ids", [])))
            if isinstance(members, list):
                referenced.update(m for m in members if isinstance(m, str))
    nodes[:] = [
        n for n in nodes
        if not (
            isinstance(n, dict)
            and n.get("external") is True
            and n.get("type") == "external"
            and not n.get("source_file")
            and n.get("id") not in referenced
        )
    ]

# Language interop families, keyed by extension, for the cross-language phantom-edge
# guard in the edge loop below. Families group by REAL interop (JS/TS share a module
# graph; C/C++/ObjC share a compilation unit via headers; JVM langs share bytecode),
# so a legitimate TS->JS import or C impl->header call survives, while a Python
# `import time` binding to a `time.ts` (#1749) or a cross-language INFERRED `calls`
# edge (#1547/#1556) is dropped. Kept local to build.py (not imported from extract.py,
# which imports build.py — a cycle) and deliberately mirrors extract._LANG_FAMILY_BY_EXT.
_EDGE_LANG_FAMILY: dict[str, str] = {
    ".py": "py", ".pyi": "py",
    ".js": "js", ".mjs": "js", ".cjs": "js", ".jsx": "js",
    ".ts": "js", ".tsx": "js", ".mts": "js", ".cts": "js",
    ".go": "go", ".rs": "rs",
    ".java": "jvm", ".kt": "jvm", ".scala": "jvm", ".groovy": "jvm",
    ".c": "c", ".h": "c", ".cc": "c", ".cpp": "c", ".hpp": "c",
    ".cxx": "c", ".hh": "c", ".hxx": "c",
    ".cu": "c", ".cuh": "c", ".metal": "c", ".m": "c", ".mm": "c", ".ino": "c",
    ".rb": "rb", ".rake": "rb", ".php": "php", ".cs": "cs", ".swift": "swift", ".lua": "lua",
    # Everything else extract._LANG_FAMILY_BY_EXT knows (#5247): an extension
    # missing here resolves to no family, so the guard silently never fires
    # (e.g. a Python `from app import db` binding to a Dart `lib/app.dart`).
    # tests/test_build.py checks that every extract extension stays covered.
    ".vue": "js", ".svelte": "js", ".astro": "js", ".ejs": "js",
    ".kts": "jvm", ".gradle": "jvm",
    ".vb": "cs", ".razor": "cs", ".cshtml": "cs", ".xaml": "cs",
    ".phtml": "php", ".php3": "php", ".php4": "php", ".php5": "php",
    ".php7": "php", ".phps": "php",
    ".luau": "lua",
    ".cbl": "cobol", ".cob": "cobol", ".cobol": "cobol", ".cpy": "cobol",
    ".liquid": "liquid",
    ".r": "r", ".sol": "solidity",
    ".erl": "erlang", ".hrl": "erlang", ".escript": "erlang",
    ".zig": "zig", ".ex": "elixir", ".exs": "elixir", ".jl": "julia",
    ".dart": "dart", ".sql": "sql",
    ".sh": "shell", ".bash": "shell",
    ".ps1": "powershell", ".psm1": "powershell", ".psd1": "powershell",
}


# Synonym mapper for known invalid file_type values that LLM subagents commonly
# emit. Keeps semantic intent close (markdown→document, tool→code) and falls
# back to "concept" for any other invalid value (see #840).
_FILE_TYPE_SYNONYMS = {
    "markdown": "document",
    "text": "document",
    "tool": "code",
    "library": "code",
    "pattern": "concept",
    "principle": "concept",
    "constraint": "concept",
    "tech": "concept",
    "technology": "concept",
    "data-source": "concept",
    "data_source": "concept",
    "gotcha": "concept",
    "framework": "concept",
}


# Hyperedge member lists are canonically keyed `nodes` (see graphify/llm.py
# extraction spec), but LLM/subagent drift and externally-supplied graph.json
# sometimes emit `members` or `node_ids`. _normalize_hyperedge_members folds
# those aliases into `nodes` at ingest so every downstream consumer reads one
# canonical key — mirroring the `from`/`to` edge-endpoint tolerance below.
_HE_MEMBER_ALIASES = ("members", "node_ids")


def _coerce_hyperedge_member_refs(he: dict, members: list) -> list:
    """Coerce a hyperedge member list to hashable scalar ids, deduped in order.

    LLM/subagent drift sometimes emits a member as an object (``{"id": "a_ts"}``)
    instead of a bare id string. Left uncoerced, the dict member is unhashable,
    so the semantic-rekey pass's ``_rekey.get(n, n)`` raised ``TypeError`` and
    aborted the whole merge — destroying a completed extraction (#2486). Object
    members collapse to their non-empty ``id`` (numeric ids str-coerced via
    ``_coerce_id``, matching #2326); members with no usable id are dropped with
    a stderr WARNING naming the hyperedge, never a crash. Hashable scalar refs
    pass through unchanged. A hyperedge that loses every member this way falls
    to the existing no-valid-members drop-with-warning in ``build_from_json``.
    """
    seen: set = set()
    coerced: list = []
    for ref in members:
        if isinstance(ref, dict):
            inner = _coerce_id(ref.get("id"))
            if inner in (None, "") or not _hashable(inner):
                print(
                    f"[graphify] WARNING: hyperedge "
                    f"'{he.get('id', '?')}' has a member object with no usable "
                    f"'id' ({ref!r}); dropping that member.",
                    file=sys.stderr,
                )
                continue
            ref = inner
        elif not _hashable(ref):
            print(
                f"[graphify] WARNING: hyperedge "
                f"'{he.get('id', '?')}' has an unusable member reference "
                f"{ref!r}; dropping that member.",
                file=sys.stderr,
            )
            continue
        if ref in seen:
            continue
        seen.add(ref)
        coerced.append(ref)
    return coerced


def _normalize_hyperedge_members(he: object) -> None:
    """Canonicalize a hyperedge's member list onto the `nodes` key, in place.

    If `nodes` is already a list it wins (canonical), and only stray alias keys
    are dropped. Otherwise the first alias (`members`, then `node_ids`) that is a
    list is moved to `nodes`, with a single stderr WARNING naming the hyperedge
    id and alias used. Leftover alias keys are always removed so downstream code
    never re-reads them. Whichever branch supplied the list, member VALUES are
    coerced to hashable scalar ids and deduped preserving order (#2486) — see
    ``_coerce_hyperedge_member_refs``.
    """
    if not isinstance(he, dict):
        return
    if isinstance(he.get("nodes"), list):
        he["nodes"] = _coerce_hyperedge_member_refs(he, he["nodes"])
    else:
        for alias in _HE_MEMBER_ALIASES:
            val = he.get(alias)
            if isinstance(val, list):
                he["nodes"] = _coerce_hyperedge_member_refs(he, val)
                print(
                    f"[graphify] WARNING: hyperedge "
                    f"'{he.get('id', '?')}' uses field '{alias}' instead of "
                    f"'nodes'; normalizing.",
                    file=sys.stderr,
                )
                break
    # Drop any leftover alias keys regardless of which branch ran above.
    for alias in _HE_MEMBER_ALIASES:
        he.pop(alias, None)


def _fold_node_aliases(node: dict) -> None:
    """Fold legacy node field aliases onto canonical keys, in place (#2194).

    ``name`` -> ``label`` and ``file``/``path``/``filepath`` -> ``source_file``
    (first non-blank alias in that order wins). Uses an empty-check (not mere
    key presence) so a node carrying ``label: ""``/``None`` next to a real
    ``name`` is healed too. When the canonical field already holds a value it
    wins and the alias key is left untouched. Without this fold an alias-only
    node enters the graph with no label/source_file: it fails validation, gets
    ``norm_label == ""`` (invisible to query/explain), and is excluded from every
    label-keyed merge/dedup — a permanent ghost that ``graphify update``
    re-feeds through build_from_json forever.

    A node-level ``confidence``/``confidence_score`` pair is folded through
    ``_fold_confidence`` too (#4529), so nodes share the normalization contract
    edges and hyperedges already have. A node without either field is left
    untouched.
    """
    if not node.get("label") and isinstance(node.get("name"), str) and node["name"]:
        node["label"] = node.pop("name")
    if not node.get("source_file"):
        for alias in ("file", "path", "filepath", "src"):
            val = node.get(alias)
            if isinstance(val, str) and val.strip():
                node["source_file"] = node.pop(alias)
                break
    _fold_confidence(node)


def _fold_confidence(obj: dict) -> None:
    """Fold a legacy/drifted ``confidence`` onto the enum, in place (#2194, #4495).

    Shared by nodes, edges and hyperedges, all of which can carry the same
    ``confidence``/``confidence_score`` pair and the same two failure modes.

    A NUMERIC ``confidence`` (pre-enum graphs stored the LLM pass's float —
    1.0/0.95/0.9/0.85 — directly in the field) normalizes to ``INFERRED``:
    numeric confidences only ever came from the LLM semantic pass, and
    LLM-derived edges/hyperedges are INFERRED by definition. The original
    float moves to ``confidence_score`` unless an explicit one is already
    present (the companion field is the authority). Without this fold, every
    reload of a pre-enum graph re-warns once per legacy entry, forever.
    ``bool`` is excluded despite subclassing ``int``: ``True`` is not a score.

    A non-exact-match STRING ``confidence`` is model drift from the same
    semantic pass, not a documented format — the extraction spec asks for the
    enum plus a separate ``confidence_score`` float, so anything else here can
    only have come from a model ignoring that spec, never a user or
    extractor. Two shapes of drift are folded differently:

    * A case variant of a real enum value (a lowercase ``"inferred"``) is
      corrected to its canonical uppercase spelling, nothing more — it IS the
      enum value, just mis-cased, so treating it as an unknown word and
      re-deriving ``confidence_score`` from it (next bullet) would be wrong.
    * Anything else (``"high"``, ``"confirmed"``, ``"medium-high"``, ...)
      folds like the numeric case above: a value that parses as a float
      backfills ``confidence_score``, and the field becomes ``INFERRED``
      regardless of whether it parsed. Without this, a graph with
      model-drifted string confidences re-warns on every command forever,
      identically to the numeric gap above.

    Structured JSON values (lists/objects) carry no usable confidence. They
    fall back to ``INFERRED`` without inventing a numeric score, just like
    an unrecognized nonnumeric string, before validation can hash them.

    ``confidence_score`` itself is NOT popped in either case: it is a
    legitimate companion field the edge loop sanitizes and to_json
    round-trips.
    """
    _conf = obj.get("confidence")
    if isinstance(_conf, (int, float)) and not isinstance(_conf, bool):
        if obj.get("confidence_score") is None:
            obj["confidence_score"] = float(_conf)
        obj["confidence"] = "INFERRED"
    elif isinstance(_conf, str) and _conf not in VALID_CONFIDENCES:
        _upper = _conf.upper()
        if _upper in VALID_CONFIDENCES:
            obj["confidence"] = _upper
        else:
            if obj.get("confidence_score") is None:
                try:
                    obj["confidence_score"] = float(_conf)
                except ValueError:
                    pass
            obj["confidence"] = "INFERRED"
    elif isinstance(_conf, (list, dict)):
        obj["confidence"] = "INFERRED"
    if not obj.get("confidence") and obj.get("confidence_score") is not None:
        obj["confidence"] = "INFERRED"


def _fold_edge_aliases(edge: dict) -> None:
    """Fold legacy edge field aliases onto canonical keys, in place (#2194).

    ``type``/``relationship`` -> ``relation`` (``type`` checked first), then
    ``confidence``/``confidence_score`` via ``_fold_confidence`` (see its own
    docstring for the numeric and string drift cases it folds).
    """
    if not edge.get("relation") and isinstance(edge.get("type"), str) and edge["type"]:
        edge["relation"] = edge.pop("type")
    if not edge.get("relation") and isinstance(edge.get("relationship"), str) and edge["relationship"]:
        edge["relation"] = edge.pop("relationship")
    _fold_confidence(edge)


def _coerce_id(value: object) -> object:
    """Return a str for a numeric id, else the value unchanged.

    ``bool`` is excluded despite subclassing ``int``: an id of ``True`` is not a
    number the model meant to name a node, and ``"True"`` would invent a label.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    return str(value)


def _hashable(value: object) -> bool:
    """True when value can be a dict key / set member (same probe as the
    inline ``try: hash(m)`` in build_from_json's hyperedge revalidation)."""
    try:
        hash(value)
    except TypeError:
        return False
    return True


def _coerce_non_string_ids(extraction: dict) -> None:
    """Coerce numeric node ids and edge/hyperedge references to str, in place (#2326).

    A backend can emit ``{"id": 10}`` where the schema says ``{"id": "10"}``.
    Every id consumer downstream assumes ``str``, so one int id aborted the build
    in three places: ``_pick_winner``'s ``_CHUNK_SUFFIX.search(n["id"])`` raised
    ``TypeError: expected string or bytes-like object``, and ``build_from_json``'s
    ``sorted(node_set)`` raised ``'<' not supported between instances of 'str'
    and 'int'`` — the latter for a lone node with nothing to dedup at all.
    Coercing keeps the node and its edges rather than dropping either, which is
    the same tolerate-and-heal treatment loose backend output already gets at the
    parse chokepoint (#1631) and in the alias folds (#2194).

    Endpoints and hyperedge members are coerced with the nodes, not after: a
    node-only coercion would renumber ``10`` to ``"10"`` and leave every edge
    pointing at the vanished ``10``, trading a loud crash for a silently
    disconnected graph. The legacy ``from``/``to`` endpoint aliases are included
    because dedup reads them directly (#803).

    Runs in BOTH ``build`` (before dedup, which keys on id) and
    ``build_from_json`` (the direct entry that reloads a persisted graph), for
    the same two-site reason as the ``_fold_node_aliases`` fold (#2194). It is
    idempotent, so the nested call on the ``build`` path is a no-op.

    Non-numeric non-str ids (``None``, lists, dicts) are left alone for
    ``validate_extraction`` to report: ``str(None) == "None"`` would fabricate a
    node id that no edge references.
    """
    for node in extraction.get("nodes") or ():
        if isinstance(node, dict) and "id" in node:
            node["id"] = _coerce_id(node["id"])
    for edge in extraction.get("edges") or ():
        if not isinstance(edge, dict):
            continue
        for key in ("source", "target", "from", "to"):
            if key in edge:
                edge[key] = _coerce_id(edge[key])
    for he in extraction.get("hyperedges") or ():
        if not isinstance(he, dict):
            continue
        # The `members`/`node_ids` aliases (#1561) are coerced too, for the
        # same reason as `from`/`to` above: they are folded onto `nodes` only
        # later, by which time the node ids they name have already become str.
        for key in ("nodes", *_HE_MEMBER_ALIASES):
            members = he.get(key)
            if isinstance(members, list):
                he[key] = [_coerce_id(ref) for ref in members]


def _repair_extraction_field_types(extraction: dict) -> None:
    """Keep valid records usable before deduplication or graph assembly."""
    dropped_nodes = dropped_edges = repaired_fields = 0
    nodes = []
    for node in extraction.get("nodes", []):
        if isinstance(node, dict):
            node_id = node.get("id")
            if "id" in node and not isinstance(node_id, str):
                dropped_nodes += 1
                continue
            if "label" in node and not isinstance(node["label"], str):
                alias = node.get("name")
                node["label"] = alias if isinstance(alias, str) and alias else node_id or ""
                repaired_fields += 1
            if "source_file" in node and not isinstance(node["source_file"], str):
                node["source_file"] = ""
                repaired_fields += 1
        nodes.append(node)
    if "nodes" in extraction:
        extraction["nodes"] = nodes

    edges = []
    for edge in extraction.get("edges", []):
        if isinstance(edge, dict):
            if "relation" in edge and not isinstance(edge["relation"], str):
                _fold_edge_aliases(edge)
            if (
                ("relation" in edge and not isinstance(edge["relation"], str))
                or any(
                    canonical in edge or alias in edge
                    for canonical, alias in (("source", "from"), ("target", "to"))
                    if not isinstance(edge.get(canonical, edge.get(alias)), str)
                )
            ):
                dropped_edges += 1
                continue
            if "source_file" in edge and not isinstance(edge["source_file"], str):
                edge["source_file"] = ""
                repaired_fields += 1
        edges.append(edge)
    if "edges" in extraction:
        extraction["edges"] = edges
    if dropped_nodes or dropped_edges or repaired_fields:
        print(
            f"[graphify] WARNING: malformed field types: skipped {dropped_nodes} node(s) "
            f"and {dropped_edges} edge(s), repaired {repaired_fields} field(s).",
            file=sys.stderr,
        )


def _norm_source_file(p: str | None, root: str | None = None) -> str | None:
    """Normalize path separators and relativize absolute paths.

    Converts backslashes to forward slashes (Windows compatibility) and, when
    root is provided, strips the absolute prefix from paths produced by semantic
    subagents so source_file is always repo-relative (fixes #932).
    """
    if not p:
        return p
    p = p.replace("\\", "/")
    if root and _is_abs(p):
        try:
            p = Path(p).relative_to(root).as_posix()
        except ValueError:
            # Lexical relative_to failed. Retry with both sides fully resolved:
            # a symlinked scan root (macOS /var -> /private/var, or a symlinked
            # home/worktree) makes the raw prefixes differ even though they point
            # at the same dir, which otherwise silently defeats prune/replace
            # matching. Only the slow path resolves, so the common lexical match
            # stays filesystem-free.
            try:
                p = Path(p).resolve().relative_to(Path(root).resolve()).as_posix()
            except (ValueError, OSError):
                pass
    return p


def _abs_identity(p: str | None, root: str | None = None) -> str | None:
    """Return a form-insensitive absolute identity for a source_file.

    prune/replace matching in build_merge otherwise compares raw strings against
    ``_norm_source_file`` output, so a node whose source_file survived in a THIRD
    form — absolute where prune_sources is relative, or vice versa, or a symlinked
    root — slips past every equality check and its nodes/edges are never pruned
    (silent survival of a deleted file's graph, #2012). Anchoring relative paths
    at ``root`` and resolving both sides to a canonical absolute posix path gives
    a fallback that matches regardless of which form each side happens to hold.
    """
    if not p:
        return None
    q = p.replace("\\", "/")
    pp = Path(q)
    if not _is_abs(q) and root:
        pp = Path(root) / q
    try:
        return pp.resolve().as_posix()
    except OSError:
        return pp.as_posix()


def _prune_identity(p: str | None, root: str | None = None) -> str | None:
    """Match corpus paths without resolving aliases *inside* the scan root.

    A scan-root symlink is an alternate spelling of the same corpus. A source
    symlink within it is a distinct corpus entry and must not delete its target
    when excluded. Resolve only the root prefix, retaining the lexical suffix.
    """
    if not p:
        return None
    q = p.replace("\\", "/")
    path = Path(q)
    if root:
        base = Path(root).resolve()
        if not _is_abs(q):
            path = base / path
        else:
            # Prefer lexical containment; resolving the full path here would
            # collapse an in-corpus alias onto its separately indexed target.
            try:
                suffix = path.relative_to(base)
            except ValueError:
                # An absolute source may use a symlinked scan-root prefix.
                # Resolve ancestors, never the source entry itself.
                for parent in path.parents:
                    try:
                        if parent.resolve() == base:
                            path = base / path.relative_to(parent)
                            break
                    except OSError:
                        continue
            else:
                path = base / suffix
    return os.path.normpath(str(path)).replace("\\", "/")


def _is_file_node_label(label: "str | None", source_file: "str | None") -> bool:
    """Whether *label* is a file node's label for *source_file* — the bare
    basename, OR a directory-qualified suffix produced by the disambiguation pass
    below (#2032). Used both to recognize file nodes when relabeling and by the
    downstream file-node predicates (analyze/tree/serve)."""
    if not label or not source_file:
        return False
    sf = str(source_file).replace("\\", "/")
    lbl = str(label)
    if lbl == sf.rsplit("/", 1)[-1]:
        return True
    return "/" in lbl and (sf == lbl or sf.endswith("/" + lbl))


def _file_node_label_index(file_nodes: list[tuple[str, str]]) -> dict[str, list[str]]:
    """Index exactly the basename and slash-delimited suffixes accepted as file labels."""
    index: dict[str, list[str]] = {}
    for node_id, source_file in file_nodes:
        path = source_file.replace("\\", "/")
        index.setdefault(path, []).append(node_id)
        for offset, char in enumerate(path):
            if char == "/" and offset + 1 < len(path):
                index.setdefault(path[offset + 1:], []).append(node_id)
    return index


def _has_independent_semantic_evidence(node: dict) -> bool:
    """Do not label-fold a semantic record with evidence of its own.

    A file mention can legitimately be folded into an AST file-self node,
    but such a fold discards the semantic record's independent explanation
    and attribution. Keep these records distinct unless the same-source
    (source_file, label) twin rule already matched them.

    Only genuine provenance counts. `metadata` and `captured_at` are attached
    to ordinary INFERRED mention ghosts by extract.py, so treating them as
    evidence would stop those ghosts folding and let duplicates proliferate
    on real graphs (#4896).
    """
    return any(
        node.get(field) not in (None, "", [], {})
        for field in ("rationale", "source_url", "author", "contributor")
    )


def _shortest_unique_suffix(sf: str, all_sfs: "set[str]") -> str:
    """Shortest trailing path suffix (basename + k parent dirs) of *sf* that is
    unique among *all_sfs*. `a/b/index.ts` vs `c/b/index.ts` -> `a/b/index.ts`;
    `x/index.ts` vs `y/index.ts` -> `x/index.ts`. Derived from the path (never the
    current label) so relabeling is idempotent across incremental rebuilds."""
    parts = [p for p in sf.replace("\\", "/").split("/") if p]
    others = [
        [p for p in o.replace("\\", "/").split("/") if p]
        for o in all_sfs if o != sf
    ]
    for k in range(1, len(parts) + 1):
        suffix = parts[-k:]
        if all(o[-k:] != suffix for o in others):
            return "/".join(suffix)
    return "/".join(parts)


def _file_label_reassignments(items: "list[tuple]") -> dict:
    """Given (key, label, source_file) triples, return {key: new_label} for file
    nodes whose basename collides with another's — the shortest unique
    directory-qualified suffix (#2032). Keys of non-colliding/basename-unique file
    nodes are omitted (their label stays bare)."""
    from collections import Counter, defaultdict
    groups: dict[str, list[tuple]] = defaultdict(list)
    for key, label, sf in items:
        if sf and label and _is_file_node_label(str(label), str(sf)):
            basename = str(sf).replace("\\", "/").rsplit("/", 1)[-1]
            groups[basename].append((key, str(sf)))
    out: dict = {}
    for members in groups.values():
        distinct = {sf for _, sf in members}
        if len(distinct) < 2:
            continue  # no collision — leave the bare basename label

        # Batch-compute shortest unique suffixes in O(M * D) linear time
        # instead of O(M^2 * D) all-pairs comparisons (#2032).
        parts_by_sf = {
            sf: tuple(p for p in sf.replace("\\", "/").split("/") if p)
            for sf in distinct
        }
        suffix_counts: Counter[tuple[str, ...]] = Counter()
        for parts in parts_by_sf.values():
            for k in range(1, len(parts) + 1):
                suffix_counts[parts[-k:]] += 1

        label_by_sf: dict[str, str] = {}
        for sf, parts in parts_by_sf.items():
            resolved = None
            for k in range(1, len(parts) + 1):
                suffix = parts[-k:]
                if suffix_counts[suffix] == 1:
                    resolved = "/".join(suffix)
                    break
            label_by_sf[sf] = resolved if resolved is not None else "/".join(parts)

        for key, sf in members:
            out[key] = label_by_sf[sf]
    return out


def _disambiguate_file_node_labels(G: "nx.Graph") -> None:
    """Relabel colliding-basename file nodes on a graph (#2032). Ids/edges are
    never changed — only display labels. Idempotent (labels derive from
    source_file, not the current possibly-qualified label)."""
    items = [(nid, a.get("label"), a.get("source_file")) for nid, a in G.nodes(data=True)]
    for nid, new_label in _file_label_reassignments(items).items():
        G.nodes[nid]["label"] = new_label


def disambiguate_file_labels_in_nodes(nodes: "list") -> None:
    """Relabel colliding-basename file nodes on a raw node-dict list, in place
    (#2032). Used by the extract --no-cluster path, which writes the merged
    extraction directly without going through build_from_json."""
    items = [
        (i, n.get("label"), n.get("source_file"))
        for i, n in enumerate(nodes) if isinstance(n, dict)
    ]
    for i, new_label in _file_label_reassignments(items).items():
        nodes[i]["label"] = new_label


def _qualify_csharp_method_labels(G: "nx.Graph") -> None:
    """Give C# method nodes an ``Owner.Name()`` display label (#4883). Ids and
    edges are never changed, and an undirected graph's owner side is read from
    the edge's recorded ``_src``/``_tgt``. Idempotent."""
    from graphify.extractors.csharp import csharp_method_label_reassignments
    method_edges = [
        (data.get("_src", u), data.get("_tgt", v))
        for u, v, data in G.edges(data=True)
        if data.get("relation") == "method"
    ]
    for nid, new_label in csharp_method_label_reassignments(
        G.nodes(data=True), method_edges
    ).items():
        G.nodes[nid]["label"] = new_label


def qualify_csharp_method_labels_in_nodes(nodes: "list", edges: "list") -> None:
    """Raw node/edge-list form of :func:`_qualify_csharp_method_labels`, in
    place, for the --no-cluster writers that bypass build_from_json (#4883)."""
    from graphify.extractors.csharp import csharp_method_label_reassignments
    method_edges = [
        (e.get("source"), e.get("target"))
        for e in edges
        if isinstance(e, dict) and e.get("relation") == "method"
    ]
    reassigned = csharp_method_label_reassignments(
        ((n.get("id"), n) for n in nodes if isinstance(n, dict)), method_edges
    )
    for n in nodes:
        if isinstance(n, dict) and n.get("id") in reassigned:
            n["label"] = reassigned[n["id"]]


def _infer_merge_root(graph_path: Path) -> str | None:
    """Best-effort scan root for relativizing paths in build_merge when the caller
    passes no ``root`` (#1571).

    Prefers the committed ``graphify-out/.graphify_root`` marker — the authoritative
    scan root graphify records at build/watch time (#686/#1423) — then falls back to
    the directory that contains the output dir (``graph.json``'s grandparent, i.e.
    ``<root>/graphify-out/graph.json`` -> ``<root>``). The grandparent heuristic is
    applied only when ``graph.json``'s own directory actually looks like a graphify
    out-dir (named like one, or holding the marker/manifest); for arbitrary layouts
    (``<root>/graph.json``, #2446) the grandparent is NOT the scan root, and guessing
    it made absolute prune_sources silently no-op. Returns None if neither resolves,
    in which case normalization is a no-op (prior behavior) and prune matching can
    still recover via :func:`_derive_prune_root`.
    """
    parent = graph_path.parent
    try:
        marker = parent / ".graphify_root"
        if marker.exists():
            recorded = marker.read_text(encoding="utf-8-sig").strip()
            recorded_path = Path(recorded)
            if recorded and recorded_path.is_dir():
                return str(recorded_path.resolve())
    except OSError:
        pass
    from .paths import GRAPHIFY_OUT
    try:
        if (
            parent.name == Path(GRAPHIFY_OUT).name
            or (parent / ".graphify_root").exists()
            or (parent / "manifest.json").exists()
        ):
            return str(parent.parent.resolve())
    except Exception:
        pass
    return None


def _build_prune_sets(
    prune_sources: "list[str] | None",
    eff_root: "str | None",
    new_sources: "set[str]",
) -> "tuple[dict[str, str], dict[str, str]]":
    """Prune match sets for build_merge / merge_raw_extraction.

    Returns ``(prune_set, prune_abs)`` mapping every match form of each prune
    entry — the raw string and the :func:`_prune_identity` absolute form —
    back to the ORIGINAL entry, so callers
    can report which entries actually matched something (#2446). Membership
    tests read like the old set-based code (``sf in prune_set``).

    "Replace" wins over a contradictory "delete" of the same source (#1796), in
    both string and absolute-identity space (#2012): every form belonging to a
    source re-extracted this run is removed.
    """
    prune_set: dict[str, str] = {}
    prune_abs: dict[str, str] = {}
    for p in (prune_sources or []):
        if not p:
            continue
        prune_set.setdefault(p, p)
        a = _prune_identity(p, eff_root)
        if a:
            prune_abs.setdefault(a, p)
    for s in new_sources:
        prune_set.pop(s, None)
        a = _prune_identity(s, eff_root)
        if a:
            prune_abs.pop(a, None)
    return prune_set, prune_abs


def _derive_prune_root(prune_sources: "list[str]", stored_sfs: "set[str]") -> "str | None":
    """Derive the scan root from absolute prune paths that matched nothing (#2446).

    When build_merge/merge_raw_extraction receive absolute prune_sources but no
    ``root``, :func:`_infer_merge_root`'s guess can be wrong for non-standard
    layouts (``graph.json`` not under ``<root>/graphify-out/``), so every prune
    entry silently no-ops. Each absolute prune path ``P`` that ends with a
    stored RELATIVE source_file ``S`` implies the candidate root
    ``P[:-len(S)-1]``. Within one graph all relative source_files share a single
    scan root, so the candidate is accepted only when it is unique and
    consistent across every suffix-matched entry; on ambiguity (or no suffix
    match at all) returns None and the caller falls through to the zero-match
    warning.
    """
    rel_sfs = [
        sf.replace("\\", "/")
        for sf in stored_sfs
        if sf and isinstance(sf, str) and not _is_abs(sf.replace("\\", "/"))
    ]
    if not rel_sfs:
        return None
    roots: set[str] = set()
    for p in prune_sources:
        if not p or not isinstance(p, str):
            continue
        q = p.replace("\\", "/")
        if not _is_abs(q):
            continue
        hits = {q[: -len(s) - 1] for s in rel_sfs if q.endswith("/" + s)}
        if len(hits) > 1:
            return None  # one entry implies two different roots — ambiguous
        roots |= hits
    if len(roots) == 1:
        return next(iter(roots))
    return None


def edge_data(G: nx.Graph, u: str, v: str) -> dict:
    """Return one edge attribute dict for (u, v), tolerating MultiGraph.

    For MultiGraph/MultiDiGraph there can be multiple parallel edges;
    this returns the first one (sufficient for callers that only need
    relation/confidence for rendering). Fixes #796.
    """
    raw = G[u][v]
    if isinstance(G, (nx.MultiGraph, nx.MultiDiGraph)):
        return next(iter(raw.values()), {})
    return raw


def edge_datas(G: nx.Graph, u: str, v: str) -> list[dict]:
    """Return every edge attribute dict for (u, v); always a list."""
    raw = G[u][v]
    if isinstance(G, (nx.MultiGraph, nx.MultiDiGraph)):
        return list(raw.values())
    return [raw]


def has_parallel_links(links: "list[dict]", directed: bool = True) -> bool:
    """True when any two link dicts share the same endpoints.

    Used to keep the serialized ``multigraph`` flag consistent with the links
    actually stored (#4500): a simple-graph write-back can restore parallel
    links from ``original_links`` while ``node_link_data`` derived
    ``multigraph: false`` from the in-memory graph, and readers that honour
    the flag then collapse the parallel edges on load.
    """
    seen: set = set()
    for link in links or []:
        if not isinstance(link, dict):
            continue
        endpoints = (link.get("source"), link.get("target"))
        key = endpoints if directed else frozenset(endpoints)
        if key in seen:
            return True
        seen.add(key)
    return False


def dedupe_nodes(nodes: list[dict]) -> list[dict]:
    """Collapse nodes sharing an ``id``, last-writer-wins on attributes.

    Mirrors what ``build_from_json``'s ``G.add_node`` does implicitly (idempotent;
    a later node overwrites an earlier one's attributes). The ``--no-cluster``
    write path dumps the raw node list without building a graph, so same-id nodes
    — e.g. a Swift ``type=module`` anchor emitted once per importing file (#1327)
    — would otherwise appear as duplicates. Insertion order follows each id's
    first appearance; the retained dict is the last one seen.
    """
    by_id: dict = {}
    for n in nodes:
        nid = n.get("id")
        if nid is None or not _hashable(nid):
            continue
        by_id[nid] = n
    return list(by_id.values())


def _execution_wins(a: dict, b: dict) -> None:
    """Fold the ``type_only`` marker of two import edges that collapse to one.

    ``type_only`` flags an import that never runs (``import type``, ``if
    TYPE_CHECKING:``); ``find_import_cycles`` skips such an edge. When two edges
    of one file pair collapse (``G.add_edge`` merges their attributes,
    ``dedupe_edges`` keeps the first), the marker of one side would stand for a
    runtime import on the other and hide its cycle. The surviving edge stays
    ``type_only`` only if every import folded into it is (#3159).
    """
    if bool(a.get("type_only")) != bool(b.get("type_only")):
        a.pop("type_only", None)
        b.pop("type_only", None)


def dedupe_edges(edges: list[dict]) -> list[dict]:
    """Collapse exact parallel edges by ``(source, target, relation)``, keeping the
    first occurrence.

    The clustered build path runs edges through a NetworkX ``DiGraph``, which
    collapses parallel edges automatically. The ``--no-cluster`` and incremental
    ``update`` write paths bypass NetworkX and concatenate edge lists raw, so
    duplicates accumulate and edge counts become non-deterministic across build
    modes / repeated updates (#1317). Deduping on the connectivity identity
    restores idempotency without losing provenance: additional locations and
    confidence evidence are folded into ``also_seen``. Callers that intentionally
    keep parallel edges (multigraph output) must not use this. ``type_only`` is
    also merged rather than first-writer-wins (see :func:`_execution_wins`).
    """
    seen: dict[tuple, dict] = {}
    out: list[dict] = []
    for e in edges:
        key = (e.get("source"), e.get("target"), e.get("relation"))
        if key in seen:
            _execution_wins(seen[key], e)
            _fold_also_seen(seen[key], e)
            continue
        seen[key] = e
        out.append(e)
    return out


def _refresh_matlab_inheritance(
    nodes: list[dict], edges: list[dict], root: str | Path | None = None,
) -> list[dict]:
    """Replace only source-owned MATLAB inheritance facts for the current nodes."""
    from graphify.extractors.resolution import _matlab_inheritance_edges
    _root = str(Path(root).resolve()) if root else None

    def rooted(item: dict) -> dict:
        if not isinstance(item, dict):
            return item
        source = item.get("source_file")
        normalized = _norm_source_file(source, _root) if isinstance(source, str) else source
        return item if normalized == source else {**item, "source_file": normalized}

    # Resolver inputs may combine absolute incoming paths with relative stored
    # paths. Canonicalize private views only; unchanged extraction context is read-only.
    resolver_nodes = [rooted(node) for node in nodes]
    resolver_edges = [rooted(edge) for edge in edges]

    matlab_sources: dict[str, str] = {}
    for node in resolver_nodes:
        if not isinstance(node, dict):
            continue
        metadata = node.get("metadata")
        node_id = node.get("id")
        source_file = node.get("source_file")
        if not isinstance(metadata, dict) or metadata.get("language") != "matlab":
            continue
        if (
            not isinstance(node_id, str)
            or not isinstance(source_file, str)
            or not source_file
        ):
            continue
        matlab_sources[node_id] = source_file

    def _is_matlab_inheritance(edge: dict) -> bool:
        if not isinstance(edge, dict) or edge.get("relation") != "inherits":
            return False
        source = edge.get("source")
        if not isinstance(source, str):
            return False
        source_file = matlab_sources.get(source)
        return (
            source_file is not None
            and edge.get("source_file") == source_file
            and _is_ast_tier(edge)
        )

    kept = [edge for edge, resolver_edge in zip(edges, resolver_edges)
            if not _is_matlab_inheritance(resolver_edge)]
    refreshed = _matlab_inheritance_edges(resolver_nodes)
    return kept + [{**edge, "_origin": "ast"} for edge in refreshed]


def _old_file_stems(rel: Path) -> list[str]:
    """Pre-migration stem forms a semantic fragment may have used for ``rel``.

    Ordered longest-first so prefix stripping is greedy and unambiguous:
      - one-parent form: ``parent.stem``  (the old _file_stem rule, #550-era)
      - zero-parent form: ``stem``        (the old llm.py prompt rule, #1509)
    """
    forms: list[str] = []
    parent = rel.parent.name
    if parent and parent not in (".", ""):
        forms.append(make_id(f"{parent}.{rel.stem}"))
    forms.append(make_id(rel.stem))
    # Dedupe while preserving order (top-level files collapse both forms).
    seen: set[str] = set()
    return [f for f in forms if f and not (f in seen or seen.add(f))]


def _alias_index(nodes: "Iterable[tuple[str, dict]]") -> dict[str, str]:
    """Map every OLD-stem spelling of a node to that node's canonical id.

    The pre-migration id recipe keyed a file's node on its stem, so a file at
    ``Kit/Event/ToolEvent.h`` used to be ``toolevent`` and is now
    ``kit_event_toolevent`` (#1504/#1509). An edge endpoint still written in the
    old spelling must resolve to the migrated node instead of dangling, so each
    node registers its old-stem forms as aliases.

    An alias is committed only when EXACTLY ONE node claims it. The old-stem
    form drops the extension and every directory but the immediate parent, so
    "ping.h" and "ping.php" in different directories both alias to bare "ping";
    committing an ambiguous alias would bind an edge to whichever same-stem file
    happened to be seen first, merging unrelated files.

    A Python module whose bare stem is a stdlib name (e.g. ``scripts/logging.py``)
    must not claim the collapsed bare-stem alias ("logging"): that alias would
    capture a genuine external ``import logging`` edge and bind it to this
    same-named local file (#4261). The directory-scoped alias form
    ("scripts_logging") is still registered, so a real stale-id reference to this
    file keeps healing.

    Both the normalized and the raw spelling of every alias are registered, so
    a caller can look an endpoint up with or without normalization.

    Shared by :func:`build_from_json` and :func:`finalize_raw_graph_endpoints`
    so the clustered and the raw (``--no-cluster``) write paths resolve an
    endpoint the same way (#4670).
    """
    from graphify.extractors.base import _file_stem as _fs
    from graphify.extractors.csharp import bare_csharp_method_label
    from graphify.extractors.resolution import _PYTHON_STDLIB_MODULE_NAMES

    _AMBIGUOUS = object()
    alias_map: dict[str, str | object] = {}

    def _register(key: str, nid: str) -> None:
        prev = alias_map.get(key)
        if prev is None:
            alias_map[key] = nid
        elif prev is not _AMBIGUOUS and prev != nid:
            alias_map[key] = _AMBIGUOUS

    # Many nodes share the same source_file; cache per-file Path/stem/stdlib work.
    file_cache: dict[str, tuple[str, str, tuple[tuple[str, str], ...]] | None] = {}
    for nid, attrs in nodes:
        if not isinstance(nid, str) or not isinstance(attrs, dict):
            continue
        sf = attrs.get("source_file")
        if not sf:
            continue
        sf_str = str(sf)
        cached = file_cache.get(sf_str)
        if cached is None:
            if sf_str in file_cache:
                continue
            if _is_abs(sf_str):
                file_cache[sf_str] = None
                continue
            rel = Path(sf_str)
            new_stem = make_id(_fs(rel))
            if not new_stem:
                file_cache[sf_str] = None
                continue
            is_py_stdlib_stem = (
                rel.suffix.lower() in (".py", ".pyi")
                and make_id(rel.stem) in _PYTHON_STDLIB_MODULE_NAMES
            )
            collected_stems: list[tuple[str, str]] = []
            for old_stem in _old_file_stems(rel):
                if old_stem == new_stem:
                    continue
                if is_py_stdlib_stem and old_stem in _PYTHON_STDLIB_MODULE_NAMES:
                    continue
                collected_stems.append((old_stem, _normalize_id(old_stem)))
            cached = (new_stem, rel.name, tuple(collected_stems))
            file_cache[sf_str] = cached
        new_stem, rel_name, stem_pairs = cached
        raw_label = str(attrs.get("label", ""))
        norm_nid = _normalize_id(nid)
        if raw_label == rel_name:
            suffix = ""  # this node IS the file, whatever its (possibly salted) id
        else:
            suffix = norm_nid[len(new_stem):] if norm_nid.startswith(new_stem) else ""
        for old_stem, norm_old_stem in stem_pairs:
            alias = old_stem + suffix
            norm_alias = _normalize_id(alias) if suffix else norm_old_stem
            _register(norm_alias, nid)
            if alias != norm_alias:
                _register(alias, nid)
        if attrs.get("_origin") == "ast":
            stripped = raw_label.strip()
            m_label = (bare_csharp_method_label(stripped, sf) if stripped.endswith("()") else None) or raw_label
            if m_label.startswith("."):
                m_name = make_id(m_label.strip().removeprefix(".").removesuffix("()"))
                m_alias = f"{new_stem}_{m_name}"
                norm_m_alias = _normalize_id(m_alias)
                if norm_nid != norm_m_alias:
                    _register(norm_m_alias, nid)
                    if m_alias != norm_m_alias:
                        _register(m_alias, nid)
    return {
        alias_key: target
        for alias_key, target in alias_map.items()
        if isinstance(target, str)
    }


def _is_std_angle_include(edge: dict) -> bool:
    """True for an include edge written as `<name>` where name is a C/C++
    standard header (`<functional>`, `<stdio.h>`), #5218.

    Such an edge's bare-stem target (`functional`) must stay an external stub:
    the alias index would otherwise bind it to any unique same-named project
    header (`libc/include/libc/functional.h`), the C/C++ counterpart of the
    Python stdlib guard in :func:`_alias_index` (#4261).
    """
    from graphify.extractors.resolution import C_STANDARD_INCLUDE_NAMES

    md = edge.get("metadata")
    if not isinstance(md, dict) or md.get("include_kind") != "angle":
        return False
    raw = md.get("raw_include")
    return isinstance(raw, str) and raw.strip() in C_STANDARD_INCLUDE_NAMES


def _node_is_matlab(attrs: object) -> bool:
    if not isinstance(attrs, dict):
        return False
    metadata = attrs.get("metadata")
    return isinstance(metadata, dict) and metadata.get("language") == "matlab"


def _alias_lang_compatible(
    edge_source_file: object,
    alias_source_file: object,
    *,
    edge_is_matlab: bool | None = None,
    alias_is_matlab: bool | None = None,
) -> bool:
    """True unless the edge's own file and the alias target's file are both in
    a KNOWN, DIFFERENT language family (#4941), or exactly one side is MATLAB.

    The uniqueness check in :func:`_alias_index` only protects against
    ambiguity between same-stem files, never against a same-named node whose
    real identity is in another language entirely: a Dart `PunchType` enum
    reference and an unrelated `PunchType.java` file both collapse to the
    bare old-stem alias "punchtype", and since only the Java file ever
    registers it, the alias commits unconditionally and binds the Dart
    reference onto the Java file. Permissive when either side's family is
    unknown (no source_file, or an extension outside the known map), so a
    legitimate same-language or provenance-less alias still resolves exactly
    as before.

    `.m` is shared by MATLAB and Objective-C, so extension families cannot
    separate them: an ObjC ``#import <ToolKit/ToolKit.h>`` would alias-bind
    to an unrelated MATLAB ``ToolKit.m`` on the shared stem. The caller
    passes each side's MATLAB provenance (from node metadata where known);
    a mismatch rejects the alias so the import stays an external stub.
    """
    if (
        edge_is_matlab is not None
        and alias_is_matlab is not None
        and edge_is_matlab != alias_is_matlab
    ):
        return False
    from graphify.extract import _lang_family
    edge_family = _lang_family(edge_source_file)
    alias_family = _lang_family(alias_source_file)
    return edge_family is None or alias_family is None or edge_family == alias_family


def _semantic_id_remap(nodes: list, root: str | None) -> dict:
    """Re-derive non-AST node ids from ``source_file`` using the canonical
    full-path stem, so a cached/LLM fragment carrying a pre-migration short id
    reconciles with the AST node instead of spawning a ghost (#1504/#1509).

    Drift-proof by construction: the new id is computed from ``source_file`` in
    code, never trusted from the fragment's own ``id`` string. AST-origin nodes
    are skipped (they are already canonical via the extract() post-pass)."""
    from graphify.extractors.base import _file_stem  # local: avoid import cost at module load

    remap: dict[str, str] = {}
    for node in nodes:
        if not isinstance(node, dict):
            continue
        if _is_ast_tier(node):
            continue
        nid = node.get("id")
        sf = node.get("source_file")
        if not nid or not isinstance(nid, str) or not sf:
            continue
        sf_norm = _norm_source_file(str(sf), root) or str(sf)
        rel = Path(sf_norm)
        if _is_abs(sf_norm):
            # Can't relativize (no/failed root) — leave the id untouched rather
            # than bake an on-disk path into it. Tested for BOTH platforms: a
            # graph built on Linux/CI carries POSIX-absolute source_files that
            # WindowsPath.is_absolute() calls relative, which leaked the whole
            # build directory into node IDs when updated on Windows (#2618).
            continue
        if not rel.name:
            # source_file equals the scan root, so _norm_source_file relativized it
            # to Path('.') — a project-level node with no per-file identity to remap.
            # Leave its id untouched (and avoid _file_stem's empty-name crash, #1618).
            continue
        new_stem = make_id(_file_stem(rel))
        if not new_stem:
            continue
        norm_nid = _normalize_id(nid)
        # Idempotency guard (#1917): an id already carrying its canonical stem is
        # done — do not re-run the legacy branch on it. When the canonical stem
        # contains a shorter legacy stem as a prefix (parent dir name == file
        # stem, e.g. `.claude/CLAUDE.md` -> `claude_claude` over legacy `claude`),
        # an already-migrated id like `claude_claude_x` still matches the legacy
        # `claude_` prefix below and would gain another stem segment on every
        # build, defeating the same_topology/no_change short-circuits. Mirrors the
        # canonical check in graph_has_legacy_ids.
        if norm_nid == new_stem or norm_nid.startswith(new_stem + "_"):
            continue
        new_id: str | None = None
        old_forms = _old_file_stems(rel)
        # #2197: on Windows, detect() can emit an ABSOLUTE source_file, and a
        # semantic fragment's id derived from that absolute path (e.g.
        # d_projects_myrepo_docs_dataflow) matches neither the canonical
        # relative stem nor the legacy short forms above — so while source_file
        # itself is healed by _norm_source_file, the id would ghost against the
        # existing graph's docs_dataflow. When the raw path was absolute and
        # relativized under root, treat the raw-absolute stem as one more
        # old-stem form — the semantic-side twin of extract.py's absolute-form
        # id registration. It is the longest form, so it goes first (greedy
        # prefix stripping, same ordering rule as _old_file_stems).
        sf_raw = str(sf).replace("\\", "/")
        if sf_raw != sf_norm and _is_abs(sf_raw):
            abs_stem = make_id(_file_stem(Path(sf_raw)))
            if abs_stem and abs_stem != new_stem and abs_stem not in old_forms:
                old_forms.insert(0, abs_stem)
        for old_stem in old_forms:
            if old_stem == new_stem:
                continue  # already canonical for this form
            if norm_nid == old_stem:
                new_id = new_stem  # the file node itself
                break
            prefix = old_stem + "_"
            if norm_nid.startswith(prefix):
                entity = norm_nid[len(prefix):]
                new_id = make_id(new_stem, entity)
                break
        if new_id and new_id != nid:
            remap[nid] = new_id
    return remap


# MCP node kinds whose ID is GLOBAL by design — deliberately shared across every
# config file that mentions them (`mcp_command_npx`, `mcp_package_...`,
# `env_var_...`), so it is not derived from ``source_file`` at all (#2408). The
# file-scoped kinds (`mcp_config_file`, `mcp_server`) ARE stem-derived and stay
# subject to legacy detection.
_MCP_GLOBAL_ID_KINDS = frozenset({"mcp_command", "mcp_package", "env_var"})


def _has_global_id(node: dict) -> bool:
    """Whether ``node``'s ID is global by construction rather than file-derived."""
    meta = node.get("metadata")
    if not isinstance(meta, dict):
        return False
    return meta.get("mcp_kind") in _MCP_GLOBAL_ID_KINDS


def legacy_id_source_prefix(graph_path: str | Path) -> str | None:
    """The scan-root prefix that a graph's stored ``source_file`` values carry.

    A build scoped to a subfolder from its parent (``graphify update sub``)
    stores ``source_file`` relative to the build's cwd (``sub/pkg/mod.py``,
    #2603) while every id is minted relative to the scan root (``pkg_mod``).
    The relative ``.graphify_root`` marker next to the graph records exactly
    that offset (``sub``). Returns it in normalized POSIX form, or None when
    there is no offset: no marker, an absolute marker (the build anchored
    source_file at the scan root itself), ``.``, or a path leaving the cwd.
    """
    try:
        text = (Path(graph_path).parent / ".graphify_root").read_text(
            encoding="utf-8-sig"
        ).strip()
    except (OSError, UnicodeError, ValueError):
        return None
    if not text:
        return None
    text = text.replace("\\", "/")
    if _is_abs(text):
        return None
    import posixpath
    prefix = posixpath.normpath(text)
    if prefix in (".", "") or prefix == ".." or prefix.startswith("../"):
        return None
    return prefix


def graph_has_legacy_ids(nodes: list, root: str | Path | None = None, sample: int = 300,
                         source_prefix: str | None = None) -> bool:
    """Whether a loaded graph still uses pre-#1504 node IDs (parent-dir / filename
    stem) rather than the full repo-relative path. Read-only consumers (query,
    serve) use this to nudge the user to rebuild, since they don't re-extract.

    Heuristic and cheap: only **file-level** nodes (source_location ``L1``) are
    inspected, because their ID is unambiguously the file stem. Symbol nodes are
    skipped — some extractors scope a symbol by package/directory (Go's
    ``_make_id(pkg_dir, name)`` → ``sub_thing``), which can coincide with an old
    file-stem form and would otherwise false-positive. Nodes whose ID is global by
    construction (see ``_MCP_GLOBAL_ID_KINDS``) are skipped for the same reason.
    Returns True as soon as one file node's ID matches an OLD stem form but not the
    canonical full-path form.

    ``source_prefix`` (see :func:`legacy_id_source_prefix`) is the cwd->scan-root
    offset stored source_file values carry; it is stripped before the stem is
    derived, since ids never include it. Without it a fresh subfolder build reads
    as legacy: ``sub/pkg/mod.py`` wants ``sub_pkg_mod``, and the real ``pkg_mod``
    looks exactly like the old one-parent form."""
    # From graphify.ids, not graphify.extractors.base: importing anything under
    # graphify.extractors loads every language extractor, which `query` and the
    # MCP server would pay on each start just for this function.
    from graphify.ids import _file_stem
    _r = str(root) if root is not None else None
    _pfx = (source_prefix.replace("\\", "/").rstrip("/") + "/") if source_prefix else None
    checked = 0
    for node in nodes:
        if not isinstance(node, dict):
            continue
        if str(node.get("source_location") or "") != "L1":
            continue  # only file-level nodes carry an unambiguous file-stem ID
        if _has_global_id(node):
            # #2408: MCP ingest stamps every node it emits with line 1 (JSON has no
            # line info), so globally-scoped nodes slip past the L1 proxy for
            # "file-level". For `sub/.mcp.json` the old bare stem is `mcp` while the
            # canonical stem is `sub_mcp`, so a perfectly valid `mcp_command_npx`
            # reads as a legacy `mcp_`-prefixed id and warns on every fresh build.
            # (A root-level `.mcp.json` never tripped it: there `mcp` IS canonical.)
            continue
        nid = node.get("id")
        sf = node.get("source_file")
        if not nid or not isinstance(nid, str) or not sf:
            continue
        sf_norm = _norm_source_file(str(sf), _r) or str(sf)
        if _is_abs(sf_norm):
            continue
        if _pfx and sf_norm.startswith(_pfx):
            sf_norm = sf_norm[len(_pfx):]
        rel = Path(sf_norm)
        if not rel.name:
            continue  # source_file == scan root -> Path('.'), no file stem (#1618)
        new_stem = make_id(_file_stem(rel))
        if not new_stem:
            continue
        norm = _normalize_id(nid)
        if norm == new_stem or norm.startswith(new_stem + "_"):
            checked += 1
        else:
            for old in _old_file_stems(rel):
                if old != new_stem and (norm == old or norm.startswith(old + "_")):
                    return True
            checked += 1
        if checked >= sample:
            break
    return False


def _doc_twin_remap(nodes: list) -> dict[str, str]:
    """Map a markdown quick-scan's bare doc node ``<slug>`` to the semantic
    ``<slug>_doc`` node for the SAME file (#1799).

    The markdown quick-scan (``extract_markdown``) mints a file node with the
    bare id ``_make_id(path)`` while the semantic pass mints ``<slug>_doc`` for
    the same document. A ``graphify update`` after a semantic build leaves both,
    splitting the file's edges across two disconnected nodes. Canonicalize to the
    semantic ``_doc`` node (it carries the richer references/hyperedges). Gated to
    ``file_type == "document"`` on BOTH twins with an identical ``source_file``,
    so an unrelated code symbol ``foo`` and ``foo_doc`` never merge. The bare
    record must be a page/file node; an AST record or a heading at the `_doc`
    ID is never a semantic twin. Legacy unmarked file twins remain supported.
    """
    by_id: dict[str, dict] = {}
    for n in nodes:
        if isinstance(n, dict) and n.get("id"):
            by_id[str(n["id"])] = n
    remap: dict[str, str] = {}
    for nid, node in by_id.items():
        if not nid.endswith("_doc"):
            continue
        bare = by_id.get(nid[:-4])
        if bare is None:
            continue
        sf = node.get("source_file")
        if not sf or bare.get("source_file") != sf:
            continue
        if node.get("file_type") != "document" or bare.get("file_type") != "document":
            continue
        if node.get("node_kind") == "heading" or node.get("_origin") == "ast":
            continue
        if bare.get("node_kind") == "heading":
            continue
        if bare.get("node_kind") != "page" and not _is_file_node_label(
            bare.get("label"), sf
        ):
            continue
        remap[nid[:-4]] = nid
    return remap


def build_from_json(extraction: dict, *, directed: bool = False, root: str | Path | None = None,
                    dedup: bool = True) -> nx.Graph:
    """Build a NetworkX graph from an extraction dict.

    directed=True produces a DiGraph that preserves edge direction (source→target).
    directed=False (default) produces an undirected Graph for backward compatibility.
    root: if given, absolute source_file paths from semantic subagents are made
        relative to root so all nodes share a consistent path key (#932).
    dedup=False preserves distinct non-AST IDs rather than coalescing nodes by
        file and label. AST/semantic and document-file twin reconciliation
        remain enabled.
    """
    _root = str(Path(root).resolve()) if root else None
    # NetworkX <= 3.1 serialised edges as "links"; remap to "edges" for compatibility.
    if "edges" not in extraction and "links" in extraction:
        extraction = dict(extraction, edges=extraction["links"])

    # Hyperedge persistence is dual-slot (#2485): to_json writes BOTH a
    # top-level `hyperedges` key AND the nested `graph.hyperedges` (node_link
    # graph attrs), but node_link_data-only writers emit just the nested slot.
    # Fold the nested slot onto the top-level key ONCE, so every downstream
    # pass (_coerce_non_string_ids, _normalize_hyperedge_members, the member
    # revalidation before G.graph["hyperedges"] is set) reads one location.
    if "hyperedges" not in extraction and isinstance(
        (extraction.get("graph") or {}).get("hyperedges"), list
    ):
        extraction = dict(extraction, hyperedges=extraction["graph"]["hyperedges"])

    # Numeric ids from a loose backend become str before anything keys on them
    # (#2326) — after the links remap so aliased edges are covered too.
    _coerce_non_string_ids(extraction)

    # Canonicalize legacy node/edge schema before validation.
    for node in extraction.get("nodes", []):
        if not isinstance(node, dict):
            continue
        if "source" in node and "source_file" not in node:
            # Count edges that reference this node so the warning is actionable (#479)
            node_id = node.get("id", "?")
            affected_edges = sum(
                1 for e in extraction.get("edges", [])
                if e.get("source") == node_id or e.get("target") == node_id
            )
            print(
                f"[graphify] WARNING: node '{node_id}' uses field 'source' instead of "
                f"'source_file' — {affected_edges} edge(s) may be misrouted. "
                f"Rename the field to 'source_file' to silence this warning.",
                file=sys.stderr,
            )
            node["source_file"] = node.pop("source")
        # Fold the remaining legacy node aliases (`name`->`label`,
        # `path`->`source_file`, #2194) before validation and before the
        # semantic-rekey / ghost-merge passes below, all of which key on
        # label/source_file and would otherwise skip the node entirely.
        _fold_node_aliases(node)
        # Default missing/None file_type to "concept" so legacy graph.json
        # entries (and stub nodes preserved by `_rebuild_code` from older
        # graphify versions that didn't always populate file_type) don't
        # trigger spurious "invalid file_type 'None'" validator warnings (#660).
        if node.get("file_type") in (None, ""):
            node["file_type"] = "concept"
        ft = node.get("file_type", "")
        if not isinstance(ft, str):
            node["file_type"] = "concept"
        elif ft and ft not in {"code", "document", "paper", "image", "rationale", "concept"}:
            node["file_type"] = _FILE_TYPE_SYNONYMS.get(ft, "concept")

    # Canonicalize hyperedge member lists (#1561): producers sometimes key the
    # member list `members`/`node_ids` instead of `nodes`. Fold aliases onto
    # `nodes` here — BEFORE validation and the semantic-rekey loop below — so
    # every downstream consumer (rekey, source_file relativize, to_json) reads
    # one canonical key, the same way edge endpoints alias from/to at build.
    # Confidence is folded here too (#4495): a hyperedge carries the same
    # confidence/confidence_score pair an edge does, and the same legacy
    # numeric or model-drifted string values, but had no fold of its own.
    for he in extraction.get("hyperedges", []) or []:
        if isinstance(he, dict):
            _normalize_hyperedge_members(he)
            _fold_confidence(he)

    # Fold legacy edge field aliases (`type`->`relation`,
    # `confidence_score`->`confidence`, #2194) BEFORE validation. The existing
    # from/to endpoint fold lives in the edge loop further down, which runs
    # after validate_extraction — too late for fields the validator requires.
    for edge in extraction.get("edges", []):
        if isinstance(edge, dict):
            _fold_edge_aliases(edge)

    _repair_extraction_field_types(extraction)
    errors = validate_extraction(extraction)
    # Dangling edges (stdlib/external imports) are expected - only warn about real schema errors.
    real_errors = [e for e in errors if "does not match any node id" not in e]
    if real_errors:
        # Break the warning down by cause (#2194): a mixed batch used to surface
        # only real_errors[0], hiding every other failure mode. Group on the
        # "missing required field 'X'" suffix and report per-cause counts plus
        # one example each, so the operator sees the full shape of the damage.
        by_cause: dict[str, list[str]] = {}
        for err in real_errors:
            m = re.search(r"missing required field '[^']*'", err)
            by_cause.setdefault(m.group(0) if m else "other schema issue", []).append(err)
        breakdown = "; ".join(
            f"{len(errs)}x {cause} (e.g. {errs[0]})" for cause, errs in by_cause.items()
        )
        print(
            f"[graphify] Extraction warning ({len(real_errors)} issues): {breakdown}",
            file=sys.stderr,
        )
    # Deterministic semantic re-key (#1504/#1509): the node-ID stem is now the
    # full repo-relative path (docs/v1/api/README.md -> docs_v1_api_readme), but
    # the semantic cache is UNVERSIONED, so a cached/LLM fragment can still carry
    # an OLD short id whose stem was just the immediate parent dir (api_readme),
    # or a prompt-drifting id with zero parent dirs (readme). Rather than trust
    # LLM prose to emit the right stem, we re-derive every non-AST node's id from
    # its own source_file in code, so a drifted fragment physically reconciles
    # with the AST node instead of spawning a ghost / a re-bill. AST-origin nodes
    # already carry canonical ids (the extract() id-remap post-pass guarantees it)
    # and are left untouched.
    _rekey: dict[str, str] = _semantic_id_remap(extraction.get("nodes", []), _root)
    if _rekey:
        for node in extraction.get("nodes", []):
            if isinstance(node, dict) and node.get("id") in _rekey:
                node["id"] = _rekey[node["id"]]
        for edge in extraction.get("edges", []):
            if not isinstance(edge, dict):
                continue
            if edge.get("source") in _rekey:
                edge["source"] = _rekey[edge["source"]]
            if edge.get("target") in _rekey:
                edge["target"] = _rekey[edge["target"]]
        for he in extraction.get("hyperedges", []) or []:
            if isinstance(he, dict) and isinstance(he.get("nodes"), list):
                # Guard on hashability (#2486): _normalize_hyperedge_members
                # has already coerced members above, but a still-unhashable ref
                # must pass through rather than abort the merge on dict.get.
                he["nodes"] = [
                    _rekey.get(n, n) if _hashable(n) else n for n in he["nodes"]
                ]

    # Merge markdown quick-scan bare doc nodes into their semantic `_doc` twin
    # for the same file, so a document is one node regardless of which pipeline
    # touched it last (#1799).
    _doc_remap = _doc_twin_remap(extraction.get("nodes", []))
    if _doc_remap:
        # Preserve structural metadata when the semantic document wins. Keep
        # its own ID, label, location and tier: copying AST provenance would
        # make an AST-only update delete the semantic layer.
        _doc_nodes = {str(n["id"]): n for n in extraction.get("nodes", [])
                      if isinstance(n, dict) and n.get("id")}
        for bare_id, doc_id in _doc_remap.items():
            for key, value in _doc_nodes[bare_id].items():
                if key not in {"id", "label", "source_location", "_origin"}:
                    _doc_nodes[doc_id].setdefault(key, value)
        extraction["nodes"] = [
            n for n in extraction.get("nodes", [])
            if not (isinstance(n, dict) and n.get("id") in _doc_remap)
        ]
        _new_edges = []
        for edge in extraction.get("edges", []):
            if isinstance(edge, dict):
                s0, t0 = edge.get("source"), edge.get("target")
                if s0 in _doc_remap:
                    edge["source"] = _doc_remap[s0]
                if t0 in _doc_remap:
                    edge["target"] = _doc_remap[t0]
                # Drop only self-loops the remap itself collapsed (a bare->_doc
                # link becoming doc->doc); leave any pre-existing self-loop alone.
                if edge.get("source") == edge.get("target") and (s0 in _doc_remap or t0 in _doc_remap):
                    continue
            _new_edges.append(edge)
        extraction["edges"] = _new_edges
        for he in extraction.get("hyperedges", []) or []:
            if isinstance(he, dict) and isinstance(he.get("nodes"), list):
                # Same hashability guard as the _rekey pass above (#2486).
                he["nodes"] = [
                    _doc_remap.get(n, n) if _hashable(n) else n for n in he["nodes"]
                ]

    G: nx.Graph = nx.DiGraph() if directed else nx.Graph()
    for node in extraction.get("nodes", []):
        # Skip dict nodes with a missing or non-hashable id (e.g. a list emitted
        # by a buggy LLM extraction) so NetworkX add_node never raises
        # TypeError: unhashable type. Non-dict nodes are deliberately left to
        # raise as before, so callers that probe build for shape errors (e.g.
        # the multigraph diagnostic) still observe the malformed shape.
        if isinstance(node, dict):
            if "id" not in node:
                continue
            try:
                hash(node["id"])
            except TypeError:
                print(
                    f"[graphify] WARNING: skipping node with non-hashable id "
                    f"{node['id']!r} (must be a string).",
                    file=sys.stderr,
                )
                continue
            if "source_file" in node:
                node["source_file"] = _norm_source_file(node["source_file"], _root)
            # definition_file names a file inside the scanned tree exactly like
            # source_file (the #2990 decl/def merge stamps it from the impl's
            # source_file BEFORE this normalization runs), so it must be made
            # portable the same way - it used to ship absolute, leaking the
            # build host's layout into graph.json and MCP get_node (#3223).
            if "definition_file" in node:
                node["definition_file"] = _norm_source_file(node["definition_file"], _root)
        G.add_node(node["id"], **{k: v for k, v in node.items() if k != "id"})
    node_set = set(G.nodes())

    # #1145 (extended): merge LLM ghost-duplicate nodes into AST canonical nodes.
    # Original bug: AST uses parent-qualified IDs (mingpt_bpe_get_pairs) while LLM
    # uses bare-stem IDs (bpe_get_pairs) — different IDs, same symbol.
    # Original fix only caught LLM nodes with source_location=None; LLM now
    # populates source_location, so those ghosts survived. Extended fix: use
    # _origin=="ast" as the canonical signal. AST nodes always win; any non-AST
    # node sharing (basename, label) with an AST node is a ghost.
    _loc_nodes: dict[tuple[str, str], str] = {}   # (source_file, label) -> canonical node id
    _loc_collisions: set[tuple[str, str]] = set()  # keys shared by 2+ AST nodes
    _noloc_nodes: dict[tuple[str, str], str] = {}  # (source_file, label) -> ghost node id
    _ast_file_nodes: list[tuple[str, str]] = []  # (node_id, source_file) for AST file-self nodes (#3344)
    _ast_method_nodes: dict[tuple[str, str], list[str]] = {}  # (source_file, norm_method) -> [ast_nid, ...]
    from graphify.extractors.csharp import bare_csharp_method_label

    # Pass 1: collect canonical nodes — AST-origin nodes take precedence over LLM nodes.
    # When 2+ AST nodes share a key (same-named symbols in same-named files across
    # directories, e.g. render in two index.ts), the key is ambiguous: merging a
    # ghost would pick an arbitrary winner via set-iteration order (#1257). Track
    # those keys so Pass 2 skips them — same conservatism as
    # _rewire_unique_stub_nodes, which only merges when exactly one real def exists.
    # Iterate in a deterministic (sorted) order, not set-iteration order, so the
    # canonical winner and the ambiguity decisions below don't flip run-to-run
    # with CPython's per-process string-hash seed (#1753) — the same reason the
    # edge-iteration loop further down sorts on purpose.
    for nid in sorted(node_set):
        attrs = G.nodes[nid]
        label = str(attrs.get("label", "")).strip()
        sf = str(attrs.get("source_file", ""))
        if not label or not sf:
            continue
        # Strict _origin check on purpose — NOT _is_ast_tier (#2334): existing
        # graph items are backfilled with _origin at load time, so inside a
        # build the only unstamped items are fresh SEMANTIC chunks (extract()
        # always stamps AST output). Those may carry drifted 'L<line>'
        # source_locations (the very ghosts #1145-extended collapses), and the
        # shape fallback would misread them as AST — turning two same-file LLM
        # duplicates into a fake AST/AST collision that blocks their merge.
        is_ast = attrs.get("_origin") == "ast"
        if attrs.get("source_location") or is_ast:
            # Key on the FULL normalized source_file, not the bare basename
            # (#2068): the AST/LLM ghost twins of #1145 always share the same
            # source_file (different ids, same file), so full-path keying still
            # collapses them, while unrelated same-basename nodes in DIFFERENT
            # directories (docs/a/index.md vs docs/b/index.md) now get distinct
            # keys and are never falsely merged. This subsumes the #1753/#1257
            # cross-file ambiguity guard, which is why the non-AST branch below
            # no longer needs it.
            key = (sf, label)
            if is_ast:
                # Two AST nodes on the same key (same file, same label) is an
                # ambiguous collision.
                if key in _loc_nodes and G.nodes[_loc_nodes[key]].get("_origin") == "ast":
                    _loc_collisions.add(key)
                # AST-origin nodes always overwrite a prior non-AST entry.
                _loc_nodes[key] = nid
                # #3344: a self-referential semantic pass (e.g. re-extracting a
                # saved graphify-out/memory/*.md query answer) mints a NEW
                # non-AST node for every bare file path/basename it mentions in
                # prose ("App.tsx", "customer-app/index.ts"), stamped with
                # source_file = the memory doc being read, NOT the file named in
                # the prose. That wrong source_file means such a ghost can never
                # hit the (sf, label) key above — same underlying bug as #1145,
                # just with the (source_file, label) *pair* broken instead of
                # only the id. Record every AST node whose own label already
                # names its own file (_is_file_node_label — the same "is this a
                # file node" predicate the label-disambiguation pass uses) so
                # Pass 2b below can catch these by label alone.
                if _is_file_node_label(label, sf):
                    _ast_file_nodes.append((nid, sf))
                # Only a method-shaped label (`.name()`) is a method-ghost
                # candidate — gate on BOTH the leading dot and the `()` suffix so
                # a dotfile label like `.env` is never mistaken for a method
                # (#3705 follow-up). Key on the normalized name for parity with
                # the alias index below and the rest of the dedup passes.
                m_label = bare_csharp_method_label(label, sf) or label
                if m_label.startswith(".") and m_label.endswith("()"):
                    m_name = make_id(m_label.removeprefix(".").removesuffix("()"))
                    _ast_method_nodes.setdefault((sf, m_name), []).append(nid)
            else:
                # First non-AST node for this (file, label) wins as canonical; a
                # later same-key node is a genuine same-file duplicate and still
                # collapses in Pass 2.
                _loc_nodes.setdefault(key, nid)

    # Pass 2: find ghosts — non-AST nodes that have an AST canonical twin.
    _ghost_remap: dict[str, str] = {}  # ghost_id -> canonical_id
    for nid in sorted(node_set):
        attrs = G.nodes[nid]
        if attrs.get("_origin") == "ast":
            continue  # AST nodes are never ghosts (strict check — see Pass 1)
        label = str(attrs.get("label", "")).strip()
        sf = str(attrs.get("source_file", ""))
        if not label or not sf:
            continue
        key = (sf, label)
        if key in _loc_collisions:
            continue  # ambiguous key: no safe canonical winner, leave ghost intact
        if key in _loc_nodes and _loc_nodes[key] != nid:
            if not dedup and G.nodes[_loc_nodes[key]].get("_origin") != "ast":
                continue
            # #4896: an independent semantic explanation is not a disposable
            # AST twin even when it names the SAME physical source file.
            # Preserve the original semantic id, rationale and source attribution.
            if _has_independent_semantic_evidence(attrs):
                continue
            _noloc_nodes[key] = nid
        elif key not in _loc_nodes:
            # Spec-conformant method ghost omitting class segment / leading dot
            # (#3705). Normalize the same way the index was built so raw-label
            # casing/punctuation differences still match; remap only on a single
            # unambiguous AST-method candidate.
            m_name = make_id(label.removeprefix(".").removesuffix("()"))
            m_candidates = _ast_method_nodes.get((sf, m_name), [])
            if len(m_candidates) == 1:
                _ghost_remap[nid] = m_candidates[0]
    # For every ghost that has an AST counterpart, record a remap.
    for key, sem_id in _noloc_nodes.items():
        ast_id = _loc_nodes.get(key)
        if ast_id is not None:
            _ghost_remap[sem_id] = ast_id

    # Pass 2b (#3344): catch ghosts the (source_file, label) key above cannot,
    # because their source_file is simply wrong — a semantic pass over a
    # document that only *mentions* a file (a saved graphify-out/memory/*.md
    # query answer, a README, an ADR) stamps the file's own name as a new
    # node's label but the DOCUMENT's path as source_file, since it has no way
    # to know the mentioned file's real path. Resolve these by label alone
    # against an index of AST file-self nodes collected in Pass 1. "App.tsx"
    # matches source_file ".../App.tsx", and "customer-app/index.ts" matches ".../apps/customer-app/index.ts" (a
    # directory-qualified suffix, e.g. the leading "apps/" the prose dropped).
    # Conservative by construction: a label matching 0 or 2+ AST files is left
    # alone (0 = no known file, 2+ = genuinely ambiguous — same "no safe
    # canonical winner" rule Pass 2's _loc_collisions already applies).
    if _ast_file_nodes:
        file_nodes_by_label = _file_node_label_index(_ast_file_nodes)
        for nid in sorted(node_set):
            if nid in _ghost_remap:
                continue  # already resolved by the exact (sf, label) key
            attrs = G.nodes[nid]
            if attrs.get("_origin") == "ast":
                continue
            label = str(attrs.get("label", "")).strip()
            if not label:
                continue
            matches = file_nodes_by_label.get(label, [])
            if (
                len(matches) == 1
                and not _has_independent_semantic_evidence(attrs)
                and not _is_file_node_label(label, attrs.get("source_file"))
            ):
                _ghost_remap[nid] = matches[0]

    # Remove ghost nodes from the graph; edges will be re-pointed via norm_to_id.
    for ghost_id in _ghost_remap:
        G.remove_node(ghost_id)
        node_set.discard(ghost_id)
    if _ghost_remap:
        # These folds are intentional (#1145, #3344, #3705), so the write
        # guards must not read them as lost nodes. Report them on the same
        # {merged-away id: survivor id} channel entity dedup uses (#4940).
        G.graph.setdefault("_dedup_remap", {}).update(_ghost_remap)

    # Normalized ID map: lets edges survive when the LLM generates IDs with
    # slightly different casing or punctuation than the AST extractor.
    # e.g. "Session_ValidateToken" maps to "session_validatetoken".
    # An external stub carried over from an earlier graph is derived data: a
    # cold build of the same tree has no such node and resolves the endpoint
    # through the alias index below. Letting the stub match first kept an
    # incremental import on it after the file it names was added (#5723), so
    # stubs are only the last resort.
    stub_ids = {nid for nid in node_set if _is_external_stub(G.nodes[nid])}
    stub_norm = {_normalize_id(nid): nid for nid in stub_ids}
    norm_to_id: dict[str, str] = {
        _normalize_id(nid): nid for nid in node_set
        if not nid.startswith(STYLESHEET_REFERENCE_PREFIX) and nid not in stub_ids
    }
    # Also map ghost IDs to their canonical AST replacements.
    for ghost_id, canonical_id in _ghost_remap.items():
        norm_to_id[_normalize_id(ghost_id)] = canonical_id
        norm_to_id[ghost_id] = canonical_id
    # Pre-migration alias index (#1504): register each canonical node's OLD-stem id
    # forms as aliases so a stale-id edge endpoint coming from an un-re-keyed
    # fragment (e.g. an incremental update whose fragment references a symbol in a
    # file that was NOT re-extracted) still resolves to the migrated node instead
    # of dangling. Only fills gaps — never overrides a real node id.
    #
    # The old-stem form drops the extension and (for the file node itself) every
    # directory but the immediate parent, so it collapses easily: "ping.h" and
    # "ping.php" in different directories both alias to bare "ping". Collecting
    # every candidate for an alias BEFORE committing any of them — and only
    # committing when exactly one candidate claims it — keeps this a precise
    # re-keying aid instead of a silent cross-file (and cross-language) merge.
    # Without this, a dangling edge to a bare, deliberately-unscoped fallback id
    # (e.g. the C/C++ extractor's last-resort target for an #include it couldn't
    # resolve to a real path) could ride this alias onto whichever unrelated
    # same-stem file happened to be inserted first into ``node_set`` — a Python
    # set, so "first" is hash-order, not anything meaningful.
    #
    # A file node's OWN id is not always a clean ``new_stem`` prefix: when a
    # same-directory ``.h``/``.cpp`` pair collides on their shared pre-extension
    # id, _disambiguate_colliding_node_ids salts both apart into ids like
    # ``tools_aolserver_utility_h_tools_aolserver_utility`` — which no longer
    # string-prefixes cleanly for the suffix math below. Detecting "this IS the
    # file node" by label (every file node's label is its own basename,
    # regardless of id mangling) instead of by id shape keeps a salted file node
    # in the alias competition, so a genuine collision (a C header AND an
    # unrelated same-named PHP script) is still caught as ambiguous instead of
    # the header silently dropping out of the race and leaving the PHP file as
    # the lone (wrong) "unambiguous" winner.
    #
    # The index itself lives in _alias_index so the raw (--no-cluster) write
    # path resolves endpoints identically (#4670).
    #
    # Kept apart from norm_to_id, not merged into it: the uniqueness check in
    # _alias_index only protects against two same-stem files in the SAME
    # language racing for one alias, never against a same-named node whose
    # real identity is in another language (#4941). Gating the alias lookup
    # itself, below, catches that case without touching the unconditional
    # normalized-id and ghost-remap entries norm_to_id already carries.
    alias_to_id = _alias_index((nid, G.nodes[nid]) for nid in node_set)

    def _resolve_endpoint(raw_id: str, edge_source_file: object, relation: str = "", allow_alias: bool = True, edge_is_matlab: bool | None = None) -> str:
        if raw_id.startswith(STYLESHEET_REFERENCE_PREFIX):
            return raw_id
        norm = _normalize_id(raw_id)
        resolved = norm_to_id.get(norm)
        if resolved is not None:
            return resolved
        if not allow_alias:
            return stub_norm.get(norm, raw_id)
        alias_target = alias_to_id.get(norm)
        if alias_target is not None and _alias_lang_compatible(
            edge_source_file, G.nodes[alias_target].get("source_file"),
            edge_is_matlab=edge_is_matlab,
            alias_is_matlab=_node_is_matlab(G.nodes[alias_target]),
        ):
            target_attrs = G.nodes[alias_target]
            target_sf = target_attrs.get("source_file", "")
            is_file_node = (
                target_attrs.get("label") == Path(target_sf).name
                if target_sf else False
            )
            if not (relation in ("calls", "indirect_call") and is_file_node):
                return alias_target
        return stub_norm.get(norm, raw_id)

    # Iterate edges in a deterministic order. The graph is undirected and stores
    # direction in _src/_tgt; when two edges collapse onto the same node pair the
    # last write wins, so an unstable iteration order flips _src/_tgt run-to-run
    # and makes the serialized graph churn. Sorting fixes the last-write outcome.
    dropped_schema_edges = 0
    _ext_cache: dict[str, str] = {"": ""}

    def _sf_ext(sf: object) -> str:
        s = str(sf) if sf else ""
        ext = _ext_cache.get(s)
        if ext is None:
            ext = Path(s).suffix.lower()
            _ext_cache[s] = ext
        return ext

    # MATLAB provenance of an edge's own source_file, by exact node match.
    # .m/.mm stay unknown (shared MATLAB/ObjC); any other known extension is
    # definitively non-MATLAB. Unknown stays None (permissive fallback).
    _sf_matlab: dict[str, bool] = {}
    for _nid in node_set:
        if _nid in stub_ids:
            continue
        _sf = G.nodes[_nid].get("source_file")
        if _sf:
            _sf_matlab[str(_sf)] = _node_is_matlab(G.nodes[_nid])
            _nsf = _norm_source_file(str(_sf), _root)
            if _nsf:
                _sf_matlab.setdefault(_nsf, _sf_matlab[str(_sf)])

    def _peek_matlab(raw_id: object) -> bool | None:
        """Alias/norm candidate's MATLAB provenance, before accepting it."""
        if not isinstance(raw_id, str):
            return None
        if raw_id in node_set and raw_id not in stub_ids:
            return _node_is_matlab(G.nodes[raw_id])
        cand = norm_to_id.get(_normalize_id(raw_id)) or alias_to_id.get(_normalize_id(raw_id))
        if cand is not None and cand not in stub_ids:
            return _node_is_matlab(G.nodes[cand])
        return None

    for edge in sorted(
        extraction.get("edges", []),
        key=lambda e: (
            str(e.get("source", e.get("from", ""))),
            str(e.get("target", e.get("to", ""))),
            str(e.get("relation", "")),
        ),
    ):
        if "source" not in edge and "from" in edge:
            edge["source"] = edge["from"]
        if "target" not in edge and "to" in edge:
            edge["target"] = edge["to"]
        if "source" not in edge or "target" not in edge:
            continue
        src, tgt = edge["source"], edge["target"]
        # Skip edges with non-hashable endpoints (e.g. a list emitted by a buggy
        # LLM extraction) so the `not in node_set` membership test below never
        # raises TypeError: unhashable type. The validator already reported these.
        try:
            hash(src)
            hash(tgt)
        except TypeError:
            print(
                f"[graphify] WARNING: skipping edge with non-hashable endpoint "
                f"(source={src!r}, target={tgt!r}).",
                file=sys.stderr,
            )
            continue
        # Remap mismatched IDs via normalization before dropping the edge.
        _edge_rel = str(edge.get("relation", ""))
        _edge_is_matlab = (
            _node_is_matlab(G.nodes[src])
            if src in node_set and src not in stub_ids else None
        )
        _tgt_is_matlab = (
            _node_is_matlab(G.nodes[tgt])
            if isinstance(tgt, str) and tgt in node_set and tgt not in stub_ids else None
        )
        # Both endpoints' alias-target provenance, peeked BEFORE either
        # resolution is accepted: with both endpoints undeclared aliases the
        # target status is otherwise None for the source check, so a MATLAB
        # source candidate binds unchecked and the refreshed status then
        # launders a MATLAB target candidate into a same-family pair even
        # when the edge's own file is the other family. Declared-node
        # fast paths keep precedence; unknown stays permissive (None).
        _src_peek_matlab = _peek_matlab(src)
        _tgt_peek_matlab = _tgt_is_matlab if _tgt_is_matlab is not None else _peek_matlab(tgt)
        _edge_sf = edge.get("source_file")
        _edge_file_matlab: bool | None = None
        if _edge_sf:
            _edge_file_matlab = _sf_matlab.get(str(_edge_sf))
            if _edge_file_matlab is None:
                _nsf = _norm_source_file(str(_edge_sf), _root)
                if _nsf:
                    _edge_file_matlab = _sf_matlab.get(_nsf)
            if _edge_file_matlab is None:
                _eext = _sf_ext(_edge_sf)
                if _eext in _EDGE_LANG_FAMILY and _eext not in (".m", ".mm"):
                    _edge_file_matlab = False
        if src not in node_set or src in stub_ids:
            _src_gate = _tgt_is_matlab if _tgt_is_matlab is not None else (
                _edge_file_matlab if _edge_file_matlab is not None else _tgt_peek_matlab
            )
            src = _resolve_endpoint(src, edge.get("source_file"), _edge_rel, edge_is_matlab=_src_gate)
            if src in node_set and src not in stub_ids:
                # Source may have just alias-resolved: refresh provenance so
                # the target check below sees the resolved node's language.
                _edge_is_matlab = _node_is_matlab(G.nodes[src])
        if tgt not in node_set or tgt in stub_ids:
            _tgt_gate = _edge_is_matlab if _edge_is_matlab is not None else (
                _edge_file_matlab if _edge_file_matlab is not None else _src_peek_matlab
            )
            tgt = _resolve_endpoint(
                tgt, edge.get("source_file"), _edge_rel,
                allow_alias=not _is_std_angle_include(edge),
                edge_is_matlab=_tgt_gate,
            )
        if src not in node_set or tgt not in node_set:
            # An import/re-export whose target is not a declared node points at
            # an external module (stdlib / third-party / another repo). Mint a
            # typed external stub so the on-disk graph.json has no undeclared
            # endpoint (#2873), rather than dropping the edge and leaving loaders
            # to materialise an attribute-less phantom. Only the missing *target*
            # of an import-family edge is stubbed; a dangling source, or a
            # missing endpoint on any other relation (e.g. a sourceless external
            # call target, suppressed by #3156), is still dropped.
            if (
                edge.get("relation") in _EXTERNAL_STUB_RELATIONS
                and src in node_set
                and tgt not in node_set
                and isinstance(tgt, str)
            ):
                _mint_external_stub(G, node_set, tgt)
            else:
                continue  # external/stdlib target on a non-import relation - expected
        # `target_file` is a transient import-disambiguation salt hint (#1814)
        # with no downstream reader; it holds an absolute path, so it must never
        # be persisted. Disambiguation already pops it off fresh extractions —
        # dropping it here as well keeps a pre-fix graph's stale absolute hint
        # from surviving an incremental build_merge, which re-serializes base
        # edges through here without re-running disambiguation.
        # `local_alias` is the same shape of transient hint (#2082): it exists only
        # for the module arm of _resolve_python_member_calls to match an aliased
        # import receiver, and extract() already drops it once that pass has run.
        # Dropping it here too covers a stale pre-fix graph re-serialized through
        # an incremental build_merge, same rationale as target_file above.
        # Sanitize numeric edge fields (#1960): an explicit ``"weight": null`` in
        # the extraction JSON survives ``.get("weight", 1.0)`` (the key is present,
        # so the default never applies) and reaches Louvain/Leiden as None,
        # crashing modularity arithmetic with a TypeError (graspologic's Leiden
        # even panics on NaN). Coerce to float and fall back to the schema default
        # of 1.0 for anything the clustering backends reject — None, non-numeric
        # strings, NaN/inf, negatives — while numeric strings coerce cleanly.
        # Repair (not drop) the key so graph.json round-trips a clean value and a
        # cluster-only/--update reload never re-ingests the null.
        attrs = {k: v for k, v in edge.items() if k not in ("source", "target", "target_file", "local_alias")}
        for _num_key in ("weight", "confidence_score"):
            if _num_key in attrs:
                try:
                    _num_val = float(attrs[_num_key])
                except (TypeError, ValueError):
                    _num_val = 1.0
                if not math.isfinite(_num_val) or _num_val < 0:
                    _num_val = 1.0
                attrs[_num_key] = _num_val
        if "also_seen" in attrs:
            _fold_also_seen(attrs, {})
        # Backfill source_file from the endpoint nodes (every node carries one).
        # Semantic/LLM edges occasionally omit it, which downstream validation
        # flags and leaves query results with no file reference (#1279).
        if not attrs.get("source_file"):
            attrs["source_file"] = (
                G.nodes[src].get("source_file")
                or G.nodes[tgt].get("source_file")
                or ""
            )
        if "source_file" in attrs:
            attrs["source_file"] = _norm_source_file(attrs["source_file"], _root)
        if "also_seen" in attrs:
            for evidence in edge_evidence(attrs)[1:]:
                if evidence.get("source_file"):
                    evidence["source_file"] = _norm_source_file(evidence["source_file"], _root)
            _fold_also_seen(attrs, {})
        # Relation aliases are folded before validation, but a still-missing
        # relation has no trustworthy default. Other historically tolerated edge
        # gaps have repair/default paths elsewhere in this builder; relation does
        # not. Fail closed rather than persist an uninterpretable edge (#4809).
        if "relation" not in attrs:
            dropped_schema_edges += 1
            continue
        if attrs.get("definition_file"):
            # Same portability rule as source_file (#3223); heals a graph
            # written before the fix on its next rebuild.
            attrs["definition_file"] = _norm_source_file(attrs["definition_file"], _root)
        # Drop cross-language phantom edges — the same short names (render, parse,
        # time, ...) recur across language boundaries, so an unresolved target can
        # bind to a same-named node in another language. The extraction spec forbids
        # this for `calls`; it is equally invalid for `imports`/`references` (a
        # Python `import time` must not bind to a `time.ts`, #1749).
        _edge_rel = attrs.get("relation")
        if _edge_rel in ("calls", "imports", "imports_from", "references"):
            # .m is shared with Objective-C. Keep that provenance boundary for
            # native code while letting source-backed docs/configs reach the
            # established family gate below.
            src_ext = _sf_ext(G.nodes[src].get("source_file"))
            tgt_ext = _sf_ext(G.nodes[tgt].get("source_file"))
            src_matlab = _node_is_matlab(G.nodes[src])
            tgt_matlab = _node_is_matlab(G.nodes[tgt])
            if src_matlab != tgt_matlab:
                non_matlab = G.nodes[tgt] if src_matlab else G.nodes[src]
                non_matlab_ext = tgt_ext if src_matlab else src_ext
                source_backed_doc_or_config = bool(non_matlab.get("source_file")) and (
                    non_matlab.get("file_type") in {"document", "paper", "image"}
                    or non_matlab_ext not in _EDGE_LANG_FAMILY
                )
                # An external stub endpoint (no source_file) is exempt: a
                # MATLAB import of an outside module legitimately ends on a
                # minted stub, exactly as the pre-boundary family gate kept
                # it (stub ext has no family). Source-backed cross-family
                # endpoints still drop below.
                if _is_external_stub(non_matlab):
                    pass
                elif _edge_rel == "calls" or not source_backed_doc_or_config:
                    continue
            src_fam = _EDGE_LANG_FAMILY.get(src_ext)
            tgt_fam = _EDGE_LANG_FAMILY.get(tgt_ext)
            if _edge_rel == "calls":
                # Unchanged #1547/#1556 behavior: only INFERRED calls, and drop as
                # soon as either family differs (an unknown ext counts as different).
                # A VB call the VB resolver bound to one C# target is not a name
                # match; a C# bare name matched to a VB Module member still is (#4570).
                # VB shares the "cs" family for imports/references (#5247), but a
                # call between VB and C# is a bare-name guess unless the VB resolver
                # bound it, so calls give .vb a family of its own.
                src_call_fam = "vb" if src_ext == ".vb" else src_fam
                tgt_call_fam = "vb" if tgt_ext == ".vb" else tgt_fam
                if (
                    attrs.get("confidence") == "INFERRED"
                    and src_ext and tgt_ext and src_call_fam != tgt_call_fam
                    and not attrs.get("_vbnet_resolved")
                ):
                    continue
            else:
                # imports/references: drop only when BOTH endpoints are known code
                # languages of different families, so a config->code reference
                # (unknown ext, e.g. a manifest) is never mistaken for a phantom.
                # A .liquid file legitimately references assets of other languages
                # (assets/x.js); the Liquid extractor only emits file-verified edges.
                if (
                    src_fam is not None and tgt_fam is not None and src_fam != tgt_fam
                    and src_fam != "liquid"
                ):
                    continue
        # A file-level import or re-export cannot carry useful connectivity when
        # both endpoints resolve to the same node.  This most often happens when
        # the target is an unresolved bare module name (``builtins``, ``poseidon``)
        # that the legacy-ID alias index above mistakes for the importing file's
        # own old stem.  It also covers a nested module importing its parent file:
        # at file-node granularity that relationship necessarily collapses.  Keep
        # other self-edges, notably recursive ``calls``, because those are real
        # program structure rather than import-resolution artifacts.
        if src == tgt and _edge_rel in ("imports", "imports_from", "re_exports"):
            continue
        # Preserve original edge direction - undirected graphs lose it otherwise,
        # causing display functions to show edges backwards.
        attrs["_src"] = src
        attrs["_tgt"] = tgt
        # Before the drops below, so a runtime import that folds into a
        # type-only edge still clears its marker (#3159). The reverse-direction
        # duplicate that the undirected graph drops (#1061) is another file's
        # import, not this one: the surviving edge keeps its own marker.
        # `_EXTERNAL_STUB_RELATIONS` is the import family (imports, imports_from, re_exports).
        if _edge_rel in _EXTERNAL_STUB_RELATIONS and G.has_edge(src, tgt):
            _prior = G[src][tgt]  # G is a plain Graph/DiGraph here, one dict per pair
            _reverse_dup = (
                not G.is_directed()
                and _prior.get("relation") == attrs.get("relation")
                and _prior.get("_src") == tgt and _prior.get("_tgt") == src
            )
            if _prior.get("relation") in _EXTERNAL_STUB_RELATIONS and not _reverse_dup:
                _execution_wins(_prior, attrs)
        # When the graph is undirected and the same node pair appears twice with
        # the same relation but opposite directions (e.g. a `calls` b and b `calls` a),
        # nx.Graph collapses them into one edge. The deterministic sort above means
        # the lexicographically-later direction would systematically overwrite the
        # earlier one's _src/_tgt, silently flipping the surviving edge's caller
        # and callee. First-seen direction wins instead — drop the redundant
        # reverse-direction duplicate so the original direction is preserved (#1061).
        if not G.is_directed() and G.has_edge(src, tgt):
            existing = edge_data(G, src, tgt)
            existing_rel = existing.get("relation")
            incoming_rel = attrs.get("relation")
            reverse = existing.get("_src") == tgt and existing.get("_tgt") == src
            if reverse and existing_rel == incoming_rel:
                # For an import the dropped leg is the other half of a two-file
                # cycle. Stamp the kept edge so find_import_cycles still sees it
                # (#4839); a type-only or deferred import closes no cycle.
                if (
                    incoming_rel in ("imports_from", "re_exports")
                    and not attrs.get("type_only")
                    and not attrs.get("deferred")
                ):
                    existing["reverse_import"] = True
                elif incoming_rel in ("calls", "indirect_call"):
                    # A dropped mutual-call leg is the other direction of a
                    # real call pair (visitor/descender, recursive descent).
                    # Stamp the kept edge with the dropped leg's call sites so
                    # callees/callers/chain/path still see the dropped
                    # direction (#5944), the way reverse_import keeps an
                    # import cycle visible (#4839). A pair with several
                    # dropped call sites accumulates them under also_seen
                    # instead of keeping only the last one.
                    new_site = {
                        "source_file": attrs.get("source_file"),
                        "source_location": attrs.get("source_location"),
                    }
                    stamp = existing.get("reverse_call")
                    if isinstance(stamp, dict):
                        known = [
                            (stamp.get("source_file"), stamp.get("source_location")),
                            *(
                                (s.get("source_file"), s.get("source_location"))
                                for s in stamp.get("also_seen", [])
                                if isinstance(s, dict)
                            ),
                        ]
                        key = (new_site["source_file"], new_site["source_location"])
                        if key not in known:
                            stamp.setdefault("also_seen", []).append(new_site)
                    else:
                        existing["reverse_call"] = new_site
                continue
            # Different relations in opposite directions are two facts that only
            # share a pair because the graph is undirected. A type's
            # `method`/`contains` edge and its member's usage edge back (a call,
            # a static property or constant read) are that case: last-write kept
            # whichever source id sorted later, and when the usage won the member
            # vanished from every walk of the type. The membership edge wins. If
            # the usage edge is already stored, the membership edge falls through
            # and replaces it below.
            if (
                reverse
                and existing_rel in _STRUCTURAL_MEMBER_RELATIONS
                and incoming_rel in _MEMBER_USAGE_RELATIONS
            ):
                continue
        # A pair that already carries a SPECIFIC relation must not be downgraded
        # to a generic one. Only one edge survives per pair here, and the sort
        # above orders same-pair edges by relation name, so "last write wins"
        # resolved the winner alphabetically — which put `references` after
        # `calls` and `uses` after everything. On graphify's own corpus that
        # rewrote all 144 pairs where the extraction found both `calls` and
        # `references` into plain `references`, and callflow's relation filter
        # does not include `references`, so those call sites left the call graph
        # entirely. Alphabetical order carries no meaning; keeping the specific
        # fact does. The reverse (specific arriving after generic) still
        # overwrites, so the outcome no longer depends on edge order at all.
        if G.has_edge(src, tgt):
            existing_attrs = edge_data(G, src, tgt)
            existing_rel = existing_attrs.get("relation")
            if (
                attrs.get("relation") in _GENERIC_RELATIONS
                and existing_rel is not None
                and existing_rel not in _GENERIC_RELATIONS
            ):
                continue
            if existing_rel == attrs.get("relation"):
                existing_conf = existing_attrs.get("confidence")
                incoming_conf = attrs.get("confidence")
                existing_rank = _CONFIDENCE_RANK.get(existing_conf, 0)
                incoming_rank = _CONFIDENCE_RANK.get(incoming_conf, 0)
                if existing_rank > incoming_rank:
                    _fold_also_seen(existing_attrs, attrs)
                    continue
                if existing_rank == incoming_rank:
                    # An AST edge keeps its pair against a semantic copy of the same
                    # relation (#5334). Otherwise a copy with a line number won by
                    # arrival order, the edge moved to the document, and the next
                    # --update of that document deleted the code fact. Strict
                    # _origin, not _is_ast_tier: inside a build the only unstamped
                    # items are fresh semantic chunks (see the ghost-collapse note).
                    existing_ast = existing_attrs.get("_origin") == "ast"
                    incoming_ast = attrs.get("_origin") == "ast"
                    if existing_ast != incoming_ast:
                        if existing_ast:
                            _fold_also_seen(existing_attrs, attrs)
                            continue
                        # The incoming AST edge replaces the semantic copy below.
                    elif existing_attrs.get("source_location") and not attrs.get("source_location"):
                        _fold_also_seen(existing_attrs, attrs)
                        continue
                    else:
                        existing_score = existing_attrs.get("confidence_score")
                        incoming_score = attrs.get("confidence_score")
                        if (
                            existing_score is not None
                            and incoming_score is not None
                            and existing_score > incoming_score
                        ):
                            _fold_also_seen(existing_attrs, attrs)
                            continue
                _fold_also_seen(attrs, existing_attrs)
            # add_edge merges into the stored dict: a field only the loser
            # carried (its score, its line, its also_seen) would otherwise stay
            # on the winner. That holds when a different relation replaces the
            # stored edge too: its also_seen records another relation's sites.
            for _key in (*_EVIDENCE_KEYS, "also_seen"):
                if _key not in attrs:
                    existing_attrs.pop(_key, None)
        G.add_edge(src, tgt, **attrs)
    if dropped_schema_edges:
        print(
            f"[graphify] WARNING: dropped {dropped_schema_edges} schema-invalid edge(s) "
            "missing required field 'relation'.",
            file=sys.stderr,
        )
    # A carried-over stub whose edges now resolve elsewhere is referenced by
    # nothing; a cold build never mints it, and the raw write path drops it too.
    if stub_ids:
        _he_members: set = set()
        for _he in extraction.get("hyperedges", []) or []:
            if isinstance(_he, dict):
                for _key in ("nodes", "members", "node_ids"):
                    _members = _he.get(_key)
                    if isinstance(_members, list):
                        _he_members.update(m for m in _members if isinstance(m, str))
        for _stub in sorted(stub_ids):
            if _stub in G and G.degree(_stub) == 0 and _stub not in _he_members:
                G.remove_node(_stub)
    hyperedges = extraction.get("hyperedges", [])
    if hyperedges:
        # Relativize hyperedge source_file the same way nodes and edges are
        # (above), so to_json — which has no root and writes G.graph["hyperedges"]
        # verbatim — never leaks an absolute path from a semantic subagent (#1418).
        kept_hyperedges = []
        for he in hyperedges:
            if isinstance(he, dict) and he.get("source_file"):
                he["source_file"] = _norm_source_file(he["source_file"], _root)
            # Validate members against the built node set (#1916): a hyperedge
            # member absent from the graph used to be copied into
            # G.graph["hyperedges"] verbatim and reach graph.json dangling,
            # even from a live (non-cache) extraction. Mirror the pairwise-edge
            # handling above: remap mismatched ids via normalization first,
            # then drop members that still don't resolve; drop the hyperedge
            # itself when no valid member remains (single-member hyperedges
            # are legal in this codebase, e.g. a per-file flow, so we prune
            # rather than require two survivors).
            if isinstance(he, dict) and isinstance(he.get("nodes"), list):
                valid_members = []
                for m in he["nodes"]:
                    try:
                        hash(m)
                    except TypeError:
                        continue
                    if m not in node_set and isinstance(m, str):
                        m = norm_to_id.get(_normalize_id(m), m)
                    if m in node_set:
                        valid_members.append(m)
                if not valid_members:
                    print(
                        f"[graphify] WARNING: dropping hyperedge "
                        f"{he.get('id', '?')!r} — none of its members "
                        f"{he.get('nodes')!r} match built nodes.",
                        file=sys.stderr,
                    )
                    continue
                if valid_members != he["nodes"]:
                    he["nodes"] = valid_members
            kept_hyperedges.append(he)
        if kept_hyperedges:
            G.graph["hyperedges"] = kept_hyperedges
        else:
            # Full wipeout (#2485): every incoming hyperedge failed member
            # revalidation. Store an EXPLICIT empty list — distinct from
            # "this graph never carried hyperedge metadata" — and say loudly
            # that the persisted set is about to be emptied, so the per-edge
            # warnings above can't scroll past unnoticed.
            G.graph["hyperedges"] = []
            print(
                f"[graphify] WARNING: all {len(hyperedges)} hyperedge(s) were "
                f"dropped by member revalidation; graph.json's hyperedge set "
                f"will be emptied on the next export.",
                file=sys.stderr,
            )
    # Runs LAST, after the alias-competition above (which relies on file-node
    # labels still being bare basenames): give colliding-basename file nodes a
    # directory-qualified display label so lookup/discovery can disambiguate
    # them (#2032). Labels only — ids and edges are untouched.
    _disambiguate_file_node_labels(G)
    # Also last, after the method-ghost passes above: C# methods display with
    # their owning type (#4883).
    _qualify_csharp_method_labels(G)
    return G


def build(
    extractions: list[dict],
    *,
    directed: bool = False,
    dedup: bool = True,
    dedup_llm_backend: str | None = None,
    root: str | Path | None = None,
    protected_ids: "set[str] | None" = None,
) -> nx.Graph:
    """Merge multiple extraction results into one graph.

    directed=True produces a DiGraph that preserves edge direction (source→target).
    directed=False (default) produces an undirected Graph for backward compatibility.
    dedup=True (default) runs entity deduplication before building the graph.
    dedup_llm_backend: if set (e.g. "gemini", "claude", or "kimi"), uses LLM to resolve
        ambiguous pairs in the 75–92 Jaro-Winkler score zone.
    root: if given, absolute source_file paths are made relative to root (#932).
    protected_ids: optional set of node IDs to protect from being collapsed with
        other protected nodes during incremental merge (#3477).

    With dedup disabled, extractions are merged in order and the last node's
    attributes win (NetworkX add_node overwrites). With dedup enabled, nodes
    sharing an ID use a deterministic survivor and retain missing attributes
    from duplicate records of the same source entity. Genuine cross-file ID
    collisions remain isolated and are reported.
    """
    from graphify.dedup import deduplicate_entities
    combined: dict = {"nodes": [], "edges": [], "hyperedges": [], "input_tokens": 0, "output_tokens": 0}
    for ext in extractions:
        combined["nodes"].extend(ext.get("nodes", []))
        combined["edges"].extend(ext.get("edges", []))
        combined["hyperedges"].extend(ext.get("hyperedges", []))
        combined["input_tokens"] += ext.get("input_tokens", 0)
        combined["output_tokens"] += ext.get("output_tokens", 0)
    _root = str(Path(root).resolve()) if root else None
    _dedup_collapsed = 0
    _dedup_remap: dict[str, str] = {}
    if dedup and combined["nodes"]:
        # Numeric ids must be str before dedup, which keys on them and would
        # raise TypeError in _pick_winner's regex search (#2326). build_from_json
        # coerces too, but that runs after dedup — too late for this path.
        _coerce_non_string_ids(combined)
        _repair_extraction_field_types(combined)
        # Fold legacy node field aliases before dedup (#2194): dedup runs BEFORE
        # build_from_json and keys on `label`, so a `name`/`file`/`path` alias node
        # would be invisible to it and only label-dedup one build later, after
        # build_from_json's own fold has healed the persisted graph.json.
        for n in combined["nodes"]:
            if isinstance(n, dict):
                _fold_node_aliases(n)
                # Normalize source_file and definition_file to the build root before
                # deduplication (#3472), so exact-ID collision checks and same-file
                # attribute merging operate on canonical repo-relative paths rather
                # than false-flagging absolute paths from semantic subagents as
                # different files.
                if "source_file" in n:
                    n["source_file"] = _norm_source_file(n["source_file"], _root)
                if "definition_file" in n:
                    n["definition_file"] = _norm_source_file(n["definition_file"], _root)
        _before_dedup = len(combined["nodes"])
        combined["nodes"], combined["edges"] = deduplicate_entities(
            combined["nodes"], combined["edges"], communities={},
            dedup_llm_backend=dedup_llm_backend, root=_root,
            # Hyperedge members reference node ids too, so they need the same
            # survivor rewiring the edges get (#2805).
            hyperedges=combined.get("hyperedges"),
            protected_ids=protected_ids,
            remap_out=_dedup_remap,
        )
        _dedup_collapsed = _before_dedup - len(combined["nodes"])
    G = build_from_json(combined, directed=directed, root=_root, dedup=dedup)
    # CLI reads this to tell a dedup shrink from a file deletion (#3774).
    # Popped before to_json so it is not stored in graph.json.
    if _dedup_collapsed:
        G.graph["_dedup_collapsed"] = _dedup_collapsed
    # Which ids dedup folded into which survivor, for the #479 write guard
    # (#4940). Popped by to_json, so it is not stored in graph.json.
    if _dedup_remap:
        G.graph.setdefault("_dedup_remap", {}).update(_dedup_remap)
    return G


def take_shrink_accounting(G) -> tuple[int, int]:
    """Read and remove the #3774 counters.

    ``build`` / ``build_merge`` stash these on ``G.graph`` for the extract
    CLI. ``to_json`` also removes them so any other writer cannot persist
    them into graph.json.
    """
    attrs = getattr(G, "graph", None)
    if not isinstance(attrs, dict):
        return 0, 0
    collapsed = int(attrs.pop("_dedup_collapsed", 0) or 0)
    pruned = int(attrs.pop("_pruned_node_count", 0) or 0)
    return collapsed, pruned


def take_dedup_remap(G) -> dict[str, str]:
    """Read and remove the ``{merged-away id: survivor id}`` map (#4940).

    ``build`` stashes it on ``G.graph`` when entity dedup merged nodes.
    ``to_json`` calls this to excuse a saved id the merge folded into a twin,
    and it also drops the key so it is never persisted into graph.json.
    """
    attrs = getattr(G, "graph", None)
    if not isinstance(attrs, dict):
        return {}
    remap = attrs.pop("_dedup_remap", None)
    return dict(remap) if isinstance(remap, dict) else {}


def _norm_label(label: str | None) -> str:
    """Canonical dedup key — Unicode-aware, preserves CJK/word characters."""
    if not isinstance(label, str):
        label = "" if label is None else str(label)
    label = unicodedata.normalize("NFKC", label)
    return re.sub(r"[\W_ ]+", " ", label.casefold(), flags=re.UNICODE).strip()


def deduplicate_by_label(nodes: list[dict], edges: list[dict]) -> tuple[list[dict], list[dict]]:
    """Merge nodes that share a normalised label, rewriting edge references.

    Prefers IDs without chunk suffixes (_c\\d+) and shorter IDs when tied.
    Drops self-loops created by the merge.

    Dormant: this is NOT wired into ``build()`` — the active dedup path is
    ``deduplicate_entities`` (imported and called in ``build``), which supersedes
    it. The previous "Called in build() automatically" note was never true. It
    also merges by label alone with no ``file_type`` guard, so it must not be
    enabled for code nodes: same-label symbols from different files/packages
    (e.g. two ``Account`` types) would collapse into one — the cross-file
    conflation ``deduplicate_entities`` deliberately avoids for code (#1205).
    """
    _CHUNK_SUFFIX = re.compile(r"_c\d+$")
    canonical: dict[str, dict] = {}  # norm_label -> surviving node
    remap: dict[str, str] = {}       # old_id -> surviving_id

    for node in nodes:
        key = _norm_label(node.get("label", node.get("id", "")))
        if not key:
            continue
        existing = canonical.get(key)
        if existing is None:
            canonical[key] = node
        else:
            has_suffix = bool(_CHUNK_SUFFIX.search(node["id"]))
            existing_has_suffix = bool(_CHUNK_SUFFIX.search(existing["id"]))
            if has_suffix and not existing_has_suffix:
                remap[node["id"]] = existing["id"]
            elif existing_has_suffix and not has_suffix:
                remap[existing["id"]] = node["id"]
                canonical[key] = node
            elif len(node["id"]) < len(existing["id"]):
                remap[existing["id"]] = node["id"]
                canonical[key] = node
            else:
                remap[node["id"]] = existing["id"]

    if not remap:
        return nodes, edges

    print(f"[graphify] Deduplicated {len(remap)} duplicate node(s) by label.", file=sys.stderr)
    deduped_nodes = list(canonical.values())
    deduped_edges = []
    for edge in edges:
        e = dict(edge)
        e["source"] = remap.get(e["source"], e["source"])
        e["target"] = remap.get(e["target"], e["target"])
        if e["source"] != e["target"]:
            deduped_edges.append(e)
    return deduped_nodes, deduped_edges


def _read_existing_graph_json(graph_path: Path) -> "dict | None":
    """Parse an existing graph.json for an incremental merge.

    Returns None when the file does not exist. Raises ValueError over the size
    cap and RuntimeError when the file cannot be read or parsed, so callers
    refuse to overwrite a graph they failed to read.
    """
    if not graph_path.exists():
        return None
    from graphify.security import check_graph_file_size_cap
    check_graph_file_size_cap(graph_path)
    try:
        return json.loads(graph_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise RuntimeError(
            f"Cannot read {graph_path} for incremental merge: {exc}. "
            "Delete the file and run a full rebuild."
        ) from exc


def _load_existing_graph(graph_path: Path) -> "tuple[list, list, list, bool] | None":
    """Load (nodes, edges, hyperedges, directed) from an existing graph.json for
    an incremental merge, accepting both the ``links`` and ``edges`` spellings
    and either hyperedge persistence slot (top-level or ``graph.hyperedges``).

    Reads the JSON directly instead of going through node_link_graph().
    The latter rebuilds an undirected nx.Graph and then enumerating
    edges() yields endpoints based on node insertion order, which
    silently flips directional edges (e.g. `calls`) when the callee
    was inserted before the caller. The _src/_tgt direction-preserving
    attrs are popped before saving in export.py, so going through the
    NetworkX round-trip loses direction permanently (#760).

    Returns None when the file does not exist. Raises RuntimeError when it
    exists but cannot be parsed — callers must refuse to overwrite rather
    than silently replace a possibly-recoverable graph.
    """
    data = _read_existing_graph_json(graph_path)
    if data is None:
        return None
    links_key = "links" if "links" in data else "edges"
    nodes = list(data.get("nodes", []))
    edges = list(data.get(links_key, []))
    # Hyperedge persistence is dual-slot (#2485): to_json writes BOTH a
    # top-level `hyperedges` key and the nested `graph.hyperedges` (node_link
    # graph attrs), but node_link_data-only writers emit just the nested slot.
    # build_from_json already folds the nested slot onto the top-level key;
    # this loader must do the same or an incremental merge silently drops a
    # nested-only graph's whole hyperedge set — the data loss #5081 reported,
    # still reachable through that writer shape.
    #
    # A top-level LIST wins: it is the canonical slot, so an explicit [] there
    # must not be resurrected from a stale nested copy (the CLI's source pruner
    # also edits only the top-level key). A missing, null, or otherwise
    # malformed top-level value falls back to the nested list instead of
    # dropping a set that is still readable.
    top_level = data.get("hyperedges")
    if isinstance(top_level, list):
        hyperedges = top_level
    else:
        graph_attrs = data.get("graph")
        nested = graph_attrs.get("hyperedges") if isinstance(graph_attrs, dict) else None
        hyperedges = nested if isinstance(nested, list) else []
    # Backfill tier provenance on legacy items (#2334): _origin is stamped at
    # extraction time only (extract.py for AST, and the semantic path never
    # stamps), so pre-0.9.16 graphs and externally-merged fragments carry
    # unstamped items. Stamp them via the _is_ast_tier shape fallback so the
    # graph self-heals on the next write and every downstream tier decision
    # (build_merge replace, watch reconcile) reads an explicit marker.
    for item in nodes + edges:
        if isinstance(item, dict):
            _backfill_origin(item)
    return (
        nodes,
        edges,
        hyperedges,
        bool(data.get("directed", False)),
    )


def _tier_replacement_sources(
    chunks: "Iterable[dict]",
    root: "str | Path | None" = None,
    ast_sources: "Iterable[str | Path] | None" = None,
) -> tuple[set[str], set[str]]:
    """Compute (new_ast_sources, new_sem_sources) for tier-scoped replacement.

    #3411: AST replacement ownership is derived from explicit extraction
    provenance (ast_sources or chunk-level "extracted_sources"), so cross-file
    stub nodes emitted by extractors (e.g. .sln project stubs or ProjectReference
    stubs) do not pollute the replacement set and wipe the target project's
    nodes/edges. Falls back to AST node source_file only when no provenance is
    provided.
    """
    explicit_ast_sources: set[str] = set()
    if ast_sources is not None:
        for s in ast_sources:
            if s:
                explicit_ast_sources.add(str(s))
    for ch in chunks:
        if isinstance(ch, dict):
            for s in (ch.get("extracted_sources") or []):
                if s:
                    explicit_ast_sources.add(str(s))

    new_ast_sources: set[str] = set()
    new_sem_sources: set[str] = set()

    if explicit_ast_sources:
        for sf in explicit_ast_sources:
            new_ast_sources.add(sf)
            norm = _norm_source_file(sf, root)
            if norm:
                new_ast_sources.add(norm)
    else:
        for ch in chunks:
            if not isinstance(ch, dict):
                continue
            for n in ch.get("nodes", []):
                if not isinstance(n, dict):
                    continue
                sf = n.get("source_file")
                if not sf or not _is_ast_tier(n):
                    continue
                new_ast_sources.add(sf)
                norm = _norm_source_file(sf, root)
                if norm:
                    new_ast_sources.add(norm)

    for ch in chunks:
        if not isinstance(ch, dict):
            continue
        for n in ch.get("nodes", []):
            if not isinstance(n, dict):
                continue
            sf = n.get("source_file")
            if not sf or _is_ast_tier(n):
                continue
            new_sem_sources.add(sf)
            norm = _norm_source_file(sf, root)
            if norm:
                new_sem_sources.add(norm)

    # Failure metadata overrides dispatch provenance, including an explicit
    # ast_sources argument from a caller using the older extraction contract.
    # Match identity as well as spelling so relative/absolute paths agree.
    failure_root = str(root) if root is not None else None
    failed_ast = {
        _abs_identity(str(sf), failure_root)
        for ch in chunks if isinstance(ch, dict)
        for sf in (ch.get("failed_sources") or []) if sf
    }
    new_ast_sources = {
        sf for sf in new_ast_sources if _abs_identity(sf, failure_root) not in failed_ast
    }
    return new_ast_sources, new_sem_sources


def merge_raw_extraction(
    new: dict,
    graph_path: str | Path,
    prune_sources: "list[str] | None" = None,
    root: "str | Path | None" = None,
    *,
    ast_sources: "Iterable[str | Path] | None" = None,
) -> dict:
    """Merge the existing raw graph.json forward into a fresh raw extraction
    (the ``extract --no-cluster`` incremental path, #2169).

    Replace/prune semantics mirror :func:`build_merge` exactly, so the raw and
    clustered incremental paths can't drift:

    - sources re-extracted this run REPLACE their prior contribution PER TIER
      (#2333/#2336, #3411): existing nodes/edges/hyperedges owned by them are dropped
      only when the new extraction contains the same tier (AST vs semantic,
      per :func:`_is_ast_tier`) for that source, matched in both raw and
      :func:`_norm_source_file` form (#1007). AST replacement ownership is derived
      from explicit extraction provenance (``ast_sources`` or chunk-level
      ``extracted_sources``), falling back to AST node source_file only when no
      provenance is provided (#3411);
    - ``prune_sources`` (deleted / excluded / graph-stale files) are dropped,
      with the ``_abs_identity`` third-form fallback (#2012), and "replace" wins
      over a contradictory "delete" of a re-extracted source (#1796);
    - everything else — nodes/edges/hyperedges owned by unchanged files — is
      carried forward unchanged.

    Survivors are PREPENDED to ``new``'s lists (existing-first), so the caller's
    ``dedupe_nodes`` last-writer-wins keeps fresh attributes for re-extracted
    nodes while ``dedupe_edges`` first-wins never resurrects a replaced edge
    (replaced sources' edges were already dropped above). Token counters and
    every other key of ``new`` are left untouched. Returns ``new``, mutated in
    place. Raises RuntimeError (via :func:`_load_existing_graph`) when the
    existing graph is present but unparseable — the caller must refuse to
    overwrite it. No-op when ``graph_path`` does not exist.
    """
    graph_path = Path(graph_path)
    loaded = _load_existing_graph(graph_path)
    if loaded is None:
        return new
    existing_nodes, existing_edges, existing_hyperedges, _ = loaded

    _eff_root = (
        str(Path(root).resolve()) if root is not None
        else _infer_merge_root(graph_path)
    )

    # Tier-scoped replace, mirroring build_merge (#2333/#2336, COEXIST, #3411): a
    # source re-extracted this run replaces only the tier(s) actually present
    # in the new extraction, so an AST-only re-extract keeps the file's
    # semantic layer and vice versa. AST replacement ownership is derived from
    # explicit extraction provenance (ast_sources or "extracted_sources"),
    # falling back to AST node source_files only when no provenance is provided.
    new_ast_sources, new_sem_sources = _tier_replacement_sources(
        [new], root=_eff_root, ast_sources=ast_sources
    )
    new_sources: set[str] = new_ast_sources | new_sem_sources

    # "Replace" wins over a contradictory "delete" of the same source (#1796),
    # in both string and absolute-identity space (#2012) — as in build_merge.
    prune_set, prune_abs = _build_prune_sets(prune_sources, _eff_root, new_sources)
    _prune_root = _eff_root

    def _prune_hit(sf: "str | None") -> bool:
        if not sf:
            return False
        if sf in prune_set:
            return True
        a = _prune_identity(sf, _prune_root)
        return bool(a) and a in prune_abs

    # #2446: when NONE of the prune entries match anything stored, the guessed
    # _eff_root is usually wrong (non-standard layout, no marker) and every
    # prune silently no-ops. Derive the root by suffix-matching the absolute
    # prune paths against the stored relative source_files and retry — same
    # fallback as build_merge.
    if prune_set or prune_abs:
        _stored_sfs = {
            item.get("source_file")
            for seq in (existing_nodes, existing_edges, existing_hyperedges)
            for item in seq if isinstance(item, dict)
        }
        _stored_sfs.discard(None)
        if not any(_prune_hit(sf) for sf in _stored_sfs):
            _derived = _derive_prune_root(prune_sources or [], _stored_sfs)
            if _derived is not None and _derived != _prune_root:
                _prune_root = _derived
                prune_set, prune_abs = _build_prune_sets(
                    prune_sources, _prune_root, new_sources
                )

    def _dropped(item: dict) -> bool:
        if not isinstance(item, dict):
            return True
        sf = item.get("source_file")
        # Tier-scoped replace: an item is superseded only when ITS OWN tier
        # re-extracted its source. Hyperedges are semantic-tier (no _origin,
        # null source_location), so an AST-only re-extract carries them.
        # Deletion pruning below stays tier-blind.
        own = new_ast_sources if _is_ast_tier(item) else new_sem_sources
        if sf in own or _norm_source_file(sf, _eff_root) in own:
            return True  # re-extracted this run — replaced by the new chunk
        if not sf:
            return False  # unowned — carry forward
        return _prune_hit(sf)

    # #3203: Check for unverified semantic shrink on re-extracted sources.
    unverified_semantic_shrink: dict[str, tuple[int, int]] = {}
    if new_sem_sources:
        prior_sem_counts: dict[str, int] = {}
        for n in existing_nodes:
            if isinstance(n, dict) and not _is_ast_tier(n):
                sf = n.get("source_file")
                if sf:
                    canon = _norm_source_file(sf, _eff_root) or sf
                    prior_sem_counts[canon] = prior_sem_counts.get(canon, 0) + 1

        fresh_sem_counts: dict[str, int] = {}
        for n in new.get("nodes", []):
            if isinstance(n, dict) and not _is_ast_tier(n):
                sf = n.get("source_file")
                if sf:
                    canon = _norm_source_file(sf, _eff_root) or sf
                    fresh_sem_counts[canon] = fresh_sem_counts.get(canon, 0) + 1

        for canon_sf, fresh_count in fresh_sem_counts.items():
            prior_count = prior_sem_counts.get(canon_sf, 0)
            if prior_count > 1 and fresh_count < prior_count:
                unverified_semantic_shrink[canon_sf] = (prior_count, fresh_count)

    new["nodes"] = [n for n in existing_nodes if not _dropped(n)] + list(new.get("nodes", []))
    new["edges"] = [e for e in existing_edges if not _dropped(e)] + list(new.get("edges", []))
    carried_hyper = [he for he in existing_hyperedges if not _dropped(he)]
    if carried_hyper or new.get("hyperedges"):
        new["hyperedges"] = carried_hyper + list(new.get("hyperedges", []))
    if unverified_semantic_shrink:
        new["_unverified_semantic_shrink"] = unverified_semantic_shrink
    new["edges"] = _refresh_matlab_inheritance(
        dedupe_nodes(new.get("nodes", [])), new.get("edges", []), root=_eff_root,
    )
    return new


def build_merge(
    new_chunks: list[dict],
    graph_path: str | Path | None = None,
    prune_sources: list[str] | None = None,
    *,
    directed: bool | None = None,
    dedup: bool = True,
    dedup_llm_backend: str | None = None,
    root: str | Path | None = None,
    ast_sources: "Iterable[str | Path] | None" = None,
) -> nx.Graph:
    """Load existing graph.json and return it merged with ``new_chunks``.

    Does NOT write to disk — the caller persists the result, e.g. via
    ``export.to_json(G, communities, graph_path, force=True)`` after
    clustering. ``graph_path`` is read-only here.

    Re-extracted files REPLACE their prior contribution per tier (#2333/#2336, #3411):
    a source_file present in new_chunks has its existing nodes/edges dropped
    for each tier (AST vs semantic, per :func:`_is_ast_tier`) the new chunks
    actually contain, so a changed file's stale nodes/edges don't accumulate
    while a one-tier re-extract keeps the other tier's layer intact. AST replacement
    ownership is derived from explicit extraction provenance (``ast_sources`` or
    chunk-level ``extracted_sources``), falling back to AST node source_file only
    when no provenance is provided (#3411). Files absent from new_chunks are
    preserved unchanged; deleted files are removed via prune_sources (tier-blind).
    Safe to call repeatedly.
    root: if given, absolute source_file paths in new_chunks are made relative (#932).
    directed: if None (default), honor the on-disk graph's own ``directed`` flag
    when one exists, so an incremental merge can't silently flip a directed
    graph undirected (#2342). Falls back to False when there is no existing
    graph to inherit from. An explicit True/False always overrides the on-disk
    flag.
    """
    # Iterated more than once below (source sets, the hyperedge carry, the
    # build itself), so a one-shot iterator must be materialised first.
    new_chunks = list(new_chunks)
    graph_path = Path(graph_path if graph_path is not None else _default_graph_json())
    _loaded = _load_existing_graph(graph_path)
    if _loaded is not None:
        existing_nodes, existing_edges, existing_hyperedges, existing_directed = _loaded
        had_graph = True
    else:
        existing_nodes = []
        existing_edges = []
        existing_hyperedges = []
        existing_directed = False
        had_graph = False
    if directed is None:
        directed = existing_directed if had_graph else False

    # Effective root for relativizing absolute source_file / prune paths back to the
    # stored relative source_file keys. When the caller passes root we use it;
    # otherwise fall back to the graph's recorded scan root, so absolute
    # prune_sources and new-chunk paths still match even when a caller omits root
    # (#1571 — the skill's --update runbook calls build_merge without root, so
    # absolute deleted-file paths never matched the relative node keys and their
    # nodes survived as ghosts).
    _eff_root = (
        str(Path(root).resolve()) if root is not None
        else _infer_merge_root(graph_path)
    )

    # Re-extracted files REPLACE their prior contribution. Every source_file
    # present in new_chunks is dropped from the loaded base before merging, so a
    # CHANGED file's stale nodes/edges don't accumulate across incremental
    # updates. Without this, build() merges old+new for the same file and only
    # exact-duplicate edges collapse — edges/nodes that disappeared from the new
    # version survive forever. Brand-new files aren't in base, so this is a no-op
    # for them; genuinely deleted files are still handled via prune_sources.
    # Matched in both raw and _norm_source_file form because new_chunks may carry
    # absolute win32 paths while the stored graph keeps relative posix (#1007).
    # Replacement is tier-scoped (#2333/#2336, COEXIST): each file has two
    # producers — the deterministic AST pass and the semantic/LLM pass — whose
    # node sets coexist in the graph. A re-extract of one tier must replace
    # only that tier's prior contribution, never the other's (a semantic-only
    # chunk used to delete the file's AST headings). Which tier a NEW chunk
    # item belongs to is read via _is_ast_tier (existing items were stamped by
    # _load_existing_graph above).
    #
    # #3411: AST replacement ownership is derived from explicit extraction
    # provenance (ast_sources or chunk-level "extracted_sources"), so cross-file
    # stub nodes emitted by extractors (e.g. .sln project stubs or ProjectReference
    # stubs) do not pollute the replacement set and wipe the target project's
    # nodes/edges. Falls back to AST node source_file only when no provenance is
    # provided.
    _replace_root = _eff_root
    new_ast_sources, new_sem_sources = _tier_replacement_sources(
        new_chunks, root=_replace_root, ast_sources=ast_sources
    )
    new_sources: set[str] = new_ast_sources | new_sem_sources
    # True on-disk baseline for the #479 shrink accounting at the end (#2497):
    # the rebind below removes the re-extracted sources' old nodes from
    # existing_nodes, so any later size comparison against the rebound list can
    # never see the loss it is meant to catch.
    _disk_nodes = existing_nodes
    _disk_n = len(existing_nodes)
    # Source-less nodes already isolated in the stored graph (#4399). Taken
    # before the rebind below drops the re-extracted sources' old edges, so a
    # placeholder that THIS run strands is not mistaken for a pre-existing
    # isolate by the orphan sweep after the build. Nodes the fresh chunks
    # themselves emit without an edge are spared too: a from-scratch build
    # would keep them.
    def _isolated_sourceless(nodes, edges) -> set:
        linked = {e.get(k) for e in edges if isinstance(e, dict)
                  for k in ("source", "target") if _hashable(e.get(k))}
        return {n.get("id") for n in nodes
                if isinstance(n, dict) and _hashable(n.get("id"))
                and not n.get("source_file") and n.get("id") not in linked}
    _spare_isolated = _isolated_sourceless(existing_nodes, existing_edges) | {
        nid for ch in new_chunks
        for nid in _isolated_sourceless(ch.get("nodes", []), ch.get("edges", []))
    }

    # #3203: Check for unverified semantic shrink on re-extracted sources.
    # An existing source with prior semantic nodes (> 1) that produces strictly
    # fewer semantic nodes in this extraction is flagged on G.graph so the CLI
    # can arm the shrink guard and leave the source unstamped in the manifest.
    unverified_semantic_shrink: dict[str, tuple[int, int]] = {}
    if had_graph and new_sem_sources:
        prior_sem_counts: dict[str, int] = {}
        for n in _disk_nodes:
            if isinstance(n, dict) and not _is_ast_tier(n):
                sf = n.get("source_file")
                if sf:
                    canon = _norm_source_file(sf, _replace_root) or sf
                    prior_sem_counts[canon] = prior_sem_counts.get(canon, 0) + 1

        fresh_sem_counts: dict[str, int] = {}
        for ch in new_chunks:
            for n in ch.get("nodes", []):
                if isinstance(n, dict) and not _is_ast_tier(n):
                    sf = n.get("source_file")
                    if sf:
                        canon = _norm_source_file(sf, _replace_root) or sf
                        fresh_sem_counts[canon] = fresh_sem_counts.get(canon, 0) + 1

        for canon_sf, fresh_count in fresh_sem_counts.items():
            prior_count = prior_sem_counts.get(canon_sf, 0)
            if prior_count > 1 and fresh_count < prior_count:
                unverified_semantic_shrink[canon_sf] = (prior_count, fresh_count)

    if new_sources:
        def _kept(item: dict) -> bool:
            sf = item.get("source_file")
            own = new_ast_sources if _is_ast_tier(item) else new_sem_sources
            return sf not in own and _norm_source_file(sf, _replace_root) not in own
        existing_nodes = [n for n in existing_nodes if _kept(n)]
        existing_edges = [e for e in existing_edges if _kept(e)]
        replaced_n = _disk_n - len(existing_nodes)
        if replaced_n:
            print(
                f"[graphify] Replaced {replaced_n} node(s) from re-extracted "
                f"source file(s).",
                file=sys.stderr,
            )

    # Prune set for deleted source files — both the raw form (matches nodes that
    # kept absolute source_file) and the normalised relative form (matches nodes
    # relativised by _norm_source_file at build time). .resolve() (via _eff_root)
    # handles symlinked roots and ".." / "./" segments so Path.relative_to()
    # succeeds even when the scan root is a symlink. (#1007, #1571)
    #
    # A file that was just re-extracted (present in new_chunks) is being REPLACED,
    # never deleted — so never prune it, even if the caller also lists it in
    # prune_sources. Otherwise its fresh, just-built nodes are silently removed
    # (data loss): common when an edit keeps a node's label and the caller follows
    # the old edit-workflow of passing the changed file in prune_sources (#1796).
    # "replace" wins over a contradictory "delete" of the same source. Applied in
    # both string and absolute-identity space so the third-form fallback below
    # can't resurrect the delete for a re-extracted file (#2012).
    _prune_root = _eff_root
    prune_set, prune_abs = _build_prune_sets(prune_sources, _prune_root, new_sources)
    _matched_prune_entries: set[str] = set()

    def _prune_match(sf: "str | None") -> bool:
        # Match a node/edge/hyperedge source_file against the prune set in a
        # form-insensitive way: exact string, then corpus-path identity for
        # alternate root/absolute spellings (#2012). Records
        # WHICH prune entry matched, so the prune report can count only the
        # entries that actually hit something (#2446).
        if not sf:
            return False
        hit = prune_set.get(sf)
        if hit is None:
            a = _prune_identity(sf, _prune_root)
            if a:
                hit = prune_abs.get(a)
        if hit is None:
            return False
        _matched_prune_entries.add(hit)
        return True

    # #2446: when NONE of the prune entries match anything stored, the guessed
    # _eff_root is usually wrong (non-standard layout, no marker) and every
    # prune would silently no-op. Derive the root by suffix-matching the
    # absolute prune paths against the stored relative source_files and redo
    # the prune sets with it; on ambiguity fall through to the zero-match
    # warning below. Runs before the hyperedge carry so hyperedge pruning
    # benefits too.
    if prune_set or prune_abs:
        _stored_sfs = {
            item.get("source_file")
            for seq in (_disk_nodes, existing_edges, existing_hyperedges)
            for item in seq if isinstance(item, dict)
        }
        _stored_sfs.discard(None)
        if not any(_prune_match(sf) for sf in _stored_sfs):
            _derived = _derive_prune_root(prune_sources or [], _stored_sfs)
            if _derived is not None and _derived != _prune_root:
                _prune_root = _derived
                prune_set, prune_abs = _build_prune_sets(
                    prune_sources, _prune_root, new_sources
                )

    # Carry forward hyperedges from files that were neither re-extracted nor
    # deleted (#1574). build() only sees the new chunks' hyperedges, so without
    # this every --update collapses the graph's hyperedge set down to just the
    # changed files'. Re-extracted files' prior hyperedges are dropped (their new
    # version is already in the new chunks — replace-per-source, like
    # nodes/edges); deleted files' are dropped via prune_set; (id, source_file)
    # dedup so a carried hyperedge never duplicates one the new chunks
    # re-emitted. The id alone is not an identity: ids are chosen per
    # extraction, so two files can emit the same one, and keying on it let a
    # re-extract of one file drop the other file's hyperedge (#3981). Mirrors
    # watch.py, which already preserves existing hyperedges across a rebuild.
    #
    # The carried set rides INTO build() on the base chunk rather than being
    # attached to G afterwards (#3102): entity dedup rewires every edge endpoint
    # and every hyperedge member it sees onto the survivor (#2805), but a
    # hyperedge attached after the fact kept naming the merged-away node — a
    # dangling member with no backing node in the written graph.
    carried_hyperedges: list[dict] = []
    if existing_hyperedges:
        carried = carried_hyperedges
        _new_hyperedge_keys = {
            (he.get("id"), _norm_source_file(he.get("source_file"), _eff_root) or None)
            for chunk in new_chunks
            for he in (chunk.get("hyperedges") or [])
            if isinstance(he, dict) and he.get("id")
        }
        for he in existing_hyperedges:
            if not isinstance(he, dict):
                continue
            sf = he.get("source_file")
            norm = _norm_source_file(sf, _eff_root)
            # Hyperedges are semantic-tier: only a SEMANTIC re-extract of the
            # source replaces them. An AST-only re-extract cannot regenerate
            # hyperedges, so dropping them there would be data loss (#2336).
            if sf in new_sem_sources or norm in new_sem_sources:
                continue  # semantically re-extracted — replaced by the new chunk's version
            if _prune_match(sf):
                continue  # deleted — pruned
            if he.get("id") and (he.get("id"), norm or None) in _new_hyperedge_keys:
                continue  # the new chunks re-emitted it — theirs wins
            carried.append(he)

    # Remove replaced deleted-source records before entity dedup can choose their stale
    # provenance over a freshly emitted node with the same ID. A Terraform
    # directory anchor, for example, survives deletion of its first .tf file
    # with a new source_file; pruning only AFTER build would delete the live
    # anchor too if dedup selected the old record.
    if prune_sources:
        fresh_ids = {n.get("id") for chunk in new_chunks for n in chunk.get("nodes", []) if _hashable(n.get("id"))}
        existing_nodes = [
            n for n in existing_nodes
            if not (n.get("id") in fresh_ids and _prune_match(n.get("source_file")))
        ]
        # Other deleted records and edges stay until the normal prune below:
        # it needs their connectivity to identify newly orphaned import stubs.

    base = (
        [{"nodes": existing_nodes, "edges": existing_edges, "hyperedges": carried_hyperedges}]
        if had_graph else []
    )

    # Untouched existing nodes must not be collapsed with each other during dedup (#3477).
    _protected_ids = {
        n["id"] for n in existing_nodes
        if isinstance(n, dict) and n.get("id") and _hashable(n.get("id"))
    } if had_graph else None

    all_chunks = base + [dict(chunk) for chunk in new_chunks]
    if all_chunks:
        resolver_nodes = [
            node
            for chunk in all_chunks
            for node in chunk.get("nodes", [])
            if isinstance(node, dict) and _hashable(node.get("id")) and not _prune_match(node.get("source_file"))
        ]
        merged_edges = [
            edge for chunk in all_chunks for edge in chunk.get("edges", [])
        ]
        if dedup:
            from graphify.dedup import _namespace_reference_stub_collisions
            resolver_nodes, _ = _namespace_reference_stub_collisions(
                resolver_nodes, [], None,
                Path(_eff_root).resolve() if _eff_root else None,
            )
        resolver_nodes = dedupe_nodes(resolver_nodes)
        all_chunks[0]["edges"] = _refresh_matlab_inheritance(
            resolver_nodes, merged_edges, root=_eff_root,
        )
        for chunk in all_chunks[1:]:
            chunk["edges"] = []
    G = build(
        all_chunks,
        directed=directed,
        dedup=dedup,
        dedup_llm_backend=dedup_llm_backend,
        root=_eff_root,
        protected_ids=_protected_ids,
    )

    # Runs after every merge, not only under prune_sources: re-extraction strands
    # placeholders too, e.g. per-file stubs re-pointed at a shared node (#4247)
    # or a type whose last reference was edited away (#4399).
    def _sweep_orphans() -> list:
        # Extractors create a per-file node for each IMPORTED EXTERNAL symbol
        # (`Path` from pathlib, `Counter` from collections), and those carry no
        # source_file because they are defined outside the corpus. Every edge
        # they have points at symbols in the one file they were created for, so
        # pruning that file leaves them at degree 0 — named after a file the
        # corpus no longer contains, counted in every total that reads the graph,
        # exported as a note of their own, and unreachable by any future prune
        # since there is no source_file to match on. Nothing else can collect
        # them: deletions go through deleted_files, exclusions through
        # excluded_files (#1908) and _stale_graph_sources (#1909), and all three
        # match on source_file. A node with neither a source_file nor an edge
        # names nothing and connects nothing, so dropping it loses no
        # information (#2807).
        #
        # A single pass suffices: external-import stubs are only ever edge
        # TARGETS (extractors mint them as the target of an imports_from/
        # references/inherits edge, never as a source), so removing one can
        # never drop another to degree 0. A future extractor emitting a
        # stub->stub edge would require iterating this to a fixpoint.
        # Hyperedge members are referenced out of band (G.graph, not G.edges),
        # so degree 0 does not mean "connects nothing" for them; sweeping one
        # would leave the hyperedge with a dangling member.
        _he_members = {
            m for he in (G.graph.get("hyperedges") or []) if isinstance(he, dict)
            for m in (he.get("nodes") or []) if _hashable(m)
        }
        orphaned = [
            n for n, d in G.nodes(data=True)
            if not d.get("source_file")
            and G.degree(n) == 0
            and n not in _spare_isolated
            and n not in _he_members
            # Only machine-minted placeholders (AST code stubs and #2873
            # external import stubs) are collected when re-extraction strands
            # them. A source-less semantic/curated node goes only when THIS
            # prune isolated it, as before #4399 (_isolated_before is empty
            # off the prune path).
            and (d.get("file_type") == "code" or _is_external_stub(d)
                 or (prune_sources and n not in _isolated_before))
        ]
        G.remove_nodes_from(orphaned)
        return orphaned

    # Prune nodes and edges from deleted source files
    _isolated_before: set = set()
    if prune_sources:
        # Source-less nodes already isolated before this prune (post-rebind).
        # Non-placeholder nodes among them are not this prune's doing.
        _isolated_before = {
            n for n, d in G.nodes(data=True)
            if not d.get("source_file") and G.degree(n) == 0
        }
        to_remove = [
            n for n, d in G.nodes(data=True)
            if _prune_match(d.get("source_file"))
        ]
        G.remove_nodes_from(to_remove)
        n_nodes = len(to_remove)

        edges_to_remove = [
            (u, v) for u, v, d in G.edges(data=True)
            if _prune_match(d.get("source_file"))
        ]
        if edges_to_remove:
            G.remove_edges_from(edges_to_remove)

        # build() revalidated hyperedge members BEFORE this prune removed the
        # deleted files' nodes, so a surviving cross-file hyperedge can still
        # name one of them (#5081). Now that the node set is final, mirror
        # build()'s #1916 policy: drop members that no longer resolve, and drop
        # the hyperedge itself only when no member remains (single-member
        # hyperedges are legal).
        if G.graph.get("hyperedges"):
            _pruned_hyperedges = []
            for he in G.graph["hyperedges"]:
                if not isinstance(he, dict):
                    _pruned_hyperedges.append(he)
                    continue
                members = he.get("nodes")
                if isinstance(members, list):
                    live = [m for m in members if _hashable(m) and m in G]
                    if not live:
                        continue
                    if live != members:
                        he["nodes"] = live
                _pruned_hyperedges.append(he)
            G.graph["hyperedges"] = _pruned_hyperedges

        orphaned = _sweep_orphans()
        n_nodes += len(orphaned)
        # Excuse only saved nodes this prune removed (#3774). A stub minted
        # in this run and then orphaned was never in graph.json, so counting
        # it would hide a dedup shrink. The print below still uses n_nodes,
        # which includes that stub.
        _disk_ids = {
            n.get("id") for n in _disk_nodes
            if isinstance(n, dict) and n.get("id") is not None
        }
        G.graph["_pruned_node_count"] = sum(
            1 for nid in (*to_remove, *orphaned) if nid in _disk_ids
        )

        # Report only the prune entries that ACTUALLY matched something — not
        # len(prune_sources), which counted every entry as pruned-from even
        # when a root mismatch made most of them no-ops (#2446).
        n_files = len(_matched_prune_entries)
        if n_nodes:
            print(
                f"[graphify] Pruned {n_nodes} node(s) from {n_files} deleted or "
                f"excluded source file(s).",
                file=sys.stderr,
            )
        if edges_to_remove:
            print(
                f"[graphify] Pruned {len(edges_to_remove)} edge(s) from deleted or "
                f"excluded source file(s).",
                file=sys.stderr,
            )

        if not n_nodes and not edges_to_remove:
            if (prune_set or prune_abs) and not _matched_prune_entries:
                # Live prune entries that matched NOTHING usually mean the
                # effective root is wrong (and the derived-root fallback above
                # found no consistent candidate) — warn instead of claiming the
                # graph is "already clean" (#2446).
                _p0 = next((p for p in prune_sources if p), None)
                sample_prune = _norm_source_file(_p0, _prune_root) or _p0
                sample_sf = next(
                    iter(sorted(
                        str(d.get("source_file"))
                        for _, d in G.nodes(data=True) if d.get("source_file")
                    )),
                    None,
                )
                print(
                    f"[graphify] WARNING: {len(prune_sources)} prune source(s) "
                    f"matched no nodes or edges — nothing was removed. Prune "
                    f"entry {sample_prune!r} does not correspond to any stored "
                    f"source_file (e.g. {sample_sf!r}). If these files should "
                    f"have been pruned, pass root= to build_merge so absolute "
                    f"paths relativize to the graph's source_file keys. (#2446)",
                    file=sys.stderr,
                )
            else:
                print(
                    f"[graphify] {len(prune_sources)} source file(s) deleted or "
                    f"excluded since last run — no matching nodes or edges in "
                    f"graph, already clean.",
                    file=sys.stderr,
                )

    else:
        _swept = _sweep_orphans()
        if _swept:
            # Same #3774 excuse as the prune path: only saved nodes count.
            _disk_ids = {
                n.get("id") for n in _disk_nodes
                if isinstance(n, dict) and n.get("id") is not None
            }
            G.graph["_pruned_node_count"] = sum(1 for nid in _swept if nid in _disk_ids)
            print(
                f"[graphify] Removed {len(_swept)} source-less node(s) left with "
                f"no edges by re-extraction.",
                file=sys.stderr,
            )

    # Safety check: refuse to SILENTLY drop nodes (#479, reworked in #2497).
    # The old count comparison ran against the post-replace `existing_nodes`,
    # which had already lost the re-extracted sources' old nodes — so it could
    # never fire when it mattered, and was skipped outright whenever
    # prune_sources was passed. Mirror watch._check_shrink instead: diff the
    # on-disk baseline by node identity and excuse only losses explained by
    # this run's own re-extraction (same tier) or an explicit prune. Skipped
    # under dedup, where fuzzy merging collapses ids legitimately.
    #
    # Residual tradeoff (accepted): a partial re-extraction that under-produces
    # for ITS OWN file (>= 1 node still present in new_chunks) is excused here —
    # that failure mode is owned by the extraction layer's incomplete-build
    # guard (#1951), and refusing it here would reintroduce the #1116
    # false-refuse for legitimate edits that remove symbols from a file.
    if had_graph and not dedup:
        # Ghost folds build_from_json made on purpose (#1145, #3344, #3705).
        # Read, not popped: to_json reads the same map and strips it.
        _folds = G.graph.get("_dedup_remap") or {}

        def _in_new_graph(n: dict) -> bool:
            nid = n.get("id")
            if nid is None or not _hashable(nid):
                return True  # untrackable identity — never count as lost
            if nid in G:
                return True
            # A fold into a survivor still in the graph is one node, not a
            # loss; a survivor that is gone excuses nothing (#4955).
            if _folds.get(nid) in G:
                return True
            # Doc-twin heal (#1799): build_from_json merges a markdown
            # quick-scan's bare doc node into its semantic `<id>_doc` twin for
            # the same file — a legitimate collapse, not a loss.
            return (
                isinstance(nid, str)
                and not nid.endswith("_doc")
                and n.get("file_type") == "document"
                and f"{nid}_doc" in G
                and G.nodes[f"{nid}_doc"].get("source_file") == n.get("source_file")
            )

        lost = [
            n for n in _disk_nodes
            if isinstance(n, dict) and not _in_new_graph(n)
        ]

        def _explained(n: dict) -> bool:
            sf = n.get("source_file")
            if not sf:
                return True
            own = new_ast_sources if _is_ast_tier(n) else new_sem_sources
            if sf in own or _norm_source_file(sf, _replace_root) in own:
                return True  # replaced by this run's re-extract (same tier)
            return _prune_match(sf)  # deliberately pruned this run

        unexplained = [n for n in lost if not _explained(n)]
        if unexplained:
            raise ValueError(
                f"graphify: build_merge would drop {len(unexplained)} node(s) "
                f"from sources that were neither re-extracted nor pruned this "
                f"run (e.g. {unexplained[0].get('id')!r}); graph would go "
                f"{_disk_n} → {G.number_of_nodes()} nodes. "
                f"Pass prune_sources explicitly if you intend to remove them. (#479)"
            )

    if unverified_semantic_shrink:
        G.graph["_unverified_semantic_shrink"] = unverified_semantic_shrink

    # Saved sources whose semantic nodes this run replaced or pruned on purpose,
    # for to_json's lost-node check: LLM ids are not stable across re-extracts.
    # A source with an unverified shrink (#3203) stays guarded. Popped by to_json.
    def _replaced_on_purpose(sf: str) -> bool:
        norm = _norm_source_file(sf, _replace_root) or sf
        if norm in unverified_semantic_shrink:
            return False
        return sf in new_sem_sources or norm in new_sem_sources or _prune_match(sf)

    _replaced_sources = {
        n["source_file"] for n in _disk_nodes
        if isinstance(n, dict) and not _is_ast_tier(n)
        and isinstance(n.get("source_file"), str) and n["source_file"]
        and _replaced_on_purpose(n["source_file"])
    }
    if _replaced_sources:
        G.graph["_replaced_sources"] = sorted(_replaced_sources)

    return G


def prefix_graph_for_global(
    G: nx.Graph, repo_tag: str, community_offset: int = 0
) -> nx.Graph:
    """Return a copy of G with all node IDs prefixed with repo_tag::.

    Labels are preserved unchanged (for display). A 'local_id' attribute
    is added to each node so the original ID can be recovered. Edges and
    their directional attributes (_src/_tgt) are rewritten to match the new
    prefixed IDs. The 'repo' attribute is set on every node.

    community_offset shifts each node's integer 'community' id into a shared
    id space and records the original in 'local_community': every input graph
    numbers its communities from 0, so ids carried across a merge unchanged
    collide and the aggregated community view fuses unrelated communities
    into one meta-node (#3014). 0 (the default) leaves communities untouched.
    """
    # External stubs (stdlib / third-party modules, #2873) are GLOBAL
    # identifiers, not repo-local: leaving their id unprefixed lets the same
    # module unify into one node across repos instead of fragmenting into
    # repoA::typing / repoB::typing, which is exactly the "which repos depend on
    # X" question a cross-repo merge exists to answer.
    relabel = {
        n: f"{repo_tag}::{n}"
        for n, d in G.nodes(data=True)
        if not d.get("external")
    }
    H = nx.relabel_nodes(G, relabel, copy=True)
    for node, data in H.nodes(data=True):
        if data.get("external"):
            continue  # global id, belongs to no single repo — no repo/local_id tag
        data["repo"] = repo_tag
        data.setdefault("local_id", node.split("::", 1)[1])
        cid = data.get("community")
        if community_offset and isinstance(cid, int):
            data["local_community"] = cid
            data["community"] = cid + community_offset
    for u, v, data in H.edges(data=True):
        if "_src" in data and data["_src"] in relabel:
            data["_src"] = relabel[data["_src"]]
        if "_tgt" in data and data["_tgt"] in relabel:
            data["_tgt"] = relabel[data["_tgt"]]
    # Out-of-band hyperedges must be relabeled with the nodes (#2484, after
    # @oleksii-tumanov's diagnosis in PR #1691): relabel_nodes copies graph
    # attrs by reference, so member ids kept their pre-prefix form and dangled
    # after a cross-repo merge. Rebuild the list (fresh dicts — the input
    # graph's list is shared with H) with member ids mapped through the same
    # relabel table, and prefix the hyperedge id itself so same-named
    # hyperedges from different repos cannot collide when merged.
    hyperedges = H.graph.get("hyperedges")
    if isinstance(hyperedges, list):
        rewritten = []
        for he in hyperedges:
            if isinstance(he, dict):
                he = dict(he)
                if isinstance(he.get("nodes"), list):
                    he["nodes"] = [
                        relabel.get(m, m) if _hashable(m) else m
                        for m in he["nodes"]
                    ]
                if he.get("id"):
                    he["id"] = f"{repo_tag}::{he['id']}"
            rewritten.append(he)
        H.graph["hyperedges"] = rewritten
    return H


def distinct_repo_tags(graph_paths: "list[Path]") -> "list[str]":
    """Return a unique, human-meaningful repo tag per input graph for merge-graphs.

    The naive tag (the ``graphify-out`` parent dir name) is NOT unique across
    inputs: ``src/graphify-out`` and ``frontend/src/graphify-out`` both yield
    ``src``. Prefixing both node sets with ``src::`` then makes same-stem nodes
    (a backend ``src/app.js`` and a frontend ``App.jsx``, both bare ``app``)
    collide, so ``nx.compose`` silently merges two unrelated entities and invents
    cross-runtime edges (#1729). Colliding tags are widened with their own parent
    dir (``frontend_src``), then an index suffix guarantees uniqueness so no two
    graphs ever share a prefix.
    """
    repo_dirs = [p.parent.parent for p in graph_paths]  # graphify-out/.. → repo dir
    tags = [d.name or "repo" for d in repo_dirs]
    if len(set(tags)) != len(tags):
        widened: list[str] = []
        for d in repo_dirs:
            parent = d.parent.name
            widened.append(f"{parent}_{d.name}" if parent and d.name else (d.name or "repo"))
        tags = widened
    seen: dict[str, int] = {}
    unique: list[str] = []
    for t in tags:
        seen[t] = seen.get(t, 0) + 1
        unique.append(t if seen[t] == 1 else f"{t}-{seen[t]}")
    return unique


def prune_repo_from_graph(G: nx.Graph, repo_tag: str) -> int:
    """Remove all nodes tagged with repo_tag from G in-place. Returns count removed."""
    to_remove = [n for n, d in G.nodes(data=True) if d.get("repo") == repo_tag]
    G.remove_nodes_from(to_remove)
    # Revalidate hyperedge members so removed ids don't dangle (#5452).
    hyperedges = G.graph.get("hyperedges")
    if hyperedges and to_remove:
        removed_set = set(to_remove)
        kept: list = []
        for he in hyperedges:
            if not isinstance(he, dict):
                kept.append(he)
                continue
            members = he.get("nodes")
            if not isinstance(members, list):
                kept.append(he)
                continue
            valid = []
            for m in members:
                try:
                    drop = m in removed_set
                except TypeError:
                    drop = False
                if not drop:
                    valid.append(m)
            if valid:
                if valid != members:
                    he = dict(he, nodes=valid)
                kept.append(he)
        G.graph["hyperedges"] = kept
    return len(to_remove)
