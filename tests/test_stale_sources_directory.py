"""A directory is never a live source file (#5809).

Some nodes carry a virtual ``source_file`` that is not a file: a ``.sln``
solution folder stores the folder name, an unresolved import specifier becomes
a placeholder (#4161). When that name also resolves to a directory under the
scan root (a solution folder ``src`` next to a real ``src/``), the #2210
liveness guard read the directory as a source file that left the corpus but
still exists. Every incremental run then printed the fail-closed warning, and
once the virtual source went away its node was kept as an orphan, even after
``--force``. The corpus only holds files, so liveness means a file on disk.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from graphify.cli import _read_graph_for_extraction, _stale_graph_sources
from graphify.detect import detect

_LLM_ENV_KEYS = (
    "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
    "MOONSHOT_API_KEY", "DEEPSEEK_API_KEY", "OLLAMA_BASE_URL", "OLLAMA_HOST",
    "AWS_PROFILE", "AWS_REGION", "AWS_DEFAULT_REGION", "AWS_ACCESS_KEY_ID",
)

_SLN = (
    "Microsoft Visual Studio Solution File, Format Version 12.00\n"
    'Project("{2150E333-8FDC-42A3-9474-1A3956D46DE8}") = "{folder}", "{folder}", '
    '"{A5DEB6D0-36AB-4FDF-9325-0AAE75708CFD}"\n'
    "EndProject\n"
    'Project("{FAE04EC0-301F-11D3-BF4B-00C04F79EFBC}") = "App", "App\\App.csproj", '
    '"{11111111-2222-3333-4444-555555555555}"\n'
    "EndProject\n"
)


def _run(cwd: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if k not in _LLM_ENV_KEYS}
    env["PYTHONHASHSEED"] = "0"
    r = subprocess.run([sys.executable, "-m", "graphify", *args],
                       cwd=cwd, capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout + r.stderr


def _sources(root: Path) -> set[str]:
    g = json.loads((root / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    return {n["source_file"] for n in g["nodes"] if n.get("source_file")}


def _solution(root: Path, folder: str = "src") -> Path:
    app = root / "src" / "App"
    app.mkdir(parents=True)
    (root / "src" / "App.sln").write_text(_SLN.replace("{folder}", folder), encoding="utf-8")
    (app / "App.csproj").write_text('<Project Sdk="Microsoft.NET.Sdk"></Project>\n', encoding="utf-8")
    (app / "Program.cs").write_text(
        "namespace App;\npublic class Program { public static void Main() { } }\n", encoding="utf-8")
    return root


def _rename_folder(root: Path, new: str) -> None:
    (root / "src" / "App.sln").write_text(_SLN.replace("{folder}", new), encoding="utf-8")


def test_a_directory_is_not_a_live_source(tmp_path, capsys):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "keep.md").write_text("# keep\n\nstill here\n", encoding="utf-8")
    out = tmp_path / "graphify-out"
    out.mkdir()
    graph_path = out / "graph.json"
    graph_path.write_text(json.dumps({"nodes": [
        {"id": "keep", "label": "keep", "source_file": "src/keep.md"},
        {"id": "folder", "label": "src", "source_file": "src"},
    ], "links": []}), encoding="utf-8")
    detection = detect(tmp_path)
    seen = {f for flist in detection["files"].values() for f in flist}

    stale = _stale_graph_sources(
        graph_path, _read_graph_for_extraction(graph_path), tmp_path, seen, detection=detection,
    )

    assert stale == ["src"]
    assert "fail-closed" not in capsys.readouterr().err


@pytest.mark.parametrize("command", [("extract", ".", "--code-only", "--no-viz"), ("update", ".")])
def test_a_solution_folder_named_like_a_directory(tmp_path, command):
    root = _solution(tmp_path / "repo")
    _run(root, *command)
    assert "src" in _sources(root), "fixture no longer mints the solution-folder node"

    with (root / "src" / "App" / "Program.cs").open("a", encoding="utf-8") as fh:
        fh.write("// edited\n")
    log = _run(root, *command)
    assert "fail-closed" not in log
    assert "src" in _sources(root), "a declared solution folder must be kept"

    _rename_folder(root, "Lib")
    log = _run(root, *command)
    assert "fail-closed" not in log
    sources = _sources(root)
    assert "Lib" in sources
    assert "src" not in sources, "the renamed solution folder's node is an orphan"
