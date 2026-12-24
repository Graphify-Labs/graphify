"""A re-extracted Python importer keeps its `uses` edge to an unchanged module.

`_resolve_cross_file_imports` maps each imported name to the class that
declares it. An incremental run re-extracts only the changed importer, so the
declaring module reaches the resolver as read-only resolution context, not as a
fresh result. The map was built from the fresh results alone, so the importer
lost its INFERRED `uses` edge until the next full build.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from graphify.extract import extract

_CLS = "class Cls:\n    def m(self):\n        return 1\n"
_USE = "from cls import Cls\n\n\ndef run():\n    return Cls().m()\n"


def _write(root: Path, files: dict[str, str]) -> list[Path]:
    paths = []
    for name, body in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        paths.append(path)
    return paths


def _uses(edges: list[dict]) -> set[tuple[str, str, str, float]]:
    return {
        (e["source"], e["target"], e["confidence"], e.get("confidence_score"))
        for e in edges if e.get("relation") == "uses"
    }


def _context(result: dict, unchanged: set[str]) -> list[dict]:
    """The read-only nodes an incremental run hands extract() for unchanged files."""
    return [
        {k: n[k] for k in ("id", "label", "source_file", "file_type", "type") if k in n}
        for n in result["nodes"]
        if n.get("source_file") in unchanged
    ]


@pytest.mark.parametrize(
    ("files", "changed", "edge"),
    [
        ({"cls.py": _CLS, "use.py": _USE}, "use.py", ("use_run", "cls_cls")),
        (
            {"pkg/__init__.py": "", "pkg/cls.py": _CLS,
             "pkg/use.py": _USE.replace("from cls", "from .cls")},
            "pkg/use.py", ("pkg_use_run", "pkg_cls_cls"),
        ),
        (
            {"pkg/__init__.py": "", "pkg/cls.py": _CLS,
             "pkg/use.py": _USE.replace("from cls", "from pkg.cls")},
            "pkg/use.py", ("pkg_use_run", "pkg_cls_cls"),
        ),
    ],
    ids=["absolute", "relative", "dotted"],
)
def test_importer_alone_resolves_against_context(tmp_path, files, changed, edge) -> None:
    paths = _write(tmp_path, files)
    full = extract(paths, root=tmp_path, cache_root=tmp_path / "out-full", parallel=False)
    expected = _uses(full["edges"])
    assert {(s, t) for s, t, _, _ in expected} == {edge}
    assert next(iter(expected))[2:] == ("INFERRED", 0.95)

    unchanged = {n["source_file"] for n in full["nodes"] if n.get("source_file")} - {changed}
    alone = extract(
        [tmp_path / changed], root=tmp_path, cache_root=tmp_path / "out-inc", parallel=False,
        resolution_context_nodes=_context(full, unchanged),
    )
    assert _uses(alone["edges"]) == expected
    assert all(e["source_file"] == changed for e in alone["edges"] if e["relation"] == "uses")


def test_context_only_widens_the_map(tmp_path) -> None:
    """Context never emits edges of its own, and keeps the same name filters."""
    files = {
        "cls.py": _CLS + "\n\nclass _Hidden:\n    pass\n",
        "other.py": "from cls import Cls\n\n\ndef other():\n    return Cls()\n",
        "use.py": "from cls import Cls, _Hidden\n\n\ndef run():\n    return Cls(), _Hidden()\n",
    }
    paths = _write(tmp_path, files)
    full = extract(paths, root=tmp_path, cache_root=tmp_path / "out-full", parallel=False)
    alone = extract(
        [tmp_path / "use.py"], root=tmp_path, cache_root=tmp_path / "out-inc", parallel=False,
        resolution_context_nodes=_context(full, {"cls.py", "other.py"}),
    )
    assert {(s, t) for s, t, _, _ in _uses(alone["edges"])} == {("use_run", "cls_cls")}


def _run_cli(root: Path, args: list[str]) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GRAPHIFY_")}
    env["GRAPHIFY_BACKEND"] = "none"
    env.pop("PYTHONSAFEPATH", None)
    result = subprocess.run(
        [sys.executable, "-m", "graphify", *args], cwd=root, env=env,
        capture_output=True, text=True, timeout=300,
    )
    assert result.returncode == 0, result.stderr[-2000:]


def _graph_uses(root: Path) -> set[tuple[str, str, str]]:
    data = json.loads((root / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    return {
        (e["source"], e["target"], e.get("confidence"))
        for e in data.get("links", data.get("edges", []))
        if e.get("relation") == "uses"
    }


@pytest.mark.parametrize("command", ["update", "extract"])
@pytest.mark.parametrize(
    ("initial", "step"),
    [
        ({"cls.py": _CLS, "use.py": _USE}, {"use.py": _USE + "# touched\n"}),
        ({"cls.py": _CLS}, {"use.py": _USE}),
        (
            {"pkg/__init__.py": "", "pkg/cls.py": _CLS,
             "pkg/use.py": _USE.replace("from cls", "from .cls")},
            {"pkg/use.py": _USE.replace("from cls", "from .cls") + "# touched\n"},
        ),
    ],
    ids=["touch-importer", "add-importer", "relative-import"],
)
def test_incremental_run_matches_full_build(tmp_path, command, initial, step) -> None:
    args = {
        "update": ["update", ".", "--no-cluster"],
        "extract": ["extract", ".", "--code-only", "--no-cluster"],
    }[command]
    inc, full = tmp_path / "inc", tmp_path / "full"
    inc.mkdir()
    full.mkdir()
    _write(inc, initial)
    _run_cli(inc, args)
    _write(inc, step)
    _run_cli(inc, args)
    _write(full, {**initial, **step})
    _run_cli(full, args)

    expected = _graph_uses(full)
    assert expected, "the full build has the uses edge"
    assert _graph_uses(inc) == expected


@pytest.mark.skipif(not hasattr(os, "symlink") or sys.platform == "win32", reason="POSIX symlink")
def test_incremental_run_under_a_symlinked_root(tmp_path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    files = {"pkg/__init__.py": "", "pkg/cls.py": _CLS,
             "pkg/use.py": _USE.replace("from cls", "from .cls")}
    args = ["extract", ".", "--code-only", "--no-cluster"]
    _write(link, files)
    _run_cli(link, args)
    _write(link, {"pkg/use.py": files["pkg/use.py"] + "# touched\n"})
    _run_cli(link, args)
    assert _graph_uses(link) == {("pkg_use_run", "pkg_cls_cls", "INFERRED")}
