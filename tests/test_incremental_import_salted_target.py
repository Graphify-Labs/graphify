"""An update that re-extracts only an importer must keep its import on the salted id.

``foo.c`` and ``foo.h`` both yield the file id ``foo``, so a full build salts them
to ``foo_c_foo`` and ``foo_h_foo`` and points ``main.c``'s ``#include "foo.h"`` at
``foo_h_foo``. When only ``main.c`` changed, neither colliding file was in the
batch, so the include kept the bare ``foo``: the update minted a sourceless
``foo`` node a full build never has and lost the edge to the real header. The
same happens to ``import ... from './index'`` next to ``index.ts``/``index.js``.
Each test compares the update's graph with a fresh full build of the same tree.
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


def _shape(project: Path) -> tuple[set[str], set[tuple[str, str, str]]]:
    graph = json.loads((project / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    nodes = {node["id"] for node in graph["nodes"]}
    edges = {
        (edge["source"], edge["target"], edge["relation"])
        for edge in graph.get("links", graph.get("edges", []))
    }
    return nodes, edges


_TREES = {
    "c": (
        {
            "foo.h": "int foo(void);\n",
            "foo.c": '#include "foo.h"\nint foo(void) { return 1; }\n',
            "main.c": '#include "foo.h"\nint main(void) { return foo(); }\n',
        },
        "main.c",
    ),
    "cpp": (
        {
            "w.hpp": "int w();\n",
            "w.cpp": '#include "w.hpp"\nint w() { return 1; }\n',
            "m.cpp": '#include "w.hpp"\nint main() { return w(); }\n',
        },
        "m.cpp",
    ),
    "ts": (
        {
            "src/index.ts": "export function a(): number { return 1; }\n",
            "src/index.js": "export function b() { return 2; }\n",
            "src/use.ts": "import { a } from './index';\nexport function u() { return a(); }\n",
        },
        "src/use.ts",
    ),
}


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize("command", sorted(_COMMANDS))
@pytest.mark.parametrize("tree", sorted(_TREES))
def test_update_of_importer_keeps_salted_import_target(tmp_path, tree, command):
    files, importer = _TREES[tree]

    incremental = tmp_path / "incremental"
    _write(incremental, files)
    _run(incremental, command)
    with (incremental / importer).open("a", encoding="utf-8") as handle:
        handle.write("// touched\n")
    _run(incremental, command)

    full = tmp_path / "full"
    _write(full, files)
    with (full / importer).open("a", encoding="utf-8") as handle:
        handle.write("// touched\n")
    _run(full, command)

    inc_nodes, inc_edges = _shape(incremental)
    full_nodes, full_edges = _shape(full)
    assert inc_nodes == full_nodes, (
        f"only in update: {sorted(inc_nodes - full_nodes)}; "
        f"only in full build: {sorted(full_nodes - inc_nodes)}"
    )
    assert inc_edges == full_edges, (
        f"only in update: {sorted(inc_edges - full_edges)}; "
        f"only in full build: {sorted(full_edges - inc_edges)}"
    )
