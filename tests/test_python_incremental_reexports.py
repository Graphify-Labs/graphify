"""Caller-only rebuilds resolve imports and calls through unchanged package initializers."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from graphify import extract as extract_mod
from graphify.watch import _rebuild_code


def _write_corpus(root: Path) -> Path:
    files = {
        "lib/a.py": "def f():\n    return 1\n",
        "lib/sub/impl.py": "def g():\n    return 2\n",
        # A package re-exports from a module and from a subpackage's initializer.
        "lib/sub/__init__.py": "from .impl import g\n",
        "lib/__init__.py": "from .a import f\nfrom .sub import g\n",
        "app.py": "from lib import f, g\n\n\ndef main():\n    return f() + g()\n",
    }
    for name, body in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return root / "app.py"


def _app_edges(root: Path) -> list[tuple[str, str, str, str, str]]:
    graph = json.loads((root / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    nodes = {node["id"]: node for node in graph["nodes"]}
    return sorted(
        (
            nodes[link["source"]]["label"],
            link["relation"],
            nodes[link["target"]]["label"],
            nodes[link["target"]]["source_file"],
            link["source_location"],
        )
        for link in graph["links"]
        if link["relation"] in ("imports", "calls") and link["source_file"] == "app.py"
    )


def _expected(import_line: int) -> list[tuple[str, str, str, str, str]]:
    return [
        ("app.py", "imports", "f()", "lib/a.py", f"L{import_line}"),
        ("app.py", "imports", "g()", "lib/sub/impl.py", f"L{import_line}"),
        ("main()", "calls", "f()", "lib/a.py", f"L{import_line + 4}"),
        ("main()", "calls", "g()", "lib/sub/impl.py", f"L{import_line + 4}"),
    ]


def _watch(root: Path, *, changed: Path | None = None) -> None:
    assert _rebuild_code(
        root, changed_paths=[changed] if changed else None, no_cluster=True, acquire_lock=False,
    )


def _cli(root: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "graphify", "update", "."],
        cwd=root,
        env=dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1])),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("runner", ["cli", "watcher"])
def test_caller_only_edit_preserves_edges_through_unchanged_initializers(
    tmp_path, monkeypatch, runner
):
    monkeypatch.delenv("GRAPHIFY_OUT", raising=False)
    root = tmp_path / "corpus"
    caller = _write_corpus(root)
    rebuild = _cli if runner == "cli" else _watch

    rebuild(root)
    assert _app_edges(root) == _expected(1)

    # Shift every site so a preserved edge with stale provenance fails too.
    caller.write_text("# caller edit\n" + caller.read_text(encoding="utf-8"), encoding="utf-8")

    if runner == "watcher":
        batches = []
        extract = extract_mod.extract

        def record_extract(paths, **kwargs):
            batches.append(list(paths))
            return extract(paths, **kwargs)

        monkeypatch.setattr(extract_mod, "extract", record_extract)
        _watch(root, changed=caller)
        assert batches == [[caller]]
    else:
        _cli(root)

    incremental = _app_edges(root)
    shutil.rmtree(root / "graphify-out")
    rebuild(root)
    assert _app_edges(root) == _expected(2)
    assert incremental == _expected(2)
