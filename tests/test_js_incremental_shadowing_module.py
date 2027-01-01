"""An added JS/TS file that takes over an import must re-resolve its unchanged importers.

``./index`` resolves to ``index.js`` until ``index.ts`` is added next to it, and
``./lib`` to ``lib/index.ts`` until ``lib.ts`` is added. An incremental run
re-extracted the added file (and its id-colliding sibling) but not the unchanged
importer, which kept its edges to the old target (#5724). Each end-to-end test
compares the incremental graph with a fresh full build of the same tree.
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


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root.joinpath(*rel.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


_USE_INDEX = "import { a } from './index';\nexport function u() { return a(); }\n"
_CASES = {
    # ./index: index.ts wins over index.js
    "index-ts-over-js": (
        {"src/index.js": "export function b() { return 2; }\n", "src/use.ts": _USE_INDEX},
        {"src/index.ts": "export function a(): number { return 1; }\n"},
    ),
    # ./m: m.ts wins over m.js
    "ts-over-js": (
        {
            "m.js": "export function m() { return 2; }\n",
            "app.ts": "import { m } from './m';\nexport function main() { return m(); }\n",
        },
        {"m.ts": "export function m(): number { return 1; }\n"},
    ),
    # ./m.js spelled with the extension: m.ts wins (TS ESM convention)
    "ts-over-spelled-js": (
        {
            "m.js": "export function m() { return 2; }\n",
            "app.ts": "import { m } from './m.js';\nexport function main() { return m(); }\n",
        },
        {"m.ts": "export function m(): number { return 1; }\n"},
    ),
    # ./lib: a file wins over a directory index
    "file-over-directory-index": (
        {
            "lib/index.ts": "export function x() { return 2; }\n",
            "app.ts": "import { x } from './lib';\nexport function main() { return x(); }\n",
        },
        {"lib.ts": "export function x(): number { return 1; }\n"},
    ),
}


@pytest.mark.parametrize("command", sorted(_COMMANDS))
@pytest.mark.parametrize("case", sorted(_CASES))
def test_importer_follows_added_file_that_takes_over_its_import(
    tmp_path: Path, case: str, command: str
) -> None:
    before, added = _CASES[case]

    incremental = tmp_path / "incremental"
    _write(incremental, before)
    _run(incremental, command)
    _write(incremental, added)
    _run(incremental, command)

    full = tmp_path / "full"
    _write(full, {**before, **added})
    _run(full, command)

    inc_nodes, inc_edges = _shape(incremental)
    full_nodes, full_edges = _shape(full)
    assert inc_edges == full_edges, (
        f"only incremental: {sorted(inc_edges - full_edges)}; "
        f"only full build: {sorted(full_edges - inc_edges)}"
    )
    assert inc_nodes == full_nodes, (
        f"only incremental: {sorted(inc_nodes - full_nodes)}; "
        f"only full build: {sorted(full_nodes - inc_nodes)}"
    )


@pytest.mark.parametrize(
    ("added", "expected"),
    [
        ("src/index.ts", ["src/use.ts"]),     # same import path as src/index.js
        ("src.ts", ["src/use.ts"]),           # a file over the src/ directory index
        ("src/other.ts", []),                 # a different import path
        ("other/index.ts", []),               # an index elsewhere
        ("src/index.py", []),                 # not JS/TS
    ],
)
def test_added_file_selects_only_importers_of_the_same_import_path(
    tmp_path: Path, added: str, expected: list[str]
) -> None:
    from graphify.watch import _js_shadowed_importers

    root = tmp_path.resolve()
    _write(root, {"src/index.js": "", "src/use.ts": "", "src/plain.ts": "", added: ""})

    def identity(source: str) -> str:
        path = Path(source)
        return (path if path.is_absolute() else root / path).resolve().as_posix()

    nodes = [
        {"id": "src_index", "source_file": "src/index.js"},
        {"id": "src_use", "source_file": "src/use.ts"},
        {"id": "src_plain", "source_file": "src/plain.ts"},
    ]
    edges = [
        {"source": "src_use", "target": "src_index", "relation": "imports_from",
         "source_file": "src/use.ts"},
        # src/plain.ts imports nothing that the added file could take over.
        {"source": "src_plain", "target": "ref_react", "relation": "imports_from",
         "source_file": "src/plain.ts"},
    ]
    code_files = [root / rel for rel in ("src/index.js", "src/use.ts", "src/plain.ts", added)]
    found = _js_shadowed_importers([root / added], code_files, nodes, edges, identity, set())
    assert sorted(path.relative_to(root).as_posix() for path in found) == expected
