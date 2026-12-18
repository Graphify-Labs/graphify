"""A query naming a compound identifier in words must seed that identifier.

"how does migration build the selection report" asks about the
SelectionReport class, but no single query term equals its label, and
the whole-query tier cannot fire (the question has other words). The
per-term tiers crowned single-word exact labels instead — a Filter
named "Selection", an unrelated "Report" — and the BFS never visited
the subject of the question.

The adjacent-compound tier in `_score_query` compares each pair of
consecutive query terms, joined the way an identifier joins them,
against the token-joined label: an exact compound match scores between
the whole-query tier and anything the per-term tiers can sum to for a
partial-coverage node.
"""
from __future__ import annotations

import networkx as nx

from graphify.serve import _pick_seeds, _query_terms, _score_query

QUESTION = "how does migration build the selection report"


def _graph():
    G = nx.Graph()
    G.add_node("sr", label="SelectionReport",
               source_file="fork-core/SelectionReport.kt", source_location="L69")
    G.add_node("sel", label="Selection",
               source_file="source-api/Filter.kt", source_location="L28")
    G.add_node("rep", label="Report",
               source_file="fork-core/SourceInventory.kt", source_location="L31")
    G.add_node("mig", label="Migration",
               source_file="app/Migration.kt", source_location="L3")
    G.add_node("render", label=".render()",
               source_file="fork-core/SelectionReport.kt", source_location="L71")
    G.add_edge("sr", "render")
    G.add_edge("sr", "mig")
    return G


def test_compound_identifier_tops_the_combined_ranking():
    G = _graph()
    scores = _score_query(G, _query_terms(QUESTION), collect_per_term_seeds=True)
    assert scores.ranked, "the query must score something"
    assert scores.ranked[0][1] == "sr", scores.ranked


def test_compound_identifier_is_the_first_seed():
    G = _graph()
    scores = _score_query(G, _query_terms(QUESTION), collect_per_term_seeds=True)
    seeds = _pick_seeds(
        scores.ranked, G=G,
        best_seed_by_term=scores.best_seed_by_term,
        term_order=scores.term_order,
    )
    assert seeds[0] == "sr", seeds
