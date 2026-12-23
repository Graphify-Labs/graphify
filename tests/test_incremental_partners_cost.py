"""Finding the files an incremental run re-extracts costs per file, not per node.

``_incremental_partners`` widens a changed batch with id-colliding siblings and
the importers of a changed JS/TS barrel. It walks every stored node and edge,
and each one used to pay for pathlib work on its source path (``relative_to``
for the salt prefix, ``suffix`` for the JS check), so a one-file edit of a large
graph spent seconds here. The answers depend only on the source path, so they
are now computed once per file. The partners themselves must not change.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path, PurePath

from graphify.build import _norm_source_file
from graphify.watch import _incremental_partners, _StoredSourcePaths

_LLM_ENV_KEYS = (
    "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
    "MOONSHOT_API_KEY", "DEEPSEEK_API_KEY", "OLLAMA_BASE_URL",
    "AWS_PROFILE", "AWS_REGION", "AWS_DEFAULT_REGION", "AWS_ACCESS_KEY_ID",
)


def _write_tree(root: Path, functions: int = 20) -> None:
    # math.c and math.h collide on their ids, so extract() salts them apart.
    (root / "src").mkdir(parents=True)
    decls = "".join(f"int f{i}(int a);\n" for i in range(functions))
    defs = "".join(f"int f{i}(int a) {{ return a + {i}; }}\n" for i in range(functions))
    (root / "src" / "math.h").write_text(decls, encoding="utf-8")
    (root / "src" / "math.c").write_text('#include "math.h"\n' + defs, encoding="utf-8")
    # app.ts resolves x through the lib/index.ts barrel.
    (root / "lib").mkdir()
    (root / "lib" / "x.ts").write_text(
        "".join(f"export function x{i}() {{ return {i}; }}\n" for i in range(functions)),
        encoding="utf-8",
    )
    (root / "lib" / "index.ts").write_text("export * from './x';\n", encoding="utf-8")
    (root / "app.ts").write_text(
        "import { x0, x1 } from './lib';\nexport function main() { return x0() + x1(); }\n",
        encoding="utf-8",
    )
    (root / "other.ts").write_text("export function other() { return 0; }\n", encoding="utf-8")


def _build(project: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in _LLM_ENV_KEYS}
    env["GRAPHIFY_BACKEND"] = "none"
    result = subprocess.run(
        [sys.executable, "-m", "graphify", "update", "."],
        cwd=project, capture_output=True, text=True, env=env,
    )
    assert result.returncode == 0, result.stderr
    return json.loads((project / "graphify-out" / "graph.json").read_text(encoding="utf-8"))


def _partner_finder(project: Path, graph: dict):
    """Call ``_incremental_partners`` the way an update does, on the stored graph."""
    root = project.resolve()
    paths = _StoredSourcePaths(
        graph,
        out=root / "graphify-out",
        project_root=root,
        watch_root=root,
        normalize_source=_norm_source_file,
    )
    code_files = sorted(
        p for p in root.rglob("*")
        if p.suffix in {".c", ".h", ".ts"} and "graphify-out" not in p.parts
    )

    def find(targets: list[str]) -> list[Path]:
        return _incremental_partners(
            [root / t for t in targets],
            set(),
            code_files,
            graph,
            lambda sf: paths.absolute_identity(sf, root) if sf else None,
            root,
            set(),
        )

    def names(found: list[Path]) -> list[str]:
        return [p.relative_to(root).as_posix() for p in found]

    return find, names


def test_partners_follow_collisions_and_barrels(tmp_path: Path) -> None:
    _write_tree(tmp_path)
    find, names = _partner_finder(tmp_path, _build(tmp_path))
    assert names(find(["src/math.c"])) == ["src/math.h"]
    assert names(find(["lib/index.ts"])) == ["app.ts"]
    assert names(find(["other.ts"])) == []


def _path_work(project: Path, monkeypatch, functions: int) -> dict[str, int]:
    """pathlib calls one partner search makes on a tree of ``functions`` per file."""
    _write_tree(project, functions)
    find, names = _partner_finder(project, _build(project))
    calls = {"relative_to": 0, "suffix": 0}
    relative_to = PurePath.relative_to
    suffix = PurePath.suffix

    def counted_relative_to(self, *args, **kwargs):
        calls["relative_to"] += 1
        return relative_to(self, *args, **kwargs)

    def counted_suffix(self):
        calls["suffix"] += 1
        return suffix.fget(self)

    monkeypatch.setattr(PurePath, "relative_to", counted_relative_to)
    monkeypatch.setattr(PurePath, "suffix", property(counted_suffix))
    found = find(["src/math.c", "lib/index.ts"])
    monkeypatch.undo()
    assert names(found) == ["src/math.h", "app.ts"]
    return calls


def test_partner_path_work_scales_with_files_not_nodes(tmp_path: Path, monkeypatch) -> None:
    # Same six files; the second tree has four times the nodes and edges.
    small = _path_work(tmp_path / "small", monkeypatch, functions=10)
    large = _path_work(tmp_path / "large", monkeypatch, functions=40)
    assert large == small
