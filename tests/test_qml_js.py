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
    return _script_links(root, nodes, edges)


def _public_links(root, *paths):
    result = extract(list(paths), root=root, cache_root=root / "cache")
    return _script_links(Path("."), result["nodes"], result["edges"])


def _script_links(root, nodes, edges):
    by_id = {n["id"]: n for n in nodes}
    links = []
    for edge in edges:
        if edge["relation"] not in ("calls", "references", "imports_from"):
            continue
        if edge["relation"] == "imports_from" and edge["target"] not in by_id:
            assert edge["target"].startswith("ref_")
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
    assert result["qml_context_refs"] == [[owner, "controller", "active", 5, False]]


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


@pytest.mark.parametrize("function", ["view", "load"])
def test_script_call_owner_survives_id_collisions_and_relocated_cache(tmp_path, function):
    cache_root = tmp_path / "cache"
    for folder in ("first", "second"):
        root = tmp_path / folder
        view = _write(root, "View.qml", f"""
            import "view.js" as V
            Item {{ Component.onCompleted: V.{function}() }}
        """)
        script = _write(root, "view.js", f"function {function}() {{}}")
        files = [view, script] if folder == "first" else [script, view]
        result = extract(files, root=root, cache_root=cache_root)
        assert _script_links(Path("."), result["nodes"], result["edges"]) == [
            ("View", "calls", "view.js", function + "()", "L2"),
            ("View.qml", "imports_from", "view.js", "view.js", "L1"),
        ]


def test_public_extract_recovers_only_intact_script_statements(tmp_path):
    view = _write(tmp_path, "View.qml", """
        import "scripts/outer.js" as Lib
        Item {
            function load() { Lib.before(); Lib.damaged() }
            property var callback: Lib.after
        }
    """)
    outer = _write(tmp_path, "scripts/outer.js", """
        .pragma library
        .import "leaf.js" as Leaf
        function before() { Leaf.start() }
        function damaged(;) { Leaf.bad() }
        const wrong = ;
        const after = () => Leaf.finish;
        Leaf.ready();
        Leaf(???);
        Leaf.bad(;
    """)
    leaf = _write(tmp_path, "scripts/leaf.js", """
        function start() {}
        function finish() {}
        function ready() {}
        function bad() {}
    """)
    expected = sorted([
        ("View.qml", "imports_from", "scripts/outer.js", "outer.js", "L1"),
        ("load()", "calls", "scripts/outer.js", "before()", "L3"),
        ("callback", "references", "scripts/outer.js", "after()", "L4"),
        ("outer.js", "imports_from", "scripts/leaf.js", "leaf.js", "L2"),
        ("before()", "calls", "scripts/leaf.js", "start()", "L3"),
        ("after()", "references", "scripts/leaf.js", "finish()", "L6"),
        ("outer.js", "calls", "scripts/leaf.js", "ready()", "L7"),
    ])
    assert _public_links(tmp_path, view, outer, leaf) == expected
    assert _public_links(tmp_path, leaf, outer, view) == expected


@pytest.mark.parametrize("conflict", [
    "export { first as clash;",
    "export { first as clash",
    "export const clash = ;",
    "export const clash =",
    "export function clash(",
    "export class clash {}",
    'export { first as clash } from "external";',
    'export * as clash from "external";',
])
def test_public_extract_rejects_damaged_or_ambiguous_exports(tmp_path, conflict):
    view = _write(tmp_path, "View.qml", """
        import "lib.mjs" as Lib
        Item {
            function run() {
                Lib.visible(); Lib.last()
                Lib.hidden(); Lib.bad(); Lib.damaged(); Lib.clash()
            }
        }
    """)
    script = _write(tmp_path, "lib.mjs", f"""
        function first() {{}}
        export {{ first as visible }};
        function hidden() {{}}
        export {{ hidden as bad;
        export function damaged(;) {{}}
        export const last = () => {{}};
        export {{ hidden as clash }};
        {conflict}
    """)
    assert _public_links(tmp_path, view, script) == sorted([
        ("View.qml", "imports_from", "lib.mjs", "lib.mjs", "L1"),
        ("run()", "calls", "lib.mjs", "first()", "L4"),
        ("run()", "calls", "lib.mjs", "last()", "L4"),
    ])


def test_public_extract_hoists_var_in_body_but_not_parameter_defaults(tmp_path):
    view = _write(tmp_path, "View.qml", """
        import "tools.js" as Tools
        import "outer.js" as Outer
        Item {
            function load(x = Tools.init()) { Tools.bad(); if (x) { var Tools } }
        }
    """)
    outer = _write(tmp_path, "outer.js", """
        .import "tools.js" as Tools
        function start(x = Tools.init()) { Tools.bad(); for (var Tools of xs) {} }
        function shadow(x = Tools.bad(), Tools) {}
    """)
    tools = _write(tmp_path, "tools.js", "function init() {}\nfunction bad() {}")
    links = _public_links(tmp_path, view, outer, tools)
    assert [e for e in links if e[1] != "imports_from"] == [
        ("load()", "calls", "tools.js", "init()", "L4"),
        ("start()", "calls", "tools.js", "init()", "L2"),
    ]


@pytest.mark.parametrize("binding", [
    "var Tools = ;",
    "Tools = other;",
    "Tools = ;",
    'import { other as Tools } from "external";',
    'import * as Tools from "external";',
    'import Tools from "external";',
])
def test_public_extract_does_not_trust_a_rebound_script_alias(tmp_path, binding):
    view = _write(tmp_path, "View.qml", 'import "outer.js" as Lib\nItem { onClicked: Lib.run() }')
    outer = _write(tmp_path, "outer.js", f"""
        .import "tools.js" as Tools
        function run() {{ Tools.act() }}
        {binding}
    """)
    tools = _write(tmp_path, "tools.js", "function act() {}")
    assert _public_links(tmp_path, view, outer, tools) == sorted([
        ("View.qml", "imports_from", "outer.js", "outer.js", "L1"),
        ("View", "calls", "outer.js", "run()", "L2"),
        ("outer.js", "imports_from", "tools.js", "tools.js", "L1"),
    ])


def test_public_extract_does_not_attribute_calls_to_a_duplicate_owner(tmp_path):
    view = _write(tmp_path, "View.qml", 'import "outer.js" as Lib\nItem { onClicked: Lib.run() }')
    outer = _write(tmp_path, "outer.js", """
        .import "tools.js" as Tools
        function run() { Tools.act() }
        function run() {}
    """)
    tools = _write(tmp_path, "tools.js", "function act() {}")
    assert _public_links(tmp_path, view, outer, tools) == sorted([
        ("View.qml", "imports_from", "outer.js", "outer.js", "L1"),
        ("outer.js", "imports_from", "tools.js", "tools.js", "L1"),
    ])


@pytest.mark.parametrize("replacement", [
    "var text = 0, draw = 5;",
    "var { draw } = data;",
    "draw = false;",
    "var draw = ;",
    "draw = ;",
    "var draw =",
    "var { draw } =",
    "function draw(;) {}",
    "function draw(",
    "function draw() {",
    "let draw;",
    "if (ok) { var draw = other; }",
    "if (ok) { draw = other; }",
    "for (var draw of values) {}",
    "for (draw of values) {}",
    "({ draw } = data);",
    "draw++;",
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
        function keep() {{ var draw = 1; }}
        var keep;
        if (ok) {{ let keep; keep = other; }}
        {replacement}
    """)
    links = _public_links(tmp_path, view, script)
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
    assert result.get("qml_context_refs") == [[visible, "controller", "go", 7, True]]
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
