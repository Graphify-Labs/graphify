"""An importer re-extracted because the module it awaited was added must not be served from cache.

``b.py`` imports ``pkg.mod`` before ``pkg/mod/__init__.py`` exists, so its
extraction leaves the import on an unresolved placeholder. When the module is
added, an incremental run picks ``b.py`` for re-extraction (#5651), but its AST
cache entry is keyed on its own unchanged content and replays the placeholder
(#5722). Each end-to-end test compares the incremental graph with a fresh full
build of the same tree.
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

_IMPORTER = "from pkg.mod import f\n\ndef g():\n    return f()\n"
_MODULE = "def f():\n    return 1\n"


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


_CASES = {
    "package-module": (
        {"b.py": _IMPORTER},
        {"pkg/mod/__init__.py": _MODULE},
    ),
    "base-class": (
        {"b.py": "from a import A\n\nclass B(A):\n    def m(self):\n        return self.n()\n"},
        {"a.py": "class A:\n    def n(self):\n        return 1\n"},
    ),
}


@pytest.mark.parametrize("command", sorted(_COMMANDS))
@pytest.mark.parametrize("case", sorted(_CASES))
def test_importer_of_added_module_matches_full_build(tmp_path: Path, case: str, command: str) -> None:
    importer, module = _CASES[case]

    incremental = tmp_path / "incremental"
    _write(incremental, importer)
    _run(incremental, command)
    _write(incremental, module)
    _run(incremental, command)

    full = tmp_path / "full"
    _write(full, {**importer, **module})
    _run(full, command)

    inc_nodes, inc_edges = _shape(incremental)
    full_nodes, full_edges = _shape(full)
    assert inc_edges == full_edges, (
        f"only incremental: {sorted(inc_edges - full_edges)}; "
        f"only full build: {sorted(full_edges - inc_edges)}"
    )
    if not (case == "base-class" and command == "extract"):
        # A repeated `extract` also keeps the orphaned base-class stub (#5726),
        # which the cache does not cause.
        assert inc_nodes == full_nodes, (
            f"only incremental: {sorted(inc_nodes - full_nodes)}; "
            f"only full build: {sorted(full_nodes - inc_nodes)}"
        )


def _import_targets(result: dict) -> set[str]:
    return {
        str(edge["target"]) for edge in result["edges"]
        if edge.get("relation") == "imports_from"
    }


def test_refresh_paths_skips_the_cache_hit(tmp_path: Path) -> None:
    """``extract(refresh_paths=...)`` parses the file instead of replaying its entry."""
    from graphify.extract import extract

    root = tmp_path.resolve()
    _write(root, {"b.py": _IMPORTER})
    importer = root / "b.py"
    extract([importer], root=root, cache_root=root)  # caches the placeholder
    _write(root, {"pkg/mod/__init__.py": _MODULE})
    module = root / "pkg" / "mod" / "__init__.py"

    replayed = extract([importer, module], root=root, cache_root=root)
    assert "pkg_mod" in _import_targets(replayed)

    refreshed = extract([importer, module], root=root, cache_root=root, refresh_paths=[importer])
    assert "pkg_mod" not in _import_targets(refreshed)
    assert "pkg_mod_init" in _import_targets(refreshed)


def test_parallel_worker_honours_refresh_paths(tmp_path: Path) -> None:
    """The pool worker reads the cache itself, so it must skip a refreshed path too."""
    from graphify.extract import _extract_single_file

    root = tmp_path.resolve()
    _write(root, {"b.py": _IMPORTER})
    importer = root / "b.py"
    args = (0, str(importer), str(root), str(root))
    _extract_single_file(args)  # caches the placeholder
    _write(root, {"pkg/mod/__init__.py": _MODULE})

    _, replayed = _extract_single_file(args)
    _, refreshed = _extract_single_file(
        args, refresh_paths=frozenset({os.path.abspath(importer)})
    )
    assert "pkg_mod" in _import_targets(replayed)
    assert "pkg_mod" not in _import_targets(refreshed)
