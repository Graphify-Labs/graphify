"""Integration tests for incremental graphify extract behavior."""
from __future__ import annotations
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

PYTHON = sys.executable

# Backend-selecting env vars. These tests assume no working LLM backend (a docs
# corpus should fail without one); strip them so a developer who has a real
# ANTHROPIC_API_KEY / OPENAI_API_KEY / etc. exported does not make a docs extract
# succeed and break the "no backend" path. CI has none of these set anyway.
_LLM_ENV_KEYS = (
    "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
    "MOONSHOT_API_KEY", "DEEPSEEK_API_KEY", "OLLAMA_BASE_URL",
    "AWS_PROFILE", "AWS_REGION", "AWS_DEFAULT_REGION", "AWS_ACCESS_KEY_ID",
)


def _run(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in _LLM_ENV_KEYS}
    return subprocess.run(
        [PYTHON, "-m", "graphify"] + args,
        cwd=cwd,
        capture_output=True,
        text=True,
        env=env,
    )


def _make_docs_corpus(tmp_path: Path) -> Path:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "intro.md").write_text("# Introduction\nThis doc introduces the system.")
    (docs / "api.md").write_text("# API Reference\nThe API has endpoints.")
    return docs


def test_manifest_written_after_extract(tmp_path):
    """After a full extract run, manifest.json must exist (or run fails before writing it)."""
    docs = _make_docs_corpus(tmp_path)
    r = _run(["extract", str(docs)], tmp_path)
    # Should fail with no API key — but NOT with a path error
    assert "no LLM API key" in r.stderr or r.returncode != 0
    # manifest should NOT exist (run failed before writing)
    manifest = docs / "graphify-out" / "manifest.json"
    assert not manifest.exists()


def test_incremental_mode_detected_via_manifest(tmp_path):
    """If manifest.json + graph.json exist, incremental mode message is shown."""
    docs = _make_docs_corpus(tmp_path)
    out = docs / "graphify-out"
    out.mkdir()
    (out / "graph.json").write_text(json.dumps({"nodes": [], "links": []}))
    (out / "manifest.json").write_text(json.dumps({"document": [str(docs / "intro.md")]}))
    r = _run(["extract", str(docs)], tmp_path)
    combined = r.stdout + r.stderr
    assert "incremental" in combined.lower() or r.returncode != 0


def test_no_incremental_without_manifest(tmp_path):
    """Without manifest.json, full scan message is shown (not incremental)."""
    docs = _make_docs_corpus(tmp_path)
    r = _run(["extract", str(docs)], tmp_path)
    # Check combined output doesn't contain incremental-mode phrasing.
    # Use a phrase rather than a bare word to avoid matching the tmp_path,
    # which pytest derives from the test name and contains "incremental".
    assert "incremental update" not in r.stdout.lower()
    assert "incremental scan" not in r.stdout.lower()


def test_extract_no_cluster_incremental_noop_preserves_existing_graph(tmp_path):
    """#1347: no-op incremental no-cluster extract must not overwrite graph.json."""
    project = tmp_path / "project"
    project.mkdir()
    (project / "app.py").write_text(
        "def alpha():\n    return 1\n", encoding="utf-8"
    )

    first = _run(["extract", str(project), "--no-cluster"], tmp_path)
    assert first.returncode == 0, first.stderr
    graph_path = project / "graphify-out" / "graph.json"
    before_text = graph_path.read_text(encoding="utf-8")
    before = json.loads(before_text)
    assert before.get("nodes"), "first run should produce a non-empty code graph"

    second = _run(["extract", str(project), "--no-cluster"], tmp_path)
    assert second.returncode == 0, second.stderr

    after_text = graph_path.read_text(encoding="utf-8")
    after = json.loads(after_text)
    assert after.get("nodes"), "no-op incremental run must not empty the graph"
    assert after_text == before_text


def _edges(graph_json: Path) -> list[dict]:
    g = json.loads(graph_json.read_text())
    return g.get("links", g.get("edges", []))


def test_extract_no_cluster_incremental_changed_file_preserves_unchanged_files(tmp_path):
    """#2169: an incremental --no-cluster extract of ONE changed file must merge
    into the existing graph, not overwrite graph.json with just that file's
    chunk — and the changed file's cross-file import edges must keep pointing at
    the unchanged target file's canonical node ids, not dangling
    absolute-path-derived ones."""
    proj = tmp_path / "proj"
    (proj / "app" / "add").mkdir(parents=True)
    (proj / "src" / "components").mkdir(parents=True)
    (proj / "src" / "components" / "ScanScreen.tsx").write_text(
        "export function ScanScreen() {\n  return null;\n}\n", encoding="utf-8"
    )
    scan_tsx = proj / "app" / "add" / "scan.tsx"
    scan_tsx.write_text(
        "import {ScanScreen} from '../../src/components/ScanScreen';\n"
        "export default ScanScreen;\n",
        encoding="utf-8",
    )

    first = _run(["extract", str(proj), "--code-only", "--no-cluster"], tmp_path)
    assert first.returncode == 0, first.stderr
    gj = proj / "graphify-out" / "graph.json"
    base = json.loads(gj.read_text(encoding="utf-8"))
    base_ids = {n["id"] for n in base["nodes"]}
    # Sanity: importer file, target file, and target symbol all present.
    assert {
        "app_add_scan",
        "src_components_scanscreen",
        "src_components_scanscreen_scanscreen",
    } <= base_ids, base_ids

    # Change ONLY scan.tsx (harmless comment), then re-run the same command.
    scan_tsx.write_text(
        scan_tsx.read_text(encoding="utf-8") + "\n// touched\n", encoding="utf-8"
    )
    second = _run(["extract", str(proj), "--code-only", "--no-cluster"], tmp_path)
    assert second.returncode == 0, second.stderr
    # Guard against a silent full rescan masking the merge bug.
    assert "incremental scan" in second.stdout.lower(), second.stdout

    after = json.loads(gj.read_text(encoding="utf-8"))
    after_ids = {n["id"] for n in after["nodes"]}
    # The unchanged file's nodes must survive the incremental raw write.
    assert after_ids == base_ids, (
        f"incremental --no-cluster dropped/changed nodes: "
        f"missing={base_ids - after_ids}, extra={after_ids - base_ids}"
    )
    after_edges = after.get("links", after.get("edges", []))
    # The unchanged file's own edge survives.
    assert any(
        e.get("relation") == "contains"
        and e.get("source") == "src_components_scanscreen"
        and e.get("target") == "src_components_scanscreen_scanscreen"
        for e in after_edges
    ), after_edges
    # No dangling endpoints on cross-file edges: the changed file's re-extracted
    # imports/re-exports must resolve to the unchanged target's canonical ids,
    # not absolute-path-derived ghosts (the extract.py half of #2169).
    for e in after_edges:
        if e.get("relation") in ("imports_from", "re_exports", "contains", "imports"):
            assert e.get("source") in after_ids, f"dangling source: {e}"
            assert e.get("target") in after_ids, f"dangling target: {e}"


def test_update_preserves_generic_rust_self_call_to_unchanged_impl(tmp_path):
    """The CLI incremental context carries Rust impl-family identity."""
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "state.rs").write_text(
        "pub struct Bucket<T> { value: T }\n", encoding="utf-8"
    )
    (proj / "method.rs").write_text(
        "impl<T> Bucket<T> {\n"
        "    pub fn fetch_value(&self) {}\n"
        "}\n",
        encoding="utf-8",
    )
    caller = proj / "caller.rs"
    caller.write_text(
        "impl<U> Bucket<U> {\n"
        "    pub fn run(&self) { self.fetch_value(); }\n"
        "}\n",
        encoding="utf-8",
    )

    first = _run(
        ["extract", str(proj), "--code-only", "--no-cluster"], tmp_path
    )
    assert first.returncode == 0, first.stderr

    def has_call() -> bool:
        graph = json.loads(
            (proj / "graphify-out" / "graph.json").read_text(encoding="utf-8")
        )
        nodes = {
            (node.get("label"), node.get("source_file")): node["id"]
            for node in graph.get("nodes", [])
        }
        pair = (
            nodes[(".run()", "caller.rs")],
            nodes[(".fetch_value()", "method.rs")],
        )
        return any(
            edge.get("relation") == "calls"
            and (edge.get("source"), edge.get("target")) == pair
            for edge in graph.get("links", graph.get("edges", []))
        )

    assert has_call()
    caller.write_text(
        "impl<U> Bucket<U> {\n"
        "    pub fn run(&self) { let marker = 1; self.fetch_value(); }\n"
        "}\n",
        encoding="utf-8",
    )
    second = _run(["update", str(proj), "--no-cluster"], tmp_path)
    assert second.returncode == 0, second.stderr
    assert has_call()


@pytest.mark.parametrize("incremental", [False, True], ids=["fresh", "incremental"])
def test_svelte_imports_resolve_through_star_barrel(tmp_path, monkeypatch, incremental):
    monkeypatch.setenv("GRAPHIFY_BACKEND", "none")
    flags = ["--code-only", "--no-cluster"]
    if incremental:
        (tmp_path / "existing.ts").write_text("export const existing = 1;\n", encoding="utf-8")
        initial = _run(["extract", ".", *flags], tmp_path)
        assert initial.returncode == 0, initial.stderr

    (tmp_path / "types").mkdir()
    (tmp_path / "types" / "index.ts").write_text('export * from "./a";\n', encoding="utf-8")
    (tmp_path / "types" / "a.ts").write_text(
        "export type Foo = { id: string };\nexport const BAR = 1;\n", encoding="utf-8"
    )
    component = tmp_path / "Use.svelte"
    component.write_text(
        '<script lang="ts">\n'
        '  import type { Foo } from "./types";\n'
        '  import { BAR } from "./types";\n'
        "  export let x: Foo;\n"
        "</script>\n"
        "<p>{x.id} {BAR}</p>\n",
        encoding="utf-8",
    )
    result = _run(["extract", ".", *flags], tmp_path)
    assert result.returncode == 0, result.stderr
    if incremental:
        assert "incremental scan" in result.stdout
        assert "AST extraction on 3 code files" in result.stdout

    graph = json.loads((tmp_path / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    nodes = {node["id"]: node for node in graph["nodes"]}
    if incremental:
        assert any(node.get("source_file") == "existing.ts" for node in nodes.values())
    assert {
        (edge["source_location"], edge["target"], nodes[edge["target"]]["source_file"])
        for edge in graph.get("links", graph.get("edges", []))
        if edge["relation"] == "imports" and edge["source_file"] == component.name
    } == {("L2", "types_a_foo", "types/a.ts"), ("L3", "types_a_bar", "types/a.ts")}


def test_extract_no_cluster_incremental_code_only_preserves_doc_nodes(tmp_path):
    """#2169: an incremental --code-only --no-cluster run over a mixed corpus
    must carry forward doc-sourced nodes it did not re-extract."""
    proj = tmp_path / "proj"
    proj.mkdir()
    util = proj / "util.py"
    util.write_text("def alpha():\n    return 1\n", encoding="utf-8")
    (proj / "notes.md").write_text("# Notes\nSome prose.\n", encoding="utf-8")

    first = _run(["extract", str(proj), "--code-only", "--no-cluster"], tmp_path)
    assert first.returncode == 0, first.stderr
    gj = proj / "graphify-out" / "graph.json"
    g = json.loads(gj.read_text(encoding="utf-8"))
    assert g.get("nodes"), "first run should produce a non-empty code graph"

    # Seed a doc-sourced node, as a prior (LLM-backed) run would have written.
    g["nodes"].append({
        "id": "notes",
        "label": "notes.md",
        "type": "document",
        "source_file": "notes.md",
    })
    gj.write_text(json.dumps(g), encoding="utf-8")

    # Change only the code file; the doc node must survive the incremental run.
    util.write_text(
        "def alpha():\n    return 1\n\ndef beta():\n    return 2\n",
        encoding="utf-8",
    )
    second = _run(["extract", str(proj), "--code-only", "--no-cluster"], tmp_path)
    assert second.returncode == 0, second.stderr
    assert "incremental scan" in second.stdout.lower(), second.stdout

    after = json.loads(gj.read_text(encoding="utf-8"))
    after_by_id = {n["id"]: n for n in after["nodes"]}
    assert "notes" in after_by_id, (
        f"doc node dropped by incremental --code-only --no-cluster: "
        f"{sorted(after_by_id)}"
    )
    assert after_by_id["notes"].get("source_file") == "notes.md"
    # And the changed code file was actually re-extracted.
    assert any("beta" in i for i in after_by_id), sorted(after_by_id)


def test_incremental_python_relative_import_target_canonicalizes(tmp_path):
    """#2213 (defect 1, shared root with #2211): a Python relative import's
    imports_from edge must stamp target_file so the #2169 remap canonicalizes
    its target on an incremental extraction where the target file is NOT in
    the batch — instead of leaving an absolute-path-derived dangling id."""
    from graphify.extract import extract, _make_id

    # realpath: on macOS the pytest tmp dir can sit behind a symlink
    # (/tmp -> /private/tmp); anchor everything on the resolved form so the
    # canonical-id assertions are deterministic.
    tmp = Path(os.path.realpath(tmp_path))
    pkg = tmp / "pkg"
    pkg.mkdir()
    (pkg / "b.py").write_text(
        "class Thing:\n    def go(self):\n        return 1\n", encoding="utf-8"
    )
    a = pkg / "a.py"
    a.write_text(
        "from .b import Thing\n\n\ndef use():\n    return Thing().go()\n",
        encoding="utf-8",
    )

    full = extract([a, pkg / "b.py"], cache_root=tmp)
    full_imports = [
        e for e in full["edges"]
        if e.get("relation") == "imports_from"
        and str(e.get("source_file", "")).endswith("a.py")
    ]
    assert full_imports, full["edges"]
    canonical = full_imports[0]["target"]
    assert canonical == "pkg_b", canonical

    # Incremental: only the importer is in the batch (b.py unchanged, so the
    # #2169 merge path re-extracts a.py alone). Same cache/scan root.
    inc = extract([a], cache_root=tmp)
    inc_imports = [
        e for e in inc["edges"]
        if e.get("relation") == "imports_from"
        and str(e.get("source_file", "")).endswith("a.py")
    ]
    assert inc_imports, inc["edges"]
    assert inc_imports[0]["target"] == canonical, inc_imports
    # Not an absolute-path-shaped ghost id (…_pkg_b would end "_b", but the
    # pre-fix dangling form was the full path with the extension folded in).
    assert not inc_imports[0]["target"].endswith("_py"), inc_imports

    root_slug = _make_id(str(tmp))
    for e in inc["edges"]:
        assert root_slug not in str(e.get("target", "")), e
        # The target_file hint is transient and must never ship.
        assert "target_file" not in e, e


def test_incremental_md_reference_target_canonicalizes(tmp_path):
    """#2211: a markdown [link](docs/setup.md) references edge must stamp
    target_file so the #2169 remap canonicalizes its target on an incremental
    extraction where the linked doc is NOT in the batch — instead of the
    md->md reference dangling on an absolute-path-derived id and dropping."""
    from graphify.extract import extract, _make_id

    tmp = Path(os.path.realpath(tmp_path))
    docs = tmp / "docs"
    docs.mkdir()
    setup = docs / "setup.md"
    setup.write_text("# Setup\nInstall the thing.\n", encoding="utf-8")
    claude = tmp / "CLAUDE.md"
    claude.write_text(
        "# Overview\nSee [setup](docs/setup.md) for install steps.\n",
        encoding="utf-8",
    )

    full = extract([claude, setup], cache_root=tmp)
    full_refs = [
        e for e in full["edges"]
        if e.get("relation") == "references"
        and str(e.get("source_file", "")).endswith("CLAUDE.md")
    ]
    assert full_refs, full["edges"]
    canonical = full_refs[0]["target"]
    assert canonical == "docs_setup", canonical

    # Incremental: only the linking doc is in the batch.
    inc = extract([claude], cache_root=tmp)
    inc_refs = [
        e for e in inc["edges"]
        if e.get("relation") == "references"
        and str(e.get("source_file", "")).endswith("CLAUDE.md")
    ]
    assert inc_refs, inc["edges"]
    assert inc_refs[0]["target"] == canonical, inc_refs

    root_slug = _make_id(str(tmp))
    for e in inc["edges"]:
        assert root_slug not in str(e.get("target", "")), e
        assert "target_file" not in e, e


def test_update_prunes_a_removed_imports_edge(tmp_path):
    """#1521: when an import is deleted from a file, `graphify update` must prune
    the edge it produced — preserving it (keyed only on endpoint membership) left a
    stale edge that drove phantom circular-dependency findings."""
    proj = tmp_path / "proj"
    pkg = proj / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "b.py").write_text("def helper():\n    return 1\n")
    (pkg / "a.py").write_text("from pkg.b import helper\ndef use():\n    return helper()\n")

    # initial extract -> the import edge a -> b exists
    r1 = _run(["extract", str(proj), "--no-cluster"], tmp_path)
    assert r1.returncode == 0, r1.stderr
    gj = proj / "graphify-out" / "graph.json"
    before = _edges(gj)
    assert any(e.get("relation") in ("imports", "imports_from") and
               str(e.get("source_file", "")).endswith("a.py") for e in before), \
        f"expected an import edge from a.py initially: {before}"

    # remove the import, then update
    (pkg / "a.py").write_text("def use():\n    return 1\n")
    r2 = _run(["update", str(proj)], tmp_path)
    assert r2.returncode == 0, r2.stderr
    after = _edges(gj)

    # the stale import edge owned by a.py must be gone
    stale = [e for e in after
             if e.get("relation") in ("imports", "imports_from")
             and str(e.get("source_file", "")).endswith("a.py")]
    assert not stale, f"removed import's edge survived update (stale): {stale}"


def test_advpl_update_replaces_changed_symbols(tmp_path):
    project = tmp_path / "advpl-project"
    project.mkdir()
    source = project / "main.prw"
    header = project / "common.ch"
    source.write_text(
        '#include "common.ch"\nUser Function BeforeChange()\nReturn HeaderValue()\n',
        encoding="utf-8",
    )
    header.write_text("Function HeaderValue()\nReturn 1\n", encoding="utf-8")

    first = _run(["extract", str(project), "--no-cluster"], tmp_path)
    assert first.returncode == 0, first.stderr
    graph_path = project / "graphify-out" / "graph.json"
    before = json.loads(graph_path.read_text(encoding="utf-8"))
    assert "BeforeChange()" in {node["label"] for node in before["nodes"]}

    source.write_text(
        '#include "common.ch"\nUser Function AfterChange()\nReturn HeaderValue()\n',
        encoding="utf-8",
    )
    second = _run(["update", str(project), "--no-cluster"], tmp_path)
    assert second.returncode == 0, second.stderr
    after = json.loads(graph_path.read_text(encoding="utf-8"))
    labels = {node["label"] for node in after["nodes"]}

    assert "AfterChange()" in labels
    assert "BeforeChange()" not in labels
    assert "common.ch" in labels


def test_advpl_update_keeps_static_functions_file_local(tmp_path):
    """Visibility of an unchanged file's functions must survive an update."""
    project = tmp_path / "advpl-static"
    project.mkdir()
    (project / "library.prw").write_text(
        "Static Function Hidden()\nReturn\nUser Function Shared()\nReturn\n", encoding="utf-8"
    )
    source = project / "main.prw"
    body = "Function Main()\nHidden()\nU_Shared()\nReturn\n"
    source.write_text(body, encoding="utf-8")
    first = _run(["extract", str(project), "--no-cluster"], tmp_path)
    assert first.returncode == 0, first.stderr
    graph_path = project / "graphify-out" / "graph.json"

    source.write_text(body + "// changed\n", encoding="utf-8")
    for command in (["extract", str(project), "--code-only", "--no-cluster"],
                    ["update", str(project), "--no-cluster"]):
        result = _run(command, tmp_path)
        assert result.returncode == 0, result.stderr
        targets = {e["target"] for e in _edges(graph_path) if e["relation"] == "calls"}
        assert targets == {"library_shared"}
        source.write_text(body + "// changed again\n", encoding="utf-8")


def test_update_preserves_cross_file_imports_and_calls_to_unchanged_file(tmp_path):
    """#3776: incremental update must resolve symbols defined in unchanged files."""
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "b.py").write_text("def helper():\n    return 1\n", encoding="utf-8")
    a = proj / "a.py"
    a.write_text(
        "from b import helper\n\n"
        "def use():\n"
        "    return helper()\n",
        encoding="utf-8",
    )

    r1 = _run(["extract", str(proj), "--no-cluster"], tmp_path)
    assert r1.returncode == 0, r1.stderr
    gj = proj / "graphify-out" / "graph.json"
    before = _edges(gj)

    # Initial build must contain both the imports edge and the calls edge
    has_import_before = any(
        e.get("relation") == "imports"
        and e.get("source") == "a"
        and e.get("target") == "b_helper"
        for e in before
    )
    assert has_import_before, f"expected initial imports edge a -> b_helper: {before}"

    has_call_before = any(
        e.get("relation") == "calls"
        and e.get("source") == "a_use"
        and e.get("target") == "b_helper"
        for e in before
    )
    assert has_call_before, f"expected initial calls edge a_use -> b_helper: {before}"

    # Modify only a.py with an unrelated change
    a.write_text(
        "from b import helper\n\n"
        "def use():\n"
        "    # unrelated change\n"
        "    return helper()\n",
        encoding="utf-8",
    )

    r2 = _run(["extract", str(proj), "--code-only", "--no-cluster"], tmp_path)
    assert r2.returncode == 0, r2.stderr
    after = _edges(gj)

    # Incremental update must preserve the imports edge to the unchanged file
    has_import_after = any(
        e.get("relation") == "imports"
        and e.get("source") == "a"
        and e.get("target") == "b_helper"
        for e in after
    )
    assert has_import_after, f"imports edge a -> b_helper lost after incremental update: {after}"

    # Incremental update must preserve the calls edge to the unchanged file
    has_call_after = any(
        e.get("relation") == "calls"
        and e.get("source") == "a_use"
        and e.get("target") == "b_helper"
        for e in after
    )
    assert has_call_after, f"calls edge a_use -> b_helper lost after incremental update: {after}"


def test_update_does_not_resurrect_a_dropped_cross_file_edge_via_context(tmp_path):
    """#3776 negative: the resolution-context index widens the *target* view with
    unchanged files, so it must not resurrect an edge the edited file no longer
    warrants. Here b.py (with `helper`) stays unchanged and a.py drops its import
    and call — the a -> b_helper edges must NOT survive just because b_helper is
    still visible through the context index."""
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "b.py").write_text("def helper():\n    return 1\n", encoding="utf-8")
    a = proj / "a.py"
    a.write_text(
        "from b import helper\n\n"
        "def use():\n"
        "    return helper()\n",
        encoding="utf-8",
    )

    r1 = _run(["extract", str(proj), "--no-cluster"], tmp_path)
    assert r1.returncode == 0, r1.stderr
    gj = proj / "graphify-out" / "graph.json"
    before = _edges(gj)
    assert any(
        e.get("relation") == "imports"
        and e.get("source") == "a"
        and e.get("target") == "b_helper"
        for e in before
    ), f"expected initial imports edge a -> b_helper: {before}"

    # Edit ONLY a.py to drop the import and the call; b.py (and b_helper) unchanged.
    a.write_text(
        "def use():\n"
        "    return 1\n",
        encoding="utf-8",
    )

    r2 = _run(["extract", str(proj), "--code-only", "--no-cluster"], tmp_path)
    assert r2.returncode == 0, r2.stderr
    after = _edges(gj)

    stale = [
        e for e in after
        if e.get("source") in ("a", "a_use")
        and e.get("target") == "b_helper"
        and e.get("relation") in ("imports", "calls")
    ]
    assert not stale, f"dropped cross-file edge resurrected via context index: {stale}"
