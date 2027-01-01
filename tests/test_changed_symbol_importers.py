"""An edit that adds or removes a symbol must refresh the importers naming it.

A call to a function its module doesn't define yet has no edge in the stored
graph, so nothing there points back at the caller once the function appears.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_GO = {"go.mod": "module ex.com/x\n\ngo 1.22\n"}
_PY_APP = "from store import save\n\ndef run():\n    return save()\n"
_TS_APP = 'import { save } from "%s";\nexport function run() { return save(); }\n'

# name: (files that stay as they are, edited file, without the symbol, with it)
_CASES = {
    "python-function": (
        {"app.py": _PY_APP}, "store.py",
        "def other(): return 1\n",
        "def other(): return 1\n\ndef save(): return 2\n",
    ),
    "python-reexport": (
        {"app.py": _PY_APP.replace("store", "pkg"), "pkg/__init__.py": "from .impl import save\n"},
        "pkg/impl.py",
        "def store_it(): return 2\n",
        "def save(): return 2\n",
    ),
    "python-constructor": (
        {"app.py": "from store import Store\n\ndef run():\n    return Store()\n"}, "store.py",
        "class Store:\n    def get(self): return 1\n",
        "class Store:\n    def __init__(self): self.n = 1\n    def get(self): return 1\n",
    ),
    "ts-function": (
        {"app.ts": _TS_APP % "./store"}, "store.ts",
        "export function other() { return 1; }\n",
        "export function other() { return 1; }\nexport function save() { return 2; }\n",
    ),
    "ts-barrel": (
        {"app.ts": _TS_APP % "./lib", "lib/index.ts": 'export * from "./store";\n'}, "lib/store.ts",
        "export function other() { return 1; }\n",
        "export function save() { return 2; }\n",
    ),
    "ts-constructor": (
        {"app.ts": 'import { Store } from "./store";\nexport function run() { return new Store(); }\n'},
        "store.ts",
        "export class Store { get() { return 1; } }\n",
        "export class Store { constructor() {} get() { return 1; } }\n",
    ),
    "elixir-bang-function": (
        {"lib/a.ex": "defmodule X.A do\n  alias X.Store\n  def run, do: Store.save!()\nend\n"},
        "lib/store.ex",
        "defmodule X.Store do\n  def other, do: 1\nend\n",
        "defmodule X.Store do\n  def other, do: 1\n  def save!, do: 2\nend\n",
    ),
    "go-function": (
        {**_GO, "app/run.go": 'package app\n\nimport "ex.com/x/lib"\n\nfunc Run() int { return lib.Save() }\n'},
        "lib/store.go",
        "package lib\n\nfunc Other() int { return 1 }\n",
        "package lib\n\nfunc Other() int { return 1 }\n\nfunc Save() int { return 2 }\n",
    ),
    "go-same-package": (
        {**_GO, "lib/run.go": "package lib\n\nfunc Run() int { return save() }\n"},
        "lib/store.go",
        "package lib\n\nfunc other() int { return 1 }\n",
        "package lib\n\nfunc other() int { return 1 }\n\nfunc save() int { return 2 }\n",
    ),
}


def _write(root: Path, files: dict[str, str]) -> None:
    for name, source in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")


def _calls(root: Path, output: Path, mode: str) -> set[tuple[str, str]]:
    env = {
        key: value for key, value in os.environ.items()
        if not any(part in key for part in ("API_KEY", "GRAPHIFY_", "OLLAMA", "AWS_", "PYTHONPATH"))
    }
    project = Path(__file__).resolve().parents[1]
    env.update(
        GRAPHIFY_BACKEND="none", GRAPHIFY_OUT=str(output / "graphify-out"), PYTHONPATH=str(project),
    )
    command = ["extract", str(root), "--code-only", "--no-cluster", "--out", str(output)]
    if mode == "update":
        command = ["update", str(root), "--no-cluster"]
    result = subprocess.run(
        [sys.executable, "-m", "graphify", *command], cwd=project, env=env,
        text=True, capture_output=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    graph = json.loads((output / "graphify-out/graph.json").read_text(encoding="utf-8"))
    return {
        (edge["source"], edge["target"])
        for edge in graph.get("links", graph.get("edges", []))
        if edge.get("relation") == "calls"
    }


@pytest.mark.parametrize(("mode", "case"), [
    *(("update", case) for case in sorted(_CASES)),
    ("extract", "python-function"), ("extract", "ts-barrel"),
])
def test_symbol_edit_matches_fresh_graph(tmp_path: Path, mode: str, case: str) -> None:
    unchanged, edited, without, having = _CASES[case]
    root, warm = tmp_path / "src", tmp_path / "warm"
    _write(root, {**unchanged, edited: without})
    before = _calls(root, warm, mode)

    _write(root, {edited: having})
    added = _calls(root, warm, mode)
    assert added != before
    assert added == _calls(root, tmp_path / "cold-added", mode)

    _write(root, {edited: without})
    assert _calls(root, warm, mode) == before


def test_only_importers_naming_a_changed_symbol_are_refreshed(tmp_path: Path) -> None:
    from graphify.build import _norm_source_file
    from graphify.watch import _changed_symbol_importers, _StoredSourcePaths

    root = tmp_path.resolve()
    # Path is declared outside the project, so it is never a symbol of store.py.
    store = "from pathlib import Path\n\ndef other(p: Path): return 1\n\nclass Store:\n    def get(self): return 1\n"
    _write(root, {
        "store.py": store,
        "app.py": _PY_APP,
        "quiet.py": "from pathlib import Path\nfrom store import other\n\ndef run(p: Path):\n    return other(p)\n",
        "stranger.py": "def save_all(save):\n    return save()\n",
    })
    _calls(root, root, "update")
    graph = json.loads((root / "graphify-out/graph.json").read_text(encoding="utf-8"))
    paths = _StoredSourcePaths(
        graph, out=root / "graphify-out", project_root=root, watch_root=root,
        normalize_source=_norm_source_file,
    )

    def partners(source: str) -> list[str]:
        _write(root, {"store.py": source})
        found = _changed_symbol_importers(
            [root / "store.py"], sorted(root.glob("*.py")), graph["nodes"],
            graph.get("links", graph.get("edges", [])),
            lambda sf: paths.absolute_identity(sf, root) if sf else None, root, set(),
        )
        return [p.name for p in found]

    assert partners(store.replace("return 1", "return 99")) == []
    assert partners(store + "\ndef save(): return 2\n") == ["app.py"]
    assert partners(store.replace("other", "another")) == ["quiet.py"]


@pytest.mark.parametrize(("files", "edited", "extra", "expected"), [
    pytest.param({
        "A.cs": "namespace N { public class Store { public int Get() { return 1; } } }\n",
        "B.cs": "namespace N { public class Repo { public int Id() { return 1; } } }\n",
        "C.cs": "using N;\nclass U { int R(Repo r) { return r.Id() + new Store().Get(); } }\n",
    }, "A.cs", "// note\n", ["A.cs"], id="csharp-comment"),
    pytest.param({
        "Store.php": "<?php\nnamespace L;\nclass Store {}\n",
        "Base.php": "<?php\nnamespace L;\nclass Base {}\n",
        "app.php": "<?php\nnamespace A;\nuse L\\Store;\nuse L\\Base;\n// save\nclass U extends Base {}\n",
    }, "Store.php", "function save() { return 2; }\n", ["Store.php"], id="php-third-file"),
    pytest.param({
        **_GO,
        "lib/t.go": "package lib\n\ntype S struct{}\n",
        "lib/m.go": "package lib\n\nfunc (s *S) Get() int { return 1 }\n",
        "app/a.go": 'package app\n\nimport "ex.com/x/lib"\n\nfunc Run(s *lib.S) int { return s.Get() }\n',
    }, "lib/m.go", "// note\n", ["lib/m.go"], id="go-method-comment"),
    pytest.param({
        "pkg/__init__.py": "from .impl import Store\n\ndef helper(): return 1\n",
        "pkg/impl.py": "class Store:\n    def put(self): return 1\n",
        "app.py": "from pkg import helper\n\ndef run():\n    return helper()\n",
    }, "pkg/impl.py", "    def __init__(self): self.n = 1\n", ["pkg/__init__.py", "pkg/impl.py"],
        id="python-package-client"),
])
def test_edit_reextracts_no_unrelated_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    files: dict[str, str], edited: str, extra: str, expected: list[str],
) -> None:
    import graphify.extract
    from graphify.watch import _rebuild_code

    root = tmp_path.resolve()
    _write(root, files)
    assert _rebuild_code(root, no_cluster=True)
    batches = []
    real = graphify.extract.extract

    def spy(paths, *args, **kwargs):
        batches.append(sorted(p.relative_to(root).as_posix() for p in paths))
        return real(paths, *args, **kwargs)

    monkeypatch.setattr(graphify.extract, "extract", spy)
    _write(root, {edited: files[edited] + extra})
    assert _rebuild_code(root, no_cluster=True, incremental=True)
    assert batches == [expected]
