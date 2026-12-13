"""An added Python module or package must re-resolve unchanged package importers.

When ``pkg/__init__.py`` already exists and ``b.py`` has ``from pkg import mod``,
a prior incremental run resolves ``b.py`` onto ``pkg/__init__.py`` with no
unresolved placeholder. Adding ``pkg/mod.py`` or ``pkg/sub/__init__.py`` (or
shadowing ``pkg.py`` with ``pkg/__init__.py``) therefore must widen unchanged
importers so incremental output matches a fresh full build (#5727).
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


_CASES = {
    # Issue #5727 exact repro: from pkg import mod resolves to pkg/__init__.py until pkg/mod.py is added
    "submodule-in-package": (
        {
            "pkg/__init__.py": "",
            "b.py": "from pkg import mod\n\ndef g():\n    return mod.f()\n",
        },
        {"pkg/mod.py": "def f():\n    return 1\n"},
    ),
    # from pkg import sub resolves to pkg/__init__.py until pkg/sub/__init__.py is added
    "subpackage-in-package": (
        {
            "pkg/__init__.py": "",
            "b.py": "from pkg import sub\n\ndef g():\n    return sub.f()\n",
        },
        {"pkg/sub/__init__.py": "def f():\n    return 1\n"},
    ),
    # relative import inside package sibling
    "relative-import-in-package": (
        {
            "pkg/__init__.py": "",
            "pkg/a.py": "from . import mod\n\ndef g():\n    return mod.f()\n",
        },
        {"pkg/mod.py": "def f():\n    return 1\n"},
    ),
    # __init__.py itself importing a submodule added later (no self-import edge in stored graph)
    "init-imports-added-submodule": (
        {
            "pkg/__init__.py": "from . import mod\n\ndef g():\n    return mod.f()\n",
        },
        {"pkg/mod.py": "def f():\n    return 1\n"},
    ),
    # pkg/__init__.py shadows existing pkg.py module file
    "package-shadows-module-file": (
        {
            "pkg.py": "def f():\n    return 2\n",
            "b.py": "from pkg import f\n\ndef g():\n    return f()\n",
        },
        {"pkg/__init__.py": "def f():\n    return 1\n"},
    ),
    # nested package: from pkg.sub import mod resolves to pkg/sub/__init__.py until pkg/sub/mod.py is added
    "nested-submodule-in-subpackage": (
        {
            "pkg/__init__.py": "",
            "pkg/sub/__init__.py": "",
            "b.py": "from pkg.sub import mod\n\ndef g():\n    return mod.f()\n",
        },
        {"pkg/sub/mod.py": "def f():\n    return 1\n"},
    ),
}


@pytest.mark.parametrize("command", sorted(_COMMANDS))
@pytest.mark.parametrize("case", sorted(_CASES))
def test_importer_follows_added_python_module_or_package(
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
    ("added", "init_body", "stored_mod", "expected"),
    [
        ("pkg/mod.py", "", False, ["b.py"]),
        ("pkg/sub/__init__.py", "", False, ["b.py"]),
        ("pkg/mod.py", "from . import mod\n", False, ["b.py", "pkg/__init__.py"]),
        ("pkg/mod.py", "", True, []),  # already in stored graph -> ordinary edit
        ("other/mod.py", "", False, []),
        ("pkg/mod.ts", "", False, []),
        ("mod/__init__.py", "", False, ["plain.py"]),  # shadows mod.py
    ],
)
def test_py_shadowed_importers_selection(
    tmp_path: Path,
    added: str,
    init_body: str,
    stored_mod: bool,
    expected: list[str],
) -> None:
    from graphify.watch import _py_shadowed_importers

    root = tmp_path.resolve()
    files = {
        "pkg/__init__.py": init_body,
        "mod.py": "def m():\n    return 1\n",
        "b.py": "from pkg import mod\n",
        "plain.py": "from mod import m\n",
        added: "",
    }
    _write(root, files)

    def identity(source: str) -> str:
        path = Path(source)
        return (path if path.is_absolute() else root / path).resolve().as_posix()

    nodes = [
        {"id": "pkg_init", "source_file": "pkg/__init__.py"},
        {"id": "mod", "source_file": "mod.py"},
        {"id": "b", "source_file": "b.py"},
        {"id": "plain", "source_file": "plain.py"},
    ]
    if stored_mod:
        nodes.append({"id": "pkg_mod", "source_file": "pkg/mod.py"})

    edges = [
        {
            "source": "b",
            "target": "pkg_init",
            "relation": "imports_from",
            "source_file": "b.py",
        },
        {
            "source": "plain",
            "target": "mod",
            "relation": "imports_from",
            "source_file": "plain.py",
        },
    ]
    code_files = [root / rel for rel in sorted(files)]
    found = _py_shadowed_importers([root / added], code_files, nodes, edges, identity, set())
    assert sorted(path.relative_to(root).as_posix() for path in found) == expected
