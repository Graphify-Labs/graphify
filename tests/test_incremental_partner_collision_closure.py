"""A partner found by import widening must bring its id-collision partners.

Two files that mint the same node id are re-extracted together so both keep
their salted ids. That pairing ran only for the changed files. A file pulled in
later, as the importer of a deleted module, came back with the bare id while
its unchanged twin kept the salted one.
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

_COMMANDS = {
    "update": ["update", "."],
    "extract": ["extract", ".", "--code-only", "--no-cluster"],
}


def _run(project: Path, command: str) -> None:
    env = {k: v for k, v in os.environ.items() if k not in _LLM_ENV_KEYS}
    env["GRAPHIFY_BACKEND"] = "none"
    result = subprocess.run(
        [sys.executable, "-m", "graphify", *_COMMANDS[command]],
        cwd=project, capture_output=True, text=True, env=env,
    )
    assert result.returncode == 0, result.stderr


def _shape(project: Path, command: str) -> tuple[set[str], set[tuple[str, str, str]]]:
    graph = json.loads((project / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    edges = {
        (edge["source"], edge["target"], edge["relation"])
        for edge in graph.get("links", graph.get("edges", []))
    }
    nodes = {node["id"] for node in graph["nodes"]}
    if command == "extract":
        # A repeated `graphify extract` keeps a sourceless stub nothing references
        # any more (#5726), here the old copy of a deleted or re-salted stub. That
        # is not what these tests are about, so such orphans are left out.
        linked = {end for source, target, _ in edges for end in (source, target)}
        nodes -= {
            node["id"] for node in graph["nodes"]
            if not node.get("source_file") and node["id"] not in linked
        }
    return nodes, edges


def _apply(root: Path, files: "dict[str, str | None]") -> None:
    """Write ``files``; a ``None`` value deletes the file."""
    for rel, text in files.items():
        path = root.joinpath(*rel.split("/"))
        if text is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


_CASES: "dict[str, tuple[dict[str, str], dict[str, str | None]]]" = {
    # x/core and y/core both declare `Event`, so both ids are salted. x/core is
    # re-extracted only because the package it imports is deleted.
    "go-importer-of-deleted-package": (
        {
            "go.mod": "module ex\n\ngo 1.21\n",
            "dep/dep.go": "package dep\n\nfunc X() int { return 1 }\n",
            "x/core/types.go": (
                'package core\n\nimport "ex/dep"\n\n'
                "type Event struct{}\n\nfunc Run() int { return dep.X() }\n"
            ),
            "y/core/event.go": "package core\n\ntype Event struct{}\n",
        },
        {"dep/dep.go": None},
    ),
}


@pytest.mark.parametrize("command", sorted(_COMMANDS))
@pytest.mark.parametrize("case", sorted(_CASES))
def test_widened_partner_keeps_its_salted_ids(tmp_path: Path, case: str, command: str) -> None:
    before, change = _CASES[case]

    incremental = tmp_path / "incremental" / "ex"
    _apply(incremental, before)
    _run(incremental, command)
    _apply(incremental, change)
    _run(incremental, command)

    full = tmp_path / "full" / "ex"
    _apply(full, {rel: text for rel, text in {**before, **change}.items() if text is not None})
    _run(full, command)

    inc_nodes, inc_edges = _shape(incremental, command)
    full_nodes, full_edges = _shape(full, command)
    assert inc_edges == full_edges, (
        f"only incremental: {sorted(inc_edges - full_edges)}; "
        f"only full build: {sorted(full_edges - inc_edges)}"
    )
    assert inc_nodes == full_nodes, (
        f"only incremental: {sorted(inc_nodes - full_nodes)}; "
        f"only full build: {sorted(full_nodes - inc_nodes)}"
    )
