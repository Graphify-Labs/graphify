"""Incremental JS/TS export resolution accepts persisted, qualified file labels."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


def _run(root: Path, command: str) -> tuple[set[tuple], set[tuple]]:
    env = {
        key: value for key, value in os.environ.items()
        if not any(part in key for part in ("API_KEY", "GRAPHIFY_", "OLLAMA", "AWS_", "PYTHONPATH"))
    }
    env.update(
        GRAPHIFY_BACKEND="none", PYTHONPATH=str(Path(__file__).resolve().parents[1]),
        PYTHONHASHSEED="0",
    )
    args = [command, str(root), "--no-cluster"]
    if command == "extract":
        args.append("--code-only")
    result = subprocess.run(
        [sys.executable, "-m", "graphify", *args], cwd=root, env=env,
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    graph = json.loads((root / "graphify-out/graph.json").read_text(encoding="utf-8"))
    nodes = {(node["id"], node["label"], node.get("source_file", "")) for node in graph["nodes"]}
    edges = {
        (edge["source"], edge["target"], edge["relation"], edge.get("source_file", ""),
         edge.get("source_location", ""), edge.get("confidence", ""))
        for edge in graph.get("links", graph.get("edges", []))
    }
    return nodes, edges


def _write_tree(root: Path, extension: str, shape: str) -> Path:
    if shape == "default":
        files = {
            f"a/Banner.{extension}": "export default function Banner() { return 1; }\n",
            f"b/Banner.{extension}": "export default function Banner() { return 2; }\n",
            f"a/table.{extension}": (
                "import Banner from './Banner';\n"
                "export function Table() { return Banner(); }\n"
            ),
        }
        changed = f"a/table.{extension}"
    else:
        files = {
            f"types/index.{extension}": "export * from './dash';\n",
            f"types/dash.{extension}": "export function Dash() { return 1; }\n",
            f"app/dash.{extension}": (
                "import { Dash } from '../types';\n"
                "export function run() { return Dash(); }\n"
            ),
        }
        changed = f"types/index.{extension}"
    for name, source in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    return root / changed


@pytest.mark.parametrize("command", ["update", "extract"])
@pytest.mark.parametrize("extension", ["js", "ts"])
@pytest.mark.parametrize("shape", ["default", "barrel"])
def test_duplicate_file_labels_match_fresh_build(tmp_path: Path, command: str, extension: str, shape: str):
    pytest.importorskip("tree_sitter_javascript" if extension == "js" else "tree_sitter_typescript")
    incremental = tmp_path / "incremental"
    changed = _write_tree(incremental, extension, shape)
    initial_nodes, initial_edges = _run(incremental, command)
    assert any(edge[2] == "calls" for edge in initial_edges)
    assert any("/" in label for _, label, _ in initial_nodes)
    changed.write_text("// edit\n" + changed.read_text(encoding="utf-8"), encoding="utf-8")
    got = _run(incremental, command)

    fresh = tmp_path / "fresh"
    fresh_changed = _write_tree(fresh, extension, shape)
    fresh_changed.write_text(changed.read_text(encoding="utf-8"), encoding="utf-8")
    want = _run(fresh, command)
    assert got == want, (got[0] - want[0], got[1] - want[1], want[1] - got[1])
