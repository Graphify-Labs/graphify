"""An incremental update must re-resolve unchanged importers of an added or deleted file.

An update re-extracts only the changed files, and an unchanged importer kept the
edges it was given when it was last extracted. Deleting a file it imports left its
edges into that file dangling (dropped), where a full build gives it an
unresolved-import placeholder; adding a file it already imports left it on the
placeholder, with none of the import and call edges a full build draws into the new
file. Each test compares the update's graph with a fresh full build of the same tree.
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


def _update(project: Path) -> None:
    env = {k: v for k, v in os.environ.items() if k not in _LLM_ENV_KEYS}
    env["GRAPHIFY_BACKEND"] = "none"
    result = subprocess.run(
        [sys.executable, "-m", "graphify", "update", "."],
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


_PY_IMPORTER = {"b.py": "import os\nfrom a import f\n\ndef g():\n    return f()\n"}
_PY_TARGET = {"a.py": "def f():\n    return 1\n"}
_TS_IMPORTER = {
    "app/n.ts": "import fastify from 'fastify';\n"
                "import { m } from './m';\n"
                "export function n() { return m() + fastify(); }\n",
}
_TS_TARGET = {"app/m.ts": "export function m() { return 1; }\n"}
_GO_IMPORTER = {
    "go.mod": "module ex\n\ngo 1.21\n",
    "main.go": 'package main\n\nimport "ex/p"\n\nfunc main() { p.P() }\n',
}
_GO_TARGET = {"p/p.go": "package p\n\nfunc P() int { return 1 }\n"}
_TS_BARREL = {
    "lib/x.ts": "export function x() { return 1; }\n",
    "lib/index.ts": "export * from './x';\n",
    "app.ts": "import { x } from './lib';\nexport function main() { return x(); }\n",
}

_CASES = [
    pytest.param(_PY_IMPORTER, _PY_TARGET, id="python"),
    pytest.param(_TS_IMPORTER, _TS_TARGET, id="typescript"),
    pytest.param(_GO_IMPORTER, _GO_TARGET, id="go"),
]


def _assert_same(incremental: Path, full: Path) -> None:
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


@pytest.mark.parametrize(("importer", "target"), _CASES)
def test_update_links_unchanged_importer_to_added_file(tmp_path, importer, target):
    incremental = tmp_path / "incremental"
    _write(incremental, importer)
    _update(incremental)
    _write(incremental, target)
    _update(incremental)

    full = tmp_path / "full"
    _write(full, {**importer, **target})
    _update(full)
    _assert_same(incremental, full)


@pytest.mark.parametrize(
    ("importer", "target"),
    [*_CASES, pytest.param(
        {k: v for k, v in _TS_BARREL.items() if k != "lib/x.ts"},
        {"lib/x.ts": _TS_BARREL["lib/x.ts"]},
        id="typescript-reexport",
    )],
)
def test_update_gives_unchanged_importer_a_placeholder_after_delete(tmp_path, importer, target):
    incremental = tmp_path / "incremental"
    _write(incremental, {**importer, **target})
    _update(incremental)
    for rel in target:
        incremental.joinpath(*rel.split("/")).unlink()
    _update(incremental)

    full = tmp_path / "full"
    _write(full, importer)
    _update(full)
    _assert_same(incremental, full)


def test_update_does_not_reextract_importers_of_unrelated_added_file(tmp_path, monkeypatch):
    """The added-file widening stays bounded: an importer whose placeholders do not
    name the new file is not re-extracted."""
    from graphify import watch

    project = tmp_path / "p"
    _write(project, {**_PY_IMPORTER, "c.py": "import json\n\ndef k():\n    return 0\n"})
    _update(project)
    _write(project, {"zeta.py": "def z():\n    return 0\n"})

    seen: list[list[Path]] = []
    original = watch._import_referrer_partners

    def _spy(*args, **kwargs):
        result = original(*args, **kwargs)
        seen.append(result)
        return result

    monkeypatch.setattr(watch, "_import_referrer_partners", _spy)
    monkeypatch.chdir(project)
    assert watch._rebuild_code(
        project, changed_paths=[project / "zeta.py"], no_cluster=True, acquire_lock=False,
    )
    assert seen == [[]]
