"""Caller-only rebuilds resolve imports through unchanged Python packages."""

import json
from pathlib import Path

from graphify.watch import _rebuild_code


def _write_corpus(root: Path) -> Path:
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "foo.py").write_text(
        "def f():\n    return 1\n", encoding="utf-8"
    )
    (root / "pkg" / "__init__.py").write_text(
        "from .foo import f\n", encoding="utf-8"
    )
    caller = root / "app.py"
    caller.write_text(
        "from pkg import f\n\n"
        "def main():\n"
        "    return f()\n",
        encoding="utf-8",
    )
    return caller


def _rebuild(root: Path, *, changed: Path | None = None, force: bool = False) -> None:
    assert _rebuild_code(
        root,
        changed_paths=[changed] if changed else None,
        no_cluster=True,
        acquire_lock=False,
        force=force,
    )


def _calls(root: Path) -> list[tuple[str, str, str]]:
    graph = json.loads(
        (root / "graphify-out" / "graph.json").read_text(encoding="utf-8")
    )
    nodes = {node["id"]: node for node in graph["nodes"]}
    return sorted(
        (
            nodes[edge["target"]]["label"],
            nodes[edge["target"]]["source_file"],
            edge["source_file"],
        )
        for edge in graph["links"]
        if edge["relation"] == "calls"
        and nodes[edge["source"]]["label"] == "main()"
    )


def test_caller_only_edit_resolves_through_unchanged_package_init(tmp_path, monkeypatch):
    monkeypatch.delenv("GRAPHIFY_OUT", raising=False)
    caller = _write_corpus(tmp_path / "corpus")
    root = caller.parent

    _rebuild(root)
    expected = [("f()", "pkg/foo.py", "app.py")]
    assert _calls(root) == expected

    caller.write_text(
        "# edited caller\n" + caller.read_text(encoding="utf-8"), encoding="utf-8"
    )
    _rebuild(root, changed=caller)
    incremental = _calls(root)

    _rebuild(root, force=True)
    assert incremental == expected
    assert _calls(root) == expected
