import json
from pathlib import Path
from graphify.build import build_from_json
from graphify.cluster import cluster, score_all
from graphify.analyze import god_nodes, surprising_connections
from graphify.report import generate

FIXTURES = Path(__file__).parent / "fixtures"

def make_inputs():
    extraction = json.loads((FIXTURES / "extraction.json").read_text())
    G = build_from_json(extraction)
    communities = cluster(G)
    cohesion = score_all(G, communities)
    labels = {cid: f"Community {cid}" for cid in communities}
    gods = god_nodes(G)
    surprises = surprising_connections(G)
    detection = {"total_files": 4, "total_words": 62400, "needs_graph": True, "warning": None}
    tokens = {"input": extraction["input_tokens"], "output": extraction["output_tokens"]}
    return G, communities, cohesion, labels, gods, surprises, detection, tokens

def test_report_contains_header():
    G, communities, cohesion, labels, gods, surprises, detection, tokens = make_inputs()
    report = generate(G, communities, cohesion, labels, gods, surprises, detection, tokens, "./project")
    assert "# Graph Report" in report

def test_report_contains_corpus_check():
    G, communities, cohesion, labels, gods, surprises, detection, tokens = make_inputs()
    report = generate(G, communities, cohesion, labels, gods, surprises, detection, tokens, "./project")
    assert "## Corpus Check" in report


def test_report_surfaces_unclassified_files():
    """#3511: detect() already tracks files it saw but could not classify
    (no supported extension), but nothing surfaced them -- a corpus that is
    mostly an unsupported language got the same "well covered" verdict as
    one that was actually extracted."""
    G, communities, cohesion, labels, gods, surprises, detection, tokens = make_inputs()
    detection = {
        **detection,
        "unclassified": ["Main.lean", "Util.lean", "a.toml", "b.toml", "c.toml", "readme"],
    }
    report = generate(G, communities, cohesion, labels, gods, surprises, detection, tokens, "./project")
    assert "Unclassified: 6 file(s)" in report
    assert ".lean 2" in report
    assert ".toml 3" in report


def test_report_omits_unclassified_line_when_none():
    """Backward compatible: no unclassified files, no new line."""
    G, communities, cohesion, labels, gods, surprises, detection, tokens = make_inputs()
    report = generate(G, communities, cohesion, labels, gods, surprises, detection, tokens, "./project")
    assert "Unclassified:" not in report


def test_report_surfaces_the_unclassified_warning_next_to_the_count():
    """#2942: a bare count reads as routine even when it is most of the
    corpus. When detect() decided the share was large enough to warn about,
    the report must say so right in the Corpus Check section, not bury it."""
    G, communities, cohesion, labels, gods, surprises, detection, tokens = make_inputs()
    detection = {
        **detection,
        "unclassified": ["a.xml", "b.xml", "c.xml"],
        "unclassified_warning": (
            "3 of 4 files seen (75%) have no supported extractor and are "
            "missing from this graph entirely."
        ),
    }
    report = generate(G, communities, cohesion, labels, gods, surprises, detection, tokens, "./project")
    assert "WARNING: 3 of 4 files seen (75%)" in report


def test_report_omits_the_unclassified_warning_when_detect_did_not_set_one():
    """Backward compatible: detect() decided the share was routine (or the
    key is simply absent, matching old cached detection dicts), no new line."""
    G, communities, cohesion, labels, gods, surprises, detection, tokens = make_inputs()
    detection = {**detection, "unclassified": ["a.toml"]}
    report = generate(G, communities, cohesion, labels, gods, surprises, detection, tokens, "./project")
    assert "WARNING:" not in report

def test_report_contains_god_nodes():
    G, communities, cohesion, labels, gods, surprises, detection, tokens = make_inputs()
    report = generate(G, communities, cohesion, labels, gods, surprises, detection, tokens, "./project")
    assert "## God Nodes" in report

def test_report_contains_surprising_connections():
    G, communities, cohesion, labels, gods, surprises, detection, tokens = make_inputs()
    report = generate(G, communities, cohesion, labels, gods, surprises, detection, tokens, "./project")
    assert "## Surprising Connections" in report

def test_report_contains_communities():
    G, communities, cohesion, labels, gods, surprises, detection, tokens = make_inputs()
    report = generate(G, communities, cohesion, labels, gods, surprises, detection, tokens, "./project")
    assert "## Communities" in report

def test_report_contains_ambiguous_section():
    G, communities, cohesion, labels, gods, surprises, detection, tokens = make_inputs()
    report = generate(G, communities, cohesion, labels, gods, surprises, detection, tokens, "./project")
    assert "## Ambiguous Edges" in report

def test_report_shows_token_cost():
    G, communities, cohesion, labels, gods, surprises, detection, tokens = make_inputs()
    report = generate(G, communities, cohesion, labels, gods, surprises, detection, tokens, "./project")
    assert "Token cost" in report
    assert "1,200" in report

def test_report_shows_raw_cohesion_scores():
    G, communities, cohesion, labels, gods, surprises, detection, tokens = make_inputs()
    report = generate(G, communities, cohesion, labels, gods, surprises, detection, tokens, "./project", min_community_size=1)
    assert "Cohesion:" in report
    assert "✓" not in report
    assert "⚠" not in report


def test_report_header_does_not_embed_host_absolute_path():
    """#2628 / #2598: the header must not bake the generator host absolute path
    into GRAPH_REPORT.md — it labels with the project directory basename so the
    same graph produces the same bytes on any machine."""
    G, communities, cohesion, labels, gods, surprises, detection, tokens = make_inputs()
    report = generate(G, communities, cohesion, labels, gods, surprises, detection,
                      tokens, "/Users/mike/dev/apps/secretproj")
    header = report.splitlines()[0]
    assert "/Users/mike" not in header
    assert "secretproj" in header


def test_portable_root_label():
    from graphify.report import _portable_root_label
    # Absolute paths collapse to the basename on both POSIX and Windows.
    assert _portable_root_label("/Users/mike/dev/apps/proj") == "proj"
    assert _portable_root_label(r"C:\Users\mike\dev\proj") == "proj"
    # A trailing slash still yields the directory name, not an empty label.
    assert _portable_root_label("/Users/mike/dev/proj/") == "proj"
    # Relative names pass through unchanged.
    assert _portable_root_label("./project") == "project"
    assert _portable_root_label("project") == "project"


# --- work-memory lessons section ----------------------------------------------

def test_report_work_memory_section_present_with_overlay_and_dead_ends():
    """When a work-memory overlay (preferred sources) and query-scoped dead-ends
    are supplied, the report grows a `## Work-memory lessons` section listing the
    preferred sources and, separately, the dead-ends as question -> nodes."""
    G, communities, cohesion, labels, gods, surprises, detection, tokens = make_inputs()
    learning = {
        "overlay": {
            "auth_login": {"status": "preferred", "uses": 3, "score": 2.4,
                           "label": "login()", "stale": False},
            "redis": {"status": "tentative", "uses": 1, "score": 0.5,
                      "label": "RedisClient", "stale": False},
        },
        "dead_ends": [
            {"question": "does it use websockets?", "nodes": ["WSServer"], "date": "2026-05-01"},
        ],
    }
    report = generate(G, communities, cohesion, labels, gods, surprises, detection,
                      tokens, "./project", learning=learning)
    assert "## Work-memory lessons" in report
    assert "**Preferred sources**" in report
    assert "`login()`" in report
    # Tentative is not listed in the report's preferred block.
    assert "RedisClient" not in report
    # Dead-ends are query-scoped: question -> nodes, NOT a node-level status.
    assert "**Known dead ends**" in report
    assert "does it use websockets?" in report
    assert "`WSServer`" in report


def test_report_work_memory_section_absent_without_overlay():
    """No learning input => no section; report identical to pre-feature."""
    G, communities, cohesion, labels, gods, surprises, detection, tokens = make_inputs()
    before = generate(G, communities, cohesion, labels, gods, surprises, detection,
                      tokens, "./project")
    assert "## Work-memory lessons" not in before
    # Explicit empty learning also omits the section.
    empty = generate(G, communities, cohesion, labels, gods, surprises, detection,
                     tokens, "./project", learning={"overlay": {}, "dead_ends": []})
    assert "## Work-memory lessons" not in empty
    assert before == empty


def test_import_cycles_section_present_for_code_corpus():
    # #1657: the fixture is a code corpus, so the Import Cycles section shows.
    G, communities, cohesion, labels, gods, surprises, detection, tokens = make_inputs()
    report = generate(G, communities, cohesion, labels, gods, surprises, detection, tokens, "./project")
    assert "## Import Cycles" in report


def test_import_cycles_section_absent_for_documents_only_corpus():
    # #1657: a documents-only corpus has no imports; the section is pure noise
    # ("None detected") and must be suppressed.
    extraction = {
        "nodes": [
            {"id": "d1", "label": "intro.md", "file_type": "document"},
            {"id": "d2", "label": "guide.md", "file_type": "document"},
        ],
        "edges": [{"source": "d1", "target": "d2", "relation": "references"}],
        "input_tokens": 0, "output_tokens": 0,
    }
    G = build_from_json(extraction)
    communities = cluster(G)
    cohesion = score_all(G, communities)
    labels = {cid: f"Community {cid}" for cid in communities}
    gods = god_nodes(G)
    surprises = surprising_connections(G)
    detection = {"total_files": 2, "total_words": 100, "needs_graph": True, "warning": None}
    tokens = {"input": 0, "output": 0}
    report = generate(G, communities, cohesion, labels, gods, surprises, detection, tokens, "./project")
    assert "## Import Cycles" not in report


def test_report_hubs_are_plain_text_by_default():
    # #1712: without --obsidian the _COMMUNITY_*.md notes don't exist, so wikilinks
    # would dangle (and pollute an Obsidian vault's graph view). Default to plain text.
    G, communities, cohesion, labels, gods, surprises, detection, tokens = make_inputs()
    labels = {cid: f"Widget {cid}" for cid in communities}
    report = generate(G, communities, cohesion, labels, gods, surprises, detection, tokens, "./project", min_community_size=1)
    assert "## Community Hubs (Navigation)" in report
    assert "[[_COMMUNITY_" not in report, "must not emit dangling Obsidian wikilinks by default (#1712)"
    assert any(f"- Widget {cid}" in report for cid in communities)


def test_report_hubs_use_wikilinks_when_obsidian():
    # The opt-in path keeps the vault-navigable wikilink form.
    G, communities, cohesion, labels, gods, surprises, detection, tokens = make_inputs()
    labels = {cid: f"Widget {cid}" for cid in communities}
    report = generate(G, communities, cohesion, labels, gods, surprises, detection, tokens, "./project", min_community_size=1, obsidian=True)
    assert "[[_COMMUNITY_" in report


def test_report_hub_wikilink_matches_the_exported_filename_stem():
    # The wikilink target must be exactly what export._obsidian_safe_stem
    # would name the real _COMMUNITY_*.md note for the same label, or the
    # link dangles once --obsidian actually writes the vault. A hub label
    # that happens to look like a source file (a plausible fallback name,
    # since communities can be named after their highest-degree member)
    # used to keep its ".qmd" suffix here while the export dropped it.
    from graphify.export import _obsidian_safe_stem
    G, communities, cohesion, labels, gods, surprises, detection, tokens = make_inputs()
    cid = next(iter(communities))
    labels = dict(labels)
    labels[cid] = "report.qmd"
    report = generate(G, communities, cohesion, labels, gods, surprises, detection, tokens, "./project", min_community_size=1, obsidian=True)
    expected = _obsidian_safe_stem("report.qmd")
    assert expected == "report"
    assert f"[[_COMMUNITY_{expected}|report.qmd]]" in report
    assert "[[_COMMUNITY_report.qmd|" not in report


def test_report_hub_wikilink_falls_back_to_unnamed_for_punctuation_only_label():
    # export._obsidian_safe_stem refuses to name a note after a label with no
    # word characters at all, falling back to "unnamed" instead of writing a
    # filename like "@.md". The wikilink must point at that same fallback.
    from graphify.export import _obsidian_safe_stem
    G, communities, cohesion, labels, gods, surprises, detection, tokens = make_inputs()
    cid = next(iter(communities))
    labels = dict(labels)
    labels[cid] = "@@@"
    report = generate(G, communities, cohesion, labels, gods, surprises, detection, tokens, "./project", min_community_size=1, obsidian=True)
    assert _obsidian_safe_stem("@@@") == "unnamed"
    assert "[[_COMMUNITY_unnamed|@@@]]" in report


def test_load_report_token_cost_reads_ledger_totals(tmp_path):
    """#5154: the report must show cost.json totals, not a hard-coded zero."""
    from graphify.report import load_report_token_cost, generate
    out = tmp_path / "graphify-out"
    out.mkdir()
    (out / "cost.json").write_text(
        '{"runs": [], "total_input_tokens": 136750, "total_output_tokens": 4200}\n',
        encoding="utf-8",
    )
    tokens = load_report_token_cost(out)
    assert tokens == {"input": 136750, "output": 4200}

    G, communities, cohesion, labels, gods, surprises, detection, _ = make_inputs()
    report = generate(G, communities, cohesion, labels, gods, surprises, detection, tokens, "./project")
    assert "Token cost: 136,750 input · 4,200 output" in report


def test_load_report_token_cost_missing_or_malformed_is_zero(tmp_path):
    from graphify.report import load_report_token_cost
    out = tmp_path / "graphify-out"
    out.mkdir()
    assert load_report_token_cost(out) == {"input": 0, "output": 0}
    (out / "cost.json").write_text("{not json", encoding="utf-8")
    assert load_report_token_cost(out) == {"input": 0, "output": 0}
    (out / "cost.json").write_text("[]", encoding="utf-8")
    assert load_report_token_cost(out) == {"input": 0, "output": 0}
    (out / "cost.json").write_text(
        '{"total_input_tokens": "136750", "total_output_tokens": 1}',
        encoding="utf-8",
    )
    assert load_report_token_cost(out) == {"input": 0, "output": 0}


def test_watch_rebuild_passes_cost_json_totals_to_the_report():
    """#5154: graphify update used to hard-code {0, 0} at the generate() call."""
    from pathlib import Path as _P
    source = _P("graphify/watch.py").read_text(encoding="utf-8")
    assert '{"input": 0, "output": 0}' not in source
    assert "load_report_token_cost" in source


def test_report_handles_null_and_non_numeric_confidence_scores():
    G, communities, cohesion, labels, _, _, detection, tokens = make_inputs()
    # Replace all INFERRED edge scores with invalid values so each falls back to 0.5.
    invalid_values = [None, True, float("nan"), float("inf"), 10**400]
    idx = 0
    for _, _, d in G.edges(data=True):
        if d.get("confidence") == "INFERRED":
            d["confidence_score"] = invalid_values[idx % len(invalid_values)]
            idx += 1
    G.graph["hyperedges"] = [
        {"id": "h1", "label": "Group", "nodes": ["a"], "confidence": "INFERRED", "confidence_score": None},
        {"id": "h2", "label": "Overflow", "nodes": ["a"], "confidence": "INFERRED", "confidence_score": 10**400},
    ]
    surprises = [
        {
            "source": "a",
            "target": "b",
            "relation": "calls",
            "confidence": "INFERRED",
            "confidence_score": "bad",
            "source_files": ["a.py", "b.py"],
            "note": "",
        },
        {
            "source": "b",
            "target": "c",
            "relation": "calls",
            "confidence": "EXTRACTED",
            "confidence_score": 10**400,
            "source_files": ["b.py", "c.py"],
            "note": "",
        },
    ]
    out = generate(G, communities, cohesion, labels, [], surprises, detection, tokens, "./project")
    assert "## Summary" in out
    assert "avg confidence: 0.5" in out
    assert "**Group**" in out
    assert "**Overflow**" in out
    assert "[INFERRED]" in out
    assert "[EXTRACTED]" in out


def test_report_handles_missing_or_null_corpus_stats():
    import networkx as nx

    G = nx.Graph()
    G.add_edge("a", "b", relation="calls", confidence="EXTRACTED", confidence_score=1.0)
    communities = {0: ["a", "b"]}
    cohesion = {0: 1.0}
    labels = {0: "Core"}
    tokens = {"input": 0, "output": 0}

    out_empty = generate(G, communities, cohesion, labels, [], [], {}, tokens, "./project")
    assert "- 0 files · ~0 words" in out_empty

    out_null = generate(
        G,
        communities,
        cohesion,
        labels,
        [],
        [],
        {"total_files": None, "total_words": None},
        tokens,
        "./project",
    )
    assert "- 0 files · ~0 words" in out_null


def test_report_handles_null_and_non_string_hyperedge_fields():
    import networkx as nx

    G = nx.Graph()
    G.add_edge("a", "b", relation="calls", confidence="EXTRACTED", confidence_score=1.0)
    G.graph["hyperedges"] = [
        {"id": "h1", "label": None, "nodes": None, "confidence": None},
        {"id": "h2", "label": 0, "nodes": [1, "b"], "confidence": "INFERRED"},
        {"id": 0, "label": None, "nodes": ["a"], "confidence": "INFERRED"},
    ]
    out = generate(
        G,
        {0: ["a", "b"]},
        {0: 1.0},
        {0: "Core"},
        [],
        [],
        {"total_files": 1, "total_words": 10},
        {"input": 0, "output": 0},
        "./project",
    )
    assert "- **h1** —  [INFERRED]" in out
    assert "- **0** — 1, b [INFERRED]" in out
    assert "- **0** — a [INFERRED]" in out


def test_report_handles_null_and_short_surprise_source_files():
    import networkx as nx

    G = nx.Graph()
    G.add_edge("a", "b", relation="calls", confidence="EXTRACTED", confidence_score=1.0)
    surprises = [
        {
            "source": 0,
            "target": "b",
            "relation": None,
            "confidence": None,
            "source_files": None,
            "note": None,
        },
        {
            "source": "a",
            "target": "b",
            "relation": "calls",
            "confidence": "EXTRACTED",
            "source_files": ["only_one.py"],
            "note": "",
        },
    ]
    out = generate(
        G,
        {0: ["a", "b"]},
        {0: 1.0},
        {0: "Core"},
        [],
        surprises,
        {"total_files": 1, "total_words": 10},
        {"input": 0, "output": 0},
        "./project",
    )
    assert "- `0` --related_to--> `b`  [EXTRACTED]" in out
    assert "  only_one.py → " in out


def test_generate_handles_none_metadata_dicts():
    import networkx as nx

    G = nx.Graph()
    for nid in ("a", "b", "c"):
        G.add_node(nid, label=nid, file_type="code", source_file=f"{nid}.py")
    G.add_edge("a", "b", relation="calls", confidence="EXTRACTED", confidence_score=1.0)

    out = generate(
        G,
        {0: ["a", "b", "c"]},
        None,
        None,
        [],
        [],
        None,
        None,
        "./project",
    )
    assert '### Community 0 - "Community 0"' in out
    assert "Cohesion: 0.00" in out
    assert "- Token cost: 0 input · 0 output" in out

    out_null_values = generate(
        G,
        None,
        {0: None},
        None,
        [],
        [],
        {"total_files": None, "total_words": None},
        {"input": None, "output": None},
        "./project",
    )
    assert "- 0 files · ~0 words" in out_null_values
    assert "- Token cost: 0 input · 0 output" in out_null_values
