"""Tests for the terse `file:line` lookup subcommands (graphify/terse.py).

Each command is exercised against a small hand-built graph.json fixture backed by
a real temp source tree (so `file:line` text lookups and the `callers` rg
cross-check have real files to read). The rg cross-check is tested both ways: the
"rg agrees" path (synthetic hits, all covered) and the "graph-miss" path (a real
temp source tree where rg finds a `beta(` call the fixture graph has no edge for).
"""
from __future__ import annotations

import io
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from graphify import terse
from graphify.terse import dispatch_terse
from graphify.build import build_from_json, dedupe_edges
from graphify.extract import extract
from networkx.readwrite import json_graph

# --- source tree: line numbers below MUST match the node source_locations. ---
APP_PY = """\
# app module



def alpha():
    return beta()
    # prose about alpha


def beta():
    return gamma()



def gamma():
    return 42



class Widget:

    def run(self):
        return gamma()
"""

OTHER_PY = """\
import app
from app import beta
def alpha():
    return 1
"""

# helper.py calls beta() at L4 -- the fixture graph deliberately has NO edge for
# this call, so the rg cross-check must flag it as a graph-miss.
HELPER_PY = """\
from app import beta
import app
def use():
    return beta()
"""

TEST_APP_PY = """\
import app



def test_beta():
    app.gamma()
    app.beta()
"""


def _nodes():
    def n(nid, label, sf, loc, ft="code", callable_=True):
        d = {"id": nid, "label": label, "source_file": sf,
             "source_location": loc, "file_type": ft}
        if callable_:
            d["_callable"] = True
        return d
    return [
        n("app", "app.py", "app.py", "L1", callable_=False),
        n("app_alpha", "alpha()", "app.py", "L5"),
        n("app_beta", "beta()", "app.py", "L10"),
        n("app_gamma", "gamma()", "app.py", "L15"),
        n("app_widget", "Widget", "app.py", "L20"),
        n("app_widget_run", ".run()", "app.py", "L22"),
        # a prose rationale node sharing app.py -- must never show up as a symbol
        n("app_rationale", "Some prose about the alpha helper and its callers",
          "app.py", "L7", ft="rationale", callable_=False),
        n("other", "other.py", "other.py", "L1", callable_=False),
        n("other_alpha", "alpha()", "other.py", "L3"),
        n("helper", "helper.py", "helper.py", "L1", callable_=False),
        n("tests_test_app", "test_app.py", "tests/test_app.py", "L1",
          callable_=False),
        n("tests_test_beta", "test_beta()", "tests/test_app.py", "L5"),
    ]


def _links():
    def call(src, tgt, sf, loc):
        return {"source": src, "target": tgt, "relation": "calls",
                "source_file": sf, "source_location": loc}
    return [
        call("app_alpha", "app_beta", "app.py", "L6"),
        call("app_beta", "app_gamma", "app.py", "L11"),
        call("app_widget_run", "app_gamma", "app.py", "L23"),
        call("tests_test_beta", "app_gamma", "tests/test_app.py", "L6"),
        call("tests_test_beta", "app_beta", "tests/test_app.py", "L7"),
        {"source": "app_widget", "target": "app_widget_run", "relation": "method",
         "source_file": "app.py", "source_location": "L22"},
        {"source": "app", "target": "app_alpha", "relation": "contains",
         "source_file": "app.py", "source_location": "L5"},
        {"source": "app", "target": "app_beta", "relation": "contains",
         "source_file": "app.py", "source_location": "L10"},
        {"source": "app", "target": "app_gamma", "relation": "contains",
         "source_file": "app.py", "source_location": "L15"},
        {"source": "app", "target": "app_widget", "relation": "contains",
         "source_file": "app.py", "source_location": "L20"},
        {"source": "other", "target": "app", "relation": "imports",
         "source_file": "other.py", "source_location": "L1"},
        {"source": "helper", "target": "app", "relation": "imports_from",
         "source_file": "helper.py", "source_location": "L1"},
    ]


@pytest.fixture()
def graph_path(tmp_path: Path) -> str:
    """Write the source tree + graph.json (with a .graphify_root marker) and
    return the graph.json path."""
    src = tmp_path / "src"
    (src / "tests").mkdir(parents=True)
    (src / "app.py").write_text(APP_PY, encoding="utf-8")
    (src / "other.py").write_text(OTHER_PY, encoding="utf-8")
    (src / "helper.py").write_text(HELPER_PY, encoding="utf-8")
    (src / "tests" / "test_app.py").write_text(TEST_APP_PY, encoding="utf-8")

    out = tmp_path / "graphify-out"
    out.mkdir()
    (out / ".graphify_root").write_text(str(src), encoding="utf-8")
    graph = {"directed": True, "multigraph": False,
             "nodes": _nodes(), "links": _links()}
    gp = out / "graph.json"
    gp.write_text(json.dumps(graph), encoding="utf-8")
    return str(gp)


def run(cmd, *args, graph=None):
    """Invoke a terse command, returning (exit_code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    argv = list(args)
    if graph is not None:
        argv += ["--graph", graph]
    code = dispatch_terse(cmd, argv, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


# --------------------------------------------------------------------------- #
# def
# --------------------------------------------------------------------------- #
def test_def_single(graph_path):
    code, out, err = run("def", "gamma", graph=graph_path)
    assert code == terse.EXIT_OK
    assert out.strip() == "app.py:15  def gamma():"


def test_def_lists_all_ambiguous(graph_path):
    # `def` LISTS every definition rather than refusing.
    code, out, err = run("def", "alpha", graph=graph_path)
    assert code == terse.EXIT_OK
    lines = out.strip().splitlines()
    assert "app.py:5  def alpha():" in lines
    assert "other.py:3  def alpha():" in lines
    assert len(lines) == 2


def test_def_file_qualifier(graph_path):
    code, out, err = run("def", "other.py:alpha", graph=graph_path)
    assert code == terse.EXIT_OK
    assert out.strip() == "other.py:3  def alpha():"


def test_def_class_method(graph_path):
    # Python method label is ".run()"; the class is recovered from the method edge.
    code, out, err = run("def", "Widget.run", graph=graph_path)
    assert code == terse.EXIT_OK
    assert out.strip() == "app.py:22  def run(self):"


def test_def_not_found(graph_path):
    code, out, err = run("def", "does_not_exist", graph=graph_path)
    assert code == terse.EXIT_NOT_FOUND
    assert "not found" in err
    assert "outline" in err  # suggests the fallback command


def test_rationale_node_is_not_a_definition(graph_path):
    # The prose rationale node shares app.py but must never resolve as a symbol.
    code, out, err = run("def", "Some", graph=graph_path)
    assert code == terse.EXIT_NOT_FOUND


# --------------------------------------------------------------------------- #
# callers (+ rg cross-check, + depth, + ambiguity)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(("import_line", "call", "relation"), [
    ("import prices as provider\n", "provider.signal({value})", "calls"),
    ("from prices import signal\n", "signal({value})", "calls"),
    ("", "signal({value})", "calls"),
    ("import prices as provider\n", "[provider.signal]", "indirect_call"),
    ("from prices import signal\n", "submit(signal)", "indirect_call"),
    ("", "submit(signal)", "indirect_call"),
])
@pytest.mark.parametrize("clustered", [False, True])
def test_repeated_python_calls_keep_all_sites_and_real_missing_callers(
    tmp_path, import_line, call, relation, clustered,
):
    helper = tmp_path / "prices.py"
    helper.write_text("def signal(value):\n    return value\n")
    caller = tmp_path / "caller.py"
    if not import_line:
        caller.write_text(helper.read_text() + "\n")
        paths = [caller]
        start = 5
    else:
        caller.write_text(import_line)
        paths = [helper, caller]
        start = 3
    with caller.open("a") as stream:
        stream.write(f"def run():\n    {call.format(value=1)}\n    {call.format(value=2)}\n"
                     f"    return {call.format(value=3)}\n")
    extraction = extract(paths, root=tmp_path, cache_root=tmp_path, max_workers=1)
    target = next(n["id"] for n in extraction["nodes"] if n.get("label") == "signal()")
    source = next(n["id"] for n in extraction["nodes"] if n.get("label") == "run()")
    extraction["edges"] = dedupe_edges(extraction["edges"])
    calls = [e for e in extraction["edges"]
             if (e["source"], e["target"], e["relation"]) == (source, target, relation)]
    assert len(calls) == 1
    assert set(terse._edge_sites(calls[0])) == {
        ("caller.py", start), ("caller.py", start + 1), ("caller.py", start + 2),
    }
    replay = extract(paths, root=tmp_path, cache_root=tmp_path, max_workers=1)
    replay_calls = [e for e in dedupe_edges(replay["edges"])
                    if (e["source"], e["target"], e["relation"]) == (source, target, relation)]
    assert len(replay_calls) == 1
    assert terse._edge_sites(replay_calls[0]) == terse._edge_sites(calls[0])
    if clustered:
        raw = json_graph.node_link_data(build_from_json(extraction, root=tmp_path, directed=True), edges="links")
    else:
        raw = {**extraction, "links": extraction["edges"]}
    graph = terse.TerseGraph(raw, tmp_path)
    out, err = io.StringIO(), io.StringIO()
    assert terse.cmd_callers(graph, "signal", 1, out, err) == 0
    rendered = out.getvalue()
    # The graph call sites are listed regardless of whether ripgrep is present.
    for line in range(start, start + 3):
        assert f"caller.py:{line}  run()" in rendered
    # The rg cross-check only runs when a real ripgrep binary is available
    # (CI and many dev envs have none); the mechanism itself is covered by the
    # monkeypatched `_run_rg` tests above.
    have_rg = shutil.which("rg") is not None
    if have_rg:
        assert "rg agrees" in rendered
        assert "graph-miss" not in rendered

    module = "prices" if import_line else "caller"
    (tmp_path / "missing.py").write_text(f"from {module} import signal\n"
                                       "def unseen():\n    return signal(4)\n")
    out = io.StringIO()
    assert terse.cmd_callers(graph, "signal", 1, out, err) == 0
    if have_rg:
        assert "rg found 1 call line(s)" in out.getvalue()
        assert "missing.py:3" in out.getvalue()


def test_callers_lists_graph_sites(graph_path):
    code, out, err = run("callers", "gamma", graph=graph_path)
    assert code == terse.EXIT_OK
    assert "app.py:11  beta()" in out
    assert "app.py:23  .run()" in out
    assert "tests/test_app.py:6  test_beta()" in out


def test_callers_ambiguous_fails_closed(graph_path):
    # alpha is defined twice -> callers refuses and lists the candidates.
    code, out, err = run("callers", "alpha", graph=graph_path)
    assert code == terse.EXIT_AMBIGUOUS
    assert "ambiguous" in err
    assert "app.py:5" in err and "other.py:3" in err


def test_callers_rg_agrees(graph_path, monkeypatch):
    # Synthetic rg hits that are all already covered (a graph call site + the
    # def line) -> the command prints "rg agrees".
    def fake_rg(symbol, root, glob):
        return [
            ("app.py", 11, "    return gamma()"),  # already a graph site
            ("app.py", 15, "def gamma():"),        # the definition line
        ]
    monkeypatch.setattr(terse, "_run_rg", fake_rg)
    code, out, err = run("callers", "gamma", graph=graph_path)
    assert code == terse.EXIT_OK
    assert "rg agrees" in out
    assert "graph-miss" not in out


def test_callers_rg_flags_graph_miss_real_rg(graph_path):
    # Real temp source tree: helper.py calls beta() at L4, but the fixture graph
    # has no edge for it. The rg cross-check must surface it as a graph-miss.
    if shutil.which("rg") is None:
        pytest.skip("ripgrep not installed")
    code, out, err = run("callers", "beta", graph=graph_path)
    assert code == terse.EXIT_OK
    # graph-recorded callers still listed
    assert "app.py:6  alpha()" in out
    # the real miss rg found and the graph lacks
    assert "graph-miss" in out
    assert "helper.py:4" in out
    # covered sites and the def line must NOT be reported as misses
    miss_block = out.split("graph-miss", 1)[1]
    assert "app.py:10" not in miss_block  # def line
    assert "app.py:6" not in miss_block   # already a graph site


def test_callers_rg_absent_degrades(graph_path, monkeypatch):
    monkeypatch.setattr(terse, "_run_rg", lambda *a, **k: None)
    code, out, err = run("callers", "gamma", graph=graph_path)
    assert code == terse.EXIT_OK
    assert "rg cross-check skipped" in out
    # the graph answer is still printed
    assert "app.py:11  beta()" in out


def test_callers_depth_indents(graph_path, monkeypatch):
    monkeypatch.setattr(terse, "_run_rg", lambda *a, **k: [])  # rg agrees, quiet
    code, out, err = run("callers", "gamma", "--depth", "2", graph=graph_path)
    assert code == terse.EXIT_OK
    lines = out.splitlines()
    # depth-1 caller-of-caller (alpha calls beta) is indented two spaces.
    assert any(l.startswith("  app.py:6  alpha()") for l in lines)
    # the top-level callers are not indented.
    assert any(l.startswith("app.py:11  beta()") for l in lines)


# --------------------------------------------------------------------------- #
# callees
# --------------------------------------------------------------------------- #
def test_callees(graph_path):
    code, out, err = run("callees", "beta", graph=graph_path)
    assert code == terse.EXIT_OK
    assert out.strip() == "app.py:11  gamma()"


def test_callees_class_method(graph_path):
    code, out, err = run("callees", "Widget.run", graph=graph_path)
    assert code == terse.EXIT_OK
    assert "app.py:23  gamma()" in out


# --------------------------------------------------------------------------- #
# chain
# --------------------------------------------------------------------------- #
def test_chain(graph_path):
    code, out, err = run("chain", "alpha", "gamma", graph=graph_path)
    assert code == terse.EXIT_OK
    lines = out.strip().splitlines()
    assert lines[0] == "app.py:6  alpha() -> beta()  return beta()"
    assert lines[1] == "app.py:11  beta() -> gamma()  return gamma()"


def test_chain_no_path(graph_path):
    # gamma calls nothing, so there is no path gamma -> alpha.
    code, out, err = run("chain", "gamma", "alpha", graph=graph_path)
    assert code == terse.EXIT_OK
    assert "no call path" in out


# --------------------------------------------------------------------------- #
# importers
# --------------------------------------------------------------------------- #
def test_importers(graph_path):
    code, out, err = run("importers", "app.py", graph=graph_path)
    assert code == terse.EXIT_OK
    assert "other.py:1" in out
    assert "helper.py:1" in out


def test_importers_module_name(graph_path):
    code, out, err = run("importers", "app", graph=graph_path)
    assert code == terse.EXIT_OK
    assert "other.py:1" in out


# --------------------------------------------------------------------------- #
# tests
# --------------------------------------------------------------------------- #
def test_tests_command(graph_path):
    # beta is called from a test file (tests/test_app.py) -> reported.
    code, out, err = run("tests", "beta", graph=graph_path)
    assert code == terse.EXIT_OK
    assert "tests/test_app.py:7  test_beta()" in out


def test_tests_none(graph_path):
    # alpha has no test caller -> but alpha is ambiguous; use a file qualifier.
    code, out, err = run("tests", "app.py:alpha", graph=graph_path)
    assert code == terse.EXIT_OK
    assert "no tests found" in out


def test_tests_ambiguous_fails_closed(graph_path):
    # alpha is defined twice -> tests refuses and lists the candidates, like
    # callers and callees, instead of merging both definitions' tests.
    code, out, err = run("tests", "alpha", graph=graph_path)
    assert code == terse.EXIT_AMBIGUOUS
    assert out == ""
    assert "ambiguous" in err
    assert "app.py:5" in err and "other.py:3" in err


def _two_parse_graph() -> "terse.TerseGraph":
    """parse() in csvfmt.py and jsonfmt.py, each called by its own test."""
    def fn(nid, label, sf, loc):
        return {"id": nid, "label": label, "source_file": sf,
                "source_location": loc, "file_type": "code", "_callable": True}

    def call(src, tgt, sf, loc):
        return {"source": src, "target": tgt, "relation": "calls",
                "source_file": sf, "source_location": loc}
    return terse.TerseGraph(
        {"nodes": [fn("csv_parse", "parse()", "csvfmt.py", "L1"),
                   fn("json_parse", "parse()", "jsonfmt.py", "L4"),
                   fn("t_csv", "test_csv()", "tests/test_csv.py", "L4"),
                   fn("t_json", "test_json()", "tests/test_json.py", "L4")],
         "links": [call("t_csv", "csv_parse", "tests/test_csv.py", "L5"),
                   call("t_json", "json_parse", "tests/test_json.py", "L5")]},
        Path("."),
    )


def test_tests_does_not_merge_same_named_definitions():
    graph = _two_parse_graph()
    out, err = io.StringIO(), io.StringIO()
    assert terse.cmd_tests(graph, "parse", out, err) == terse.EXIT_AMBIGUOUS
    assert "test_csv" not in out.getvalue() and "test_json" not in out.getvalue()
    out, err = io.StringIO(), io.StringIO()
    assert terse.cmd_tests(graph, "csvfmt.py:parse", out, err) == terse.EXIT_OK
    assert out.getvalue().splitlines() == ["tests/test_csv.py:5  test_csv()"]


# --------------------------------------------------------------------------- #
# outline
# --------------------------------------------------------------------------- #
def test_outline(graph_path):
    code, out, err = run("outline", "app.py", graph=graph_path)
    assert code == terse.EXIT_OK
    lines = out.strip().splitlines()
    # sorted by line, rationale node excluded
    assert lines == [
        "app.py:5  alpha()",
        "app.py:10  beta()",
        "app.py:15  gamma()",
        "app.py:20  Widget",
        "app.py:22  .run()",
    ]


def test_outline_not_found(graph_path):
    code, out, err = run("outline", "nope.py", graph=graph_path)
    assert code == terse.EXIT_NOT_FOUND


# --------------------------------------------------------------------------- #
# misc
# --------------------------------------------------------------------------- #
def test_missing_graph_file(tmp_path):
    code, out, err = run("def", "x", graph=str(tmp_path / "absent.json"))
    assert code == 1
    assert "graph file not found" in err


def test_usage_on_missing_arg(graph_path):
    code, out, err = run("chain", "onlyone", graph=graph_path)
    assert code == 1
    assert "Usage: graphify chain" in err


def test_run_rg_parses_null_delimited_windows_and_colon_paths(tmp_path, monkeypatch):
    seen: dict = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        seen["kwargs"] = kwargs
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout=(
                ".\\pkg\\helper.py\x004:    return beta()\n"
                "C:\\work\\demo\\calc.py\x006:    return beta()\n"
                "./a:1:b.py\x0012:    x: int = beta()\n"
            ),
            stderr="",
        )

    monkeypatch.setattr(terse.shutil, "which", lambda _name: "rg")
    monkeypatch.setattr(terse.subprocess, "run", fake_run)

    hits = terse._run_rg("beta", tmp_path, "*.py")
    assert "--null" in seen["cmd"]
    assert "--" in seen["cmd"]
    assert seen["kwargs"]["cwd"] == tmp_path
    assert seen["kwargs"]["encoding"] == "utf-8"
    assert seen["kwargs"]["errors"] == "replace"
    assert hits == [
        ("pkg/helper.py", 4, "return beta()"),
        ("C:/work/demo/calc.py", 6, "return beta()"),
        ("a:1:b.py", 12, "x: int = beta()"),
    ]


def test_callers_matches_backslash_source_files_against_rg_hits(tmp_path, monkeypatch):
    graph = terse.TerseGraph(
        {
            "nodes": [
                {
                    "id": "a",
                    "label": "alpha()",
                    "source_file": r"pkg\app.py",
                    "source_location": "L5",
                },
                {
                    "id": "b",
                    "label": "beta()",
                    "source_file": r"pkg\app.py",
                    "source_location": "L10",
                },
            ],
            "links": [
                {
                    "source": "a",
                    "target": "b",
                    "relation": "calls",
                    "source_file": r"pkg\app.py",
                    "source_location": "L6",
                },
            ],
        },
        tmp_path,
    )
    monkeypatch.setattr(
        terse,
        "_run_rg",
        lambda *_a, **_k: [
            ("pkg/app.py", 6, "return beta()"),
            ("pkg/app.py", 10, "def beta():"),
        ],
    )
    out, err = io.StringIO(), io.StringIO()
    code = terse.cmd_callers(graph, "beta", 1, out, err)
    assert code == terse.EXIT_OK, err.getvalue()
    assert "rg agrees" in out.getvalue()
    assert "graph-miss" not in out.getvalue()


def test_run_rg_fails_closed_on_malformed_output(graph_path, monkeypatch):
    monkeypatch.setattr(terse.shutil, "which", lambda _name: "rg")
    monkeypatch.setattr(
        terse.subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(
            cmd, 0, stdout="pkg/helper.py:4:    return gamma()\n", stderr=""
        ),
    )

    assert terse._run_rg("gamma", Path(graph_path).parent, "*.py") is None
    code, out, err = run("callers", "gamma", graph=graph_path)
    assert code == terse.EXIT_OK, err
    assert "rg cross-check skipped" in out
    assert "rg agrees" not in out


def test_run_rg_parses_newline_in_filename(tmp_path, monkeypatch):
    monkeypatch.setattr(terse.shutil, "which", lambda _name: "rg")
    monkeypatch.setattr(
        terse.subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(
            cmd,
            0,
            stdout="./weird\nname.py\x004:    return beta()\r\n./ok.py\x009:    beta()\n",
            stderr="",
        ),
    )

    hits = terse._run_rg("beta", tmp_path, "*.py")
    assert hits == [
        ("weird\nname.py", 4, "return beta()"),
        ("ok.py", 9, "beta()"),
    ]
# --- rg cross-check covers the target's whole language family ---------------
# A function defined in util.ts is called from App.tsx; a .jsx helper from
# index.js; a header's inline function from a .c file. The cross-check used to
# grep only the target's own extension, so those graph misses were hidden and
# `callers` printed "rg agrees".
@pytest.mark.parametrize(
    ("def_file", "def_line", "call_file", "call_line"),
    [
        ("util.ts", "export function helper(n: number) { return n; }",
         "App.tsx", "export const boot = helper(3);"),
        ("Button.jsx", "export function helper(s) { return s; }",
         "index.js", "export const title = helper('hi');"),
        ("index.mjs", "export function helper(s) { return s; }",
         "cli.cjs", "module.exports = helper('x');"),
        ("util.h", "static inline int helper(int n) { return n; }",
         "main.c", "int seed = helper(4);"),
        ("Util.kt", "fun helper(n: Int): Int = n",
         "build.gradle.kts", "val seed = helper(4)"),
    ],
)
def test_callers_rg_scans_the_whole_language_family(
    tmp_path, def_file, def_line, call_file, call_line
):
    if shutil.which("rg") is None:
        pytest.skip("ripgrep not installed")
    src = tmp_path / "src"
    src.mkdir()
    (src / def_file).write_text(def_line + "\n", encoding="utf-8")
    (src / call_file).write_text(call_line + "\n", encoding="utf-8")
    # A same-named call in an unrelated language must stay out of the check.
    (src / "other.py").write_text("helper(1)\n", encoding="utf-8")
    out_dir = tmp_path / "graphify-out"
    out_dir.mkdir()
    (out_dir / ".graphify_root").write_text(str(src), encoding="utf-8")
    graph = {
        "directed": True, "multigraph": False,
        "nodes": [{"id": "helper", "label": "helper()", "source_file": def_file,
                   "source_location": "L1", "file_type": "code",
                   "_callable": True}],
        "links": [],
    }
    gp = out_dir / "graph.json"
    gp.write_text(json.dumps(graph), encoding="utf-8")

    code, out, err = run("callers", "helper", graph=str(gp))
    assert code == terse.EXIT_OK
    assert "rg agrees" not in out
    miss_block = out.split("graph-miss", 1)[1]
    assert f"{call_file}:1" in miss_block
    assert "other.py" not in miss_block
    assert f"{def_file}:1" not in miss_block  # the definition line


def test_ext_to_glob_families_are_symmetric():
    # Every extension in a family maps to the same globs, so the check does not
    # depend on which side of the family the definition lives in.
    for ext, globs in terse._EXT_TO_GLOB.items():
        assert f"*{ext}" in globs
        for g in globs:
            assert terse._EXT_TO_GLOB[g[1:]] == globs


# --- importers matches a file target by source_file, not by symbol labels ----
def _label_clash_graph() -> "terse.TerseGraph":
    def node(nid, label, sf):
        return {"id": nid, "label": label, "source_file": sf,
                "source_location": "L1", "file_type": "code"}

    def imp(src, tgt, rel, sf):
        return {"source": src, "target": tgt, "relation": rel,
                "source_file": sf, "source_location": "L1"}
    return terse.TerseGraph(
        {"nodes": [node("store", "store.py", "store.py"),
                   node("store_Store", "Store", "store.py"),
                   node("legacy", "legacy.py", "legacy.py"),
                   # a class named like the module store.py, in another file
                   node("legacy_store", "store", "legacy.py"),
                   node("a", "a.py", "a.py"),
                   node("b", "b.py", "b.py"),
                   # an external module: no source_file, matched by label
                   {"id": "json", "label": "json", "source_file": "",
                    "file_type": "code"}],
         "links": [imp("a", "store_Store", "imports", "a.py"),
                   imp("a", "json", "imports", "a.py"),
                   imp("b", "legacy_store", "imports", "b.py")]},
        Path("."),
    )


# --- importers with a dotted module name --------------------------------------
def _module_graph() -> "terse.TerseGraph":
    def node(nid, label, sf):
        return {"id": nid, "label": label, "source_file": sf,
                "source_location": "L1", "file_type": "code"}

    def imp(src, tgt, sf, loc):
        return {"source": src, "target": tgt, "relation": "imports_from",
                "source_file": sf, "source_location": loc}
    return terse.TerseGraph(
        {"nodes": [node("pkg_init", "__init__.py", "pkg/__init__.py"),
                   node("pkg_store", "store.py", "pkg/store.py"),
                   node("strings", "Strings.java", "src/com/acme/util/Strings.java"),
                   node("app", "app.py", "app.py"),
                   node("main", "Main.java", "src/com/acme/app/Main.java")],
         "links": [imp("app", "pkg_store", "app.py", "L1"),
                   imp("app", "pkg_init", "app.py", "L2"),
                   imp("main", "strings", "src/com/acme/app/Main.java", "L3")]},
        Path("."),
    )


@pytest.mark.parametrize(
    ("target", "expected"),
    [("store.py", ["a.py:1"]), ("store", ["a.py:1"]), ("legacy.py", ["b.py:1"]),
     ("json", ["a.py:1"])],
)
def test_importers_ignores_a_symbol_named_like_the_file(target, expected):
    out, err = io.StringIO(), io.StringIO()
    assert terse.cmd_importers(_label_clash_graph(), target, out, err) == terse.EXIT_OK
    assert out.getvalue().split() == expected


def test_importers_bare_target_with_a_dotted_stem():
    # `foo.test` is the stem of foo.test.ts, not a file name with an extension.
    graph = terse.TerseGraph(
        {"nodes": [{"id": "ft", "label": "foo.test.ts", "source_file": "foo.test.ts",
                    "source_location": "L1", "file_type": "code"},
                   {"id": "x", "label": "x.ts", "source_file": "x.ts",
                    "source_location": "L1", "file_type": "code"}],
         "links": [{"source": "x", "target": "ft", "relation": "imports_from",
                    "source_file": "x.ts", "source_location": "L1"}]},
        Path("."),
    )
    for target in ("foo.test", "foo.test.ts"):
        out, err = io.StringIO(), io.StringIO()
        assert terse.cmd_importers(graph, target, out, err) == terse.EXIT_OK, target
        assert out.getvalue().split() == ["x.ts:1"]


def test_importers_exact_file_name_wins_over_a_longer_name_with_that_stem():
    # `config.py` names config.py, not config.py.json (whose stem is config.py).
    def node(nid, sf):
        return {"id": nid, "label": sf, "source_file": sf,
                "source_location": "L1", "file_type": "code"}

    def imp(src, tgt, sf):
        return {"source": src, "target": tgt, "relation": "imports_from",
                "source_file": sf, "source_location": "L1"}
    graph = terse.TerseGraph(
        {"nodes": [node("c", "config.py"), node("cj", "config.py.json"),
                   node("a", "a.py"), node("b", "b.ts")],
         "links": [imp("a", "c", "a.py"), imp("b", "cj", "b.ts")]},
        Path("."),
    )
    out, err = io.StringIO(), io.StringIO()
    assert terse.cmd_importers(graph, "config.py", out, err) == terse.EXIT_OK
    assert out.getvalue().split() == ["a.py:1"]


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("pkg.store", ["app.py:1"]),
        ("pkg", ["app.py:2"]),  # the package's __init__.py
        ("com.acme.util.Strings", ["src/com/acme/app/Main.java:3"]),
        ("util.Strings", ["src/com/acme/app/Main.java:3"]),
    ],
)
def test_importers_accepts_a_dotted_module_name(target, expected):
    out, err = io.StringIO(), io.StringIO()
    assert terse.cmd_importers(_module_graph(), target, out, err) == terse.EXIT_OK, err.getvalue()
    assert out.getvalue().split() == expected


@pytest.mark.parametrize("target", ["pkg.nope", "acme.Strings", "kg.store"])
def test_importers_dotted_module_matches_whole_components_only(target):
    out, err = io.StringIO(), io.StringIO()
    assert terse.cmd_importers(_module_graph(), target, out, err) == terse.EXIT_NOT_FOUND


# --- outline matches the target file by source_file, not by symbol labels ----
def _outline_graph() -> "terse.TerseGraph":
    def node(nid, label, sf, line, ft="code"):
        return {"id": nid, "label": label, "source_file": sf,
                "source_location": f"L{line}", "file_type": ft}
    return terse.TerseGraph(
        {"nodes": [node("config", "config.py", "config.py", 1),
                   node("config_load", "load()", "config.py", 1),
                   node("config_json", "config.json", "config.json", 1),
                   node("config_json_debug", "debug", "config.json", 2),
                   node("setup", "setup.md", "docs/setup.md", 1, "document"),
                   # a Markdown heading named like the target file's stem
                   node("setup_config", "config", "docs/setup.md", 1, "document"),
                   node("setup_defaults", "Defaults", "docs/setup.md", 5, "document")],
         "links": []},
        Path("."),
    )


def _outline(target: str) -> list[str]:
    out, err = io.StringIO(), io.StringIO()
    terse.cmd_outline(_outline_graph(), target, out, err)
    return out.getvalue().splitlines()


def test_outline_ignores_a_heading_named_like_the_file():
    # `# config` in docs/setup.md is not the file config.py.
    assert _outline("config.py") == ["config.py:1  load()"]


def test_outline_bare_stem_finds_the_file_not_a_same_named_symbol():
    assert _outline("config") == ["config.json:2  debug", "config.py:1  load()"]


def test_outline_of_the_doc_still_lists_its_headings():
    assert _outline("setup.md") == ["docs/setup.md:1  config", "docs/setup.md:5  Defaults"]


def test_outline_bare_target_with_a_dotted_stem():
    # `foo.test` is the stem of foo.test.ts, not a file name with an extension.
    graph = terse.TerseGraph(
        {"nodes": [{"id": "ft", "label": "foo.test.ts", "source_file": "foo.test.ts",
                    "source_location": "L1", "file_type": "code"},
                   {"id": "ft_it", "label": "it_works()", "source_file": "foo.test.ts",
                    "source_location": "L3", "file_type": "code"}],
         "links": []},
        Path("."),
    )
    for target in ("foo.test", "foo.test.ts"):
        out, err = io.StringIO(), io.StringIO()
        assert terse.cmd_outline(graph, target, out, err) == terse.EXIT_OK, target
        assert out.getvalue().splitlines() == ["foo.test.ts:3  it_works()"]


def test_outline_exact_file_name_wins_over_a_longer_name_with_that_stem():
    # `config.py` names config.py, not config.py.json (whose stem is config.py).
    graph = terse.TerseGraph(
        {"nodes": [{"id": "c", "label": "load()", "source_file": "config.py",
                    "source_location": "L1", "file_type": "code"},
                   {"id": "cj", "label": "debug", "source_file": "config.py.json",
                    "source_location": "L2", "file_type": "code"}],
         "links": []},
        Path("."),
    )
    out, err = io.StringIO(), io.StringIO()
    assert terse.cmd_outline(graph, "config.py", out, err) == terse.EXIT_OK
    assert out.getvalue().splitlines() == ["config.py:1  load()"]
def test_callers_depth_groups_children_under_their_own_caller(tmp_path, monkeypatch):
    monkeypatch.setattr(terse, "_run_rg", lambda *_a, **_k: [])
    src = tmp_path / "src"
    src.mkdir()
    out_dir = tmp_path / "graphify-out"
    out_dir.mkdir()
    (out_dir / ".graphify_root").write_text(str(src), encoding="utf-8")
    graph = {
        "directed": True,
        "multigraph": False,
        "nodes": [
            {"id": "target", "label": "target()", "source_file": "t.py",
             "source_location": "L1", "file_type": "code", "_callable": True},
            {"id": "caller1", "label": "caller1()", "source_file": "a.py",
             "source_location": "L1", "file_type": "code", "_callable": True},
            {"id": "caller2", "label": "caller2()", "source_file": "b.py",
             "source_location": "L1", "file_type": "code", "_callable": True},
            {"id": "top1", "label": "top1()", "source_file": "top1.py",
             "source_location": "L1", "file_type": "code", "_callable": True},
            {"id": "top2", "label": "top2()", "source_file": "top2.py",
             "source_location": "L1", "file_type": "code", "_callable": True},
        ],
        "links": [
            {"source": "caller1", "target": "target", "relation": "calls",
             "source_file": "a.py", "source_location": "L10"},
            {"source": "caller1", "target": "target", "relation": "calls",
             "source_file": "a.py", "source_location": "L12"},
            {"source": "caller2", "target": "target", "relation": "calls",
             "source_file": "b.py", "source_location": "L20"},
            {"source": "top1", "target": "caller1", "relation": "calls",
             "source_file": "top1.py", "source_location": "L5"},
            {"source": "top2", "target": "caller2", "relation": "calls",
             "source_file": "top2.py", "source_location": "L6"},
            # Cycle back to target must not loop infinitely.
            {"source": "target", "target": "caller1", "relation": "calls",
             "source_file": "t.py", "source_location": "L2"},
        ],
    }
    gp = out_dir / "graph.json"
    gp.write_text(json.dumps(graph), encoding="utf-8")

    expected = [
        "a.py:10  caller1()",
        "  t.py:2  target()",
        "  top1.py:5  top1()",
        "a.py:12  caller1()",
        "b.py:20  caller2()",
        "  top2.py:6  top2()",
    ]
    for depth in ("2", "3"):
        code, out, err = run("callers", "target", "--depth", depth, graph=str(gp))
        assert code == terse.EXIT_OK, err
        tree_lines = [line for line in out.splitlines() if not line.startswith("rg ")]
        assert tree_lines == expected

# --- chain FROM TO where the path returns to FROM (recursion) -----------------
def _recursive_graph() -> "terse.TerseGraph":
    def fn(nid, line):
        return {"id": nid, "label": f"{nid}()", "source_file": "m.py",
                "source_location": f"L{line}", "file_type": "code", "_callable": True}

    def call(src, tgt, line):
        return {"_src": src, "_tgt": tgt, "source": src, "target": tgt,
                "relation": "calls", "source_file": "m.py", "source_location": f"L{line}"}
    return terse.TerseGraph(
        {"nodes": [fn("fact", 1), fn("f", 5), fn("g", 9), fn("h", 13)],
         "links": [call("fact", "fact", 2), call("f", "g", 6),
                   call("g", "f", 10), call("h", "f", 14)]},
        Path("."),
    )


@pytest.mark.parametrize(
    ("src", "dst", "expected"),
    [
        ("fact", "fact", ["m.py:2  fact() -> fact()"]),
        ("f", "f", ["m.py:6  f() -> g()", "m.py:10  g() -> f()"]),
        ("g", "g", ["m.py:10  g() -> f()", "m.py:6  f() -> g()"]),
        ("h", "g", ["m.py:14  h() -> f()", "m.py:6  f() -> g()"]),
    ],
)
def test_chain_finds_a_path_back_to_a_recursive_start(src, dst, expected):
    out, err = io.StringIO(), io.StringIO()
    assert terse.cmd_chain(_recursive_graph(), src, dst, out, err) == terse.EXIT_OK
    assert out.getvalue().splitlines() == expected


def test_chain_to_self_without_recursion_has_no_path():
    out, err = io.StringIO(), io.StringIO()
    assert terse.cmd_chain(_recursive_graph(), "h", "h", out, err) == terse.EXIT_OK
    assert out.getvalue().startswith("no call path")


def test_terse_ignores_null_and_empty_src_tgt_markers(tmp_path):
    graph = {
        "directed": True,
        "multigraph": False,
        "nodes": [
            {"id": "caller", "label": "caller()", "source_file": "a.py", "source_location": "L1", "file_type": "code"},
            {"id": "callee", "label": "callee()", "source_file": "b.py", "source_location": "L2", "file_type": "code"},
        ],
        "links": [
            {
                "source": "caller",
                "target": "callee",
                "_src": None,
                "_tgt": "",
                "relation": "calls",
                "source_file": "a.py",
                "source_location": "L1",
            }
        ],
    }
    gp = tmp_path / "graph.json"
    gp.write_text(json.dumps(graph), encoding="utf-8")

    code, out, _ = run("callers", "callee", graph=str(gp))
    assert code == terse.EXIT_OK
    assert "a.py:1  caller()" in out

    code, out, _ = run("callees", "caller", graph=str(gp))
    assert code == terse.EXIT_OK
    assert "b.py:2" in out or "callee()" in out

    assert terse.TerseGraph.edge_src({"_src": 0, "source": "fallback"}) == "0"
# --------------------------------------------------------------------------- #
# FILE:NAME with a path qualifier (same basename in two directories)
# --------------------------------------------------------------------------- #
@pytest.fixture()
def same_basename_graph(tmp_path: Path) -> str:
    """Two `helper()` definitions in `a/util.py` and `b/util.py`, and a caller of
    the first. The basename `util.py` cannot tell them apart; the path can."""
    src = tmp_path / "src"
    for d, body in (("a", "    return x\n"), ("b", "    return -x\n")):
        (src / d).mkdir(parents=True)
        (src / d / "util.py").write_text("def helper(x):\n" + body, encoding="utf-8")
    (src / "a" / "main.py").write_text(
        "from a.util import helper\n\ndef go():\n    return helper(1)\n", encoding="utf-8")
    out = tmp_path / "graphify-out"
    out.mkdir()
    (out / ".graphify_root").write_text(str(src), encoding="utf-8")
    nodes = [
        {"id": "a_util_helper", "label": "helper()", "source_file": "a/util.py",
         "source_location": "L1", "file_type": "code", "_callable": True},
        {"id": "b_util_helper", "label": "helper()", "source_file": "b/util.py",
         "source_location": "L1", "file_type": "code", "_callable": True},
        {"id": "a_main_go", "label": "go()", "source_file": "a/main.py",
         "source_location": "L3", "file_type": "code", "_callable": True},
    ]
    links = [{"source": "a_main_go", "target": "a_util_helper", "relation": "calls",
              "source_file": "a/main.py", "source_location": "L4"}]
    gp = out / "graph.json"
    gp.write_text(json.dumps({"directed": True, "multigraph": False,
                              "nodes": nodes, "links": links}), encoding="utf-8")
    return str(gp)


@pytest.mark.parametrize(
    ("qualifier", "expected"),
    [
        ("a/util.py:helper", "a/util.py:1  def helper(x):"),
        ("b/util.py:helper", "b/util.py:1  def helper(x):"),
        ("b/util:helper", "b/util.py:1  def helper(x):"),
        ("./a/util.py:helper", "a/util.py:1  def helper(x):"),
        ("a\\util.py:helper", "a/util.py:1  def helper(x):"),
    ],
)
def test_def_path_qualifier_picks_one_of_same_basename(same_basename_graph, qualifier, expected):
    code, out, err = run("def", qualifier, graph=same_basename_graph)
    assert code == terse.EXIT_OK, err
    assert out.strip() == expected


def test_basename_qualifier_still_lists_both(same_basename_graph):
    code, out, err = run("def", "util.py:helper", graph=same_basename_graph)
    assert code == terse.EXIT_OK
    assert len(out.strip().splitlines()) == 2


def test_callers_path_qualifier_is_not_ambiguous(same_basename_graph, monkeypatch):
    """The ambiguity message offers FILE:NAME; the path it prints must work."""
    monkeypatch.setattr(terse, "_run_rg", lambda *a, **k: [])
    code, out, err = run("callers", "helper", graph=same_basename_graph)
    assert code != terse.EXIT_OK and "ambiguous" in err
    code, out, err = run("callers", "a/util.py:helper", graph=same_basename_graph)
    assert code == terse.EXIT_OK, err
    assert out.splitlines()[0] == "a/main.py:4  go()"


def test_path_qualifier_matches_only_whole_components(same_basename_graph):
    # `til.py` is a suffix of `util.py` but not a path component.
    code, out, err = run("def", "a/til.py:helper", graph=same_basename_graph)
    assert code == terse.EXIT_NOT_FOUND


def test_def_absolute_path_qualifier(same_basename_graph):
    """An absolute FILE under the graph root selects that file (it is made
    root-relative before matching), as a basename qualifier always could."""
    src = Path(same_basename_graph).parent.parent / "src"
    code, out, err = run("def", f"{src / 'b' / 'util.py'}:helper", graph=same_basename_graph)
    assert code == terse.EXIT_OK, err
    assert out.strip() == "b/util.py:1  def helper(x):"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("C:\\proj\\a\\util.py:helper", ("C:\\proj\\a\\util.py", "helper")),
        ("c:/proj/a/util.py:helper", ("c:/proj/a/util.py", "helper")),
        ("C:\\proj\\a\\util.py", (None, "C:\\proj\\a\\util.py")),
        ("ns::f", (None, "ns::f")),
    ],
)
def test_parse_name_keeps_a_drive_letter_in_the_file_part(name, expected):
    assert terse._parse_name(name) == expected


def test_drive_letter_qualifier_is_made_root_relative():
    root = Path("C:/proj")
    assert terse._qualifier_path(root, "C:\\proj\\a\\util.py") == "a/util.py"
    assert terse._qualifier_path(root, "c:/PROJ/a/util.py") == "a/util.py"


def _windows_graph() -> "terse.TerseGraph":
    def n(nid, sf):
        return {"id": nid, "label": "helper()", "source_file": sf,
                "source_location": "L1", "file_type": "code", "_callable": True}
    return terse.TerseGraph(
        {"nodes": [n("a_helper", "a/util.py"), n("b_helper", "b/util.py")],
         "links": []},
        Path("C:/proj"),
    )


@pytest.mark.parametrize(
    "name",
    ["C:\\Proj\\A\\Util.py:helper", "c:/PROJ/a/UTIL.PY:helper", "C:\\proj\\A\\util:helper"],
)
def test_drive_letter_qualifier_ignores_case_like_windows(name):
    # Windows paths are case-insensitive, so a drive-letter qualifier selects the
    # recorded file whatever the casing of its directories and file name.
    assert [x["id"] for x in terse.resolve(_windows_graph(), name)] == ["a_helper"]


def test_relative_path_qualifier_stays_case_sensitive():
    # Only a drive-letter path says "Windows"; a relative one keeps exact casing.
    assert terse.resolve(_windows_graph(), "A/util.py:helper") == []


# --------------------------------------------------------------------------- #
# importers with a path target (same basename in two directories)
# --------------------------------------------------------------------------- #
@pytest.fixture()
def two_index_graph(tmp_path: Path) -> str:
    """`web/x/index.ts` and `web/y/index.ts`, each imported by its own file."""
    src = tmp_path / "src"
    for d, sym in (("x", "X"), ("y", "Y")):
        (src / "web" / d).mkdir(parents=True)
        (src / "web" / d / "index.ts").write_text(f"export const {sym} = 1;\n", encoding="utf-8")
        (src / "web" / f"a{d}.ts").write_text(
            f'import {{ {sym} }} from "./{d}";\nexport const a{d} = {sym};\n', encoding="utf-8")
    out = tmp_path / "graphify-out"
    out.mkdir()
    (out / ".graphify_root").write_text(str(src), encoding="utf-8")
    nodes, links = [], []
    for d, sym in (("x", "X"), ("y", "Y")):
        nodes += [
            {"id": f"web_{d}_index", "label": "index.ts", "source_file": f"web/{d}/index.ts",
             "source_location": "L1", "file_type": "code"},
            {"id": f"web_{d}_index_{d}", "label": sym, "source_file": f"web/{d}/index.ts",
             "source_location": "L1", "file_type": "code"},
            {"id": f"web_a{d}", "label": f"a{d}.ts", "source_file": f"web/a{d}.ts",
             "source_location": "L1", "file_type": "code"},
        ]
        links.append({"source": f"web_a{d}", "target": f"web_{d}_index_{d}", "relation": "imports",
                      "source_file": f"web/a{d}.ts", "source_location": "L1"})
    gp = out / "graph.json"
    gp.write_text(json.dumps({"directed": True, "multigraph": False,
                              "nodes": nodes, "links": links}), encoding="utf-8")
    return str(gp)


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("web/x/index.ts", "web/ax.ts:1"),
        ("web/y/index.ts", "web/ay.ts:1"),
        ("./web/x/index.ts", "web/ax.ts:1"),
        ("web/x/index", "web/ax.ts:1"),
        ("x/index.ts", "web/ax.ts:1"),
        ("web\\y\\index.ts", "web/ay.ts:1"),
    ],
)
def test_importers_path_target_reports_only_that_file(two_index_graph, target, expected):
    code, out, err = run("importers", target, graph=two_index_graph)
    assert code == terse.EXIT_OK, err
    assert out.split() == [expected]


def test_importers_basename_target_still_matches_every_file(two_index_graph):
    code, out, err = run("importers", "index.ts", graph=two_index_graph)
    assert code == terse.EXIT_OK
    assert out.split() == ["web/ax.ts:1", "web/ay.ts:1"]


def test_importers_unknown_path_not_found(two_index_graph):
    code, out, err = run("importers", "web/z/index.ts", graph=two_index_graph)
    assert code == terse.EXIT_NOT_FOUND


def _relabel_file_nodes(graph_path: str) -> None:
    """Give the two index.ts file nodes the disambiguated labels the extractor
    writes for same-named files (`x/index.ts`, `y/index.ts`)."""
    gp = Path(graph_path)
    g = json.loads(gp.read_text(encoding="utf-8"))
    for n in g["nodes"]:
        if n["id"] in ("web_x_index", "web_y_index"):
            n["label"] = n["source_file"].split("/", 1)[1]
    gp.write_text(json.dumps(g), encoding="utf-8")


@pytest.mark.parametrize("target", ["web/x/index.ts", "./web/x/index.ts", "x/index.ts"])
def test_outline_path_target_lists_only_that_file(two_index_graph, target):
    _relabel_file_nodes(two_index_graph)
    code, out, err = run("outline", target, graph=two_index_graph)
    assert code == terse.EXIT_OK, err
    assert out.strip().splitlines() == ["web/x/index.ts:1  X"]


def test_outline_basename_target_still_lists_every_file(two_index_graph):
    _relabel_file_nodes(two_index_graph)
    code, out, err = run("outline", "index.ts", graph=two_index_graph)
    assert code == terse.EXIT_OK
    assert out.strip().splitlines() == ["web/x/index.ts:1  X", "web/y/index.ts:1  Y"]


def test_outline_unknown_path_not_found(two_index_graph):
    code, out, err = run("outline", "web/z/index.ts", graph=two_index_graph)
    assert code == terse.EXIT_NOT_FOUND


@pytest.mark.parametrize("cmd", ["importers", "outline"])
def test_absolute_path_target_under_the_root(two_index_graph, cmd):
    """An absolute path to a file under the graph root is made root-relative,
    so it finds the file instead of "not found"."""
    src = Path(two_index_graph).parent.parent / "src"
    code, out, err = run(cmd, str(src / "web" / "x" / "index.ts"), graph=two_index_graph)
    assert code == terse.EXIT_OK, err
    expected = ["web/ax.ts:1"] if cmd == "importers" else ["web/x/index.ts:1", "X"]
    assert out.split() == expected


def test_drive_letter_importers_and_outline_targets_ignore_case(two_index_graph):
    # A Windows path target is case-insensitive, like a drive-letter FILE qualifier.
    raw = json.loads(Path(two_index_graph).read_text(encoding="utf-8"))
    graph = terse.TerseGraph(raw, Path("C:/proj"))
    out, err = io.StringIO(), io.StringIO()
    assert terse.cmd_importers(graph, "C:\\Proj\\Web\\X\\Index.ts", out, err) == terse.EXIT_OK
    assert out.getvalue().split() == ["web/ax.ts:1"]
    out, err = io.StringIO(), io.StringIO()
    assert terse.cmd_outline(graph, "c:/PROJ/web/Y/INDEX.TS", out, err) == terse.EXIT_OK
    assert "web/y/index.ts" in out.getvalue() and "web/x" not in out.getvalue()
    # A relative path keeps exact casing.
    assert terse.cmd_importers(graph, "Web/X/index.ts", io.StringIO(), io.StringIO()) \
        == terse.EXIT_NOT_FOUND


@pytest.mark.parametrize("target", ["@angular/core", "pkg/mod#node"])
def test_importers_slash_target_still_matches_an_id_or_external_module(target):
    # A scoped package is an external module node (no source_file) whose label
    # contains `/`; a node id may contain `/` too. Neither is a path target.
    graph = terse.TerseGraph(
        {"nodes": [{"id": "ext", "label": "@angular/core", "source_file": "",
                    "file_type": "code"},
                   {"id": "pkg/mod#node", "label": "mod", "source_file": "",
                    "file_type": "code"},
                   {"id": "app", "label": "app.ts", "source_file": "app.ts",
                    "source_location": "L1", "file_type": "code"}],
         "links": [{"source": "app", "target": "ext", "relation": "imports",
                    "source_file": "app.ts", "source_location": "L1"},
                   {"source": "app", "target": "pkg/mod#node", "relation": "imports",
                    "source_file": "app.ts", "source_location": "L2"}]},
        Path("."),
    )
    out, err = io.StringIO(), io.StringIO()
    assert terse.cmd_importers(graph, target, out, err) == terse.EXIT_OK, err.getvalue()
    assert out.getvalue().split() == ["app.ts:1" if target.startswith("@") else "app.ts:2"]
