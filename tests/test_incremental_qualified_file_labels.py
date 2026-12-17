"""Incremental rebuilds resolve through files whose graph.json label is qualified.

graph.json stores colliding file-node labels as directory suffixes such as
``lib/index.ts`` (#2032). The incremental resolver context is read back from
graph.json, and the JS/TS barrel and Markdown citation resolvers recognize a
file node by its bare basename. Editing an importer of a non-unique barrel, or a
doc that links a non-unique code file, used to drop those edges and mint a
phantom ``lib_index_load`` target until the next full rebuild.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_LLM_ENV_KEYS = (
    "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
    "MOONSHOT_API_KEY", "DEEPSEEK_API_KEY", "OLLAMA_BASE_URL", "OLLAMA_HOST",
    "AWS_PROFILE", "AWS_REGION", "AWS_DEFAULT_REGION", "AWS_ACCESS_KEY_ID",
)

_RELATIONS = {"imports", "imports_from", "calls", "references"}


@pytest.fixture(autouse=True)
def _requires_typescript():
    pytest.importorskip("tree_sitter_typescript")


def _graphify(cwd: Path, *args: str) -> None:
    env = {k: v for k, v in os.environ.items() if k not in _LLM_ENV_KEYS}
    env["PYTHONHASHSEED"] = "0"
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
    r = subprocess.run([sys.executable, "-m", "graphify", *args],
                       cwd=cwd, capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stdout + r.stderr


def _corpus(root: Path) -> None:
    files = {
        "lib/store.ts": "export function load() { return 1; }\n",
        "lib/index.ts": "export { load } from './store';\n",
        # A second index.ts makes graph.json qualify both labels.
        "other/index.ts": "export function other() { return 2; }\n",
        "main.ts": "import { load } from './lib';\nexport function task() { return load(); }\n",
        "NOTES.md": "# Notes\n\nSee [the store barrel](lib/index.ts).\n",
    }
    for name, body in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")


def _labels(root: Path) -> dict[str, str]:
    g = json.loads((root / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    return {n["id"]: n["label"] for n in g["nodes"]}


def _edges(root: Path) -> set[tuple[str, str, str]]:
    g = json.loads((root / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    return {
        (e["source"], e["relation"], e["target"])
        for e in g.get("links", g.get("edges", []))
        if e["relation"] in _RELATIONS
    }


@pytest.mark.parametrize(
    ("args", "edited"),
    [
        (("update", "."), ("main.ts", "NOTES.md")),
        (("extract", ".", "--code-only"), ("main.ts",)),
    ],
    ids=["update", "extract-code-only"],
)
def test_incremental_rebuild_matches_full_build(tmp_path: Path, args, edited) -> None:
    warm = tmp_path / "warm"
    _corpus(warm)
    _graphify(warm, *args)
    assert {"lib/index.ts", "other/index.ts"} <= set(_labels(warm).values())

    for name in edited:
        with open(warm / name, "a", encoding="utf-8") as fh:
            fh.write("\n// edited\n" if name.endswith(".ts") else "\nMore text.\n")
    _graphify(warm, *args)

    cold = tmp_path / "cold"
    shutil.copytree(warm, cold, ignore=shutil.ignore_patterns("graphify-out"))
    _graphify(cold, *args)

    expected = _edges(cold)
    assert ("main", "imports", "lib_store_load") in expected
    assert ("main_task", "calls", "lib_store_load") in expected
    if "NOTES.md" in edited:
        assert ("notes", "references", "lib_index") in expected
    assert _edges(warm) == expected
    # No phantom node, and the persisted labels stay qualified.
    assert _labels(warm) == _labels(cold)


def test_resolver_labels_undo_only_the_qualification_a_build_applied() -> None:
    from graphify.build import resolver_file_labels

    nodes = [
        {"id": "lib_index", "label": "lib/index.ts", "source_file": "lib/index.ts"},
        {"id": "other_index", "label": "other/index.ts", "source_file": "other/index.ts"},
        {"id": "main", "label": "main.ts", "source_file": "main.ts"},
        # An external package node: its label is its specifier, not a file path.
        {"id": "tauri_apps_api", "label": "@tauri-apps/api", "source_file": "@tauri-apps/api", "type": "module"},
    ]
    assert resolver_file_labels(nodes) == {"lib_index": "index.ts", "other_index": "index.ts"}
