from __future__ import annotations

import json

import networkx as nx
import pytest
from networkx.readwrite import json_graph

import graphify.__main__ as mainmod


def _write_graph(tmp_path):
    graph = nx.DiGraph()
    graph.add_node("target", label="Foo", source_file="pkg/foo.py", source_location="L1")
    graph.add_node("caller", label="X()", source_file="app.py", source_location="L4")
    graph.add_node("barrel", label="__init__.py", source_file="pkg/__init__.py", source_location=None)
    graph.add_node("consumer", label="app.py", source_file="app.py", source_location=None)
    graph.add_edge("caller", "target", relation="calls", context="call", confidence="EXTRACTED")
    graph.add_edge("barrel", "target", relation="re_exports", context="export", confidence="EXTRACTED")
    graph.add_edge("consumer", "target", relation="imports", context="import", confidence="EXTRACTED")
    graph_path = tmp_path / "graph.json"
    graph_path.write_text(json.dumps(json_graph.node_link_data(graph, edges="links")), encoding="utf-8")
    return graph_path


def test_affected_cli_reverse_traverses_impact_edges(monkeypatch, tmp_path, capsys):
    graph_path = _write_graph(tmp_path)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(
        mainmod.sys,
        "argv",
        ["graphify", "affected", "Foo", "--graph", str(graph_path)],
    )

    mainmod.main()

    out = capsys.readouterr().out
    assert "Affected nodes for Foo" in out
    assert "X()" in out
    assert "calls" in out
    assert "__init__.py" in out
    assert "re_exports" in out
    assert "app.py" in out
    assert "imports" in out


@pytest.fixture()
def affected_test_graph(tmp_path):
    graph = nx.MultiDiGraph()
    graph.add_node("target", label="Foo", source_file="pkg/foo.ts")
    graph.add_node("test_foo", label="Foo", source_file="pkg/foo.test.ts")
    graph.add_node("test_caller", label="testCaller", source_file=r"C:\work\TeStS\bridge.ts")
    graph.add_node("test_indirect", label="viaTestOnly", source_file="pkg/indirect.ts")
    graph.add_node("caller", label="prodCaller", source_file="pkg/contest.ts")
    graph.add_node("callee", label="prodCallee", source_file="pkg/callee.ts")
    graph.add_edge("test_foo", "target", relation="calls")
    graph.add_edge("test_caller", "target", relation="calls")
    graph.add_edge("test_indirect", "test_caller", relation="calls")
    graph.add_edge("caller", "target", relation="references")
    graph.add_edge("caller", "target", relation="calls", source_location="L10")
    graph.add_edge("target", "callee", relation="calls")
    graph_path = tmp_path / "graph.json"
    graph_path.write_text(json.dumps(json_graph.node_link_data(graph, edges="links")), encoding="utf-8")
    return graph_path


def test_affected_cli_no_tests_filters_seed_and_reverse_walk(monkeypatch, capsys, affected_test_graph):
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    args = ["graphify", "affected", "target", "--relation", "calls", "--graph", str(affected_test_graph)]
    monkeypatch.setattr(mainmod.sys, "argv", args)

    mainmod.main()

    default = capsys.readouterr().out
    assert "- testCaller [calls]" in default
    assert "- viaTestOnly [calls]" in default

    # The test node also named Foo must not compete with the production seed.
    args[2] = "Foo"
    args.append("--no-tests")
    mainmod.main()

    assert capsys.readouterr().out.splitlines() == [
        "Affected nodes for Foo",
        "Relations: calls",
        "Depth: 2",
        "- prodCaller [calls] pkg/contest.ts:L10",
    ]


@pytest.mark.parametrize("target", ["test_foo", "pkg/foo.test.ts"])
def test_affected_cli_no_tests_excludes_explicit_test_targets(monkeypatch, capsys, affected_test_graph, target):
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(
        mainmod.sys,
        "argv",
        ["graphify", "affected", target, "--graph", str(affected_test_graph), "--no-tests"],
    )

    with pytest.raises(SystemExit) as exc:
        mainmod.main()

    assert exc.value.code == 4
    assert capsys.readouterr().err.strip() == f"No unique node match for {target}"


def test_affected_cli_relation_filter_limits_reverse_traversal(monkeypatch, tmp_path, capsys):
    graph_path = _write_graph(tmp_path)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(
        mainmod.sys,
        "argv",
        ["graphify", "affected", "Foo", "--relation", "calls", "--graph", str(graph_path)],
    )

    mainmod.main()

    out = capsys.readouterr().out
    assert "Relations: calls" in out
    assert "X()" in out
    assert "__init__.py" not in out


def test_affected_cli_forces_directed_on_undirected_graph(monkeypatch, tmp_path, capsys):
    """A graph persisted with directed=false must still recover caller->callee
    direction (#1174): affected on the callee returns the caller, not the callee
    or nothing. Without forcing directed=True, node_link_graph builds an
    undirected Graph, predecessors() collapses, and the reverse traversal breaks.
    """
    graph = nx.DiGraph()
    graph.add_node("A", label="caller_fn", source_file="a.py", source_location="L1")
    graph.add_node("B", label="callee_fn", source_file="b.py", source_location="L2")
    graph.add_edge("A", "B", relation="calls", context="call", confidence="EXTRACTED")

    data = json_graph.node_link_data(graph, edges="links")
    # Persist as undirected on disk to reproduce the bug condition.
    data["directed"] = False
    graph_path = tmp_path / "graph.json"
    graph_path.write_text(json.dumps(data), encoding="utf-8")

    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(
        mainmod.sys,
        "argv",
        ["graphify", "affected", "B", "--relation", "calls", "--graph", str(graph_path)],
    )

    mainmod.main()

    out = capsys.readouterr().out
    # A (the caller) is affected by a change to B (the callee).
    assert "caller_fn" in out
    assert "calls" in out
    # B is the query node, not an affected node, and the result is not empty.
    assert "No affected nodes found." not in out


def test_affected_cli_loads_edges_keyed_graph(monkeypatch, tmp_path, capsys):
    """graphify's `extract` writes graph.json with an "edges" key (not networkx's
    default "links"). affected.load_graph must handle it; before the edges/links
    normalization it raised an uncaught KeyError: 'links' (same class as #1198)."""
    graph = nx.DiGraph()
    graph.add_node("target", label="Foo", source_file="pkg/foo.py", source_location="L1")
    graph.add_node("caller", label="X()", source_file="app.py", source_location="L4")
    graph.add_edge("caller", "target", relation="calls", context="call", confidence="EXTRACTED")

    # Emulate graphify extract output: top-level "edges" key instead of "links".
    data = json_graph.node_link_data(graph, edges="links")
    data["edges"] = data.pop("links")
    graph_path = tmp_path / "graph.json"
    graph_path.write_text(json.dumps(data), encoding="utf-8")

    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(
        mainmod.sys,
        "argv",
        ["graphify", "affected", "Foo", "--graph", str(graph_path)],
    )

    mainmod.main()

    out = capsys.readouterr().out
    assert "Affected nodes for Foo" in out
    assert "X()" in out
    assert "calls" in out


def test_resolve_seed_bare_name_matches_callable_label():
    from graphify.affected import resolve_seed

    graph = nx.DiGraph()
    graph.add_node("a", label="classifyProperty()", source_file="pkg/entity.py")
    graph.add_node("b", label="classifyPropertySafe()", source_file="app/context.py")

    assert resolve_seed(graph, "classifyProperty") == "a"
    assert resolve_seed(graph, "classifyPropertySafe") == "b"


def test_resolve_seed_decorated_query_matches_bare_label():
    from graphify.affected import resolve_seed

    graph = nx.DiGraph()
    graph.add_node("a", label="Foo", source_file="pkg/foo.py")
    graph.add_node("b", label="FooBar", source_file="pkg/foobar.py")

    assert resolve_seed(graph, "Foo()") == "a"


def test_resolve_seed_matches_unicode_normalized_label():
    import unicodedata

    from graphify.affected import resolve_seed

    graph = nx.DiGraph()
    graph.add_node("a", label="Auditoría", source_file="pkg/auditoria.py")

    assert resolve_seed(graph, unicodedata.normalize("NFD", "Auditoría")) == "a"


def test_resolve_seed_preserves_distinct_accents():
    from graphify.affected import resolve_seed

    graph = nx.DiGraph()
    graph.add_node("a", label="resume", source_file="pkg/resume.py")
    graph.add_node("b", label="résumé", source_file="pkg/resume_accented.py")

    assert resolve_seed(graph, "resume") == "a"


def test_resolve_seed_bare_name_tie_still_returns_none():
    from graphify.affected import resolve_seed

    graph = nx.DiGraph()
    graph.add_node("a", label="dup()", source_file="pkg/one.py")
    graph.add_node("b", label="dup()", source_file="pkg/two.py")

    assert resolve_seed(graph, "dup") is None


def test_resolve_seed_source_file_path_prefers_file_level_node():
    from graphify.affected import resolve_seed

    graph = nx.DiGraph()
    source_file = "app/api/example/route.ts"
    graph.add_node(
        "example_route_get",
        label="GET()",
        source_file=source_file,
        source_location="L42",
    )
    graph.add_node(
        "example_route",
        label="route.ts",
        source_file=source_file,
        source_location="L1",
    )

    assert resolve_seed(graph, source_file) == "example_route"


def test_resolve_seed_source_file_trailing_slash_parity():
    """A trailing path separator must not change the match (parity with explain's
    _find_node, which tokenizes the path and drops the slash)."""
    from graphify.affected import resolve_seed

    graph = nx.DiGraph()
    source_file = "app/api/example/route.ts"
    graph.add_node("get", label="GET()", source_file=source_file, source_location="L42")
    graph.add_node("file", label="route.ts", source_file=source_file, source_location="L1")

    assert resolve_seed(graph, source_file + "/") == "file"


def test_resolve_seed_source_file_ambiguous_no_file_node_returns_none():
    """Several nodes share a source_file but none is the L1 file node and none's
    basename matches the path — must not guess; return None."""
    from graphify.affected import resolve_seed

    graph = nx.DiGraph()
    source_file = "pkg/handlers.py"
    graph.add_node("a", label="handle_a()", source_file=source_file, source_location="L10")
    graph.add_node("b", label="handle_b()", source_file=source_file, source_location="L20")

    assert resolve_seed(graph, source_file) is None


def test_affected_cli_source_file_path_uses_file_level_node(monkeypatch, tmp_path, capsys):
    graph = nx.DiGraph()
    source_file = "app/api/example/route.ts"
    graph.add_node(
        "example_route_get",
        label="GET()",
        source_file=source_file,
        source_location="L42",
    )
    graph.add_node(
        "example_route",
        label="route.ts",
        source_file=source_file,
        source_location="L1",
    )
    graph.add_node(
        "consumer",
        label="consumer.ts",
        source_file="app/consumer.ts",
        source_location="L1",
    )
    graph.add_edge(
        "consumer",
        "example_route",
        relation="imports_from",
        context="import",
        confidence="EXTRACTED",
    )
    graph_path = tmp_path / "graph.json"
    graph_path.write_text(json.dumps(json_graph.node_link_data(graph, edges="links")), encoding="utf-8")

    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(
        mainmod.sys,
        "argv",
        ["graphify", "affected", source_file, "--graph", str(graph_path)],
    )

    mainmod.main()

    out = capsys.readouterr().out
    assert "Affected nodes for route.ts" in out
    assert "consumer.ts" in out
    assert "imports_from" in out
    assert "No unique node matched" not in out


# ── BUG1: caller lists must show the call-SITE line, not the caller def line ──

def _write_callsite_graph(tmp_path):
    """A caller whose call site (L158) differs from its own def line (L90)."""
    g = nx.DiGraph()
    g.add_node("loader", label="_load_apollo_app_state()",
               source_file="apollo_pipeline_status.py", source_location="L90")
    g.add_node("transition", label="transition_state()",
               source_file="state.py", source_location="L56")
    # The call happens at line 158 inside the caller's file.
    g.add_edge("loader", "transition", relation="calls", context="call",
               confidence="EXTRACTED", source_file="apollo_pipeline_status.py",
               source_location="L158")
    gp = tmp_path / "graph.json"
    gp.write_text(json.dumps(json_graph.node_link_data(g, edges="links")), encoding="utf-8")
    return gp


def test_affected_reports_call_site_line_not_def_line(monkeypatch, tmp_path, capsys):
    gp = _write_callsite_graph(tmp_path)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(mainmod.sys, "argv",
                        ["graphify", "affected", "transition_state", "--graph", str(gp)])
    mainmod.main()
    out = capsys.readouterr().out
    assert "apollo_pipeline_status.py:L158" in out, "must report the call SITE line (BUG1)"
    assert "apollo_pipeline_status.py:L90" not in out, "must NOT report the caller's def line"


def test_affected_falls_back_to_def_line_when_edge_has_no_location(monkeypatch, tmp_path, capsys):
    """An edge with no stored location honestly falls back to the node's def line."""
    g = nx.DiGraph()
    g.add_node("loader", label="load()", source_file="a.py", source_location="L90")
    g.add_node("t", label="target()", source_file="b.py", source_location="L5")
    g.add_edge("loader", "t", relation="calls", confidence="INFERRED")  # no source_location
    gp = tmp_path / "graph.json"
    gp.write_text(json.dumps(json_graph.node_link_data(g, edges="links")), encoding="utf-8")
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(mainmod.sys, "argv", ["graphify", "affected", "target", "--graph", str(gp)])
    mainmod.main()
    assert "a.py:L90" in capsys.readouterr().out


def test_affected_resolves_equivalent_path_forms(tmp_path, monkeypatch):
    """`./x.py`, an absolute path and `x.py` name one file and must resolve alike.

    The graph stores repo-relative `source_file`, and `resolve_seed` compared the
    query to it as a plain string. `./pkg/foo.py` and `/abs/repo/pkg/foo.py`
    therefore matched nothing, `affected` printed an empty list and exited 0 — a
    blast-radius tool reporting "nothing depends on this" about a file with three
    dependents, and indistinguishable both from a genuine zero and from a typo.
    """
    from graphify.affected import resolve_seed

    graph = nx.DiGraph()
    graph.add_node("target", label="Foo", source_file="pkg/foo.py", source_location="L1")
    graph.add_node("caller", label="X()", source_file="app.py", source_location="L4")
    graph.add_edge("caller", "target", relation="calls")

    monkeypatch.chdir(tmp_path)
    for query in (
        "pkg/foo.py",
        "./pkg/foo.py",
        str(tmp_path / "pkg" / "foo.py"),
    ):
        assert resolve_seed(graph, query) == "target", query


def test_affected_absolute_seed_resolves_via_graph_root_off_cwd(tmp_path, monkeypatch, capsys):
    """An absolute-path seed resolves off the graph's location, not the cwd (#2706).

    The shipped `./`/absolute fix only matched when the working directory already
    was the analysed repo root. Editors and scripts pass an absolute path from
    anywhere, so `affected` kept answering "nothing depends on this" — the
    maintainer's noted follow-up. The root is now derived from the graph's own
    location (`<root>/graphify-out/graph.json`).
    """
    from graphify.paths import GRAPHIFY_OUT_NAME

    repo_root = tmp_path / "repo"
    out_dir = repo_root / GRAPHIFY_OUT_NAME
    out_dir.mkdir(parents=True)
    g = nx.DiGraph()
    g.add_node("target", label="Foo", source_file="pkg/foo.py", source_location="L1")
    g.add_node("caller", label="X()", source_file="app.py", source_location="L4")
    g.add_edge("caller", "target", relation="calls")
    gp = out_dir / "graph.json"
    gp.write_text(json.dumps(json_graph.node_link_data(g, edges="links")), encoding="utf-8")

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)  # NOT the repo root — mimics an editor/script caller
    abs_seed = str(repo_root / "pkg" / "foo.py")
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(mainmod.sys, "argv", ["graphify", "affected", abs_seed, "--graph", str(gp)])
    mainmod.main()

    out = capsys.readouterr().out
    assert "Affected nodes for Foo" in out
    assert "X()" in out


def test_affected_absolute_seed_outside_root_misses_cleanly(tmp_path, monkeypatch, capsys):
    """An absolute seed that is NOT under the derived repo root must report a clean
    no-match, not silently traverse from a wrong/guessed node (#2706)."""
    from graphify.paths import GRAPHIFY_OUT_NAME

    repo_root = tmp_path / "repo"
    out_dir = repo_root / GRAPHIFY_OUT_NAME
    out_dir.mkdir(parents=True)
    g = nx.DiGraph()
    g.add_node("target", label="Foo", source_file="pkg/foo.py", source_location="L1")
    g.add_node("caller", label="X()", source_file="app.py", source_location="L4")
    g.add_edge("caller", "target", relation="calls")
    gp = out_dir / "graph.json"
    gp.write_text(json.dumps(json_graph.node_link_data(g, edges="links")), encoding="utf-8")

    monkeypatch.chdir(tmp_path)
    outside_seed = str(tmp_path / "other-repo" / "pkg" / "foo.py")  # same basename, different tree
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(mainmod.sys, "argv",
                        ["graphify", "affected", outside_seed, "--graph", str(gp)])
    # An unmatched seed now exits EXIT_NOT_FOUND instead of 0 (#4792).
    with pytest.raises(SystemExit) as excinfo:
        mainmod.main()
    from graphify.cli import EXIT_NOT_FOUND

    assert excinfo.value.code == EXIT_NOT_FOUND

    out = capsys.readouterr().out
    assert "Affected nodes for Foo" not in out          # must NOT resolve to the in-root Foo


def test_affected_absolute_seed_with_graph_not_under_out_dir(tmp_path, monkeypatch, capsys):
    """Fallback layout: when --graph points at a graph.json NOT under the
    graphify-out dir, the root is the graph's own parent (`else gp.parent`)."""
    repo_root = tmp_path / "repo"
    repo_root.mkdir(parents=True)
    g = nx.DiGraph()
    g.add_node("target", label="Foo", source_file="pkg/foo.py", source_location="L1")
    g.add_node("caller", label="X()", source_file="app.py", source_location="L4")
    g.add_edge("caller", "target", relation="calls")
    gp = repo_root / "graph.json"  # directly under repo_root, not graphify-out/
    gp.write_text(json.dumps(json_graph.node_link_data(g, edges="links")), encoding="utf-8")

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    abs_seed = str(repo_root / "pkg" / "foo.py")
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(mainmod.sys, "argv",
                        ["graphify", "affected", abs_seed, "--graph", str(gp)])
    mainmod.main()

    out = capsys.readouterr().out
    assert "Affected nodes for Foo" in out
    assert "X()" in out



def test_affected_lists_every_call_line_of_an_edge_ascending(monkeypatch, tmp_path, capsys):
    """An edge folded from several call sites shows all its lines, sorted numerically."""
    g = nx.DiGraph()
    g.add_node("caller", label="caller.liquid", source_file="snippets/caller.liquid", source_location="L1")
    g.add_node("callee", label="callee.liquid", source_file="snippets/callee.liquid", source_location="L1")
    g.add_edge("caller", "callee", relation="renders", confidence="EXTRACTED",
               source_file="snippets/caller.liquid", source_location="L100",
               also_seen=[{"confidence": "EXTRACTED", "source_file": "snippets/caller.liquid", "source_location": "L58"},
                          {"confidence": "EXTRACTED", "source_file": "snippets/other.liquid", "source_location": "L7"}])
    gp = tmp_path / "graph.json"
    gp.write_text(json.dumps(json_graph.node_link_data(g, edges="links")), encoding="utf-8")
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(mainmod.sys, "argv",
                        ["graphify", "affected", "callee.liquid", "--relation", "renders", "--graph", str(gp)])
    mainmod.main()
    out = capsys.readouterr().out
    assert "snippets/caller.liquid:L58,L100" in out
    assert "L7" not in out


def _class_theme_graph(tmp_path, with_css: bool):
    from graphify.build import build_from_json
    from graphify.extract import extract

    root = tmp_path / ("with" if with_css else "without")
    files = {
        "layout/theme.liquid": "{{ content_for_layout }}\n",
        "sections/main.liquid": "{% render 'card' %}\n<div class=\"btn\"></div>\n",
        "snippets/card.liquid": "<a class=\"btn\"></a>\n{% stylesheet %}\n.card-x { color: red }\n{% endstylesheet %}\n",
        "snippets/other.liquid": "<i class=\"btn card-x\"></i>\n",
    }
    if with_css:
        files["assets/base.css"] = ".btn { color: red }\n"
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    paths = sorted(p for p in root.rglob("*") if p.suffix in {".liquid", ".css"})
    return build_from_json(extract(paths, cache_root=root, root=root, parallel=False), directed=True)


def _affected_sources(graph, label: str) -> set[str]:
    from graphify.affected import affected_nodes

    seed = next(n for n, d in graph.nodes(data=True) if d.get("label") == label)
    return {str(graph.nodes[h.node_id].get("source_file")) for h in affected_nodes(graph, seed)}


def test_affected_of_a_liquid_file_does_not_grow_with_css_class_edges(tmp_path):
    without = _affected_sources(_class_theme_graph(tmp_path, False), "card.liquid")
    with_css = _affected_sources(_class_theme_graph(tmp_path, True), "card.liquid")
    assert len(with_css) == len(without) and any(s.endswith("sections/main.liquid") for s in with_css)


def test_affected_of_a_css_file_lists_the_liquid_that_uses_its_classes(tmp_path):
    sources = _affected_sources(_class_theme_graph(tmp_path, True), "base.css")
    assert any(s.endswith("sections/main.liquid") for s in sources)
    assert any(s.endswith("snippets/card.liquid") for s in sources)


def test_affected_single_line_edge_keeps_plain_format(monkeypatch, tmp_path, capsys):
    gp = _write_callsite_graph(tmp_path)
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(mainmod.sys, "argv",
                        ["graphify", "affected", "transition_state", "--graph", str(gp)])
    mainmod.main()
    assert "apollo_pipeline_status.py:L158\n" in capsys.readouterr().out + "\n"
