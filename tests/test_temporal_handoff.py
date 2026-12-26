"""Temporal questions get a session-memory hand-off note; structural ones never do.

The graph is deterministic AST structure and stores no session history, so
"why was this added" / "what changed last week" questions cannot be answered
from it. The MCP `query_graph` tool and `graphify query` append a one-line
capability note on those questions, including the no-match path, without
changing `_query_graph_text`'s result or the CLI exit codes that depend on it.
GRAPH_REPORT.md carries a one-line pairing footer.
"""
import json
from pathlib import Path

import networkx as nx

import graphify.__main__ as mainmod
from graphify.cli import EXIT_NOT_FOUND
from graphify.serve import (
    _QUERY_NO_MATCH,
    _TEMPORAL_HANDOFF_NOTE,
    _query_graph_text,
    _temporal_handoff_note,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _make_graph() -> nx.Graph:
    G = nx.Graph()
    G.add_node("n1", label="extract", source_file="extract.py", source_location="L10", community=0)
    G.add_node("n2", label="cluster", source_file="cluster.py", source_location="L5", community=0)
    G.add_edge("n1", "n2", relation="calls", confidence="INFERRED", context="call")
    return G


def _write_graph(tmp_path) -> Path:
    path = tmp_path / "graph.json"
    path.write_text(json.dumps({
        "directed": False, "multigraph": False, "graph": {},
        "nodes": [
            {"id": "n1", "label": "extract", "source_file": "extract.py", "source_location": "L10"},
            {"id": "n2", "label": "cluster", "source_file": "cluster.py", "source_location": "L5"},
        ],
        "links": [{"source": "n1", "target": "n2", "relation": "calls", "confidence": "EXTRACTED"}],
    }))
    return path


def _run_query(monkeypatch, capsys, question, graph):
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(mainmod.sys, "argv", ["graphify", "query", question, "--graph", str(graph)])
    code = None
    try:
        mainmod.main()
    except SystemExit as exc:
        code = exc.code
    return code, capsys.readouterr().out


def test_note_fires_on_temporal_questions():
    for q in [
        "why was this retry added",
        "what changed last week in the auth flow",
        "who added extract",
        "when was cluster introduced",
        "what did we decide about caching",
        "history of the extract module",
    ]:
        assert _temporal_handoff_note(q) == _TEMPORAL_HANDOFF_NOTE, q


def test_note_silent_on_structural_questions():
    for q in [
        "how does extract relate to cluster",
        "where is cluster defined",
        "what does extract do",
        "show the auth flow",
        "explain the architecture",
        "what connects extract to cluster",
    ]:
        assert _temporal_handoff_note(q) == "", q


def test_note_is_case_insensitive():
    assert _temporal_handoff_note("WHY WAS this added") == _TEMPORAL_HANDOFF_NOTE


def test_query_text_itself_stays_free_of_the_note():
    G = _make_graph()
    assert _TEMPORAL_HANDOFF_NOTE not in _query_graph_text(G, "why was extract added")
    assert _query_graph_text(G, "why was the zzzznonexistent thing decided") == _QUERY_NO_MATCH


def test_cli_appends_note_for_temporal_question(monkeypatch, capsys, tmp_path):
    code, out = _run_query(monkeypatch, capsys, "why was extract added", _write_graph(tmp_path))
    assert code in (None, 0)
    assert "extract" in out
    assert out.rstrip().endswith(_TEMPORAL_HANDOFF_NOTE.strip())


def test_cli_no_note_for_structural_question(monkeypatch, capsys, tmp_path):
    _, out = _run_query(monkeypatch, capsys, "how does extract relate to cluster", _write_graph(tmp_path))
    assert _TEMPORAL_HANDOFF_NOTE.strip() not in out


def test_cli_no_match_keeps_exit_code_and_carries_note(monkeypatch, capsys, tmp_path):
    code, out = _run_query(monkeypatch, capsys, "why was the zzzznonexistent thing decided", _write_graph(tmp_path))
    assert code == EXIT_NOT_FOUND
    assert _QUERY_NO_MATCH in out
    assert out.rstrip().endswith(_TEMPORAL_HANDOFF_NOTE.strip())


def test_cli_no_match_structural_has_no_note(monkeypatch, capsys, tmp_path):
    code, out = _run_query(monkeypatch, capsys, "zzzznonexistent", _write_graph(tmp_path))
    assert code == EXIT_NOT_FOUND
    assert _TEMPORAL_HANDOFF_NOTE.strip() not in out


def _fixture_report() -> str:
    from graphify.analyze import god_nodes, surprising_connections
    from graphify.build import build_from_json
    from graphify.cluster import cluster, score_all
    from graphify.report import generate

    extraction = json.loads((FIXTURES / "extraction.json").read_text())
    G = build_from_json(extraction)
    communities = cluster(G)
    return generate(
        G, communities, score_all(G, communities),
        {cid: f"Community {cid}" for cid in communities},
        god_nodes(G), surprising_connections(G),
        {"total_files": 4, "total_words": 62400, "needs_graph": True, "warning": None},
        {"input": extraction["input_tokens"], "output": extraction["output_tokens"]},
        "./project",
    )


def test_report_carries_pairing_footer():
    report = _fixture_report()
    assert "session memory layer" in report
    assert report.rstrip().endswith("sessions._")
