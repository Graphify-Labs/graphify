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


@pytest.mark.parametrize("schema", [67, 68, 69, 70, 71, 72, 73])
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


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = (tmp_path / "src").resolve()
    root.mkdir()
    monkeypatch.chdir(root)
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1]))
    monkeypatch.setenv("GRAPHIFY_MAX_WORKERS", "1")
    return root


def _rebuild(root, mode, *changed):
    if mode == "cli":
        subprocess.run([sys.executable, "-m", "graphify", "extract", str(root),
                        "--code-only", "--no-cluster"], check=True, env=os.environ.copy())
    else:
        assert _rebuild_code(root, changed_paths=list(changed) or None,
                             no_cluster=mode == "watch-raw", acquire_lock=False)
    return json.loads((root / "graphify-out/graph.json").read_text(encoding="utf-8"))


def test_qt_replay_keeps_collision_partners_without_refreshing_unrelated_inputs(project):
    from graphify.watch import _incremental_batch

    files = [project / name for name in ("View.qml", "lib.py", "lib.ts", "other.go")]
    for path in files:
        path.touch()
    view, python, typescript, other = files

    def batch(changed):
        return _incremental_batch([changed], set(), files, {}, str, project, set())

    assert batch(other) == ([other], [])
    assert batch(view) == ([view, python, typescript], [])


@pytest.mark.parametrize("mode", ["watch-raw", "cli"])
def test_qt_replay_does_not_cache_a_shadowed_python_import(project, mode):
    (project / "View.qml").write_text("Item {}")
    (project / "pkg.py").write_text("def f(): return 1\n")
    (project / "b.py").write_text("import pkg\ndef g(): return pkg.f()\n")

    def targets(*changed):
        data = _rebuild(project, mode, *changed)
        files = {n["id"]: n["source_file"] for n in data["nodes"]}
        return sorted((e["relation"], files[e["target"]])
                      for e in data.get("links", data.get("edges", ()))
                      if e["source_file"] == "b.py" and e["relation"] in {"imports", "calls"})

    assert targets() == [("calls", "pkg.py"), ("imports", "pkg.py")]
    package = project / "pkg/__init__.py"
    package.parent.mkdir()
    package.write_text("def f(): return 2\n")
    assert targets(package) == [("calls", "pkg/__init__.py"), ("imports", "pkg/__init__.py")]


@pytest.mark.parametrize("mode", ["watch", "watch-raw", "cli"])
def test_removing_one_cpp_connection_keeps_the_other_file(project, mode):
    (project / "types.hpp").write_text("""class Sender : public QObject {
    Q_OBJECT
signals: void ready();
};
class Receiver : public QObject {
    Q_OBJECT
public slots: void apply();
};
""")
    for name in ("a", "b"):
        (project / f"{name}.cpp").write_text(f"""#include "types.hpp"
void {name}(Sender *s, Receiver *r) {{
    QObject::connect(s, &Sender::ready, r, &Receiver::apply);
}}
""")

    def connection(*changed):
        data = _rebuild(project, mode, *changed)
        edges = [e for e in data.get("links", data.get("edges", ())) if e["relation"] == "connects"]
        assert len(edges) == 1
        return edges[0]

    first = connection()
    surviving, = first["also_seen"]
    assert {first["source_file"], surviving["source_file"]} == {"a.cpp", "b.cpp"}
    removed = project / first["source_file"]
    removed.unlink()
    current = connection(removed)
    assert current["source_file"] == surviving["source_file"]
    assert "also_seen" not in current
    header = project / "types.hpp"
    original = header.read_text()
    header.write_text(original.replace("signals:", "public:"))
    changed = _rebuild(project, mode, header)
    assert not any(e["relation"] == "connects" for e in changed.get("links", changed.get("edges", ())))
    header.write_text(original)
    assert connection(header)["source_file"] == surviving["source_file"]


@pytest.mark.parametrize("mode", ["watch", "watch-raw", "cli"])
def test_python_only_event_links_track_both_endpoints_and_wiring(project, mode):
    pkg = project / "pkg"
    pkg.mkdir()
    signal, slot, wire = (pkg / name for name in ("source.py", "view.py", "wire.py"))
    source = "from PySide6.QtCore import QObject, Signal\nclass Source(QObject):\n    ready = Signal()\n"
    signal.write_text(source)
    slot.write_text("class View:\n    def onReady(self): pass\n")
    wiring = """from .source import Source
from .view import View
def bind():
    job = Source()
    view = View()
    job.ready.connect(view.onReady)
"""
    wire.write_text(wiring)

    def events(*changed):
        data = _rebuild(project, mode, *changed)
        return sorted((e["relation"], e["source_file"]) for e in data.get("links", data.get("edges", ()))
                      if e.get("context") in {"qt_connect", "qt_disconnect", "qt_emit"})

    connected = [("connects", "pkg/wire.py")]
    assert events() == connected
    slot.write_text("class View:\n    def onHold(self): pass\n")
    assert not events(slot)
    slot.write_text("class View:\n    def onReady(self): pass\n")
    assert events(slot) == connected
    wire.write_text(wiring + "    job.ready.disconnect(view.onReady)\n")
    both = connected + [("disconnects", "pkg/wire.py")]
    assert events(wire) == both
    signal.write_text(source.replace("Signal()", "None"))
    assert not events(signal)
    signal.write_text(source)
    assert events(signal) == both


@pytest.mark.parametrize("mode", ["watch", "watch-raw", "cli"])
def test_qml_calls_follow_module_exports_and_overload_changes(project, mode):
    lib = project / "lib"
    lib.mkdir()
    manifest = lib / "qmldir"
    manifest.write_text("module Utils\nColors 1.0 first.js\n")
    for name in ("first.js", "second.js"):
        (lib / name).write_text("function pick() { return true }\n")
    header = project / "Model.hpp"
    source = """class Model : public QObject {
    Q_OBJECT
    QML_ELEMENT
    QML_SINGLETON
public:
    Q_SLOT void setColor(bool);
    Q_INVOKABLE void setColor(int, int);
};
"""
    header.write_text(source)
    (project / "Page.qml").write_text(
        "import Utils 1.0 as Helpers\nItem { function run() { Model.setColor(Helpers.Colors.pick()) } }"
    )

    def calls(*changed):
        data = _rebuild(project, mode, *changed)
        nodes = {n["id"]: n for n in data["nodes"]}
        return sorted((nodes[e["target"]]["source_file"], nodes[e["target"]]["label"])
                      for e in data.get("links", data.get("edges", ()))
                      if e["relation"] == "calls" and nodes[e["source"]]["label"] == "run()")

    native = ("Model.hpp", ".setColor()")
    assert calls() == [native, ("lib/first.js", "pick()")]
    manifest.write_text("module Utils\nColors 1.0 second.js\n")
    assert calls(manifest) == [native, ("lib/second.js", "pick()")]
    header.write_text(source.replace("Q_SLOT ", "").replace("Q_INVOKABLE ", ""))
    assert calls(header) == [("lib/second.js", "pick()")]
    (lib / "second.js").unlink()
    assert calls(lib / "second.js") == []


@pytest.mark.parametrize("mode", ["watch", "watch-raw", "cli"])
def test_incremental_qt_links_match_fresh_extraction(tmp_path, project, mode):
    root = project
    header = root / "native.hpp"
    header.write_text("class Native { Q_OBJECT\n QML_NAMED_ELEMENT(Widget)\n};\n")
    py = root / "model.py"
    declaration = ("from PySide6.QtCore import QObject\nfrom PySide6.QtQml import QmlNamedElement\n"
                   '@QmlNamedElement("Panel")\nclass {}(QObject): pass\n')
    view = root / "Screen.qml"
    py.write_text(declaration.format("First"))
    view.write_text("Item { Widget { id: native } Panel { id: panel } }")

    def rebuild(*changed):
        graph = _rebuild(root, mode, *changed)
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
