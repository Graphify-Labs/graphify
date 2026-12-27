"""An incremental run must re-resolve unchanged importers of a file that was just added.

An importer extracted before the file it imports existed holds an
unresolved-import placeholder (``a``, ``ref_m``, ``go_pkg_ex_p``). An update or a
repeated ``extract`` re-extracted only the new file, so the importer kept the
placeholder a full build no longer mints and never gained the ``imports`` /
``calls`` edges into the new file. Each test compares the incremental graph with a
fresh full build of the same tree.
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
    "python": (
        {"b.py": "import os\nfrom a import f\n\ndef g():\n    return f()\n"},
        {"a.py": "def f():\n    return 1\n"},
    ),
    "typescript": (
        {
            "app/n.ts": "import fastify from 'fastify';\n"
                        "import { m } from './m';\n"
                        "export function n() { return m() + fastify(); }\n",
        },
        {"app/m.ts": "export function m() { return 1; }\n"},
    ),
    "typescript-declaration": (
        {"app.ts": "import { A } from './api';\nexport function main(): A { return { x: 1 }; }\n"},
        {"api.d.ts": "export interface A { x: number }\n"},
    ),
    "typescript-declaration-index": (
        {"app.ts": "import { A } from './types';\nexport function main(): A { return { x: 1 }; }\n"},
        {"types/index.d.ts": "export interface A { x: number }\n"},
    ),
    "typescript-index": (
        {"app.ts": "import { x } from './lib';\nexport function main() { return x(); }\n"},
        {"lib/index.ts": "export function x() { return 1; }\n"},
    ),
    "go": (
        {
            "go.mod": "module ex\n\ngo 1.21\n",
            "main.go": 'package main\n\nimport "ex/p"\n\nfunc main() { p.P() }\n',
        },
        {"p/p.go": "package p\n\nfunc P() int { return 1 }\n"},
    ),
    "rust": (
        # A plain `use crate::m::f;` placeholders on the ITEM it binds (`f`,
        # the name `main` later calls), not the module (`m`), so the added
        # file's own module name never appears in the placeholder's id (#5725).
        {"src/main.rs": "mod m;\nuse crate::m::f;\nfn main() { f(); }\n"},
        {"src/m.rs": "pub fn f() {}\n"},
    ),
}


@pytest.mark.parametrize("command", sorted(_COMMANDS))
@pytest.mark.parametrize("case", sorted(_CASES))
def test_unchanged_importer_links_to_added_file(tmp_path: Path, case: str, command: str) -> None:
    importer, target = _CASES[case]

    incremental = tmp_path / "incremental"
    _write(incremental, importer)
    _run(incremental, command)
    _write(incremental, target)
    _run(incremental, command)

    full = tmp_path / "full"
    _write(full, {**importer, **target})
    _run(full, command)

    inc_nodes, inc_edges = _shape(incremental)
    full_nodes, full_edges = _shape(full)
    assert inc_nodes == full_nodes, (
        f"only incremental: {sorted(inc_nodes - full_nodes)}; "
        f"only full build: {sorted(full_nodes - inc_nodes)}"
    )
    assert inc_edges == full_edges, (
        f"only incremental: {sorted(inc_edges - full_edges)}; "
        f"only full build: {sorted(full_edges - inc_edges)}"
    )


def _partners(tmp_path: Path, added: str) -> list[str]:
    """Run the added-file matcher against a stored graph of three importers."""
    from graphify.watch import _added_import_partners

    files = {
        "src/uses_lib.py": "",   # waits on `lib_helpers` (a directory token in the middle)
        "src/uses_src.py": "",   # waits on `src_core` (a common directory name first)
        "src/uses_util.py": "",  # waits on `util` (a bare stem)
        added: "",
    }
    _write(tmp_path, files)
    root = tmp_path.resolve()

    def identity(source: str) -> str:
        path = Path(source)
        return (path if path.is_absolute() else root / path).resolve().as_posix()

    nodes = [
        {"id": "src_uses_lib", "source_file": "src/uses_lib.py"},
        {"id": "src_uses_src", "source_file": "src/uses_src.py"},
        {"id": "src_uses_util", "source_file": "src/uses_util.py"},
        {"id": "lib_helpers", "source_file": ""},
        {"id": "src_core", "source_file": ""},
        {"id": "util", "source_file": ""},
    ]
    edges = [
        {"source": "src_uses_lib", "target": "lib_helpers", "relation": "imports_from",
         "source_file": "src/uses_lib.py", "_origin": "ast"},
        {"source": "src_uses_src", "target": "src_core", "relation": "imports_from",
         "source_file": "src/uses_src.py", "_origin": "ast"},
        {"source": "src_uses_util", "target": "util", "relation": "imports",
         "source_file": "src/uses_util.py", "_origin": "ast"},
    ]
    code_files = [root / rel for rel in files]
    found = _added_import_partners([root / added], code_files, nodes, edges, identity, set())
    return sorted(path.relative_to(root).as_posix() for path in found)


@pytest.mark.parametrize(
    ("added", "expected"),
    [
        # A common directory name in the added file's path widens nothing.
        ("src/zeta.py", []),
        ("lib/zeta.py", []),
        ("src/lib/zeta.py", []),
        # The stem that ends a placeholder id does.
        ("lib/helpers.py", ["src/uses_lib.py"]),
        ("src/core.py", ["src/uses_src.py"]),
        ("tools/util.py", ["src/uses_util.py"]),
        # A directory module matches on its directory.
        ("src/core/__init__.py", ["src/uses_src.py"]),
        # A stem only in the middle of an id does not.
        ("other/lib.py", []),
    ],
)
def test_added_file_widens_only_importers_whose_placeholder_names_it(
    tmp_path: Path, added: str, expected: list[str]
) -> None:
    assert _partners(tmp_path, added) == expected


@pytest.mark.parametrize("command", sorted(_COMMANDS))
def test_java_restored_import_with_a_same_named_file_in_another_package(tmp_path, command):
    files = {
        "store/Policy.java": (
            "package store;\nimport lib.Prefs;\n"
            "class Policy { int load() { return Prefs.get(); } }\n"
        ),
        "other/Prefs.java": (
            "package other;\npublic class Prefs { public static int get() { return 2; } }\n"
        ),
    }
    provider = {"lib/Prefs.java": "package lib;\npublic class Prefs { public static int get() { return 1; } }\n"}
    full = tmp_path / "full"
    _write(full, {**files, **provider})
    _run(full, command)
    expected_nodes, expected = _shape(full)
    call = ("store_policy_policy_load", "lib_prefs_prefs_get", "calls")
    assert call in expected

    project = tmp_path / "incremental"
    _write(project, files)
    _run(project, command)
    for phase in ("add", "restore"):
        _write(project, provider)
        _run(project, command)
        nodes, edges = _shape(project)
        assert nodes == expected_nodes, phase
        assert call in edges, phase
        assert edges == expected, phase
        if phase == "add":
            (project / "lib/Prefs.java").unlink()
            _run(project, command)
            assert not any(rel == "calls" for _, _, rel in _shape(project)[1])


def test_java_file_alias_widens_only_matching_java_importers(tmp_path):
    from graphify.watch import _added_import_partners

    sources = ["Policy.java", "Other.java", "Caller.kt", "NonImport.java", "other/Prefs.java", "lib/Prefs.java"]
    _write(tmp_path, dict.fromkeys(sources, ""))
    files = [tmp_path / name for name in sources]
    nodes = [{"id": "other_prefs", "source_file": "other/Prefs.java", "label": "other/Prefs.java"}]
    edges = [
        {"source_file": name, "target": "other_prefs", "relation": rel, "_origin": "ast"}
        for name, rel in [("Policy.java", "imports"), ("Caller.kt", "imports"), ("NonImport.java", "calls")]
    ]

    def identity(source):
        return (tmp_path / source).resolve().as_posix()

    assert _added_import_partners([files[-1]], files, nodes, edges, identity, set()) == [files[0]]
    assert _added_import_partners([files[1]], files, nodes, edges, identity, set()) == []
    assert _added_import_partners([files[-2]], files, nodes, edges, identity, set()) == []
