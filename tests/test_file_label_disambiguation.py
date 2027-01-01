"""File-node labels are disambiguated when basenames collide (#2032).

In directory-per-entrypoint repos (Supabase Edge Functions, Next.js pages,
Rust mod.rs, Python __init__.py) many files share a basename, so basename-only
file-node labels collide and `explain`/discovery can't tell them apart. When a
basename collides, file nodes get a shortest-unique directory-qualified label;
unique basenames are left bare. Ids/edges are never changed — only labels.
"""
from __future__ import annotations

import networkx as nx
import pytest

from graphify.build import (
    _disambiguate_file_node_labels,
    _is_file_node_label,
    _shortest_unique_suffix,
    disambiguate_file_labels_in_nodes,
)


def test_disambiguate_raw_node_list_for_no_cluster_path():
    """The extract --no-cluster path writes the merged node dicts directly
    (bypassing build_from_json), so the list-based variant must relabel too."""
    nodes = [
        {"id": "po", "label": "index.ts", "file_type": "code", "source_file": "fn/process-order/index.ts"},
        {"id": "sr", "label": "index.ts", "file_type": "code", "source_file": "fn/send-receipt/index.ts"},
        {"id": "m", "label": "main.ts", "file_type": "code", "source_file": "main.ts"},
        {"id": "sym", "label": "handler", "file_type": "code", "source_file": "fn/process-order/index.ts"},
    ]
    disambiguate_file_labels_in_nodes(nodes)
    by_id = {n["id"]: n["label"] for n in nodes}
    assert by_id["po"] == "process-order/index.ts"
    assert by_id["sr"] == "send-receipt/index.ts"
    assert by_id["m"] == "main.ts"
    assert by_id["sym"] == "handler"


def test_is_file_node_label_and_suffix_helpers():
    assert _is_file_node_label("index.ts", "a/b/index.ts")
    assert _is_file_node_label("b/index.ts", "a/b/index.ts")  # qualified form
    assert not _is_file_node_label("index", "a/b/index.ts")   # a symbol, not the file
    assert not _is_file_node_label("helper()", "a/b/index.ts")
    all_sfs = {"supabase/functions/process-order/index.ts",
               "supabase/functions/send-receipt/index.ts"}
    assert _shortest_unique_suffix("supabase/functions/process-order/index.ts", all_sfs) == "process-order/index.ts"
    # root-level file colliding with a nested one keeps the bare basename
    assert _shortest_unique_suffix("index.ts", {"index.ts", "a/index.ts"}) == "index.ts"


def _file_node(nid, sf):
    return (nid, {"label": sf.rsplit("/", 1)[-1], "file_type": "code", "source_file": sf})


def test_colliding_file_labels_are_qualified_uniques_left_bare():
    G = nx.DiGraph()
    for nid, sf in [
        ("po", "supabase/functions/process-order/index.ts"),
        ("sr", "supabase/functions/send-receipt/index.ts"),
        ("main", "src/main.ts"),
    ]:
        G.add_node(nid, **_file_node(nid, sf)[1])
    # a symbol inside one of the files must NOT be relabeled
    G.add_node("sym", label="handler", file_type="code", source_file="supabase/functions/process-order/index.ts")

    _disambiguate_file_node_labels(G)

    assert G.nodes["po"]["label"] == "process-order/index.ts"
    assert G.nodes["sr"]["label"] == "send-receipt/index.ts"
    assert G.nodes["main"]["label"] == "main.ts", "unique basename must stay bare"
    assert G.nodes["sym"]["label"] == "handler", "symbol nodes must be untouched"


def test_disambiguation_is_idempotent():
    G = nx.DiGraph()
    G.add_node("a", label="index.ts", file_type="code", source_file="x/a/index.ts")
    G.add_node("b", label="index.ts", file_type="code", source_file="x/b/index.ts")
    _disambiguate_file_node_labels(G)
    first = {n: G.nodes[n]["label"] for n in G}
    # Re-run over already-qualified labels: must be stable (derived from path).
    _disambiguate_file_node_labels(G)
    assert {n: G.nodes[n]["label"] for n in G} == first
    assert first == {"a": "a/index.ts", "b": "b/index.ts"}


def test_three_way_collision_grows_suffix_until_unique():
    G = nx.DiGraph()
    G.add_node("a", label="index.ts", file_type="code", source_file="a/x/index.ts")
    G.add_node("b", label="index.ts", file_type="code", source_file="b/x/index.ts")
    _disambiguate_file_node_labels(G)
    # basename + one dir ("x/index.ts") still collides, so grow to two dirs.
    assert G.nodes["a"]["label"] == "a/x/index.ts"
    assert G.nodes["b"]["label"] == "b/x/index.ts"


def test_end_to_end_build_and_lookup(tmp_path):
    """Full pipeline: two entry-point index.ts files get distinguishable labels
    and both resolve via serve._find_node."""
    from graphify.extract import extract
    from graphify.build import build_from_json
    from graphify.serve import _find_node

    fns = tmp_path / "supabase" / "functions"
    (fns / "process-order").mkdir(parents=True)
    (fns / "send-receipt").mkdir(parents=True)
    (fns / "process-order" / "index.ts").write_text("export function processOrder() { return 1; }\n")
    (fns / "send-receipt" / "index.ts").write_text("export function sendReceipt() { return 2; }\n")
    (tmp_path / "main.ts").write_text("export function main() { return 0; }\n")

    result = extract(
        [fns / "process-order" / "index.ts", fns / "send-receipt" / "index.ts", tmp_path / "main.ts"],
        cache_root=tmp_path / "cache", parallel=False,
    )
    G = build_from_json(result, root=str(tmp_path))

    file_labels = {
        d["label"] for _, d in G.nodes(data=True)
        if _is_file_node_label(d.get("label"), d.get("source_file"))
    }
    assert "process-order/index.ts" in file_labels
    assert "send-receipt/index.ts" in file_labels
    assert "main.ts" in file_labels  # unique basename stays bare

    # Discovery works for both the directory name and the qualified path.
    assert _find_node(G, "process-order")
    assert _find_node(G, "process-order/index.ts")
    po = _find_node(G, "process-order/index.ts")[0]
    assert G.nodes[po]["label"] == "process-order/index.ts"


def test_large_collision_group_reassignments():
    """Verify O(M * D) batch reassignment correctly disambiguates large collision groups."""
    from graphify.build import _file_label_reassignments, _shortest_unique_suffix

    paths = [f"pkg_{i}/sub_{i % 10}/module_{i % 5}/index.ts" for i in range(200)]
    items = [(f"id_{i}", "index.ts", paths[i]) for i in range(200)]

    reassigned = _file_label_reassignments(items)
    distinct = set(paths)
    for i, path in enumerate(paths):
        key = f"id_{i}"
        expected = _shortest_unique_suffix(path, distinct)
        assert reassigned[key] == expected


def test_duplicate_source_files_with_distinct_keys():
    """Multiple nodes pointing to the same source_file (e.g. doc twin / AST twin)
    must both receive the disambiguated label."""
    from graphify.build import _file_label_reassignments

    items = [
        ("ast_po", "index.ts", "fn/process-order/index.ts"),
        ("doc_po", "index.ts", "fn/process-order/index.ts"),
        ("ast_sr", "index.ts", "fn/send-receipt/index.ts"),
    ]
    reassigned = _file_label_reassignments(items)
    assert reassigned["ast_po"] == "process-order/index.ts"
    assert reassigned["doc_po"] == "process-order/index.ts"
    assert reassigned["ast_sr"] == "send-receipt/index.ts"


def test_label_goes_back_to_basename_once_the_collision_is_gone():
    """A node carried over from an earlier graph keeps the qualified label it
    got while a same-named sibling existed; once the sibling is gone a full
    build labels it with the bare basename, so the pass must too."""
    G = nx.DiGraph()
    G.add_node("x_utils", label="x/utils.py", file_type="code", source_file="x/utils.py")
    G.add_node("sym", label="x/utils.py", file_type="code", source_file="y/x/utils.py.md")
    _disambiguate_file_node_labels(G)
    assert G.nodes["x_utils"]["label"] == "utils.py"
    assert G.nodes["sym"]["label"] == "x/utils.py", "not a file label for its source"

    nodes = [{"id": "x_util", "label": "x/util.ts", "file_type": "code", "source_file": "x/util.ts"}]
    disambiguate_file_labels_in_nodes(nodes)
    assert nodes[0]["label"] == "util.ts"


def test_shrinking_three_way_collision_shortens_the_survivors():
    G = nx.DiGraph()
    for nid, sf in [("a", "a/x/index.ts"), ("b", "b/x/index.ts"), ("c", "c/index.ts")]:
        G.add_node(nid, label="index.ts", file_type="code", source_file=sf)
    _disambiguate_file_node_labels(G)
    assert G.nodes["a"]["label"] == "a/x/index.ts"
    G.remove_node("b")
    _disambiguate_file_node_labels(G)
    assert G.nodes["a"]["label"] == "x/index.ts"
    assert G.nodes["c"]["label"] == "c/index.ts"


@pytest.mark.parametrize("command", ["update", "extract"])
@pytest.mark.parametrize("name", ["utils.py", "util.c", "util.ts"])
def test_incremental_run_drops_the_qualifier_when_the_sibling_is_deleted(
    tmp_path, command: str, name: str
) -> None:
    import json
    import os
    import subprocess
    import sys

    args = {"update": ["update", "."], "extract": ["extract", ".", "--code-only", "--no-cluster"]}[command]
    # No ambient GRAPHIFY_* setting (GRAPHIFY_FORCE would turn both runs into
    # full builds) and no LLM credentials.
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("GRAPHIFY_") and not k.endswith("_API_KEY")
           and k not in ("OLLAMA_BASE_URL", "AWS_PROFILE")}
    env["GRAPHIFY_BACKEND"] = "none"
    body = "int FN(void) { return 1; }\n" if name.endswith(".c") else (
        "export function FN() { return 1; }\n" if name.endswith(".ts") else "def FN():\n    return 1\n")
    for d in ("x", "y"):
        (tmp_path / d).mkdir()
        (tmp_path / d / name).write_text(body.replace("FN", f"fn_{d}"), encoding="utf-8")

    def run() -> dict:
        result = subprocess.run([sys.executable, "-m", "graphify", *args], cwd=tmp_path,
                                capture_output=True, text=True, env=env)
        assert result.returncode == 0, result.stderr
        graph = json.loads((tmp_path / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
        # The fixture parsed: each live file's function is in the graph.
        functions = {n["label"] for n in graph["nodes"]}
        assert "fn_x()" in functions, sorted(functions)
        return {n.get("source_file"): n["label"] for n in graph["nodes"]
                if n.get("source_file") and n["label"] in (name, f"x/{name}", f"y/{name}")}

    assert run()[f"x/{name}"] == f"x/{name}"
    (tmp_path / "y" / name).unlink()
    assert run() == {f"x/{name}": name}
