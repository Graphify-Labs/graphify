"""An update that edits a barrel must re-resolve the unchanged files importing through it.

``app.ts`` imports ``x`` from ``./lib``, and ``lib/index.ts`` re-exports it from
``./x``. Re-pointing the barrel at ``./z`` changes where ``app.ts``'s import and
call land, but ``app.ts`` itself is unchanged, so an update that re-extracted only
the barrel kept the EXTRACTED ``imports``/``calls`` edges to ``lib/x.ts``, which a
full build of the same tree never has. Each test compares the update's graph with
a fresh full build.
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


def _edges(project: Path) -> set[tuple[str, str, str, str]]:
    graph = json.loads((project / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    return {
        (edge["source"], edge["target"], edge["relation"], edge.get("confidence", ""))
        for edge in graph.get("links", graph.get("edges", []))
    }


def _write_tree(root: Path, barrel_target: str) -> None:
    (root / "lib").mkdir(parents=True)
    (root / "lib" / "x.ts").write_text("export function x() { return 1; }\n", encoding="utf-8")
    (root / "lib" / "z.ts").write_text("export function x() { return 9; }\n", encoding="utf-8")
    (root / "lib" / "index.ts").write_text(f"export * from './{barrel_target}';\n", encoding="utf-8")
    (root / "app.ts").write_text(
        "import { x } from './lib';\nexport function main() { return x(); }\n",
        encoding="utf-8",
    )


def _write_nested_tree(root: Path, barrel_target: str) -> None:
    _write_tree(root, barrel_target)
    # app.ts now imports through a second barrel that re-exports the first.
    (root / "api.ts").write_text("export * from './lib';\n", encoding="utf-8")
    (root / "app.ts").write_text(
        "import { x } from './api';\nexport function main() { return x(); }\n",
        encoding="utf-8",
    )


@pytest.mark.parametrize("command", ["update", "extract"])
@pytest.mark.parametrize("writer", [_write_tree, _write_nested_tree], ids=["direct", "nested"])
def test_retargeted_barrel_matches_full_build(tmp_path: Path, command: str, writer) -> None:
    incremental = tmp_path / "incremental"
    writer(incremental, "x")
    _run(incremental, command)
    (incremental / "lib" / "index.ts").write_text("export * from './z';\n", encoding="utf-8")
    _run(incremental, command)

    full = tmp_path / "full"
    writer(full, "z")
    _run(full, command)

    got, want = _edges(incremental), _edges(full)
    assert ("app_main", "lib_z_x", "calls", "EXTRACTED") in want
    assert not {e for e in got if e[1] == "lib_x_x" and e[0].startswith("app")}, sorted(got - want)
    assert got == want, (sorted(got - want), sorted(want - got))



@pytest.mark.parametrize("command", ["update", "extract"])
@pytest.mark.parametrize(
    "reexport",
    [
        "export * from './z';",
        "export /* re-export */ * from './z';",
        "export // re-export\n* from './z';",
        "export { x } /* from z */ from './z';",
    ],
    ids=["plain", "block-comment", "line-comment", "comment-before-from"],
)
def test_module_that_first_becomes_a_barrel_matches_full_build(
    tmp_path: Path, command: str, reexport: str
) -> None:
    """``lib/index.ts`` defined ``x`` itself and now re-exports it from ``./z``.

    The stored graph has no ``re_exports`` edge from it yet, so it was not seen
    as a barrel and ``app.ts`` was not re-extracted: its import and call edges
    to the removed ``lib_index_x`` dangled and the edges to ``lib/z.ts`` a full
    build draws were never made. Comments between the re-export's tokens
    must not hide it.
    """
    def plain(root: Path) -> None:
        _write_tree(root, "x")
        (root / "lib" / "index.ts").write_text("export function x() { return 1; }\n", encoding="utf-8")

    incremental = tmp_path / "incremental"
    plain(incremental)
    _run(incremental, command)
    (incremental / "lib" / "index.ts").write_text(reexport + "\n", encoding="utf-8")
    _run(incremental, command)

    full = tmp_path / "full"
    _write_tree(full, "z")
    (full / "lib" / "index.ts").write_text(reexport + "\n", encoding="utf-8")
    _run(full, command)

    got, want = _edges(incremental), _edges(full)
    assert ("app_main", "lib_z_x", "calls", "EXTRACTED") in want
    assert got == want, (sorted(got - want), sorted(want - got))


@pytest.mark.parametrize("command", ["update", "extract"])
@pytest.mark.parametrize(
    "reexport",
    ["export * from './x';", "export { x } from './x';", "export * as ns from './x';"],
    ids=["star", "named", "namespace"],
)
def test_barrel_that_stops_reexporting_matches_full_build(
    tmp_path: Path, command: str, reexport: str
) -> None:
    """``lib/index.ts`` re-exported ``x`` from ``./x`` and now defines its own ``x``.

    Its stored ``re_exports`` edge marks it as a barrel, so ``app.ts`` must be
    re-extracted, or it keeps its EXTRACTED edges to ``lib_x_x``.
    """
    def write(root: Path, index: str) -> None:
        _write_tree(root, "x")
        (root / "lib" / "index.ts").write_text(index + "\n", encoding="utf-8")

    local = "export function x() { return 5; }"
    incremental = tmp_path / "incremental"
    write(incremental, reexport)
    _run(incremental, command)
    (incremental / "lib" / "index.ts").write_text(local + "\n", encoding="utf-8")
    _run(incremental, command)

    full = tmp_path / "full"
    write(full, local)
    _run(full, command)

    got, want = _edges(incremental), _edges(full)
    assert not {e for e in got if e[1] == "lib_x_x" and e[0].startswith("app")}, sorted(got - want)
    assert got == want, (sorted(got - want), sorted(want - got))


def test_barrel_only_the_graph_still_names_matches_full_build(tmp_path: Path) -> None:
    """``lib/index.ts`` is gone and the manifest never listed it.

    ``extract`` finds it only by reconciling the stored graph against the scan,
    not among the manifest's deleted files, so ``app.ts`` was not re-extracted
    and kept its EXTRACTED edges to ``lib_x_x`` through the pruned barrel.
    """
    incremental = tmp_path / "incremental"
    _write_tree(incremental, "x")
    _run(incremental, "extract")
    manifest_path = incremental / "graphify-out" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest.pop("lib/index.ts", None) is not None
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    (incremental / "lib" / "index.ts").unlink()
    _run(incremental, "extract")

    full = tmp_path / "full"
    _write_tree(full, "x")
    (full / "lib" / "index.ts").unlink()
    _run(full, "extract")

    got, want = _edges(incremental), _edges(full)
    assert not {e for e in got if e[1] == "lib_x_x" and e[0].startswith("app")}, sorted(got - want)
    assert got == want, (sorted(got - want), sorted(want - got))
