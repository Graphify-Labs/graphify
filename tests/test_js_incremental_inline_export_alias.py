"""An edited importer keeps its edges through an unchanged module's inline exports.

``export const LIMIT = BASE_LIMIT`` makes ``LIMIT`` another name for an imported
binding. A full build links the importer to both ``middle.ts``'s ``LIMIT`` and the
definition in ``base.ts``. An update that re-extracted only the importer never
read the alias, because its declaration sits inside the export statement, and
lost the edges to the definition.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from graphify.watch import _rebuild_code

_BASE = (
    "export const BASE_LIMIT = 5;\n"
    "export function baseRun() { return 1; }\n"
    "export class BaseStore {}\n"
)
_IMPORT = 'import { BASE_LIMIT, baseRun, BaseStore } from "./base";\n'
_READ = 'import { LIMIT } from "./middle";\nexport function use() { return LIMIT; }\n'
_LIMIT_EDGES = {("main", "imports", "base_base_limit")}
_CASES = {
    # name: (middle.ts after its import, main.ts, edges main.ts must own)
    "const": ("export const LIMIT = BASE_LIMIT;\n", _READ, _LIMIT_EDGES),
    "typed-const": ("export const LIMIT: number = BASE_LIMIT;\n", _READ, _LIMIT_EDGES),
    "chain": ("const step = BASE_LIMIT;\nexport const LIMIT = step;\n", _READ, _LIMIT_EDGES),
    "call": (
        "export const run = baseRun;\n",
        'import { run } from "./middle";\nexport function use() { return run(); }\n',
        {("main", "imports", "base_baserun"), ("main_use", "calls", "base_baserun")},
    ),
    "extends": (
        "export const Store = BaseStore;\n",
        'import { Store } from "./middle";\nexport class FileStore extends Store {}\n',
        {("main", "imports", "base_basestore"), ("main_filestore", "inherits", "base_basestore")},
    ),
    # Resolved before the fix too: the declaration is a statement of its own.
    "separate-export": ("const LIMIT = BASE_LIMIT;\nexport { LIMIT };\n", _READ, _LIMIT_EDGES),
}


@pytest.fixture(autouse=True)
def _requires_typescript():
    pytest.importorskip("tree_sitter_typescript")


def _write_corpus(root: Path, middle: str, main: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for name, body in (("base.ts", _BASE), ("middle.ts", _IMPORT + middle), ("main.ts", main)):
        (root / name).write_text(body, encoding="utf-8")


def _update(root: Path, runner: str, *changed: str) -> None:
    if runner == "watcher":
        assert _rebuild_code(
            root, changed_paths=[root / name for name in changed] or None,
            no_cluster=True, acquire_lock=False,
        )
        return
    env = {
        key: value for key, value in os.environ.items()
        if not key.endswith("_API_KEY") and not key.startswith(("GRAPHIFY_", "OLLAMA_", "AWS_"))
    }
    env.update(PYTHONHASHSEED="0", PYTHONPATH=str(Path(__file__).resolve().parents[1]))
    result = subprocess.run(
        [sys.executable, "-m", "graphify", "extract", ".", "--code-only", "--no-cluster"],
        cwd=root, env=env, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _graph(root: Path) -> tuple[set[tuple], set[tuple]]:
    graph = json.loads((root / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    nodes = {(node["id"], node["label"], node.get("source_file")) for node in graph["nodes"]}
    edges = {
        (edge["source"], edge["relation"], edge["target"], edge["source_file"],
         edge.get("source_location"), edge.get("confidence"))
        for edge in graph.get("links", graph.get("edges", []))
    }
    return nodes, edges


@pytest.mark.parametrize("runner", ["cli", "watcher"])
@pytest.mark.parametrize("case", sorted(_CASES))
def test_edited_importer_resolves_through_unchanged_inline_export(tmp_path, monkeypatch, case, runner):
    monkeypatch.setenv("GRAPHIFY_MAX_WORKERS", "1")
    middle, main, expected = _CASES[case]
    edited = main + "// edited\n"
    warm, cold = tmp_path / "warm", tmp_path / "cold"

    _write_corpus(warm, middle, main)
    _update(warm, runner)
    (warm / "main.ts").write_text(edited, encoding="utf-8")
    _update(warm, runner, "main.ts")

    _write_corpus(cold, middle, edited)
    _update(cold, runner)

    want = _graph(cold)
    assert expected <= {edge[:3] for edge in want[1]}
    assert _graph(warm) == want
