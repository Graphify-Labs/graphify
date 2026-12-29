"""A carried-over external stub must not outrank the real node a cold build resolves to.

``A.java`` imports ``app.util.B`` before ``B.java`` exists, so its import lands
on an external stub ``b``. Once ``B.java`` is added, a cold build has no ``b``
node and resolves the endpoint through the alias index to ``src_app_util_b``.
An incremental build still carried the stub from the earlier graph, matched the
endpoint to it by exact id, and kept the import there (#5723). Each end-to-end
test compares the incremental graph with a fresh full build of the same tree.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_LLM_ENV_KEYS = (
    "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
    "MOONSHOT_API_KEY", "DEEPSEEK_API_KEY", "OLLAMA_BASE_URL",
    "AWS_PROFILE", "AWS_REGION", "AWS_DEFAULT_REGION", "AWS_ACCESS_KEY_ID",
)

# `update` writes through build_from_json (clustered); `extract --no-cluster`
# through the raw path (finalize_raw_graph_endpoints).
_COMMANDS = {
    "update": ["update", "."],
    "extract": ["extract", ".", "--code-only", "--no-cluster"],
}

_IMPORTER = {
    "src/app/A.java": "package app;\nimport app.util.B;\n"
                      "class A { int a() { return new B().b(); } }\n",
}
_ADDED = {
    "src/app/util/B.java": "package app.util;\npublic class B { public int b() { return 1; } }\n",
}


def _run(project: Path, command: str) -> None:
    env = {k: v for k, v in os.environ.items() if k not in _LLM_ENV_KEYS}
    env["GRAPHIFY_BACKEND"] = "none"
    result = subprocess.run(
        [sys.executable, "-m", "graphify", *_COMMANDS[command]],
        cwd=project, capture_output=True, text=True, env=env,
    )
    assert result.returncode == 0, result.stderr


def _shape(project: Path) -> tuple[set[str], set[tuple[str, str, str]]]:
    graph = json.loads((project / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    nodes = {node["id"] for node in graph["nodes"]}
    edges = {
        (edge["source"], edge["target"], edge["relation"])
        for edge in graph.get("links", graph.get("edges", []))
    }
    return nodes, edges


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root.joinpath(*rel.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize("command", sorted(_COMMANDS))
def test_java_import_of_added_class_matches_full_build(tmp_path: Path, command: str) -> None:
    incremental = tmp_path / "incremental"
    _write(incremental, _IMPORTER)
    _run(incremental, command)
    assert ("src_app_a", "b", "imports") in _shape(incremental)[1]
    _write(incremental, _ADDED)
    _run(incremental, command)

    full = tmp_path / "full"
    _write(full, {**_IMPORTER, **_ADDED})
    _run(full, command)

    inc_nodes, inc_edges = _shape(incremental)
    full_nodes, full_edges = _shape(full)
    assert ("src_app_a", "src_app_util_b", "imports") in full_edges
    assert inc_edges == full_edges, (
        f"only incremental: {sorted(inc_edges - full_edges)}; "
        f"only full build: {sorted(full_edges - inc_edges)}"
    )
    assert inc_nodes == full_nodes, (
        f"only incremental: {sorted(inc_nodes - full_nodes)}; "
        f"only full build: {sorted(full_nodes - inc_nodes)}"
    )


def _stub(nid: str) -> dict:
    return {"id": nid, "label": nid, "file_type": "concept", "type": "external",
            "external": True, "source_file": ""}


def _extraction(stubs: list[str], target: str) -> dict:
    nodes = [
        {"id": "src_app_a", "label": "A.java", "file_type": "code",
         "source_file": "src/app/A.java", "_origin": "ast"},
        {"id": "src_app_util_b", "label": "B.java", "file_type": "code",
         "source_file": "src/app/util/B.java", "_origin": "ast"},
        *(_stub(s) for s in stubs),
    ]
    edges = [{"source": "src_app_a", "target": target, "relation": "imports",
              "confidence": "EXTRACTED", "source_file": "src/app/A.java"}]
    return {"nodes": nodes, "edges": edges}


@pytest.mark.parametrize("path", ["clustered", "raw"])
def test_carried_stub_yields_to_unique_alias_and_is_dropped(path: str) -> None:
    """``b`` is both a carried-over stub and the alias of ``src_app_util_b``."""
    data = _extraction(["b"], "b")
    if path == "clustered":
        from graphify.build import build_from_json

        graph = build_from_json(data)
        assert graph.has_edge("src_app_a", "src_app_util_b")
        assert "b" not in graph
    else:
        from graphify.build import finalize_raw_graph_endpoints

        raw = {"nodes": data["nodes"], "links": data["edges"]}
        finalize_raw_graph_endpoints(raw)
        assert [(e["source"], e["target"]) for e in raw["links"]] == [("src_app_a", "src_app_util_b")]
        assert "b" not in {n["id"] for n in raw["nodes"]}


@pytest.mark.parametrize("path", ["clustered", "raw"])
def test_carried_stub_without_an_alias_is_kept(path: str) -> None:
    """A genuinely external import keeps its stub: nothing else answers to it."""
    data = _extraction(["org_lib_thing"], "org_lib_thing")
    if path == "clustered":
        from graphify.build import build_from_json

        graph = build_from_json(data)
        assert graph.has_edge("src_app_a", "org_lib_thing")
    else:
        from graphify.build import finalize_raw_graph_endpoints

        raw = {"nodes": data["nodes"], "links": data["edges"]}
        finalize_raw_graph_endpoints(raw)
        assert [(e["source"], e["target"]) for e in raw["links"]] == [("src_app_a", "org_lib_thing")]
        assert "org_lib_thing" in {n["id"] for n in raw["nodes"]}
