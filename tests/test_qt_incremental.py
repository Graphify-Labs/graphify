"""Keep Qt aliases independent of which end of a binding changed."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from graphify import cache
from graphify.extract import extract
from graphify.watch import _rebuild_code

pytest.importorskip("tree_sitter_qmljs")


def _bindings(data):
    nodes = {n["id"]: n for n in data["nodes"]}
    return sorted((nodes[e.get("_src", e["source"])]["label"],
                   nodes[e.get("_tgt", e["target"])]["label"],
                   nodes[e.get("_tgt", e["target"])].get("source_file") or "")
                  for e in data.get("links", data.get("edges", ()))
                  if e["relation"] == "instantiates")


@pytest.mark.parametrize("schema", [67, 68, 69])
def test_prior_ast_entries_without_qt_metadata_are_not_reused(tmp_path, monkeypatch, schema):
    header = tmp_path / "Backend.hpp"
    header.write_text("class Backend { Q_OBJECT\n QML_NAMED_ELEMENT(Panel)\n};\n")
    qml = tmp_path / "Screen.qml"
    qml.write_text("Item { Panel { id: panel } }")
    with monkeypatch.context() as old:
        old.setattr(cache, "_AST_CACHE_SCHEMA", schema)
        cache.save_cached(header, {"nodes": [], "edges": []}, root=tmp_path)
        assert cache.load_cached(header, root=tmp_path) is not None
    assert cache.load_cached(header, root=tmp_path) is None
    assert _bindings(extract([header, qml], root=tmp_path)) == [("panel", "Backend", "Backend.hpp")]


def test_changed_qml_uses_unchanged_class_from_direct_resolution_context(tmp_path):
    header = tmp_path / "Backend.hpp"
    header.write_text("class Backend { Q_OBJECT\n QML_NAMED_ELEMENT(Panel)\n};\n")
    qml = tmp_path / "Screen.qml"
    qml.write_text("Item { Panel { id: first } }")
    result = extract([header, qml], root=tmp_path)
    old = [n for n in result["nodes"] if n.get("source_file") == "Backend.hpp"]
    snapshot = json.dumps(old, sort_keys=True)
    qml.write_text("Item { Panel { id: second } }")
    fresh = extract([qml], root=tmp_path, resolution_context_nodes=old)
    assert not any(n.get("source_file") == "Backend.hpp" for n in fresh["nodes"])
    assert json.dumps(old, sort_keys=True) == snapshot
    assert _bindings({**fresh, "nodes": old + fresh["nodes"]}) == [("second", "Backend", "Backend.hpp")]


@pytest.mark.parametrize("mode", ["watch", "watch-raw", "cli"])
def test_incremental_qt_links_match_fresh_extraction(tmp_path, monkeypatch, mode):
    root = tmp_path / "src"
    root.mkdir()
    monkeypatch.chdir(root)
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1]))
    monkeypatch.setenv("GRAPHIFY_MAX_WORKERS", "1")
    header = root / "native.hpp"
    header.write_text("class Native { Q_OBJECT\n QML_NAMED_ELEMENT(Widget)\n};\n")
    py = root / "model.py"
    declaration = ("from PySide6.QtCore import QObject\nfrom PySide6.QtQml import QmlNamedElement\n"
                   '@QmlNamedElement("Panel")\nclass {}(QObject): pass\n')
    view = root / "Screen.qml"
    py.write_text(declaration.format("First"))
    view.write_text("Item { Widget { id: native } Panel { id: panel } }")

    def rebuild(*changed):
        if mode == "cli":
            subprocess.run([sys.executable, "-m", "graphify", "extract", str(root),
                            "--code-only", "--no-cluster"], check=True, env=os.environ.copy())
        else:
            assert _rebuild_code(root, changed_paths=list(changed) or None,
                                 no_cluster=mode == "watch-raw", acquire_lock=False)
        graph = json.loads((root / "graphify-out/graph.json").read_text(encoding="utf-8"))
        paths = [p for p in (header, py, view) if p.exists()]
        fresh = extract(paths, root=root, cache_root=tmp_path / "control")
        assert _bindings(graph) == _bindings(fresh)
        return _bindings(graph)

    assert ("panel", "First", "model.py") in rebuild()
    view.write_text("Item { Widget { id: changed } Panel { id: panel } }")
    assert ("changed", "Native", "native.hpp") in rebuild(view)
    py.write_text(declaration.format("Second"))
    assert ("panel", "Second", "model.py") in rebuild(py)
    py.unlink()
    assert not any(path == "model.py" for _, _, path in rebuild(py))
    py.write_text(declaration.format("Third"))
    assert ("panel", "Third", "model.py") in rebuild(py)
