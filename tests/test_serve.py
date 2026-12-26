"""Tests for serve.py - MCP graph query helpers (no mcp package required)."""
import importlib.util
import json
import subprocess
import sys
import unicodedata

import pytest
import networkx as nx
from networkx.readwrite import json_graph

from graphify.serve import (
    _node_arg,
    _int_arg,
    _strip_diacritics,
    _communities_from_graph,
    _score_nodes,
    _score_query,
    _compute_idf,
    _EXACT_MATCH_BONUS,
    _SOURCE_MATCH_BONUS,
    _pick_seeds,
    _bfs,
    _dfs,
    _find_node,
    _trigrams,
    _node_search_text,
    _get_trigram_index,
    _trigram_candidates,
    _edge_matches_context,
    _filter_graph_by_context,
    _infer_context_filters,
    _query_terms,
    _query_graph_text,
    _resolve_context_filters,
    _subgraph_to_text,
    _cut_lines_to_budget,
    _load_graph,
    _neighbor_lines,
    _community_header,
    _search_tokens,
    _shortest_path_text,
    _import_cycles_text,
)


def _make_graph() -> nx.Graph:
    G = nx.Graph()
    G.add_node("n1", label="extract", source_file="extract.py", source_location="L10", community=0)
    G.add_node("n2", label="cluster", source_file="cluster.py", source_location="L5", community=0)
    G.add_node("n3", label="build", source_file="build.py", source_location="L1", community=1)
    G.add_node("n4", label="report", source_file="report.py", source_location="L1", community=1)
    G.add_node("n5", label="isolated", source_file="other.py", source_location="L1", community=2)
    G.add_edge("n1", "n2", relation="calls", confidence="INFERRED", context="call")
    G.add_edge("n2", "n3", relation="imports", confidence="EXTRACTED", context="import")
    G.add_edge("n3", "n4", relation="uses", confidence="EXTRACTED")
    return G


# --- _communities_from_graph ---

def test_communities_from_graph_basic():
    G = _make_graph()
    communities = _communities_from_graph(G)
    assert 0 in communities
    assert 1 in communities
    assert "n1" in communities[0]
    assert "n2" in communities[0]
    assert "n3" in communities[1]

def test_communities_from_graph_no_community_attr():
    G = nx.Graph()
    G.add_node("a", label="foo")  # no community attr
    communities = _communities_from_graph(G)
    assert communities == {}

def test_communities_from_graph_isolated():
    G = _make_graph()
    communities = _communities_from_graph(G)
    assert 2 in communities
    assert "n5" in communities[2]


# --- _score_nodes ---

def test_score_nodes_exact_label_match():
    G = _make_graph()
    scored = _score_nodes(G, ["extract"])
    nids = [nid for _, nid in scored]
    assert "n1" in nids
    assert scored[0][1] == "n1"  # highest score first

def test_score_nodes_no_match():
    G = _make_graph()
    scored = _score_nodes(G, ["xyzzy"])
    assert scored == []

def test_score_nodes_source_file_partial():
    G = _make_graph()
    # "cluster.py" contains "cluster" - should score 0.5 for source match
    scored = _score_nodes(G, ["cluster"])
    nids = [nid for _, nid in scored]
    assert "n2" in nids


def test_score_nodes_ignores_trailing_punctuation():
    G = _make_graph()
    scored = _score_nodes(G, ["extract?"])
    assert scored[0][1] == "n1"


def test_score_nodes_multiword_exact_label_outranks_superset():
    """A multi-word query equal to a whole label must resolve uniquely.

    Regression for the `graphify path` "No path found" bug: every node sharing
    the query's token set scored identically (no single token equals a
    multi-word label, so the per-token exact tier never fired), the tie broke by
    arbitrary node-id sort, and a wrong/disconnected endpoint was chosen. The
    full-query tier in _score_nodes must make the exact label win strictly.
    """
    G = nx.Graph()
    # Reproduce the real graph: norm_label keeps punctuation (strip_diacritics +
    # lower, NOT tokenized), so the ':' survives. A tokenized query can never
    # equal that, which is exactly why the first-cut fix was a no-op for
    # punctuated labels. The exact node must still win via the label's tokenized
    # form.
    def _add(nid, label, src):
        G.add_node(nid, label=label, norm_label=label.lower(),
                   source_file=src, community=0)

    _add("exact", "UOCE: Dehumidifier Driver", "uoce_dehumidifier.yaml")
    _add("super", "UOCE: Dehumidifier Driver State Machine", "uoce_dehumidifier.yaml")
    _add("decoy", "Dehumidifier Driver Helper", "uoce_dehumidifier.yaml")

    # CLI resolves endpoints as [t.lower() for t in label.split()].
    scored = _score_nodes(G, [t.lower() for t in "UOCE: Dehumidifier Driver".split()])

    # Resolves uniquely to the exact label, strictly ahead of the superset.
    assert scored[0][1] == "exact"
    assert scored[0][0] > scored[1][0], "exact label must strictly outrank superset/token-bag matches"


def test_score_nodes_coverage_lone_generic_exact_hit_loses_to_multi_term_match():
    """A lone generic-word exact match must not bury a multi-term match.

    Reproduces #1602: in a multi-term query, a single generic term that
    exactly equals a short leaf label (query term "list" vs a list() function
    node) received the full exact-tier bonus and outranked every node matching
    several of the query's terms, even when the query contained the target's
    literal identifier. The per-term exact/prefix tiers are now scaled by
    squared term coverage, so a 1-of-5-terms collision drops below a
    multi-term match. The leaves live in the same directory as the target
    (the realistic case) to pin that source-path hits do not count as
    coverage and hand the collision its exact tier back.
    """
    G = nx.Graph()

    def _add(nid, label, src):
        G.add_node(nid, label=label, norm_label=label.lower(),
                   source_file=src, community=0)

    _add("target", "ClientLive.Index", "lib/clients_live/index.ex")
    _add("form", "ClientLive.Form", "lib/clients_live/form.ex")
    _add("show", "ClientLive.Show", "lib/clients_live/show.ex")
    # Same-named tiny leaf functions: "list" == bare label fires the exact
    # tier. Placed in the target's own directory so their source paths also
    # substring-match the query term "clients": a path hit must not inflate
    # the coverage that multiplies the exact tier.
    for i in range(3):
        _add(f"leaf{i}", "list()", f"lib/clients_live/helpers{i}.ex")
    # Filler making "list" a common (low-IDF) token, as in a real graph where
    # list()/get()/new() style names are ubiquitous.
    for i in range(24):
        _add(f"filler{i}", f"shopping list {i}", f"lib/filler{i}.ex")

    # The user pastes the real identifier plus context words; tokenization
    # yields 5 terms: clientlive, index, clients, list, columns.
    scored = _score_nodes(G, [t.lower() for t in "ClientLive.Index clients list columns".split()])
    by_id = {nid: s for s, nid in scored}

    assert scored[0][1] == "target"
    assert by_id["target"] > by_id["leaf0"], (
        "a 1-of-5-terms exact collision must not outrank the node matching 3 of 5 terms"
    )


def test_score_nodes_coverage_full_coverage_query_is_unchanged():
    """Coverage scaling must not touch full-coverage queries (coverage == 1).

    A single-term identifier lookup keeps the exact tier's full magnitude, so
    `query "FooBarService"` behavior is byte-identical to before #1602.
    """
    G = _make_graph()
    scored = _score_nodes(G, ["extract"])
    w = _compute_idf(G, ["extract"])["extract"]
    assert scored[0][1] == "n1"
    # Full-query exact tier (10x) + per-term exact tier + source hit
    # ("extract" in "extract.py"), all undampened.
    expected = (_EXACT_MATCH_BONUS * 10 + _EXACT_MATCH_BONUS + _SOURCE_MATCH_BONUS) * w
    assert scored[0][0] == pytest.approx(expected)


def test_find_node_ignores_trailing_punctuation():
    G = _make_graph()
    assert _find_node(G, "extract?") == ["n1"]


def test_find_node_matches_full_punctuated_unicode_label():
    G = nx.Graph()
    G.add_node("n1", label="Skill /auditar — Auditoría inquisitiva de enlaces")

    assert _find_node(G, "Skill /auditar — Auditoría inquisitiva de enlaces") == ["n1"]


def test_find_node_matches_punctuated_file_label_exactly():
    # #1704: an exactly-typed punctuated file label must resolve through explain,
    # just like it does through path/query.
    G = nx.Graph()
    G.add_node("f1", label="blockStream.ts", norm_label="blockstream.ts",
               source_file="lib/blockStream.ts", source_location="L1")
    G.add_node("f2", label="blockStream.test.ts", norm_label="blockstream.test.ts",
               source_file="lib/blockStream.test.ts", source_location="L1")
    assert _find_node(G, "blockStream.ts")[0] == "f1"
    assert _find_node(G, "blockStream.test.ts")[0] == "f2"


def test_find_node_resolves_when_label_and_norm_label_diverge():
    # #1704 hardening: the tokenized-label tier only rescues the match by
    # coincidence (label tokenizes the same as the query). When `label` and
    # `norm_label` diverge, only the symmetric `norm_query == norm_label` match
    # resolves it. Here label tokenizes to "blockstream" but norm_label is
    # "blockstream.ts" — this fails without the norm_query path.
    G = nx.Graph()
    G.add_node("n1", label="BlockStream", norm_label="blockstream.ts",
               source_file="lib/x.ts", source_location="L1")
    assert _find_node(G, "blockStream.ts") == ["n1"]


def test_find_node_matches_punctuated_node_id_exactly():
    # #2467: the id is only ever compared against `term`, which tokenizes on \w+
    # ("concept:domain:widget" -> "concept domain widget"), so no id carrying
    # punctuation could equal it. Only the symmetric `norm_query == nid_norm`
    # match resolves an exactly-typed node id.
    G = nx.Graph()
    G.add_node("concept:domain:widget", label="Widget", norm_label="widget",
               source_file="docs/domain.md", source_location="L1")
    G.add_node("plain_node_id", label="Plain", norm_label="plain",
               source_file="docs/plain.md", source_location="L1")
    assert _find_node(G, "concept:domain:widget") == ["concept:domain:widget"]
    assert _find_node(G, "plain_node_id") == ["plain_node_id"]   # unpunctuated ids as before
    assert _find_node(G, "Widget") == ["concept:domain:widget"]  # label lookup as before


def test_find_node_matches_merge_graphs_namespaced_node_id():
    # #2467: `prefix_graph_for_global` namespaces every id with "<repo>::", so on a
    # merged graph no node at all resolved by id — including the id that `explain`
    # itself had just printed.
    G = nx.Graph()
    G.add_node("backend::src_server_router_go", label="Router()",
               norm_label="router()", source_file="src/server/router.go",
               source_location="L12")
    assert _find_node(G, "backend::src_server_router_go") == ["backend::src_server_router_go"]


# --- trigram candidate prefilter (the trigram index that shrinks the O(N) scan) ---


def _force_full_scan(monkeypatch):
    """Disable the prefilter so a call exercises the original full-node scan."""
    monkeypatch.setattr("graphify.serve._trigram_candidates", lambda *a, **k: None)


def _make_big_graph(n: int = 150) -> nx.Graph:
    """A graph large enough that the selectivity guard lets the fast-path fire for
    rare terms and fall back for common ones. Most labels share the 'item'/'node'
    stem (common), plus a few distinctive rare labels and one punctuated label."""
    G = nx.Graph()
    for i in range(n):
        G.add_node(f"id{i}", label=f"item node {i}", source_file=f"pkg/item_{i}.py")
    G.add_node("rareA", label="ZebraQuokkaWidget", source_file="zoo/zqw.py")
    G.add_node("rareB", label="MarmosetGadget handler", source_file="zoo/marmoset.py")
    G.add_node("punct", label="Foo.Bar:Baz", source_file="pkg/foobar.py")
    return G


def _make_non_ascii_id_graph(n: int = 40) -> nx.Graph:
    """A graph whose ids carry Hangul, large enough that the prefilter really runs.

    The filler nodes are load-bearing: `_trigram_candidates` bails out to a full
    scan when `min(present) > int(n * 0.10)`, so on a two-node graph any present
    trigram trips the guard and the index path — where #2467's second defect lives —
    is never exercised at all."""
    G = nx.Graph()
    for i in range(n):
        G.add_node(f"id{i}", label=f"item node {i}", source_file=f"pkg/item_{i}.py")
    G.add_node("concept:domain:한글", label="Hangul domain",
               source_file="docs/한글.md", source_location="L1")
    G.add_node("문서_목록", label="DocumentList",
               source_file="src/문서_목록.py", source_location="L1")
    return G


def test_trigrams_basic():
    assert _trigrams("foobar") == {"foo", "oob", "oba", "bar"}
    assert _trigrams("ab") == {"ab"}        # <3 chars -> whole string is the key
    assert _trigrams("") == set()


def test_node_search_text_includes_all_matched_fields():
    G = _make_big_graph()
    text = _node_search_text(G.nodes["punct"], "punct")
    # norm_label, tokenized label, nid, raw source, and tokenized source are all
    # present, NUL-separated so trigrams can't span fields.
    parts = text.split("\x00")
    assert parts[0] == "foo.bar:baz"          # norm_label (punctuation kept)
    assert parts[1] == "foo bar baz"          # label_tokens (tokenized)
    assert parts[2] == "punct"                # nid
    assert parts[3] == "pkg/foobar.py"        # source_file
    assert parts[4] == "pkg foobar py"        # source_file tokens
    assert len(parts) == 5                    # no folded-id field for an ASCII id (#2467)


def test_node_search_text_appends_folded_non_ascii_node_id():
    # #2467: for a Hangul id the raw and folded forms differ — precomposed syllables
    # against conjoining jamo. Queries are trigrammed from the folded form, so the
    # index has to carry it too, appended so the other field positions do not move.
    G = _make_non_ascii_id_graph()
    nid = "concept:domain:한글"
    parts = _node_search_text(G.nodes[nid], nid).split("\x00")
    assert parts[2] == nid
    assert parts[5] == _strip_diacritics(nid).lower()
    assert parts[5] != parts[2]


def test_trigram_candidates_fast_path_fires_for_rare_term():
    G = _make_big_graph()
    cand = _trigram_candidates(G, ["zebraquokkawidget"])
    assert cand is not None                   # selective -> fast-path used
    assert "rareA" in cand
    assert len(cand) < G.number_of_nodes()    # a real shrink, not the whole graph


def test_trigram_candidates_falls_back_on_common_term():
    G = _make_big_graph()
    # 'item' is in the label of every one of the 150 'item node N' nodes -> the
    # rarest trigram is still common -> guard returns None (full-scan fallback).
    assert _trigram_candidates(G, ["item"]) is None


def test_trigram_candidates_falls_back_on_short_token():
    G = _make_big_graph()
    assert _trigram_candidates(G, ["ab"]) is None   # <3 chars -> can't trigram-filter


def test_pruning_absent_terms_preserves_full_scan_scores_and_seeds(monkeypatch):
    stock = _make_big_graph()
    one_shot = stock.copy()
    monkeypatch.setattr(one_shot, "_graphify_one_shot_query", True, raising=False)
    terms = ["item", "zebraquokkawidget", "absentxyzzyg"]

    assert _trigram_candidates(stock, terms) is None
    expected = _score_query(stock, terms, collect_per_term_seeds=True)

    assert _score_query(one_shot, terms, collect_per_term_seeds=True) == expected


def test_score_nodes_prefilter_is_identical_to_full_scan(monkeypatch):
    G = _make_big_graph()
    queries = ["zebraquokkawidget", "marmosetgadget handler", "foo bar baz",
               "item", "node 42", "nonexistentxyz"]
    for q in queries:
        terms = _query_terms(q)
        fast = _score_nodes(G, terms)
        _force_full_scan(monkeypatch)
        full = _score_nodes(G, terms)
        monkeypatch.undo()
        assert fast == full, f"prefilter diverged from full scan for {q!r}"


def test_find_node_prefilter_is_identical_to_full_scan(monkeypatch):
    G = _make_big_graph()
    # includes the punctuated label, exercised via its tokenized (label_tokens) form
    for label in ["ZebraQuokkaWidget", "MarmosetGadget handler", "Foo Bar Baz",
                  "item node 7", "missing"]:
        fast = _find_node(G, label)
        _force_full_scan(monkeypatch)
        full = _find_node(G, label)
        monkeypatch.undo()
        assert fast == full, f"_find_node prefilter diverged (order!) for {label!r}"


def test_find_node_matches_non_ascii_node_id_through_prefilter():
    # #2467: `_node_search_text` indexed the id raw while every query folds through
    # `_strip_diacritics`. NFKD decomposes a Hangul syllable into conjoining jamo,
    # which have combining class 0 and so survive the combining-character filter —
    # the needle's trigrams and the posting's trigrams were disjoint and the node
    # was dropped from the candidate list before any predicate could see it.
    G = _make_non_ascii_id_graph()
    for nid in ("concept:domain:한글", "문서_목록"):
        assert unicodedata.normalize("NFKD", nid) != nid   # fixture must stay NFKD-sensitive
        needles = [" ".join(_search_tokens(nid)), _strip_diacritics(nid).lower()]
        candidates = _trigram_candidates(G, needles)
        assert candidates is not None                      # index path, not the full-scan fallback
        assert nid in candidates
        assert _find_node(G, nid) == [nid]


def test_find_node_node_id_prefilter_is_identical_to_full_scan(monkeypatch):
    # #2467: an id must resolve the same way whether the candidates came from the
    # trigram index or from the full scan.
    G = _make_non_ascii_id_graph()
    for label in ["concept:domain:한글", "문서_목록", "id7", "item node 7",
                  "DocumentList", "missing"]:
        fast = _find_node(G, label)
        _force_full_scan(monkeypatch)
        full = _find_node(G, label)
        monkeypatch.undo()
        assert fast == full, f"_find_node prefilter diverged (order!) for {label!r}"


def test_find_node_label_tokens_branch_covered_by_index():
    # "foo bar baz" matches label "Foo.Bar:Baz" only via the tokenized label_tokens
    # form (the dotted/colon norm_label never contains the spaced query). The index
    # must surface this node as a candidate, or the prefilter would silently drop it.
    G = _make_big_graph()
    assert _find_node(G, "Foo Bar Baz") == ["punct"]


def test_find_node_source_file_path_prefers_file_level_node():
    G = _make_big_graph()
    source_file = "app/api/example/route.ts"
    # Insert the function node first to prove source-file lookup reorders the
    # file-level node ahead of other nodes from the same file.
    G.add_node(
        "example_route_get",
        label="GET()",
        source_file=source_file,
        source_location="L42",
    )
    G.add_node(
        "example_route",
        label="route.ts",
        source_file=source_file,
        source_location="L1",
    )

    matches = _find_node(G, source_file)

    assert matches[0] == "example_route"
    assert "example_route_get" in matches


def test_trigram_index_cached_and_rebuilt_per_graph():
    G = _make_big_graph()
    idx1 = _get_trigram_index(G)
    assert idx1 is _get_trigram_index(G)            # cached on the same graph object
    assert G.graph["_trigram_index"] is idx1
    G2 = _make_big_graph()
    assert _get_trigram_index(G2) is not idx1       # a fresh graph rebuilds (reload safety)


def test_query_terms_strips_search_punctuation():
    # "what" is a question stopword (dropped); punctuation is still stripped from "extract?".
    assert _query_terms("what calls extract?") == ["calls", "extract"]


def test_query_terms_drops_question_stopwords():
    # Natural-language question words are dropped so content words drive seeding:
    # "how does the frontier cache work" must reduce to the content terms, or it
    # seeds on "how"/"the"/"work" (which prefix-match prose labels) instead.
    assert _query_terms("how does the frontier cache work") == ["frontier", "cache"]


def test_query_terms_drops_get_question_filler():
    assert _query_terms("how does payroll.approve get authorized") == [
        "payroll", "approve", "authorized",
    ]


@pytest.mark.parametrize("verb", ["gets", "got", "getting"])
def test_query_terms_drops_get_variants(verb):
    assert _query_terms(f"payroll {verb} authorized") == ["payroll", "authorized"]


@pytest.mark.parametrize(("question", "expected"), [
    ("get", ["get"]),
    ("how do I get it", ["how", "get"]),
])
def test_query_terms_get_only_falls_back_to_unfiltered(question, expected):
    assert _query_terms(question) == expected


def test_pick_seeds_get_question_ignores_framework_hub():
    # #4684: unlike the short, low-degree leaves guarded by #1602, a framework
    # decorator hub must not become a seed just because the question says get.
    G = nx.DiGraph()
    G.add_node("get", label="Get")
    G.add_node("approve", label="approvePayroll", source_file="src/payroll.ts")
    G.add_node("authorize", label="authorize", source_file="src/auth.ts")
    G.add_edge("approve", "authorize")
    for i in range(20):
        controller = f"controller_{i}"
        G.add_node(controller, label=f"Controller{i}")
        G.add_edge(controller, "get", relation="imports")

    terms = _query_terms("how does payroll approve get authorized")
    qs = _score_query(G, terms, collect_per_term_seeds=True)
    seeds = _pick_seeds(
        qs.ranked, G=G, best_seed_by_term=qs.best_seed_by_term,
        term_order=qs.term_order,
    )
    assert "get" not in seeds
    assert "approve" in seeds
    # Node lookup remains unfiltered even when get is a query stopword.
    assert _find_node(G, "Get") == ["get"]


def test_query_terms_all_stopwords_falls_back_to_unfiltered():
    # An all-stopword query keeps its terms rather than seeding on nothing.
    assert _query_terms("how does it work") == ["how", "does", "work"]


def test_query_terms_drops_german_question_stopwords():
    # #1900: German full-sentence queries must reduce to the content noun.
    # In a mostly-English corpus "wie"/"funktioniert" are rare, get high IDF
    # weight, and out-seed the actual keyword unless dropped here.
    assert _query_terms("Wie funktioniert die Authentifizierung?") == ["authentifizierung"]


def test_query_terms_all_german_stopwords_falls_back_to_unfiltered():
    # Existing all-stopword fallback applies to German fillers too: the query
    # keeps its terms rather than seeding on nothing.
    terms = _query_terms("wie funktioniert das")
    assert terms == ["wie", "funktioniert", "das"]


def test_pick_seeds_german_query_seeds_content_node_not_heading_noise():
    """End-to-end for #1900: a German question over a graph with German
    heading-noise nodes must seed on the content noun, not on nodes that
    happen to contain 'die'/'wie'/'wird'."""
    G = nx.DiGraph()
    G.add_node("cfg", label="Die Konfiguration", source_file="docs/konfiguration.md")
    G.add_node("sec", label="Wie wird gesichert", source_file="docs/sicherheit.md")
    G.add_node("auth", label="Authentifizierung", source_file="src/auth.py")
    G.add_node("helper", label="login_helper", source_file="src/auth.py")
    G.add_edge("helper", "auth")

    q = "Wie funktioniert die Authentifizierung?"
    terms = _query_terms(q)
    # #1918: _score_query does combined scoring + per-term singleton winners in
    # one traversal; _pick_seeds consumes best_seed_by_term for the per-term
    # guarantee (replaces the old terms= per-term rescoring).
    qs = _score_query(G, terms, collect_per_term_seeds=True)
    seeds = _pick_seeds(qs.ranked, G=G, best_seed_by_term=qs.best_seed_by_term)
    assert "auth" in seeds
    assert "cfg" not in seeds
    assert "sec" not in seeds


def test_query_terms_filters_only_short_english_terms(monkeypatch):
    import graphify.serve as serve_mod

    class FakeJieba:
        def cut(self, text):
            return {
                "前端": ["前端"],
                "依赖": ["依赖"],
                "安装": ["安装"],
                "包管理器": ["包", "管理器"],
                "项目约定": ["项目", "约定"],
                "a前": ["a", "前"],
            }[text]

    monkeypatch.setattr(serve_mod, "_jieba", FakeJieba())
    terms = _query_terms("前端 dependency 依赖 install 安装 to of 包管理器 项目约定 a前")
    assert terms == ["前端", "dependency", "依赖", "install", "安装", "包", "管理器", "包管理器", "项目", "约定", "项目约定", "前", "a前"]


def test_query_graph_text_keeps_short_non_english_terms():
    G = nx.Graph()
    G.add_node("frontend", label="前端", source_file="docs/前端.md", source_location="L1", community=0)
    text = _query_graph_text(G, "前端", mode="bfs", depth=1)
    assert "No matching nodes found." not in text
    assert "NODE 前端" in text


def test_infer_context_filters_for_calls_question():
    assert _infer_context_filters("who calls extract") == ["call"]


def test_resolve_context_filters_explicit_overrides_heuristic():
    filters, source = _resolve_context_filters("who calls extract", ["field"])
    assert filters == ["field"]
    assert source == "explicit"


# --- _bfs ---

def test_bfs_depth_1():
    G = _make_graph()
    visited, edges = _bfs(G, ["n1"], depth=1)
    assert "n1" in visited
    assert "n2" in visited  # direct neighbor
    assert "n3" not in visited  # 2 hops away

def test_bfs_depth_2():
    G = _make_graph()
    visited, edges = _bfs(G, ["n1"], depth=2)
    assert "n3" in visited  # n1 -> n2 -> n3

def test_bfs_disconnected():
    G = _make_graph()
    visited, edges = _bfs(G, ["n5"], depth=3)
    assert visited == {"n5"}  # isolated node

def test_bfs_returns_edges():
    G = _make_graph()
    visited, edges = _bfs(G, ["n1"], depth=1)
    assert len(edges) >= 1
    assert any(u == "n1" or v == "n1" for u, v in edges)


def test_filter_graph_by_context_limits_traversal():
    G = _make_graph()
    filtered = _filter_graph_by_context(G, ["call"])
    visited, edges = _bfs(filtered, ["n1"], depth=2)
    assert "n2" in visited
    assert "n3" not in visited
    assert edges == [("n1", "n2")]


# --- _dfs ---

def test_dfs_depth_1():
    G = _make_graph()
    visited, edges = _dfs(G, ["n1"], depth=1)
    assert "n1" in visited
    assert "n2" in visited
    assert "n3" not in visited

def test_dfs_full_chain():
    G = _make_graph()
    visited, edges = _dfs(G, ["n1"], depth=5)
    assert {"n1", "n2", "n3", "n4"}.issubset(visited)


# --- _subgraph_to_text ---

def test_subgraph_to_text_contains_labels():
    G = _make_graph()
    text = _subgraph_to_text(G, {"n1", "n2"}, [("n1", "n2")])
    assert "extract" in text
    assert "cluster" in text

def test_subgraph_to_text_truncates():
    G = _make_graph()
    # Very small budget forces truncation
    text = _subgraph_to_text(G, {"n1", "n2", "n3", "n4"}, [("n1", "n2")], token_budget=1)
    assert "truncated" in text

def test_subgraph_to_text_edge_included():
    G = _make_graph()
    text = _subgraph_to_text(G, {"n1", "n2"}, [("n1", "n2")])
    assert "EDGE" in text
    assert "calls" in text


def test_subgraph_to_text_includes_edge_context():
    G = _make_graph()
    text = _subgraph_to_text(G, {"n1", "n2"}, [("n1", "n2")])
    assert "context=call" in text


# --- work-memory overlay annotation on NODE lines -----------------------------

def test_subgraph_to_text_annotates_node_with_learning_status():
    """An annotated node gets a `learning=<status>` suffix inside its NODE
    bracket; an un-annotated node gets none."""
    G = _make_graph()
    G.graph["_learning_overlay"] = {
        "n1": {"status": "preferred", "stale": False},
    }
    text = _subgraph_to_text(G, {"n1", "n2"}, [("n1", "n2")])
    lines = {l.split()[1]: l for l in text.splitlines() if l.startswith("NODE ")}
    assert "learning=preferred]" in lines["extract"]
    assert "learning=" not in lines["cluster"]  # un-annotated node


def test_subgraph_to_text_marks_stale_status():
    G = _make_graph()
    G.graph["_learning_overlay"] = {"n1": {"status": "contested", "stale": True}}
    text = _subgraph_to_text(G, {"n1"}, [])
    assert "learning=contested:stale]" in text


def test_subgraph_to_text_learning_suffix_counts_against_budget():
    """The learning= suffix is part of the NODE line BEFORE the budget cut, so it
    is included in the char_budget accounting (a budget tight enough to fit the
    bare line but not the suffixed line forces truncation)."""
    G = _make_graph()
    bare = _subgraph_to_text(G, {"n1", "n2", "n3"}, [])
    # token_budget chosen so the un-annotated render fits without truncation...
    budget = (len(bare) // 3) + 1
    assert "truncated" not in _subgraph_to_text(G, {"n1", "n2", "n3"}, [],
                                                token_budget=budget)
    # ...but once every node carries a learning= suffix, the same budget overflows.
    G.graph["_learning_overlay"] = {
        n: {"status": "preferred", "stale": False} for n in ("n1", "n2", "n3")
    }
    annotated = _subgraph_to_text(G, {"n1", "n2", "n3"}, [], token_budget=budget)
    assert "learning=preferred" in annotated
    assert "truncated" in annotated


def test_subgraph_to_text_no_overlay_is_unchanged():
    """With no overlay on the graph, NODE lines carry no learning= suffix."""
    G = _make_graph()
    text = _subgraph_to_text(G, {"n1", "n2"}, [("n1", "n2")])
    assert "learning=" not in text


def test_query_graph_text_explicit_context_filter_changes_traversal():
    G = _make_graph()
    text = _query_graph_text(G, "extract", mode="bfs", depth=2, token_budget=2000, context_filters=["call"])
    assert "Context: call (explicit)" in text
    assert "cluster" in text
    assert "build" not in text


def test_query_graph_text_heuristic_context_filter_changes_traversal():
    G = _make_graph()
    text = _query_graph_text(G, "who calls extract", mode="bfs", depth=2, token_budget=2000)
    assert "Context: call (heuristic)" in text
    assert "cluster" in text
    assert "build" not in text


def _uses_only_payment_graph() -> nx.Graph:
    """LLM-extracted shape from #2529: plenty of `uses` edges, no `context`."""
    G = nx.Graph()
    G.add_node(
        "payment_gateway",
        label="PaymentGateway",
        source_file="payment.py",
        source_location="L1",
        community=0,
    )
    for i in range(8):
        nid = f"helper_{i:02d}"
        G.add_node(
            nid,
            label=f"Helper{i:02d}",
            source_file=f"helper{i:02d}.py",
            source_location="L1",
            community=0,
        )
        G.add_edge("payment_gateway", nid, relation="uses")
        if i % 3 == 0:
            leaf = f"leaf_{i:02d}"
            G.add_node(
                leaf,
                label=f"Leaf{i:02d}",
                source_file=f"leaf{i:02d}.py",
                source_location="L1",
                community=0,
            )
            G.add_edge(nid, leaf, relation="uses")
    return G


def test_heuristic_modules_word_does_not_collapse_uses_only_graph():
    """#2529: 'modules' infers an import filter. On a uses-only graph that
    filter has nothing to keep, so BFS used to stop at the seed (1 node).
    The heuristic must be discarded and the uses neighbourhood returned."""
    G = _uses_only_payment_graph()
    unfiltered = _query_graph_text(G, "PaymentGateway setup", mode="bfs", depth=2)
    collapsed = _query_graph_text(
        G, "which modules handle PaymentGateway setup", mode="bfs", depth=2
    )
    unfiltered_n = int(unfiltered.split("nodes found")[0].rsplit("|", 1)[-1].strip())
    collapsed_n = int(collapsed.split("nodes found")[0].rsplit("|", 1)[-1].strip())
    assert unfiltered_n > 1
    assert collapsed_n == unfiltered_n
    assert "discarded" in collapsed
    assert "heuristic" in collapsed
    assert "Helper00" in collapsed


def test_heuristic_template_word_discards_missing_generic_arg_filter():
    """#2529: 'template' infers generic_arg. A graph with no such edges must
    not silently shrink to the seeds."""
    G = _uses_only_payment_graph()
    text = _query_graph_text(G, "PaymentGateway template", mode="bfs", depth=2)
    n = int(text.split("nodes found")[0].rsplit("|", 1)[-1].strip())
    assert n > 1
    assert "discarded: no matching edges" in text


def test_heuristic_still_filters_when_seeds_have_matching_edges():
    """A heuristic that the graph can actually satisfy still narrows BFS."""
    G = _make_graph()
    text = _query_graph_text(G, "who calls extract", mode="bfs", depth=2)
    assert "Context: call (heuristic)" in text
    assert "discarded" not in text
    assert "cluster" in text
    assert "build" not in text


def test_edge_matches_context_falls_back_to_relation():
    """#2529 part 2: --context call keeps a calls edge that has no context attr."""
    assert _edge_matches_context({"relation": "calls"}, {"call"}) is True
    assert _edge_matches_context({"relation": "uses"}, {"call"}) is False
    assert _edge_matches_context({"context": "call", "relation": "uses"}, {"call"}) is True


def test_edge_matches_context_explicit_context_blocks_relation_fallback():
    # A ``calls`` edge is a call whatever context it carries (#5257), including
    # a Dart ``bloc_event`` tag. The generic relation fallback still does not
    # pull an unrelated relation in through that context, and a heritage edge
    # tagged ``type`` is kept by an ``inherits`` filter.
    assert _edge_matches_context({"context": "bloc_event", "relation": "calls"}, {"call"}) is True
    assert _edge_matches_context({"context": "bloc_event", "relation": "calls"}, {"bloc_event"}) is True
    assert _edge_matches_context({"context": "bloc_event", "relation": "imports"}, {"import"}) is False
    assert _edge_matches_context({"context": "cross_repo", "relation": "same_type_as"}, {"call"}) is False
    assert _edge_matches_context({"context": "type", "relation": "inherits"}, {"inherits"}) is True


def test_filter_graph_by_context_matches_relation_when_context_absent():
    G = nx.Graph()
    G.add_node("a", label="A")
    G.add_node("b", label="B")
    G.add_node("c", label="C")
    G.add_edge("a", "b", relation="calls")
    G.add_edge("a", "c", relation="uses")
    filtered = _filter_graph_by_context(G, ["call"])
    assert filtered.has_edge("a", "b")
    assert not filtered.has_edge("a", "c")


def test_explicit_context_filter_is_not_discarded_when_empty():
    """Explicit --context is opt-in: keep it even if it matches nothing."""
    G = _uses_only_payment_graph()
    text = _query_graph_text(
        G, "PaymentGateway setup", mode="bfs", depth=2, context_filters=["import"]
    )
    assert "Context: import (explicit, matched 0 edges)" in text
    assert "discarded" not in text
    n = int(text.split("nodes found")[0].rsplit("|", 1)[-1].strip())
    assert n == 1


# --- _load_graph ---

def test_load_graph_roundtrip(tmp_path):
    G = _make_graph()
    data = json_graph.node_link_data(G, edges="links")
    p = tmp_path / "graph.json"
    p.write_text(json.dumps(data))
    G2 = _load_graph(str(p))
    assert G2.number_of_nodes() == G.number_of_nodes()
    assert G2.number_of_edges() == G.number_of_edges()

def test_load_graph_missing_file(tmp_path):
    graphify_dir = tmp_path / "graphify-out"
    graphify_dir.mkdir()
    with pytest.raises(SystemExit):
        _load_graph(str(graphify_dir / "nonexistent.json"))


def test_load_graph_corrupted_json_prints_recovery_message(tmp_path, capsys):
    """json.JSONDecodeError is a ValueError subclass, so its except clause
    must be checked before the bare (ValueError, FileNotFoundError) clause,
    or the corrupted-graph recovery hint is unreachable (#2005)."""
    p = tmp_path / "graph.json"
    p.write_text("{not valid json")
    with pytest.raises(SystemExit):
        _load_graph(str(p))
    err = capsys.readouterr().err
    assert "graph.json is corrupted" in err
    assert "Re-run /graphify to rebuild" in err


def test_load_graph_generic_value_error_message_unchanged(tmp_path, capsys):
    """A non-decode ValueError (e.g. a non-.json path) must still print the
    generic error, not the corrupted-graph hint — pins the except-clause
    order from #2005 so a future refactor can't collapse them back."""
    p = tmp_path / "graph.txt"
    p.write_text("not a graph")
    with pytest.raises(SystemExit):
        _load_graph(str(p))
    err = capsys.readouterr().err
    assert "must be a .json file" in err
    assert "corrupted" not in err


def test_load_graph_rejects_oversized_file(monkeypatch, tmp_path, capsys):
    # #F4: oversized graph.json must fail fast (SystemExit) with a clear error.
    G = _make_graph()
    data = json_graph.node_link_data(G, edges="links")
    p = tmp_path / "graph.json"
    p.write_text(json.dumps(data))
    monkeypatch.setattr("graphify.security._MAX_GRAPH_FILE_BYTES", 16)
    with pytest.raises(SystemExit):
        _load_graph(str(p))
    err = capsys.readouterr().err
    assert "exceeds" in err
    assert "byte cap" in err


def test_load_graph_accepts_under_cap(monkeypatch, tmp_path):
    # Verifies the cap path does not regress the normal load.
    G = _make_graph()
    data = json_graph.node_link_data(G, edges="links")
    p = tmp_path / "graph.json"
    p.write_text(json.dumps(data))
    # Cap well above the actual file size — load proceeds.
    monkeypatch.setattr("graphify.security._MAX_GRAPH_FILE_BYTES", 10 * 1024 * 1024)
    G2 = _load_graph(str(p))
    assert G2.number_of_nodes() == G.number_of_nodes()


# --- #874: MCP hot-reload ---

def _write_graph(path, nodes: list[str]) -> None:
    """Write a minimal graph.json with the given node IDs."""
    G = nx.DiGraph()
    for n in nodes:
        G.add_node(n, label=n, community=0)
    data = json_graph.node_link_data(G, edges="links")
    path.write_text(json.dumps(data), encoding="utf-8")


def test_maybe_reload_detects_graph_change(tmp_path):
    """serve() picks up a new graph.json written after startup (#874)."""
    import time
    from unittest.mock import patch

    out = tmp_path / "graphify-out"
    out.mkdir()
    graph_path = out / "graph.json"
    _write_graph(graph_path, ["alpha", "beta"])

    # Bootstrap _load_graph + _communities_from_graph to verify the reload path
    G1 = _load_graph(str(graph_path))
    assert set(G1.nodes()) == {"alpha", "beta"}

    # Simulate file changing (bump mtime by touching)
    time.sleep(0.01)
    _write_graph(graph_path, ["alpha", "beta", "gamma"])

    G2 = _load_graph(str(graph_path))
    assert "gamma" in G2.nodes()


def test_load_graph_cache_key_changes_with_content(tmp_path):
    """mtime_ns + size uniquely identifies a graph version (#874)."""
    import time

    out = tmp_path / "graphify-out"
    out.mkdir()
    graph_path = out / "graph.json"
    _write_graph(graph_path, ["a"])

    s1 = graph_path.stat()
    key1 = (s1.st_mtime_ns, s1.st_size)

    time.sleep(0.01)
    _write_graph(graph_path, ["a", "b"])

    s2 = graph_path.stat()
    key2 = (s2.st_mtime_ns, s2.st_size)

    assert key1 != key2, "stat key must change when file content changes"


# --- IDF weighting tests (#897) ---

def _make_noisy_graph() -> nx.Graph:
    """20 error-handler nodes + 1 rare identifier: FooBarService."""
    G = nx.Graph()
    for i in range(20):
        G.add_node(f"err{i}", label=f"error_handler_{i}", source_file=f"err{i}.py", community=0)
        if i > 0:
            G.add_edge(f"err{i-1}", f"err{i}", relation="calls", confidence="EXTRACTED")
    G.add_node("fbs", label="FooBarService", source_file="service.py", community=1)
    G.add_node("fbs_dep", label="ServiceClient", source_file="client.py", community=1)
    G.add_edge("fbs", "fbs_dep", relation="uses", confidence="EXTRACTED")
    return G


def test_idf_downweights_common_terms():
    """'error' matches 20 nodes, 'foobarservice' matches 1 — IDF should make
    FooBarService rank first despite error's higher raw frequency."""
    G = _make_noisy_graph()
    scored = _score_nodes(G, ["foobarservice", "error"])
    assert scored, "should have results"
    assert scored[0][1] == "fbs", (
        f"FooBarService should rank first, got {scored[0][1]}"
    )


def test_idf_cached_on_graph():
    """IDF results are stored in G.graph so repeated queries don't recompute."""
    G = _make_graph()
    _score_nodes(G, ["extract"])
    assert "_idf_cache" in G.graph
    assert "extract" in G.graph["_idf_cache"]


def test_idf_new_graph_starts_fresh():
    """Two separate graph instances must not share an IDF cache."""
    G1 = _make_graph()
    G2 = _make_graph()
    _score_nodes(G1, ["extract"])
    assert "_idf_cache" not in G2.graph


def test_idf_rare_term_gets_high_weight():
    """A term matching only 1 of N nodes should get IDF > 1."""
    import math
    G = _make_graph()  # 5 nodes
    idf = _compute_idf(G, ["extract"])
    # extract matches only n1: IDF = log(1 + 5/2) ≈ 1.25
    assert idf["extract"] > 1.0


def test_idf_common_term_gets_low_weight():
    """A term matching most nodes should get IDF < 1."""
    import math
    G = nx.Graph()
    # 'handle' in every node label
    for i in range(20):
        G.add_node(f"n{i}", label=f"handle_{i}", source_file=f"f{i}.py")
    idf = _compute_idf(G, ["handle"])
    assert idf["handle"] < 1.0


# --- _pick_seeds tests (#897) ---

def test_pick_seeds_dominant_identifier_gives_one_seed():
    """FooBarService at 1000 vs error nodes at 1.0 → only 1 seed chosen."""
    scored = [(1000.0, "fbs"), (1.0, "err1"), (0.9, "err2")]
    seeds = _pick_seeds(scored)
    assert seeds == ["fbs"]


def test_pick_seeds_close_scores_keeps_multiple():
    """When all scores are within 20% of the top, keep up to 3 seeds."""
    scored = [(10.0, "a"), (9.0, "b"), (8.5, "c")]
    seeds = _pick_seeds(scored)
    assert len(seeds) == 3


def test_pick_seeds_empty():
    assert _pick_seeds([]) == []


def test_pick_seeds_single():
    assert _pick_seeds([(5.0, "x")]) == ["x"]


def test_pick_seeds_respects_max_k():
    """Never return more than max_k seeds even when all scores are close."""
    scored = [(10.0, f"n{i}") for i in range(10)]
    seeds = _pick_seeds(scored, max_k=3)
    assert len(seeds) == 3


def test_pick_seeds_without_diversity_args_is_unchanged():
    """G/best_seed_by_term are optional and default to None: existing callers
    see identical behavior to before this change."""
    scored = [(1000.0, "fbs"), (1.0, "err1"), (0.9, "err2")]
    assert _pick_seeds(scored) == ["fbs"]


def test_pick_seeds_diversity_recovers_starved_term(monkeypatch):
    """Reproduces #1445: a vague natural-language query where one term's
    incidental EXACT match on an unrelated node (e.g. a common word also used
    as an unrelated field/identifier) outscores every SUBSTRING match on the
    query's other, actually-relevant terms by ~1000x. Without
    G/best_seed_by_term, the 20%-gap cutoff discards the relevant candidate
    entirely; with them, it is recovered as a guaranteed per-term seed.
    """
    G = nx.DiGraph()
    # "unrelated" is an exact label match for the query term "unrelated" and
    # has no connection to the actually-relevant "target" node.
    G.add_node("noise", label="unrelated", source_file="design_tokens.json")
    # "target" only substring-matches the query term "widget" via its label.
    G.add_node("target", label="rate_limit_widget", source_file="src/widget.py")
    G.add_node("other", label="something_else", source_file="src/other.py")
    G.add_edge("other", "target")

    terms = ["unrelated", "widget"]
    # `_score_query` does the combined scoring and the per-term singleton
    # winner tracking in one traversal; `_pick_seeds` consumes its
    # `best_seed_by_term` to satisfy the per-term guarantee without rescoring.
    qs = _score_query(G, terms, collect_per_term_seeds=True)
    scored = qs.ranked

    # Sanity check the premise: without diversity, only the exact match survives.
    seeds_before = _pick_seeds(scored)
    assert seeds_before == ["noise"]

    seeds_after = _pick_seeds(scored, G=G, best_seed_by_term=qs.best_seed_by_term)
    assert "noise" in seeds_after
    assert "target" in seeds_after


# --- generic-symbol seed flooding (#1766) ---

def test_pick_seeds_dedups_homonymous_generic_labels():
    """Many nodes sharing one generic label (e.g. framework `GET` handlers)
    must contribute at most ONE seed, not consume every slot (#1766). A
    distinct, relevant label still gets its own seed."""
    G = nx.DiGraph()
    for i in range(5):
        G.add_node(f"get{i}", label="GET", source_file=f"routes/r{i}.py")
    G.add_node("um", label="users_model", source_file="models/users.py")
    # Score all the GET nodes above users_model so, pre-fix, they'd take every slot.
    scored = [(1000.0, f"get{i}") for i in range(5)] + [(900.0, "um")]
    seeds = _pick_seeds(scored, G=G)
    get_seeds = [s for s in seeds if s.startswith("get")]
    assert len(get_seeds) == 1, f"expected one GET representative, got {get_seeds}"
    # A different, well-within-gap label is not starved out by the GET flood.
    assert "um" in seeds


def test_pick_seeds_dedup_key_is_case_and_diacritic_normalized():
    """`GET`/`Get`/`get` are the same generic label and must dedup together."""
    G = nx.DiGraph()
    G.add_node("a", label="GET", source_file="a.py")
    G.add_node("b", label="Get", source_file="b.py")
    G.add_node("c", label="get", source_file="c.py")
    scored = [(1000.0, "a"), (990.0, "b"), (980.0, "c")]
    seeds = _pick_seeds(scored, G=G)
    assert len(seeds) == 1, f"case-variant duplicates not collapsed: {seeds}"


def test_pick_seeds_per_term_guarantee_does_not_reintroduce_generic_dupe(monkeypatch):
    """The per-term guarantee loop must honor the same per-label cap, so it can't
    add a second `GET` after dedup already seeded one (#1766)."""
    G = nx.DiGraph()
    for i in range(3):
        G.add_node(f"get{i}", label="GET", source_file=f"r{i}.py")
    G.add_node("um", label="users_model", source_file="users.py")
    G.add_edge("um", "get0")
    terms = ["get", "users"]
    qs = _score_query(G, terms, collect_per_term_seeds=True)
    seeds = _pick_seeds(qs.ranked, G=G, best_seed_by_term=qs.best_seed_by_term)
    get_seeds = [s for s in seeds if s.startswith("get")]
    assert len(get_seeds) == 1, f"per-term guarantee reintroduced a GET dupe: {seeds}"


def test_pick_seeds_keeps_same_label_node_that_is_only_match_for_a_term():
    """A node sharing a seeded label must still be seeded when it is the only
    match for a query term the label doesn't contain: `alpha` matches only
    `alpha_pre`'s source path, so the seeded `PreToolUse` twin can't cover it (#5027)."""
    G = nx.Graph()
    G.add_node("hooks_pre", label="PreToolUse", source_file="plugins/core/lib/core_hooks/handler/pre_tool_use.rb")
    G.add_node("hooks_run", label=".run", source_file="plugins/core/lib/core_hooks/handler/pre_tool_use.rb")
    G.add_node("alpha_pre", label="PreToolUse", source_file="plugins/core-alpha/lib/alpha/pre_tool_use.rb")
    G.add_edge("hooks_pre", "hooks_run")
    qs = _score_query(G, ["core", "alpha", "PreToolUse", "hook", "handler"], collect_per_term_seeds=True)
    assert qs.best_seed_by_term["alpha"] == "alpha_pre"
    seeds = _pick_seeds(qs.ranked, G=G, best_seed_by_term=qs.best_seed_by_term, term_order=qs.term_order)
    assert "alpha_pre" in seeds, f"only match for 'alpha' was dropped by the label cap: {seeds}"


def test_pick_seeds_per_term_still_caps_same_label_winner_of_a_label_term():
    """The #5027 exception is narrow: when the term is part of the shared label,
    the seeded twin already matches it, so a different same-label winner is still
    capped. `get2` wins `get` on the degree tie-break while the first loop seeds
    `get0`, so this reaches the per-term cap (#1766)."""
    G = nx.DiGraph()
    for i in range(3):
        G.add_node(f"get{i}", label="GET", source_file=f"r{i}.py")
    G.add_node("x", label="x_helper", source_file="x.py")
    G.add_edge("get2", "x")
    qs = _score_query(G, ["get"], collect_per_term_seeds=True)
    assert qs.best_seed_by_term["get"] == "get2"
    seeds = _pick_seeds(qs.ranked, G=G, best_seed_by_term=qs.best_seed_by_term)
    assert seeds == ["get0"], f"per-term guarantee added a second GET: {seeds}"


def test_score_nodes_scores_identical_labels_equally():
    """Guard against a per-label multiplicity penalty leaking into _score_nodes
    (shared by shortest_path / explain endpoint resolution): two nodes with the
    SAME label must receive the SAME score for a query, i.e. the fix lives in
    seed selection, not in the shared scorer (#1766 followup)."""
    G = nx.DiGraph()
    G.add_node("g1", label="GET", source_file="a.py")
    G.add_node("g2", label="GET", source_file="b.py")
    G.add_node("g3", label="GET", source_file="c.py")
    by_id = {nid: s for s, nid in _score_nodes(G, ["get"])}
    assert by_id["g1"] == by_id["g2"] == by_id["g3"], (
        f"identical-label nodes scored differently: {by_id}"
    )


# --- actionable truncation hint (#897) ---

def test_subgraph_to_text_truncation_hint_is_actionable():
    """Truncation message must tell Claude what to do, not just say truncated."""
    G = _make_graph()
    text = _subgraph_to_text(G, {"n1", "n2", "n3", "n4"}, [("n1", "n2")], token_budget=1)
    assert "truncated" in text
    assert "get_node" in text or "context_filter" in text


# --- integration: identifier + noise query seeds from identifier (#897) ---

def test_query_seeds_from_identifier_not_noise():
    """'FooBarService error handling' should expand from FooBarService,
    not from error-handler nodes, so ServiceClient appears in results."""
    G = _make_noisy_graph()
    text = _query_graph_text(G, "FooBarService error handling", mode="bfs", depth=2)
    assert "FooBarService" in text
    assert "ServiceClient" in text


# --- relational-intent verbs must not seat decoy seeds (#2507) ---

def _make_callers_graph() -> nx.Graph:
    """A service, three callers wired via context='call' edges, and a decoy
    whose tokenized label ('callstorewithamount') prefix-matches the intent
    verb 'calls' — the #2507 pollution vector."""
    G = nx.Graph()
    G.add_node("svc", label="ChargeCustomerService", source_file="billing/charge.py")
    G.add_node("c1", label="BillingJob", source_file="billing/job.py")
    G.add_node("c2", label="CheckoutFlow", source_file="checkout/flow.py")
    G.add_node("c3", label="RetryWorker", source_file="workers/retry.py")
    for caller in ("c1", "c2", "c3"):
        G.add_edge(caller, "svc", relation="calls", context="call")
    G.add_node("decoy", label=".callStoreWithAmount()", source_file="store/amount.py")
    return G


def test_relational_verb_does_not_seat_decoy_seed():
    """'Who calls X?' must seed on X, not on a decoy that merely prefix-matches
    the intent verb 'calls' via its tokenized label (#2507). The gap window
    already excludes the decoy; the per-term guarantee must not re-seat it."""
    G = _make_callers_graph()
    # Sanity-check the pollution premise: the decoy IS the singleton winner for
    # 'calls', so pre-fix the guarantee loop would have seated it as a BFS root.
    qs = _score_query(G, _query_terms("Who calls ChargeCustomerService?"), collect_per_term_seeds=True)
    assert qs.best_seed_by_term.get("calls") == "decoy"

    text = _query_graph_text(G, "Who calls ChargeCustomerService?", mode="bfs", depth=2)
    header = text.splitlines()[0]
    assert "ChargeCustomerService" in header.split("Start:")[1]
    assert ".callStoreWithAmount()" not in header
    for caller in ("BillingJob", "CheckoutFlow", "RetryWorker"):
        assert caller in text


def test_relational_verb_as_bare_query_still_seeds_symbol():
    """All-intent fallback: a query that is ONLY intent words keeps the seed
    guarantee, so a corpus-legit identifier literally named 'calls' stays
    reachable via the bare query 'calls' (#2507, preserving #1597's intent)."""
    G = nx.Graph()
    G.add_node("calls_fn", label="calls", source_file="src/calls.py")
    G.add_node("other", label="unrelated_helper", source_file="src/other.py")
    text = _query_graph_text(G, "calls", mode="bfs", depth=1)
    assert "No matching nodes found." not in text
    assert "calls" in text.splitlines()[0].split("Start:")[1]


def test_relational_verb_symbol_still_wins_seat_on_merit():
    """Demotion only strips the GUARANTEE: a node literally named 'calls' whose
    score sits within the gap window is still seeded alongside the other term's
    node on a multi-term query (#2507)."""
    G = nx.Graph()
    G.add_node("calls_fn", label="calls", source_file="src/calls.py")
    G.add_node("ext", label="extract", source_file="src/extract.py")
    text = _query_graph_text(G, "calls extract", mode="bfs", depth=1)
    start = text.splitlines()[0].split("Start:")[1]
    assert "calls" in start
    assert "extract" in start


def test_uses_phrasing_does_not_seat_decoy_seed():
    """'what uses X' must not seat a decoy that prefix-matches the intent verb
    'uses' (#2507). 'uses' is deliberately NOT a _CONTEXT_HINTS alias (its
    relation is ambiguous); the demotion set alone handles it."""
    G = nx.Graph()
    G.add_node("svc", label="ChargeCustomerService", source_file="billing/charge.py")
    G.add_node("c1", label="BillingJob", source_file="billing/job.py")
    G.add_edge("c1", "svc", relation="uses", context="call")
    G.add_node("decoy", label="usesDiscountCode()", source_file="promo/discount.py")
    text = _query_graph_text(G, "what uses ChargeCustomerService?", mode="bfs", depth=2)
    header = text.splitlines()[0]
    assert "ChargeCustomerService" in header.split("Start:")[1]
    assert "usesDiscountCode()" not in header


def test_infer_context_filters_for_callers_question():
    """'callers of X' phrasing infers the call context (#2507 companion)."""
    assert _infer_context_filters("callers of ChargeCustomerService") == ["call"]


def test_query_graph_text_parameter_type_context_filter_changes_traversal():
    import networkx as nx
    from graphify.serve import _query_graph_text

    graph = nx.Graph()
    graph.add_node("process", label="process", source_file="sample.cs", source_location="L20")
    graph.add_node("payload", label="Payload", source_file="sample.cs", source_location="L5")
    graph.add_node("other", label="PayloadFactory", source_file="sample.cs", source_location="L40")
    graph.add_edge("process", "payload", relation="references", context="parameter_type", confidence="EXTRACTED")
    graph.add_edge("process", "other", relation="calls", context="call", confidence="EXTRACTED")

    text = _query_graph_text(graph, "who accepts Payload", context_filters=["parameter_type"])

    assert "parameter_type" in text
    assert "Payload" in text
    assert "PayloadFactory" not in text


def test_query_graph_text_context_filter_aliases_resolve():
    import networkx as nx
    from graphify.serve import _normalize_context_filters

    assert _normalize_context_filters(["param"]) == ["parameter_type"]
    assert _normalize_context_filters(["parameter"]) == ["parameter_type"]
    assert _normalize_context_filters(["return"]) == ["return_type"]
    assert _normalize_context_filters(["returns"]) == ["return_type"]
    assert _normalize_context_filters(["generic"]) == ["generic_arg"]
    assert _normalize_context_filters(["generics"]) == ["generic_arg"]
    assert _normalize_context_filters(["annotation"]) == ["attribute"]
    assert _normalize_context_filters(["decorator"]) == ["attribute"]
    # Pass-through for already-canonical values
    assert _normalize_context_filters(["parameter_type"]) == ["parameter_type"]
    assert _normalize_context_filters(["field"]) == ["field"]


# --- Chinese segmentation ---

def test_serve_import_is_clean_under_syntax_warnings(tmp_path):
    """Optional tokenizers must remain importable under Python's strict warning mode."""
    if importlib.util.find_spec("jieba") is None:
        pytest.skip("jieba tokenizer extra is not installed")
    result = subprocess.run(
        [
            sys.executable,
            "-X", f"pycache_prefix={tmp_path / 'pycache'}",
            "-W", "error::SyntaxWarning",
            "-c", "import graphify.serve as serve; assert serve._jieba is not None",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr

def test_query_terms_chinese_segments_with_cached_jieba(monkeypatch):
    """Chinese text should use the cached jieba module and keep the original term."""
    import graphify.serve as serve_mod

    class FakeJieba:
        def cut(self, text):
            assert text == "页面路由"
            return ["页面", "路由"]

    monkeypatch.setattr(serve_mod, "_jieba", FakeJieba())
    terms = _query_terms("页面路由")
    assert terms == ["页面", "路由", "页面路由"]


def test_query_terms_chinese_mixed():
    """Mixed Chinese and English text should be handled correctly."""
    terms = _query_terms("前端 router 路由配置")
    assert "前端" in terms
    assert "router" in terms
    assert "路由" in terms
    assert "配置" in terms


def test_query_terms_non_chinese_scripts_are_not_segmented():
    """Japanese kana and Hangul are kept as terms but not segmented as Chinese."""
    import graphify.serve as serve_mod

    assert not serve_mod._has_chinese("かなカナ한글")
    assert serve_mod._query_terms("かなカナ한글") == ["かなカナ한글"]


def test_query_terms_chinese_no_jieba_fallback(monkeypatch):
    """When jieba is not installed, fallback to character bigrams."""
    import graphify.serve as serve_mod

    monkeypatch.setattr(serve_mod, "_jieba", None)
    terms = serve_mod._query_terms("页面路由")
    # bigram fallback: ["页面", "面路", "路由"] + original "页面路由"
    assert "页面" in terms
    assert "路由" in terms
    assert "页面路由" in terms
    assert len(terms) == 4


def test_score_nodes_chinese_substring_match():
    """Searching for '路由' should match a node with label containing '路由'."""
    G = nx.Graph()
    G.add_node("n1", label="路由桥接核对表", source_file="doc.md", community=0)
    G.add_node("n2", label="其他内容", source_file="doc.md", community=0)
    scored = _score_nodes(G, ["路由"])
    nids = [nid for _, nid in scored]
    assert "n1" in nids
    assert "n2" not in nids


def test_query_text_chinese_finds_routing_nodes():
    """Full pipeline: '页面路由' should find nodes with '路由' in label."""
    G = nx.Graph()
    G.add_node("parent", label="页面路由规范", source_file="doc.md", source_location="L1", community=0)
    G.add_node("child", label="路由桥接核对表", source_file="doc.md", source_location="L10", community=0)
    G.add_edge("parent", "child", relation="contains", confidence="EXTRACTED")
    text = _query_graph_text(G, "页面路由", mode="bfs", depth=2)
    assert "No matching nodes found." not in text
    assert "路由" in text


# --- get_community header (#1448): show the community name, no placeholder doubling ---

def test_community_header_shows_real_name():
    assert _community_header(12, "Auth & Sessions") == "Community 12 — Auth & Sessions"


def test_community_header_skips_placeholder_name():
    # community_name is written as the "Community N" placeholder for unnamed
    # communities; the header must not read "Community 12 — Community 12".
    assert _community_header(12, "Community 12") == "Community 12"


def test_community_header_falls_back_when_no_name():
    assert _community_header(7, None) == "Community 7"
    assert _community_header(7, "") == "Community 7"


def test_community_header_sanitizes_name():
    # control characters in an LLM-derived name are stripped (F-010)
    out = _community_header(3, "Pay\x00ments\x1b[31m")
    assert out.startswith("Community 3 — ")
    assert "\x00" not in out and "\x1b" not in out


# --- single-pass scoring refactor: reference-impl equality + one-traversal ---


def _reference_best_seed_by_term(G: nx.Graph, terms: list[str]) -> dict[str, str]:
    """Test-only oracle for the legacy per-term `_pick_seeds(terms=...)` loop.

    Re-creates what `_pick_seeds` did before the single-pass refactor: rescore
    the whole graph per token via `_score_nodes(G, [token])`, take the top-
    scoring ties, and break them by `max(tied, key=degree)` (which, over a
    list sorted by `(-score, label_len, nid)`, returns the highest-degree node
    with ties broken toward the shortest label then the smallest node id).
    This is the semantics `_score_query(..., collect_per_term_seeds=True)` now
    produces inline during its single traversal.
    """
    norm_terms = sorted({tok for t in terms for tok in _search_tokens(t)})
    best: dict[str, str] = {}
    for term in norm_terms:
        term_scored = _score_nodes(G, [term])
        if not term_scored:
            continue
        best_score = term_scored[0][0]
        tied = [nid for s, nid in term_scored if s == best_score]
        best_nid = max(tied, key=lambda n: G.degree(n)) if len(tied) > 1 else term_scored[0][1]
        best[term] = best_nid
    return best


def _make_random_scoring_graph(n: int, *, seed: int) -> nx.DiGraph:
    """Reproducible broad-match DiGraph: short constructed labels + edge noise.

    Labels draw from a small syllable pool so tokens collide across nodes,
    forcing the trigram prefilter to be selective and exercising score ties
    on common tokens. Edge noise provides degree variance so the legacy
    tie-break (`max(tied, key=degree)`) is exercised against the new
    `(-singleton, -degree, label_len, nid)` key tuple.
    """
    import random

    rng = random.Random(seed)
    syllables = [
        "foo", "bar", "baz", "get", "set", "run", "user", "name", "path",
        "build", "report", "extract", "router", "config", "service",
        "handler", "token", "auth", "rate", "limit", "widget", "model",
    ]
    G: nx.DiGraph = nx.DiGraph()
    for i in range(n):
        label = "_".join(rng.sample(syllables, rng.randint(1, 3)))
        G.add_node(f"n{i}", label=label, source_file=f"src/{label[:8]}.py")
    for _ in range(n * 2):
        a, b = rng.randrange(n), rng.randrange(n)
        if a != b:
            G.add_edge(f"n{a}", f"n{b}", relation="calls", confidence="EXTRACTED")
    return G


SYLLABLE_QUERIES = [
    ["get"],                                      # single token, exact-match
    ["get", "user"],                              # two distinct tokens
    ["router", "service", "handler"],             # multi-token identifier
    ["extract", "build", "report", "path"],       # broad term
    ["nonexistent"],                              # no matches
    ["nonexistent", "get"],                       # one missing term + match
    ["bar", "bar"],                               # repeated token (must dedupe)
    ["baz", "run", "set", "auth", "rate", "limit"], # many tokens
]


@pytest.mark.parametrize("terms", SYLLABLE_QUERIES)
def test_score_query_ranked_matches_score_nodes_byte_identical(terms):
    """`_score_query(..., collect_per_term_seeds=False).ranked` is the byte-for-
    byte match of `_score_nodes(G, terms)` — guaranteeing path/explain/tests see
    no behavior change from the refactor."""
    G = _make_random_scoring_graph(80, seed=7)
    assert _score_query(G, terms, collect_per_term_seeds=False).ranked == _score_nodes(G, terms)


@pytest.mark.parametrize("terms", SYLLABLE_QUERIES)
def test_score_query_best_seed_by_term_matches_legacy_singleton_scoring(terms):
    """Per-token winner the single-pass scorer records matches the legacy
    `_score_nodes([token])` + `max(tied, key=degree)` oracle exactly."""
    G = _make_random_scoring_graph(80, seed=7)
    ref = _reference_best_seed_by_term(G, terms)
    opt = _score_query(G, terms, collect_per_term_seeds=True).best_seed_by_term
    assert ref == opt, f"terms={terms}: legacy={ref} optimized={opt}"


@pytest.mark.parametrize("terms", SYLLABLE_QUERIES)
def test_pick_seeds_with_optimized_best_seed_matches_legacy_semantics(terms):
    """The seeds produced by `_pick_seeds(qs.ranked, G=G, best_seed_by_term=
    qs.best_seed_by_term)` exactly match what the legacy `_pick_seeds(terms=...)`
    loop would have produced (recreated via the reference oracle)."""
    G = _make_random_scoring_graph(80, seed=7)
    qs = _score_query(G, terms, collect_per_term_seeds=True)
    ref_best = _reference_best_seed_by_term(G, terms)
    # Legacy `_pick_seeds(terms=...)` ran `_score_nodes(G, [term])` per token
    # to build ref_best, then deduped by label key. The new `_pick_seeds(
    # best_seed_by_term=...)` only swaps the source of the per-token winners,
    # so it must produce the same seeds given equivalent inputs.
    opt_seeds = _pick_seeds(qs.ranked, G=G, best_seed_by_term=qs.best_seed_by_term)
    ref_seeds = _pick_seeds(qs.ranked, G=G, best_seed_by_term=ref_best)
    assert opt_seeds == ref_seeds, f"terms={terms}: ref={ref_seeds} opt={opt_seeds}"
    # Per-term guarantee: every legacy winner with a non-empty seed slot is
    # accounted for — either it appears in the seed list or another node with
    # the same normalized label already claimed the slot (#1766 label dedup).
    ref_seed_set = set(ref_seeds)
    for term, nid in ref_best.items():
        if nid in ref_seed_set:
            continue
        nid_label = (G.nodes[nid].get("norm_label")
                     or G.nodes[nid].get("label")
                     or nid)
        seeded_with_same_label = any(
            (G.nodes[s].get("norm_label") or G.nodes[s].get("label") or s) == nid_label
            for s in ref_seeds
        )
        assert seeded_with_same_label, (
            f"term {term!r} winner {nid!r} dropped without label-dedup reason"
        )


def test_score_query_matches_legacy_across_random_deterministic_graphs():
    """Across many deterministic random graphs and many random multi-term
    queries, the single-pass scorer's combined ranking, per-token winners,
    and resulting seed list all match the legacy semantics. Exercises label
    collisions, ties, broad terms, missing terms, and graph size variance."""
    import random

    rng = random.Random(42)
    syllables = [
        "foo", "bar", "baz", "get", "set", "run", "user", "name", "path",
        "build", "report", "extract", "router", "config", "service",
        "handler", "token", "auth", "rate", "limit", "widget", "model",
    ]
    for trial in range(30):
        n = rng.randint(20, 200)
        G = _make_random_scoring_graph(n, seed=rng.randint(0, 10**9))
        nq = rng.randint(1, 5)
        terms = [rng.choice(syllables) for _ in range(nq)]
        ref_best = _reference_best_seed_by_term(G, terms)
        opt = _score_query(G, terms, collect_per_term_seeds=True)
        # (a) Combined ranking unchanged.
        assert opt.ranked == _score_nodes(G, terms), (
            f"trial {trial}: combined ranking diverged for terms={terms}"
        )
        # (b) Per-token winners match the legacy per-term rescoring loop.
        assert opt.best_seed_by_term == ref_best, (
            f"trial {trial}: best_seed_by_term diverged; ref={ref_best} opt={opt.best_seed_by_term}"
        )
        # (c) Final seed list is identical under the legacy semantics.
        ref_seeds = _pick_seeds(opt.ranked, G=G, best_seed_by_term=ref_best)
        opt_seeds = _pick_seeds(opt.ranked, G=G, best_seed_by_term=opt.best_seed_by_term)
        assert opt_seeds == ref_seeds, (
            f"trial {trial}: seeds diverged; ref={ref_seeds} opt={opt_seeds}"
        )


def test_score_query_matches_legacy_under_full_scan_fallback(monkeypatch):
    """When the trigram prefilter falls back to a full-graph scan, the
    single-pass path still produces identical rankings and per-term winners.

    Forces `_trigram_candidates` to return None so the combined iterates the
    whole graph — mirroring per-token `_score_nodes([token])` which would also
    full-scan when its own trigram search isn't selective."""
    monkeypatch.setattr(
        "graphify.serve._trigram_candidates", lambda G, needles: None
    )
    terms = ["router", "service", "handler"]
    G = _make_random_scoring_graph(80, seed=19)
    ref_best = _reference_best_seed_by_term(G, terms)
    opt = _score_query(G, terms, collect_per_term_seeds=True)
    assert opt.ranked == _score_nodes(G, terms)
    assert opt.best_seed_by_term == ref_best


def test_query_graph_text_makes_exactly_one_score_query_call(monkeypatch):
    """`_query_graph_text` must invoke `_score_query` exactly once per query,
    regardless of how many tokens the query has — eliminating the legacy
    T+1-pass rescoring. `_score_nodes` must NOT be called from the query path
    (only path/explain still call it)."""
    G = _make_random_scoring_graph(60, seed=23)
    original_sq = _score_query
    original_sn = _score_nodes

    state = {"sq": 0, "sn": 0}

    def counting_sq(*a, **k):
        state["sq"] += 1
        return original_sq(*a, **k)

    def counting_sn(*a, **k):
        state["sn"] += 1
        return original_sn(*a, **k)

    monkeypatch.setattr("graphify.serve._score_query", counting_sq)
    monkeypatch.setattr("graphify.serve._score_nodes", counting_sn)

    queries = [
        "foo",                                              # one term
        "foo bar",                                          # two
        "router service handler",                          # three (the scenario the RFC targets)
        "get user run name path",                          # five
        "extract build report router config service token rate limit widget",  # ten
    ]
    for q in queries:
        state["sq"] = 0
        state["sn"] = 0
        _query_graph_text(G, q, mode="bfs", depth=1)
        assert state["sq"] == 1, (
            f"expected exactly one _score_query call for {q!r}, got {state['sq']}"
        )
        assert state["sn"] == 0, (
            f"query path must not call _score_nodes; got {state['sn']} call(s) for {q!r}"
        )


def test_score_query_collect_per_term_seeds_false_omits_tracking(monkeypatch):
    """`collect_per_term_seeds=False` returns empty `best_seed_by_term` and
    does not pay for per-token best tracking — preserving the cost contract
    for path/explain/tests callers that only want the combined ranking."""
    G = _make_random_scoring_graph(50, seed=29)
    qs = _score_query(G, ["foo", "bar", "baz"], collect_per_term_seeds=False)
    assert qs.best_seed_by_term == {}
    # And the combined output is still byte-identical to _score_nodes.
    assert qs.ranked == _score_nodes(G, ["foo", "bar", "baz"])


# --- BUG2: seed survival, truncation notice, deterministic ordering ----------

def _star_graph(n_spokes=40):
    """A high-degree hub plus a low-degree answer node, to force the answer past
    a pure degree-sorted / BFS cut unless seed-first ordering protects it."""
    G = nx.Graph()
    G.add_node("hub", label="Hub", source_file="hub.py", source_location="L1", community=0)
    for i in range(n_spokes):
        G.add_node(f"s{i}", label=f"spoke{i}", source_file=f"s{i}.py", source_location="L1", community=0)
        G.add_edge("hub", f"s{i}", relation="calls", confidence="EXTRACTED")
    # low-degree answer node, attached to one spoke
    G.add_node("answer", label="CompanySpacingGate", source_file="gate.py",
               source_location="L12", community=0)
    G.add_edge("s0", "answer", relation="calls", confidence="EXTRACTED")
    return G


def test_subgraph_to_text_seed_survives_truncation():
    """BUG2: a low-degree answer node passed as a seed is rendered first and
    survives a tiny budget, and truncation is announced."""
    G = _star_graph()
    nodes = set(G.nodes)
    text = _subgraph_to_text(G, nodes, list(G.edges()), token_budget=30, seeds=["answer"])
    assert "CompanySpacingGate" in text, "seed node was cut (BUG2)"
    node_lines = [l for l in text.splitlines() if l.startswith("NODE ")]
    assert "CompanySpacingGate" in node_lines[0], "seed must render first"
    assert "TRUNCATED" in text


def test_query_graph_text_passes_seeds_so_answer_survives():
    """BUG2 regression guard: the query path must pass seeds to the renderer (a
    branch merge had dropped the argument), so a queried low-degree symbol
    appears in the body even when the output is truncated."""
    G = _star_graph()
    text = _query_graph_text(G, "CompanySpacingGate", mode="bfs", depth=2, token_budget=40)
    # Present in the body, not merely the Start: header.
    body = text.split("\n\n", 1)[-1]
    assert "CompanySpacingGate" in body


def test_subgraph_to_text_truncation_notice_at_top():
    G = _star_graph()
    text = _subgraph_to_text(G, set(G.nodes), list(G.edges()), token_budget=30, seeds=["answer"])
    assert text.startswith("[!] TRUNCATED"), f"notice not at top: {text[:60]!r}"
    assert "of" in text.splitlines()[0] and "nodes" in text.splitlines()[0]
    assert "truncated" in text  # end marker still present


def test_budget_hint_for_document_edges_without_call_context():
    from itertools import combinations

    nodes = {f"doc{n}" for n in range(12)}
    edges = list(combinations(sorted(nodes), 2))
    graph = nx.Graph()
    graph.add_edges_from(edges, relation="references")
    for budget, notice in [(20, "TRUNCATED"), (240, "Complete answer over budget")]:
        text = _subgraph_to_text(graph, nodes, edges, token_budget=budget)
        assert notice in text
        assert "get_node" in text
        assert "context_filter=['call']" not in text


def test_subgraph_to_text_no_notice_when_under_budget():
    G = _make_graph()
    text = _subgraph_to_text(G, {"n1", "n2"}, [("n1", "n2")], token_budget=2000)
    assert "TRUNCATED" not in text and "truncated" not in text


def test_subgraph_to_text_no_banner_when_only_edges_overflow():
    """#2601: nodes render before edges, so a budget overflow that only trims
    trailing edges cuts zero whole nodes. The banner must not fire with a
    misleading "showing N of N nodes … among the 0 cut nodes" — that pushes an
    agent to distrust a complete answer and issue pointless narrowing calls."""
    import itertools

    G = nx.Graph()
    labels = [f"n{i}" for i in range(4)]
    for lbl in labels:
        G.add_node(lbl, label=lbl, source_file="f.py", source_location="L1", community="c")
    edges = list(itertools.combinations(labels, 2))
    for u, v in edges:
        G.add_edge(u, v, relation="calls", confidence="high")
    # Budget large enough for every NODE line but not the trailing EDGE lines.
    text = _subgraph_to_text(G, set(G.nodes), edges, token_budget=60)
    node_lines = [l for l in text.splitlines() if l.startswith("NODE ")]
    edge_lines = [l for l in text.splitlines() if l.startswith("EDGE ")]
    assert len(node_lines) == len(labels), "every node must still be shown"
    assert "TRUNCATED" not in text and "truncated" not in text
    assert "cut nodes" not in text
    # A complete answer renders the whole subgraph: suppressing the banner must
    # not silently truncate the trailing edges either (a `return output[:cut_at]`
    # would drop them and still pass the assertions above).
    assert len(edge_lines) == len(edges), "all edges must survive a complete answer"


def test_subgraph_to_text_overshoot_notice_when_edges_exceed_budget():
    """#2784: once every node fits, edges are never dropped (#2601) — but that
    used to mean the char_budget check silently stopped applying, so a query
    could cost 4-6x its requested budget with zero indication. The complete
    answer must still be returned whole, but the overshoot must be visible and
    must not repeat the "raise the budget" advice that caused the blow-up."""
    import itertools

    G = nx.Graph()
    labels = [f"n{i}" for i in range(20)]
    for lbl in labels:
        G.add_node(lbl, label=lbl, source_file="f.py", source_location="L1", community="c")
    edges = list(itertools.combinations(labels, 2))
    for u, v in edges:
        G.add_edge(u, v, relation="calls", confidence="high")
    node_chars = len("\n".join(f"NODE {l} [src=f.py loc=L1 community=c]" for l in labels))
    budget = (node_chars // 3) + 5  # fits every node, nowhere near every edge
    text = _subgraph_to_text(G, set(G.nodes), edges, token_budget=budget)
    node_lines = [l for l in text.splitlines() if l.startswith("NODE ")]
    edge_lines = [l for l in text.splitlines() if l.startswith("EDGE ")]
    assert len(node_lines) == len(labels)
    assert len(edge_lines) == len(edges), "complete answer: edges must not be dropped"
    assert "Complete answer over budget" in text
    assert str(len(labels)) in text and str(len(edges)) in text
    assert "raise" not in text.lower(), "must not repeat the advice that caused the overshoot"
    assert "TRUNCATED" not in text and "truncated" not in text


def test_subgraph_to_text_no_overshoot_notice_when_edges_fit_too():
    """The honest-overshoot notice is additive: a complete answer that already
    fits the budget must render exactly as before, with no notice at all."""
    import itertools

    G = nx.Graph()
    labels = [f"n{i}" for i in range(3)]
    for lbl in labels:
        G.add_node(lbl, label=lbl, source_file="f.py", source_location="L1", community="c")
    edges = list(itertools.combinations(labels, 2))
    for u, v in edges:
        G.add_edge(u, v, relation="calls", confidence="high")
    text = _subgraph_to_text(G, set(G.nodes), edges, token_budget=2000)
    assert "Complete answer over budget" not in text
    assert "TRUNCATED" not in text and "truncated" not in text


def test_subgraph_to_text_order_is_deterministic():
    """Equal-degree nodes render in a stable order regardless of set iteration."""
    G = nx.Graph()
    for i in range(10):
        G.add_node(f"z{i}", label=f"z{i}", source_file=f"z{i}.py", source_location="L1", community=0)
    nodes = set(G.nodes)
    a = _subgraph_to_text(G, nodes, [])
    b = _subgraph_to_text(G, set(reversed(list(nodes))), [])
    assert a == b


# --- #2069: token budget on get_neighbors / get_community line lists ----------

def test_cut_lines_to_budget_under_budget_is_byte_identical():
    lines = ["Neighbors of X:", "  --> a [calls] [EXTRACTED]", "  --> b [calls] [EXTRACTED]"]
    out = _cut_lines_to_budget(lines, token_budget=2000, narrow_hint="use relation_filter")
    assert out == "\n".join(lines)
    assert "TRUNCATED" not in out and "truncated" not in out


def test_cut_lines_to_budget_over_budget_announces_at_top():
    lines = [f"  --> node{i} [calls] [EXTRACTED]" for i in range(200)]
    out = _cut_lines_to_budget(lines, token_budget=20, narrow_hint="use get_node for a specific symbol")
    # Top notice (silence must not read as absence) + accurate counts + bottom marker + hint.
    assert out.startswith("[!] TRUNCATED: showing ")
    first = out.splitlines()[0]
    assert "of 200 lines" in first
    assert "use get_node for a specific symbol" in out
    assert "truncated" in out  # end marker retained
    # shown count in the notice matches the actual kept line count.
    import re
    shown = int(re.search(r"showing (\d+) of", first).group(1))
    body = out.split("\n\n", 1)[1].split("\n... (truncated", 1)[0]
    assert body.count("\n") + 1 == shown


def test_subgraph_to_text_ignores_dangling_src_tgt(monkeypatch):
    """#2080 review: a stray/dangling _src/_tgt on an edge (hand-edited or
    adversarial graph.json) must NOT crash rendering; fall back to (u, v)."""
    G = nx.Graph()
    G.add_node("a", label="Alpha", source_file="a.py", source_location="L1", community=0)
    G.add_node("b", label="Beta", source_file="b.py", source_location="L2", community=0)
    # _src names a node that doesn't exist -> must be ignored, no KeyError.
    G.add_edge("a", "b", relation="calls", confidence="EXTRACTED", _src="ghost", _tgt="b")
    out = _subgraph_to_text(G, {"a", "b"}, [("a", "b")])
    assert "EDGE" in out and "Alpha" in out and "Beta" in out  # rendered, didn't crash


def test_subgraph_to_text_honors_valid_src_tgt_direction():
    """#2080: a valid _src/_tgt (the stored direction) is honored even when the
    traversal tuple is reversed."""
    G = nx.Graph()
    G.add_node("caller", label="caller", source_file="c.py", source_location="L1", community=0)
    G.add_node("callee", label="callee", source_file="d.py", source_location="L2", community=0)
    # Edge collected as (callee, caller) by traversal, but stored direction is caller->callee.
    G.add_edge("callee", "caller", relation="calls", confidence="EXTRACTED", _src="caller", _tgt="callee")
    out = _subgraph_to_text(G, {"caller", "callee"}, [("callee", "caller")])
    edge_line = next(l for l in out.splitlines() if l.startswith("EDGE"))
    assert "caller --calls" in edge_line and "--> callee" in edge_line


# --- _shortest_path_text direction (#2487) ---

def _directed_chain() -> nx.DiGraph:
    """alpha --calls--> beta --calls--> gamma, as _load_graph would load it
    (directed storage, arc order = true direction on post-#563 files)."""
    G = nx.DiGraph()
    for n in ("alpha", "beta", "gamma"):
        G.add_node(n, label=n)
    G.add_edge("alpha", "beta", relation="calls")
    G.add_edge("beta", "gamma", relation="calls")
    return G


def test_shortest_path_tool_directed_respects_direction():
    out = _shortest_path_text(_directed_chain(), {"source": "alpha", "target": "gamma"})
    assert "Shortest path (2 hops)" in out
    assert out.count("-->") == 2
    assert "<--" not in out


def test_shortest_path_tool_directed_backwards_is_no_path():
    # Directed is the default (#2487): walking the chain backwards must report
    # no directed path, with the undirected opt-out hint, not a reversed path.
    out = _shortest_path_text(_directed_chain(), {"source": "gamma", "target": "alpha"})
    assert "No directed path found" in out
    assert "undirected=true" in out
    assert "-->" not in out
    assert "<--" not in out


def test_shortest_path_tool_undirected_opt_in():
    out = _shortest_path_text(
        _directed_chain(), {"source": "gamma", "target": "alpha", "undirected": True}
    )
    assert "Shortest path (2 hops)" in out
    assert out.count("<--calls--") == 2
    assert "-->" not in out


def test_shortest_path_tool_routes_through_a_contains_edge(tmp_path):
    """#3878 (serve mirror): a directed path from a symbol out to the file that
    defines a symbol it calls must route through the reverse of the stored
    file -> symbol `contains` edge, instead of dead-ending at 'No directed
    path'. The printed hop still shows the real stored direction (`<--contains--`).
    """
    G = nx.DiGraph()
    for n in ("a.py", "b.py", "helper_a", "helper_b"):
        G.add_node(n, label=n)
    G.add_edge("a.py", "helper_a", relation="contains")
    G.add_edge("b.py", "helper_b", relation="contains")
    G.add_edge("helper_a", "helper_b", relation="calls")

    out = _shortest_path_text(G, {"source": "helper_a", "target": "b.py"})
    assert "No directed path" not in out
    assert "Shortest path (2 hops)" in out
    # calls hop forward, then back out to the file via the reverse contains hop,
    # printed in its true stored direction.
    assert "--calls-->" in out
    assert "<--contains--" in out


def test_underscore_query_matches_hyphenated_label():
    r"""Separator-blind seeding: `_` must split like `-` does.

    `\w` counts `_` as a word character but not `-`, so a query written with
    underscores stayed one un-matchable token while the label tokenized into
    parts. Both sides run through _search_tokens, so normalising there keeps
    query and label consistent. Regression for the 2026-07-29 finding: the
    graph could not find its own `local_id` spelling of a node.
    """
    G = nx.Graph()
    G.add_node("n1", label="graph-first-guard.py", source_file="bin/graph-first-guard.py",
               source_location="L1", community=0)
    G.add_node("n2", label="unrelated", source_file="other.py", source_location="L1", community=1)

    hyphen = _score_nodes(G, _query_terms("graph-first-guard"))
    underscore = _score_nodes(G, _query_terms("graph_first_guard"))

    assert hyphen, "hyphenated query must match (this already worked)"
    assert underscore, "underscored query must match the same node"
    assert hyphen[0][1] == underscore[0][1] == "n1"


def test_snake_case_identifier_still_matches_itself():
    """Splitting on `_` must not break plain snake_case lookups."""
    G = nx.Graph()
    G.add_node("n1", label="_query_terms", source_file="graphify/serve.py",
               source_location="L128", community=0)
    G.add_node("n2", label="unrelated", source_file="other.py", source_location="L1", community=1)

    scored = _score_nodes(G, _query_terms("_query_terms"))
    assert scored and scored[0][1] == "n1"


def test_underscore_query_does_not_let_a_single_token_outrank_the_real_match():
    """Splitting on `_` broadens seeding, so an unrelated single-token node can now
    be scored — but coverage-scaling/IDF must keep it from out-ranking the node
    that matches the full multi-token query (the over-match guard for this fix)."""
    G = nx.Graph()
    G.add_node("real", label="user-service-client",
               source_file="a.py", source_location="L1", community=0)
    G.add_node("noise", label="user",
               source_file="b.py", source_location="L1", community=1)
    scored = _score_nodes(G, _query_terms("user_service_client"))
    assert scored, "the multi-token query must match the full-label node"
    assert scored[0][1] == "real", f"a single-token node out-ranked the real match: {scored}"


def test_resolve_single_node_shared_by_get_node_and_get_neighbors():
    """ADR-0001 finding 1: the resolver both tools now use returns an Ambiguous
    message when the winning tier spans multiple files, a clean node id for a
    unique label, and a not-found message otherwise."""
    from graphify.serve import _resolve_single_node

    G = nx.Graph()
    G.add_node("a", label="extract", source_file="a/x.py")
    G.add_node("b", label="extract", source_file="b/y.py")
    G.add_node("u", label="unique_helper", source_file="c/z.py")

    nid, err = _resolve_single_node(G, "extract")
    assert nid is None
    assert err.startswith("Ambiguous:")

    nid, err = _resolve_single_node(G, "unique_helper")
    assert err is None
    assert nid == "u"

    nid, err = _resolve_single_node(G, "nonexistent")
    assert nid is None
    assert "No node matching" in err


def test_resolve_single_node_reports_a_substring_near_miss_as_such():
    """`MailController` must not come back as `EmailController` (#3917)."""
    from graphify.serve import _resolve_single_node

    G = nx.Graph()
    G.add_node("mail", label="EmailController",
               source_file="Controller/EmailController.php", source_location="L12")

    nid, err = _resolve_single_node(G, "mailcontroller")
    assert nid is None
    assert err.startswith("No exact match for 'mailcontroller'")
    assert "EmailController" in err
    assert "Controller/EmailController.php L12" in err
    assert "Controller/EmailController.php::EmailController" in err


def test_resolve_single_node_still_takes_a_prefix_shorthand():
    """Prefix matching is how a caller starts typing a name, so it still resolves."""
    from graphify.serve import _resolve_single_node

    G = nx.Graph()
    G.add_node("mail", label="EmailController",
               source_file="Controller/EmailController.php", source_location="L12")

    assert _resolve_single_node(G, "email") == ("mail", None)


def test_resolve_single_node_takes_an_exact_node_id_before_ranking():
    """An id that tokenizes like its source path lost to that file's L1 node, so
    the "Retry with the full node id" advice itself failed (#5343)."""
    from graphify.serve import _resolve_single_node

    G = nx.MultiDiGraph()
    G.add_node("docs_example_skill_skill", label="example-skill/SKILL.md",
               source_file="docs/example-skill/SKILL.md", source_location="L1")
    G.add_node("docs_example-skill_SKILL.md", label="example-skill/SKILL.md",
               source_file="docs/example-skill/SKILL.md")

    for nid in G:
        assert _resolve_single_node(G, nid) == (nid, None)
    nid, err = _resolve_single_node(G, "example-skill/SKILL.md")
    assert nid is None
    assert err is not None and err.startswith("Ambiguous:")


def test_resolve_single_node_prefers_an_exact_name_over_a_substring():
    from graphify.serve import _resolve_single_node

    G = nx.Graph()
    G.add_node("mail", label="MailController", source_file="Controller/MailController.php")
    G.add_node("email", label="EmailController", source_file="Controller/EmailController.php")

    assert _resolve_single_node(G, "mailcontroller") == ("mail", None)


def test_near_miss_lists_at_most_five_candidates():
    from graphify.serve import _resolve_single_node

    G = nx.Graph()
    for i in range(7):
        G.add_node(f"c{i}", label=f"A{i}PostController", source_file=f"Controller/Post{i}.php")

    nid, err = _resolve_single_node(G, "post")
    assert nid is None
    assert "A0PostController" in err
    assert "A4PostController" in err
    assert "A5PostController" not in err
    assert "... and 2 more" in err



# --- rationale attribute scoring (#2293) ---

_FAB_RATIONALE = (
    "Hidden when the mini card is dismissed and while the geolocation popover "
    "is open, because that popover opens upward into the DirectionsFAB's space."
)


def _rationale_graph():
    """A doc-derived rule node whose LABEL shares no token with the question
    while its `rationale` attribute states the answer in plain words — the
    #2293 shape. Neighbors carry the identifier-ish labels a codebase would."""
    G = nx.Graph()
    G.add_node("rule", label="FAB visibility rule", source_file="docs/fab.md", rationale=_FAB_RATIONALE)
    G.add_node("fab", label="DirectionsFAB", source_file="src/DirectionsFAB.tsx")
    G.add_node("geo", label="GeolocationButton", source_file="src/GeolocationButton.tsx")
    G.add_node("card", label="MiniCard", source_file="src/MiniCard.tsx")
    for u, v in [("rule", "fab"), ("fab", "geo"), ("rule", "card")]:
        G.add_edge(u, v, relation="references", confidence="EXTRACTED")
    return G


def test_score_nodes_reads_rationale_when_label_does_not_match():
    G = _rationale_graph()
    assert [nid for _, nid in _score_nodes(G, ["popover"])] == ["rule"]


def test_score_nodes_rationale_tier_sits_below_label_substring_and_above_source():
    G = nx.Graph()
    G.add_node("lbl", label="popover-anchor", source_file="ui/a.py")
    G.add_node("rat", label="Sheet drag", source_file="ui/b.py", rationale="starts only once the popover is closed")
    G.add_node("src", label="Thing", source_file="ui/popover/thing.py")
    assert [nid for _, nid in _score_nodes(G, ["popover"])] == ["lbl", "rat", "src"]


def test_score_nodes_rationale_does_not_count_toward_term_coverage():
    """Like the source tier, a rationale hit adds recall but must not restore
    the coverage-scaled exact tier: if it counted, `a` would gain roughly three
    quarters of an exact-match bonus over `b`, not a sub-unit nudge."""
    from graphify.serve import _EXACT_MATCH_BONUS
    G = nx.Graph()
    G.add_node("a", label="cache", source_file="x.py", rationale="pinned because of drift")
    G.add_node("b", label="cache", source_file="y.py")
    score = {nid: s for s, nid in _score_nodes(G, ["cache", "pinned"])}
    assert score["a"] > score["b"]
    assert score["a"] - score["b"] < _EXACT_MATCH_BONUS * 0.5


def test_score_nodes_tolerates_list_valued_rationale():
    G = nx.Graph()
    G.add_node("n", label="X", source_file="x.py", rationale=["first reason", "popover second"])
    assert [nid for _, nid in _score_nodes(G, ["popover"])] == ["n"]


def test_node_search_text_includes_rationale_so_trigram_prefilter_stays_complete():
    parts = _node_search_text(
        {"label": "Foo", "source_file": "a.py", "rationale": "Because the Popover opens upward"}, "foo"
    ).split("\x00")
    assert "because the popover opens upward" in parts
    # No rationale: field layout unchanged (the #2467 positions still hold).
    assert len(_node_search_text({"label": "Foo", "source_file": "a.py"}, "foo").split("\x00")) == 5


def test_query_graph_text_seeds_the_node_whose_rationale_answers_a_why_question():
    G = _rationale_graph()
    text = _query_graph_text(
        G, "why is the directions button hidden when the geolocation popover opens",
        mode="bfs", depth=2, token_budget=2000,
    )
    header = text.split("\n\n", 1)[0]
    assert "FAB visibility rule" in header, header


def test_node_arg_accepts_label_node_id_and_id_aliases():
    # get_node/get_neighbors must serve a client that passes the node under any of these keys;
    # a node_id-only call used to raise KeyError('label') instead of resolving.
    assert _node_arg({"label": "Foo()"}) == "Foo()"
    assert _node_arg({"node_id": "Foo()"}) == "Foo()"
    assert _node_arg({"id": "Foo()"}) == "Foo()"
    # label wins when several are present; a non-string is coerced, not fatal
    assert _node_arg({"label": "a", "node_id": "b"}) == "a"
    assert _node_arg({"node_id": 123}) == "123"
    # nothing usable -> empty string, so the caller can answer with guidance
    assert _node_arg({}) == ""
    assert _node_arg({"relation_filter": "calls"}) == ""


def test_dotted_python_symbol_resolves_by_module_path():
    """`pkg.mod.func` / `pkg.mod:func` resolve via the module's file (#4366)."""
    from graphify.serve import _resolve_single_node
    G = nx.Graph()
    G.add_node("cli_main", label="main()", source_file="src/pkg/cli.py", source_location="L26")
    G.add_node("other_main", label="main()", source_file="src/pkg/other.py", source_location="L5")
    G.add_node("engine_scan", label="scan()", source_file="src/pkg/engine/__init__.py", source_location="L9")
    G.add_node("wf", label="scan job", source_file=".github/workflows/scan.yml", source_location="L1")
    for query, expected in [
        ("pkg.cli.main", "cli_main"),
        ("pkg.cli:main", "cli_main"),
        ("pkg.other.main()", "other_main"),
        ("pkg.engine.scan", "engine_scan"),
    ]:
        assert _resolve_single_node(G, query) == (expected, None), query
    nid, err = _resolve_single_node(G, "pkg.missing.main")
    assert nid is None and err


def test_dotted_python_symbol_same_file_tie_is_refused():
    """A function and a same-named method in one module are a tie, not a guess."""
    from graphify.serve import _resolve_single_node
    G = nx.Graph()
    G.add_node("f", label="run()", source_file="pkg/mod.py", source_location="L1")
    G.add_node("m", label=".run()", source_file="pkg/mod.py", source_location="L9")
    nid, err = _resolve_single_node(G, "pkg.mod.run")
    assert nid is None and err.startswith("Ambiguous")


def test_dotted_python_symbol_same_file_tie_is_refused_by_path_endpoint():
    """`path` refuses the same dotted tie `get_node`/`explain` do (#4366)."""
    from graphify.serve import _resolve_path_endpoint
    G = nx.Graph()
    G.add_node("f", label="run()", source_file="pkg/mod.py", source_location="L1")
    G.add_node("m", label=".run()", source_file="pkg/mod.py", source_location="L9")
    nid, _, err = _resolve_path_endpoint(G, "pkg.mod.run")
    assert nid is None and err.startswith("Ambiguous")
# --- parallel-edge preservation (#4500) ---

def _parallel_edge_graph_json(tmp_path):
    """A graph.json like the #4500 reporter's: parallel links stored while the
    serialized flag says multigraph:false."""
    p = tmp_path / "graph.json"
    p.write_text(json.dumps({
        "directed": True, "multigraph": False, "graph": {},
        "nodes": [
            {"id": "src_app_app", "label": "App()"},
            {"id": "src_app_app_applyseed", "label": "applySeed()"},
        ],
        "links": [
            {"source": "src_app_app", "target": "src_app_app_applyseed",
             "relation": "contains", "confidence": "EXTRACTED",
             "source_file": "src/App.tsx", "source_location": "80"},
            {"source": "src_app_app", "target": "src_app_app_applyseed",
             "relation": "calls", "confidence": "EXTRACTED",
             "source_file": "src/App.tsx", "source_location": "163"},
        ],
    }))
    return str(p)


def test_load_graph_repairs_multigraph_false_with_parallel_links(tmp_path):
    G = _load_graph(_parallel_edge_graph_json(tmp_path))
    assert G.is_multigraph()
    # graph_stats reports G.number_of_edges(): the reporter's 134 stored links
    # became 131 loaded edges; here both must survive.
    assert G.number_of_edges() == 2
    got = sorted(
        d.get("relation")
        for u, v, d in G.edges(data=True)
        if (u, v) == ("src_app_app", "src_app_app_applyseed")
    )
    assert got == ["calls", "contains"], got


def test_load_graph_keeps_simple_graph_simple(tmp_path):
    p = tmp_path / "graph.json"
    p.write_text(json.dumps({
        "directed": True, "multigraph": False, "graph": {},
        "nodes": [{"id": "a", "label": "a"}, {"id": "b", "label": "b"}],
        "links": [{"source": "a", "target": "b", "relation": "calls", "confidence": "EXTRACTED"}],
    }))
    G = _load_graph(str(p))
    assert not G.is_multigraph()
    assert G.number_of_edges() == 1


def test_neighbor_lines_shows_every_parallel_relationship(tmp_path):
    G = _load_graph(_parallel_edge_graph_json(tmp_path))
    lines = _neighbor_lines(G, "src_app_app")
    assert len(lines) == 2, lines
    assert any("[contains]" in l and "App.tsx:80" in l for l in lines), lines
    assert any("[calls]" in l and "App.tsx:163" in l for l in lines), lines
    # each relationship keeps its own metadata: no combined/merged edge
    assert len({l for l in lines}) == 2


def test_neighbor_lines_relation_filter_applies_per_edge(tmp_path):
    G = _load_graph(_parallel_edge_graph_json(tmp_path))
    lines = _neighbor_lines(G, "src_app_app", rel_filter="calls")
    assert len(lines) == 1, lines
    assert "[calls]" in lines[0]


def test_subgraph_to_text_renders_every_parallel_edge(tmp_path):
    G = _load_graph(_parallel_edge_graph_json(tmp_path))
    text = _subgraph_to_text(
        G,
        {"src_app_app", "src_app_app_applyseed"},
        [("src_app_app", "src_app_app_applyseed")],
    )
    edge_lines = [l for l in text.splitlines() if l.startswith("EDGE ")]
    assert len(edge_lines) == 2, edge_lines
    assert any("--contains " in l and "App.tsx:80" in l for l in edge_lines), edge_lines
    assert any("--calls " in l and "App.tsx:163" in l for l in edge_lines), edge_lines


def test_query_graph_text_surfaces_parallel_relationships(tmp_path):
    G = _load_graph(_parallel_edge_graph_json(tmp_path))
    text = _query_graph_text(G, "applySeed", token_budget=2000)
    assert "--contains " in text, text
    assert "--calls " in text, text


# --- a tie only by case goes to the exact spelling ---------------------------

def _case_pair_graph() -> nx.Graph:
    # Go keeps `CheckHealth` and `checkHealth` apart (#2779): an exported method
    # and its unexported helper on one type, in one file.
    G = nx.Graph()
    G.add_node("api_server_checkhealth", label=".CheckHealth()",
               source_file="api/server.go", source_location="L9")
    G.add_node("api_server_checkhealth_efb2ee", label=".checkHealth()",
               source_file="api/server.go", source_location="L13")
    G.add_edge("api_server_checkhealth", "api_server_checkhealth_efb2ee", relation="calls")
    return G


@pytest.mark.parametrize("query, expected", [
    ("CheckHealth", "api_server_checkhealth"),
    ("checkHealth", "api_server_checkhealth_efb2ee"),
    (".checkHealth()", "api_server_checkhealth_efb2ee"),
])
def test_a_name_spelled_exactly_wins_a_tie_that_is_only_case(query, expected):
    from graphify.serve import _resolve_single_node

    nid, err = _resolve_single_node(_case_pair_graph(), query)
    assert err is None, err
    assert nid == expected


def test_a_case_tie_neither_spelling_matches_stays_ambiguous():
    from graphify.serve import _resolve_single_node

    nid, err = _resolve_single_node(_case_pair_graph(), "checkhealth")
    assert nid is None
    assert err.startswith("Ambiguous:"), err


def test_an_exact_spelling_does_not_break_a_tie_between_two_files():
    # Same spelling in two files is a real ambiguity: case cannot settle it.
    from graphify.serve import _resolve_single_node

    G = _case_pair_graph()
    G.add_node("web_router_checkhealth", label=".CheckHealth()",
               source_file="web/router.go", source_location="L4")
    nid, err = _resolve_single_node(G, "CheckHealth")
    assert nid is None
    assert err.startswith("Ambiguous:"), err


# --- schema/namespace-qualified labels (#5080) ---

def _qualified_graph() -> nx.Graph:
    """A SQL function behind a schema prefix, plus nodes whose whole label is one query token."""
    G = nx.Graph()
    for i in range(4):
        G.add_node(f"migrations/04{i}_widget_sweep.sql::public.sweep_widget_state()",
                   label="public.sweep_widget_state()", norm_label="public.sweep_widget_state()",
                   source_file=f"migrations/04{i}_widget_sweep.sql", community=0)
    G.add_node("consts_sweep", label="SWEEP", norm_label="sweep", source_file="src/consts.py", community=0)
    G.add_node("consts_widget", label="WIDGET", norm_label="widget", source_file="src/consts.py", community=0)
    G.add_node("types_state", label="State", norm_label="state", source_file="src/types.py", community=0)
    for i in range(6):
        G.add_node(f"noise_{i}", label=f"unrelated_{i}", source_file=f"src/noise{i}.py", community=1)
    return G


def test_qualified_label_beats_a_whole_label_token_collision():
    """`query sweep_widget_state` must seed on `public.sweep_widget_state()` (#5080).

    Every one of `SWEEP`, `WIDGET` and `State` exactly equals a query token while
    the function only prefix/substring-matches them, so without the qualified
    tier the three collisions take the seed slots and the function never gets
    traversed — whereas `explain sweep_widget_state` lists it. The user does not
    type the schema, so the qualifier cannot be part of the match.
    """
    G = _qualified_graph()
    scored = _score_nodes(G, ["sweep_widget_state"])
    target = "migrations/040_widget_sweep.sql::public.sweep_widget_state()"

    assert scored[0][1] == target
    # All four migrations define the same function, so they tie; what matters is
    # that the collisions come after them rather than taking the seed slots.
    assert all(nid.startswith("migrations/") for _s, nid in scored[:4])
    assert scored[4][0] < scored[0][0], "the qualified match must strictly outrank the token collisions"

    text = _query_graph_text(G, "sweep_widget_state", token_budget=4000)
    assert "public.sweep_widget_state()" in text


@pytest.mark.parametrize("question", ["public.sweep_widget_state", "public.sweep_widget_state()"])
def test_typing_the_qualifier_still_works(question):
    """Pinning the qualifier keeps resolving — and lands on the exact tier, not the qualified one."""
    G = _qualified_graph()
    scored = _score_nodes(G, [question])
    assert scored[0][1].startswith("migrations/040_widget_sweep.sql::public.sweep_widget_state()")
    assert _find_node(G, question)


def test_qualified_tier_stays_below_an_exact_label():
    """A label equal to the query always wins over a qualified label ending in it."""
    G = nx.Graph()
    G.add_node("qualified", label="public.sweep()", norm_label="public.sweep()", source_file="m.sql", community=0)
    G.add_node("plain", label="sweep", norm_label="sweep", source_file="s.py", community=0)
    scored = _score_nodes(G, ["sweep"])
    assert scored[0][1] == "plain"


def test_qualified_tier_ignores_a_partial_tail():
    """Only a tail equal to the whole query counts; a longer tail must not."""
    G = nx.Graph()
    G.add_node("long", label="public.sweep_state_machine()", norm_label="public.sweep_state_machine()",
               source_file="m.sql", community=0)
    G.add_node("other", label="sweep", norm_label="sweep", source_file="s.py", community=0)
    by_id = {nid: s for s, nid in _score_nodes(G, ["sweep"])}
    assert by_id["other"] > 0
    assert by_id["long"] < by_id["other"]


def test_qualified_tail_split():
    from graphify.serve import _qualified_tail

    assert _qualified_tail("public.sweep_widget_state()") == (1, "sweep widget state")
    assert _qualified_tail("Index.ClientLive") == (1, "clientlive")
    assert _qualified_tail("fmt.Println") == (1, "println")
    assert _qualified_tail("Widget::sweep") == (1, "sweep")
    # Not names: file extensions, numbers, plain snake_case.
    assert _qualified_tail("lib/foo/bar.py") == (2, "bar")
    assert _qualified_tail("3.14") is None
    assert _qualified_tail("HTTPClient") is None
    assert _qualified_tail("sweep_widget_state") is None
    assert _qualified_tail("") is None


def _make_heritage_graph() -> nx.Graph:
    """Square inherits Base and implements IShape.

    Mirrors what the C#/Java/Python extractors emit: heritage edges with no
    `context`. One TypeScript-style edge carries `context="type"`.
    """
    G = nx.Graph()
    labels = {"square": "Square", "base": "Base", "ishape": "IShape", "helper": "Helper"}
    for nid, label in labels.items():
        G.add_node(nid, label=label, source_file="shapes.py", source_location="L1", community=0)
    G.add_edge("square", "base", relation="inherits", confidence="EXTRACTED")
    G.add_edge("square", "ishape", relation="implements", confidence="EXTRACTED")
    G.add_edge("square", "helper", relation="calls", confidence="EXTRACTED", context="call")
    G.add_edge("base", "helper", relation="imports", confidence="EXTRACTED", context="import")
    return G


def test_context_filter_inheritance_aliases_resolve():
    from graphify.serve import _normalize_context_filters

    assert _normalize_context_filters(["inheritance"]) == ["inherits"]
    assert _normalize_context_filters(["superclass"]) == ["inherits"]
    assert _normalize_context_filters(["implements"]) == ["implements"]
    assert _normalize_context_filters(["interface"]) == ["implements"]


def test_context_filter_reaches_heritage_edges_without_a_context():
    G = _make_heritage_graph()
    filtered = _filter_graph_by_context(G, ["inherits"])
    assert set(filtered.edges()) == {("square", "base")}
    # All nodes survive the filter, as before.
    assert set(filtered.nodes()) == set(G.nodes())


def test_context_filter_implements_is_not_folded_into_inherits():
    G = _make_heritage_graph()
    assert set(_filter_graph_by_context(G, ["implements"]).edges()) == {("square", "ishape")}


def test_context_filter_type_still_means_the_typescript_context():
    G = _make_heritage_graph()
    assert _filter_graph_by_context(G, ["type"]).number_of_edges() == 0
    G.add_edge("square", "base", relation="inherits", confidence="EXTRACTED", context="type")
    assert _filter_graph_by_context(G, ["type"]).number_of_edges() == 1


def test_context_filter_still_ignores_edges_without_a_context():
    G = _make_heritage_graph()
    G.add_edge("helper", "square", relation="uses")
    assert set(_filter_graph_by_context(G, ["call"]).edges()) == {("square", "helper")}


def test_query_graph_text_reports_a_filter_that_matches_no_edge():
    G = _make_heritage_graph()
    text = _query_graph_text(
        G, "Square", mode="bfs", depth=2, token_budget=2000, context_filters=["return_type"]
    )
    assert "Context: return_type (explicit, matched 0 edges)" in text
    assert "1 nodes found" in text


def test_query_graph_text_inheritance_filter_walks_the_hierarchy():
    G = _make_heritage_graph()
    text = _query_graph_text(
        G, "Square", mode="bfs", depth=2, token_budget=2000, context_filters=["inherits"]
    )
    assert "Context: inherits (explicit)" in text
    assert "2 nodes found" in text
    assert "helper" not in text


def _make_two_repo_graph() -> nx.Graph:
    """What `merge-graphs` writes for two repos: a local call, a member call it
    resolved across the repo boundary, and a contract type both repos declare."""
    G = nx.Graph()
    nodes = {
        "web::checkout": ("Checkout", "web", "web/checkout.py"),
        "web::cart": ("Cart", "web", "web/cart.py"),
        "web::order": ("Order", "web", "web/order.py"),
        "pay::charge": ("charge", "pay", "pay/charge.py"),
        "pay::order": ("Order", "pay", "pay/order.py"),
    }
    for nid, (label, repo, source_file) in nodes.items():
        G.add_node(nid, label=label, repo=repo, source_file=source_file, source_location="L1", community=0)
    G.add_edge("web::checkout", "web::cart", relation="calls", confidence="EXTRACTED", context="call")
    G.add_edge(
        "web::checkout", "pay::charge",
        relation="calls", confidence="INFERRED", confidence_score=0.85, context="cross_repo",
    )
    G.add_edge(
        "web::order", "pay::order",
        relation="same_type_as", confidence="INFERRED", confidence_score=0.85, context="cross_repo",
    )
    return G


def test_call_filter_keeps_calls_resolved_across_repos():
    filtered = _filter_graph_by_context(_make_two_repo_graph(), ["call"])
    assert set(filtered.edges()) == {("web::checkout", "web::cart"), ("web::checkout", "pay::charge")}


def test_cross_repo_filter_still_matches_by_context():
    filtered = _filter_graph_by_context(_make_two_repo_graph(), ["cross_repo"])
    assert set(filtered.edges()) == {("web::checkout", "pay::charge"), ("web::order", "pay::order")}


def test_who_calls_question_reaches_a_caller_in_another_repo():
    text = _query_graph_text(_make_two_repo_graph(), "who calls charge", mode="bfs", depth=1, token_budget=2000)
    assert "Context: call (heuristic)" in text
    assert "Checkout" in text


def test_int_arg_and_shortest_path_handle_null_arguments():
    assert _int_arg({"depth": None}, "depth", 3, min_val=1, max_val=6) == 3
    assert _int_arg({}, "depth", 3, min_val=1, max_val=6) == 3
    assert _int_arg({"depth": 0}, "depth", 3, min_val=1, max_val=6) == 1
    assert _int_arg({"depth": 99}, "depth", 3, min_val=1, max_val=6) == 6

    out = _shortest_path_text(
        _make_graph(),
        {"source": "extract", "target": "build", "max_hops": None, "undirected": None},
    )
    assert "extract" in out and "build" in out
def test_strip_diacritics_ascii_fast_path_and_unicode_folding():
    assert _strip_diacritics("") == ""
    assert _strip_diacritics("hello_world_123") == "hello_world_123"
    assert _strip_diacritics(None) == ""
    assert _strip_diacritics(123) == "123"
    assert _strip_diacritics("café naïve résumé") == "cafe naive resume"


def test_shortest_path_handles_mixed_int_and_str_node_ids():
    """Mixed int/str node IDs must not raise TypeError in _path_search_graph."""
    G = nx.DiGraph()
    G.add_node(1, label="alpha", source_file="a.py")
    G.add_node("n2", label="beta", source_file="b.py")
    G.add_node(3, label="gamma", source_file="c.py")
    G.add_edge(1, "n2", relation="calls", confidence="EXTRACTED")
    G.add_edge("n2", 3, relation="contains", confidence="EXTRACTED")

    directed_out = _shortest_path_text(G, {"source": "alpha", "target": "gamma"})
    assert "alpha" in directed_out and "gamma" in directed_out

    # Reverse `contains` hop also works in directed mode: gamma -> n2
    rev_out = _shortest_path_text(G, {"source": "gamma", "target": "beta"})
    assert "gamma" in rev_out and "beta" in rev_out

    undirected_out = _shortest_path_text(G, {"source": "gamma", "target": "alpha", "undirected": True})
    assert "gamma" in undirected_out and "alpha" in undirected_out
def test_import_cycles_text_reports_cycles_and_respects_bounds():
    G = nx.DiGraph()
    G.add_node("a", label="a.py", source_file="a.py")
    G.add_node("b", label="b.py", source_file="b.py")
    G.add_node("c", label="c.py", source_file="c.py")
    G.add_edge("a", "b", relation="imports_from", source_file="a.py")
    G.add_edge("b", "a", relation="imports_from", source_file="b.py")
    G.add_edge("b", "c", relation="imports_from", source_file="b.py")
    G.add_edge("c", "a", relation="imports_from", source_file="c.py")

    out = _import_cycles_text(G, {"max_cycle_length": 5, "top_n": 10})
    assert "Import cycles (2 found):" in out
    assert "a.py -> b.py -> a.py (length 2)" in out
    assert "a.py -> b.py -> c.py -> a.py (length 3)" in out

    bounded = _import_cycles_text(G, {"max_cycle_length": 2, "top_n": 10})
    assert "Import cycles (1 found):" in bounded
    assert "length 3" not in bounded

    null_args = _import_cycles_text(G, {"max_cycle_length": None, "top_n": None})
    assert "Import cycles (2 found):" in null_args

    zero_top = _import_cycles_text(G, {"top_n": 0})
    assert zero_top == "No circular import dependencies detected."

    acyclic = nx.DiGraph()
    acyclic.add_node("a", label="a.py", source_file="a.py")
    acyclic.add_node("b", label="b.py", source_file="b.py")
    acyclic.add_edge("a", "b", relation="imports_from", source_file="a.py")
    assert _import_cycles_text(acyclic, {}) == "No circular import dependencies detected."


def test_query_graph_and_induced_edges_handle_mixed_int_and_str_node_ids():
    from graphify.serve import _complete_induced_edges, _query_graph_text

    G = nx.DiGraph()
    G.add_node(1, label="alpha", file_type="code", source_file="a.py")
    G.add_node("2", label="beta", file_type="code", source_file="b.py")
    G.add_edge(1, "2", relation="calls", confidence="EXTRACTED")
    G.add_edge("2", 1, relation="calls", confidence="EXTRACTED")

    bfs_out = _query_graph_text(G, "alpha", mode="bfs", depth=2)
    dfs_out = _query_graph_text(G, "alpha", mode="dfs", depth=2)
    assert "beta" in bfs_out
    assert "beta" in dfs_out

    edges_seen: list[tuple] = []
    _complete_induced_edges(G, {1, "2"}, edges_seen)
    assert set(edges_seen) == {(1, "2"), ("2", 1)}


def test_shortest_path_handles_null_empty_and_non_string_labels():
    from graphify.serve import _shortest_path_text

    G = nx.DiGraph()
    G.add_node(1, label=None, file_type="code", source_file="a.py")
    G.add_node("2", label=0, file_type="code", source_file="b.py")
    G.add_node("3", label="", file_type="code", source_file="c.py")
    G.add_edge(1, "2", relation=None, confidence=None)
    G.add_edge("2", "3", relation="calls", confidence="EXTRACTED")

    out = _shortest_path_text(G, {"source": "1", "target": "3"})
    assert "Shortest path (2 hops):" in out
    assert "1 --related--> 0 --calls [EXTRACTED]--> 3" in out


def test_import_cycles_rejects_malformed_and_bool_values():
    from graphify.serve import _import_cycles_text

    G = nx.DiGraph()
    G.add_node("a", label="a.py", source_file="a.py")
    G.add_node("b", label="b.py", source_file="b.py")
    G.add_edge("a", "b", relation="imports_from", source_file="a.py")
    G.add_edge("b", "a", relation="imports_from", source_file="b.py")

    assert _import_cycles_text(G, {"max_cycle_length": "bad"}) == "error: max_cycle_length must be an integer"
    assert _import_cycles_text(G, {"top_n": True}) == "error: top_n must be an integer"
    assert _import_cycles_text(G, {"max_cycle_length": float("inf")}) == "error: max_cycle_length must be an integer"

    out = _import_cycles_text(G, {"max_cycle_length": "3", "top_n": "5"})
    assert "Import cycles (1 found):" in out
    assert "a.py -> b.py -> a.py (length 2)" in out


def test_query_graph_text_rejects_non_string_question():
    G = nx.DiGraph()
    G.add_node("a", label="foo", file_type="code", source_file="a.py")

    assert _query_graph_text(G, None) == "error: question must be a string"  # type: ignore[arg-type]
    assert _query_graph_text(G, 123) == "error: question must be a string"  # type: ignore[arg-type]
    assert _query_graph_text(G, "") == "No matching nodes found."
