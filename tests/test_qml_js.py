"""Qualified JavaScript imports in QML and Qt script resources."""
from pathlib import Path
from textwrap import dedent

import pytest

from graphify.extract import extract, extract_js, extract_qml
from graphify.extractors.qml_js import resolve_qml_js

pytest.importorskip("tree_sitter_qmljs")


def _write(root, name, code):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dedent(code).strip() + "\n", encoding="utf-8")
    return path


def _resolve(root, *paths):
    results = [extract_qml(p) if p.suffix == ".qml" else extract_js(p) for p in paths]
    nodes = [n for result in results for n in result["nodes"]]
    edges = [e for result in results for e in result["edges"]]
    resolve_qml_js(results, nodes, edges)
    by_id = {n["id"]: n for n in nodes}
    links = []
    for edge in edges:
        if edge["relation"] not in ("calls", "references", "imports_from"):
            continue
        target = by_id[edge["target"]]
        if not target["source_file"].endswith((".js", ".mjs")):
            continue
        assert edge["confidence"] == "EXTRACTED"
        assert edge["source_file"] == by_id[edge["source"]]["source_file"]
        target_file = Path(target["source_file"]).relative_to(root).as_posix()
        links.append((by_id[edge["source"]]["label"], edge["relation"], target_file,
                      target["label"], edge["source_location"]))
    return sorted(links)


def test_qml_import_facts_preserve_path_module_version_and_alias(tmp_path):
    view = _write(tmp_path, "View.qml", """
        import QtQuick
        import Acme.Controls 2.15 as Controls
        import "../widgets"
        import './helpers.js' as Helper
        Item { visible: controller.active }
    """)
    result = extract_qml(view)
    assert result.get("qml_imports") == [
        dict(source="QtQuick", alias="", version="", line=1, is_path=False),
        dict(source="Acme.Controls", alias="Controls", version="2.15", line=2, is_path=False),
        dict(source="../widgets", alias="", version="", line=3, is_path=True),
        dict(source="./helpers.js", alias="Helper", version="", line=4, is_path=True),
    ]
    owner = next(n["id"] for n in result["nodes"] if n["label"] == "View")
    assert result["qml_context_refs"] == [(owner, "controller", "active", 5, False)]


def test_public_extract_resolves_nested_script_imports_after_id_remap(tmp_path):
    view = _write(tmp_path, "ui/Screen.qml", """
        import "../scripts/common.js" as Util
        Item { function load() { return Util.format() } }
    """)
    common = _write(tmp_path, "scripts/common.js", """
        .pragma library
        .import "dates.js" as Dates
        function format() { return Dates.today() }
    """)
    dates = _write(tmp_path, "scripts/dates.js", "function today() { return 1 }")
    other = _write(tmp_path, "ui/dates.js", "function today() { return 2 }")
    for files in ([view, common, dates, other], [other, dates, common, view]):
        result = extract(files, root=tmp_path, cache_root=tmp_path / "cache")
        nodes = {n["id"]: n for n in result["nodes"]}
        links = {(nodes[e["source"]]["label"], e["relation"], nodes[e["target"]]["source_file"],
                  nodes[e["target"]]["label"]) for e in result["edges"]
                 if e["source"] in nodes and e["target"] in nodes}
        assert ("Screen.qml", "imports_from", "scripts/common.js", "common.js") in links
        assert ("load()", "calls", "scripts/common.js", "format()") in links
        assert ("format()", "calls", "scripts/dates.js", "today()") in links
        assert ("format()", "calls", "ui/dates.js", "today()") not in links


@pytest.mark.parametrize("replacement", [
    "var text = 0, draw = 5;",
    "var { draw } = data;",
    "draw = false;",
])
def test_overwritten_script_function_is_not_callable_or_a_callback(tmp_path, replacement):
    view = _write(tmp_path, "View.qml", """
        import "tools.js" as Tools
        Item {
            onClicked: { Tools.draw(); Tools.keep() }
            property var callback: Tools.draw
        }
    """)
    script = _write(tmp_path, "tools.js", f"""
        function draw() {{}}
        {replacement}
        function keep() {{ var draw = 1; }}
        var keep;
    """)
    links = _resolve(tmp_path, view, script)
    assert [e for e in links if e[1] != "imports_from"] == [
        ("View", "calls", "tools.js", "keep()", "L3"),
    ]


@pytest.mark.parametrize("manifest,source", [
    ("ui.qrc", '<RCC><qresource prefix="/assets"><file alias="tools.js">src/util.js</file></qresource></RCC>'),
    ("CMakeLists.txt", "qt_add_resources(app js PREFIX /assets BASE src FILES src/tools.js)"),
])
def test_resource_script_import_uses_indexed_file_not_basename(tmp_path, manifest, source):
    metadata = _write(tmp_path, manifest, source)
    path = "src/util.js" if manifest == "ui.qrc" else "src/tools.js"
    script = _write(tmp_path, path, "function render() {}")
    other = _write(tmp_path, "tools.js", "function render() {}")
    view = _write(tmp_path, "View.qml", """
        import "qrc:/assets/tools.js" as Tools
        Item { onClicked: Tools.render() }
    """)
    result = extract([view, metadata, script, other], root=tmp_path, cache_root=tmp_path / "cache")
    nodes = {n["id"]: n for n in result["nodes"]}
    assert {(e["relation"], nodes[e["target"]]["source_file"]) for e in result["edges"]
            if e["source_file"] == "View.qml" and e["relation"] in {"calls", "imports_from"}} == {
        ("imports_from", path), ("calls", path),
    }


def test_exact_relative_script_owns_calls_and_callback_references(tmp_path):
    view = _write(tmp_path, "ui/View.qml", """
        import "../one/./tool.js" as A
        import "../two/tool.js" as B
        import '../format.mjs' as Format
        Item {
            property int total: A.calc(B.calc())
            property var callback: A.calc
            function show() { Format.pretty(total) }
            Item { id: button; onClicked: Format.clear }
        }
    """)
    one = _write(tmp_path, "one/tool.js", "function calc() {}")
    two = _write(tmp_path, "two/tool.js", "function calc() {}")
    fmt = _write(tmp_path, "format.mjs", """
        function format() {}
        export {format as pretty}
        export const clear = () => {}
    """)
    expected = sorted([
        ("View.qml", "imports_from", "one/tool.js", "tool.js", "L1"),
        ("View.qml", "imports_from", "two/tool.js", "tool.js", "L2"),
        ("View.qml", "imports_from", "format.mjs", "format.mjs", "L3"),
        ("total", "calls", "one/tool.js", "calc()", "L5"),
        ("total", "calls", "two/tool.js", "calc()", "L5"),
        ("callback", "references", "one/tool.js", "calc()", "L6"),
        ("show()", "calls", "format.mjs", "format()", "L7"),
        ("button", "references", "format.mjs", "clear()", "L8"),
    ])
    assert _resolve(tmp_path, view, one, two, fmt) == expected
    assert _resolve(tmp_path, fmt, two, one, view) == expected


def test_only_unambiguous_exposed_top_level_functions_are_reachable(tmp_path):
    view = _write(tmp_path, "View.qml", """
        import "tools.js" as Tools
        import "mod.mjs" as Mod
        import "tools.js" as Clash
        import "mod.mjs" as Clash
        Item {
            function run() {
                Tools.nested(); Tools.method(); Tools.scoped(); Tools.duplicate()
                Mod.hidden(); Clash.visible(); Other.visible()
                Mod.visible()
            }
        }
    """)
    tools = _write(tmp_path, "tools.js", """
        function outer() { function nested() {} }
        class Cls { method() {} }
        if (cond) { function scoped() {} }
        function duplicate() {}
        function duplicate() {}
        function visible() {}
    """)
    mod = _write(tmp_path, "mod.mjs", "function hidden() {}\nexport function visible() {}")
    links = _resolve(tmp_path, view, tools, mod)
    assert [e for e in links if e[1] == "calls"] == [
        ("run()", "calls", "mod.mjs", "visible()", "L9")
    ]


def test_colliding_symbol_ids_do_not_pick_whichever_script_was_last(tmp_path):
    view = _write(tmp_path, "View.qml", 'import "lib.js" as Lib\nItem { onClicked: Lib.run() }')
    script = _write(tmp_path, "lib.js", "function run() {}")
    sibling = _write(tmp_path, "lib.mjs", "export function run() {}")
    links = _resolve(tmp_path, view, script, sibling)
    assert ("View.qml", "imports_from", "lib.js", "lib.js", "L1") in links
    assert not any(e[2] == "lib.mjs" for e in links)
    assert links == _resolve(tmp_path, view, sibling, script)


def test_relative_importer_and_absolute_script_share_the_same_corpus(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    view = _write(Path("ui"), "View.qml", """
        import "../lib.js" as Lib
        Item { onClicked: Lib.run() }
    """)
    script = _write(tmp_path, "lib.js", "function run() {}")
    assert ("View", "calls", "lib.js", "run()", "L2") in _resolve(tmp_path, view, script)


def test_embedded_bindings_only_hide_names_in_their_own_scope(tmp_path):
    view = _write(tmp_path, "View.qml", """
        import "tools.js" as Tools
        Item {
            function param(Tools) { Tools.run() }
            function hoisted() { Tools.run(); if (ok) { var Tools = other } }
            function block() {
                { const {Tools} = other; Tools.run() }
                Tools.run()
            }
            function cb() { items.map(Tools => Tools.run()); return Tools.run }
            function caught() { try {} catch (Tools) { Tools.run() } }
            Item { id: local; property var Tools; onClicked: Tools.run() }
            Item { id: hidden; onClicked: { if (ok) { var Tools = other } Tools.run() } }
            Item { id: event; onClicked: function(Tools) { Tools.run() } }
            Item { id: live; onClicked: Tools.run() }
        }
    """)
    tools = _write(tmp_path, "tools.js", "function run() {}")
    links = _resolve(tmp_path, view, tools)
    assert [e for e in links if e[1] != "imports_from"] == [
        ("block()", "calls", "tools.js", "run()", "L7"),
        ("cb()", "references", "tools.js", "run()", "L9"),
        ("live", "calls", "tools.js", "run()", "L14"),
    ]


def test_embedded_locals_do_not_bind_to_qml_ids_methods_or_qt_context(tmp_path):
    view = _write(tmp_path, "View.qml", """
        Item {
            Item { id: service; function go() {} }
            function refresh() {}
            function hidden(service, refresh, controller, local) {
                service.go(); refresh(); controller.go(); local()
            }
            function visible() { service.go(); refresh(); controller.go() }
        }
    """)
    result = extract_qml(view)
    visible = next(n["id"] for n in result["nodes"] if n["label"] == "visible()")
    assert result.get("qml_context_refs") == [(visible, "controller", "go", 7, True)]
    assert not result["raw_calls"]
    assert {e["source"] for e in result["edges"]
            if e["relation"] in ("calls", "references")} == {visible}


def test_signal_parameter_is_scoped_to_its_own_implicit_handler(tmp_path):
    view = _write(tmp_path, "View.qml", """
        import "tools.js" as Tools
        Item {
            signal changed(var Tools)
            onChanged: { Tools.run() }
            onClicked: (Tools.run)()
        }
    """)
    tools = _write(tmp_path, "tools.js", "function run() {}")
    assert _resolve(tmp_path, view, tools) == sorted([
        ("View.qml", "imports_from", "tools.js", "tools.js", "L1"),
        ("View", "calls", "tools.js", "run()", "L5"),
    ])


def test_qt_script_imports_stay_local_to_the_importing_script(tmp_path):
    view = _write(tmp_path, "View.qml", """
        import "scripts/outer.js" as Outer
        Item { onClicked: { Outer.run(); Tools.act() } }
    """)
    outer = _write(tmp_path, "scripts/outer.js", """
        .pragma library
        // .import "../fake.js" as Fake
        .import "../tools.js" as Tools
        function run() { Tools.act(); Fake.act() }
        function hidden(Tools) { Tools.act() }
        function callback() { return Tools.act }
        function local() { const Tools = other; return Tools.act }
    """)
    tools = _write(tmp_path, "tools.js", "function act() {}")
    fake = _write(tmp_path, "fake.js", "function act() {}")
    assert _resolve(tmp_path, view, outer, tools, fake) == sorted([
        ("View.qml", "imports_from", "scripts/outer.js", "outer.js", "L1"),
        ("View", "calls", "scripts/outer.js", "run()", "L2"),
        ("outer.js", "imports_from", "tools.js", "tools.js", "L3"),
        ("run()", "calls", "tools.js", "act()", "L4"),
        ("callback()", "references", "tools.js", "act()", "L6"),
    ])


def test_out_of_corpus_import_is_not_read_or_matched_by_basename(tmp_path, monkeypatch):
    view = _write(tmp_path, "ui/View.qml", """
        import "lib.js" as Local
        import "../ignored/lib.js" as Ignored
        Item { onClicked: { Local.run(); Ignored.run() } }
    """)
    local = _write(tmp_path, "ui/lib.js", "function run() {}")
    excluded = _write(tmp_path, "ignored/lib.js", "function run() {}")
    read = Path.read_bytes

    def read_detected(path):
        assert path.resolve() != excluded.resolve()
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", read_detected)
    assert _resolve(tmp_path, view, local) == sorted([
        ("View.qml", "imports_from", "ui/lib.js", "lib.js", "L1"),
        ("View", "calls", "ui/lib.js", "run()", "L3"),
    ])
