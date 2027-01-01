"""Mapped Kotlin imports point only to the declaration, never a bare-name stub."""

from pathlib import Path

import pytest

from graphify.build import build_from_json
from graphify.extract import extract


@pytest.mark.parametrize("ext", [".kt", ".kts"])
def test_mapped_kotlin_import_target(tmp_path: Path, ext: str):
    (tmp_path / ".graphifyrc").write_text(f"language.ktsrc={ext}\n", encoding="utf-8")
    caller = tmp_path / "Demo.ktsrc"
    caller.write_text("package demo\nimport tools.Widget\nfun run() = Widget()\n", encoding="utf-8")
    model = tmp_path / "Models.ktsrc"
    model.write_text("package tools\nclass Widget\n", encoding="utf-8")

    raw = extract([caller, model], root=tmp_path, cache_root=tmp_path / "out", parallel=False)
    graph = build_from_json(raw, root=tmp_path, directed=True)
    targets = [
        graph.nodes[v]["label"] for u, v, e in graph.edges(data=True)
        if graph.nodes[u]["label"] == caller.name and e["relation"] == "imports"
    ]
    assert targets == ["Widget"]
    widget = next(n["id"] for n in raw["nodes"] if n["label"] == "Widget")
    assert {e["target"] for e in raw["edges"] if e["relation"] == "imports"} == {widget}
