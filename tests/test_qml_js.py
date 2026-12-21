"""Qualified JavaScript imports in QML and Qt script resources."""
from pathlib import Path
from textwrap import dedent

import pytest

from graphify.build import build_from_json
from graphify.extract import collect_files, extract, extract_js, extract_qml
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


def _graph_links(root, reverse=False):
    paths = collect_files(root)
    result = extract(paths[::-1] if reverse else paths, root=root, cache_root=root.parent / "cache")
    graph = build_from_json(result, root=root, directed=True)
    return sorted(
        (graph.nodes[src]["label"], edge["relation"], graph.nodes[tgt]["source_file"],
         graph.nodes[tgt]["label"], edge["source_location"])
        for src, tgt, edge in graph.edges(data=True)
        if edge["relation"] in {"calls", "references"}
        and graph.nodes[src]["source_file"].endswith((".qml", ".js"))
        and graph.nodes[src]["source_file"] != graph.nodes[tgt]["source_file"]
    )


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
    assert result["qml_context_refs"] == [[owner, "controller", "active", 5, "value"]]


@pytest.mark.parametrize("breaks", [
    (b"\r",) * 4, (b"\n",) * 4, (b"\r\n",) * 4, (b"\r\n", b"\r", b"\n", b"\r"),
], ids=["cr", "lf", "crlf", "mixed"])
def test_script_import_locations_follow_physical_lines(tmp_path, breaks):
    view = _write(tmp_path, "View.qml", 'import "outer.js" as Outer\nItem {}')
    outer = tmp_path / "outer.js"
    lines = [b'// header', b'.import "a.js" as A', b'/* two', b'lines */']
    outer.write_bytes(b"".join(line + sep for line, sep in zip(lines, breaks))
                      + b'.import "b.js" as B')
    a = _write(tmp_path, "a.js", "function first() {}")
    b = _write(tmp_path, "b.js", "function second() {}")
    links = _public_links(tmp_path, view, outer, a, b)
    assert [link for link in links if link[0] == "outer.js"] == [
        ("outer.js", "imports_from", "a.js", "a.js", "L2"),
        ("outer.js", "imports_from", "b.js", "b.js", "L5"),
    ]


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


def test_script_uses_inside_nested_functions_and_methods_keep_their_own_owner(tmp_path):
    view = _write(tmp_path, "View.qml", 'import "outer.js" as Lib\nItem { onClicked: Lib.run() }')
    outer = _write(tmp_path, "outer.js", """
        .import "tools.js" as Tools
        function run() {
            function helper() { Tools.act() }
            function* steps() { yield Tools.act() }
        }
        class Panel { show() { Tools.act() } }
        class Field {
            run = () => Tools.act();
        }
        var literal = { open() { Tools.act() } };
        function local() {
            class Inner { x = Tools.act(); static { Tools.act() } }
        }
        function packed() { function m() {} class K { m() { Tools.act() } } }
    """)
    tools = _write(tmp_path, "tools.js", "function act() {}")
    links = _public_links(tmp_path, view, outer, tools)
    assert [e for e in links if e[0] != "View" and e[1] == "calls"] == sorted([
        ("helper()", "calls", "tools.js", "act()", "L3"),
        ("steps()", "calls", "tools.js", "act()", "L4"),
        (".show()", "calls", "tools.js", "act()", "L6"),
        (".run()", "calls", "tools.js", "act()", "L8"),
        ("open()", "calls", "tools.js", "act()", "L10"),
        ("local()", "calls", "tools.js", "act()", "L12"),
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
    "function reset() { draw = other; }",
    "function reset() { if (ok) { draw = other; } }",
    "var reset = () => { ({ draw } = data); };",
    "class Reset { run() { draw++; } }",
    "class Reset { static { var draw; } run() { draw = other; } }",
    "function reset(o) { for (draw.k in o) { draw = other; } }",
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


def test_writes_to_function_locals_keep_the_script_function(tmp_path):
    view = _write(tmp_path, "View.qml", """
        import "tools.js" as Tools
        Item { onClicked: Tools.draw() }
    """)
    script = _write(tmp_path, "tools.js", """
        function draw() {}
        function param(draw) { draw = 1; }
        function hoisted() { draw = 1; var draw; }
        function inner() { function draw() {} draw = 2; }
        var arrow = draw => { draw++; };
        var named = function draw() { draw = 3; };
        function block() { if (ok) { let draw; draw = 4; } }
        function caught() { try {} catch (draw) { draw = 5; } }
    """)
    links = _public_links(tmp_path, view, script)
    assert [e for e in links if e[1] != "imports_from"] == [
        ("View", "calls", "tools.js", "draw()", "L2"),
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
    assert result.get("qml_context_refs") == [[visible, "controller", "go", 7, "call"]]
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


def _write_helpers_module(root, qmldir="module Example.Helpers\nTheme 1.1 Theme.js"):
    _write(root, "utils/qmldir", qmldir)
    _write(root, "utils/Theme.js", """
        .pragma library
        .import "colors.js" as Colors
        function colorFor(x) { return Colors.pick(x) }
        function outer() { function hidden() {} }
    """)
    _write(root, "utils/colors.js", "function pick(x) { return x }")


def test_single_level_namespace_uses_stay_in_the_imported_namespace(tmp_path):
    root = tmp_path / "project"
    _write(root, "lib/qmldir", "module Colors\nsingleton Palette 1.0 Palette.qml")
    _write(root, "lib/Palette.qml", "pragma Singleton\nQtObject { function colorFor(x) { return x } }")
    view = _write(root, "Page.qml", """
        import Colors 1.0 as Theme
        Item {
            property var palette: Theme.Palette
            function run(x) { Theme.colorFor(x); Theme.Palette.colorFor(x) }
            function local(Theme) { Theme.colorFor(1) }
        }
    """)
    result = extract_qml(view)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    assert [(labels[src], name, member, line, context)
            for src, name, member, line, context in result["qml_context_refs"]] == [
        ("palette", "Theme", "Palette", 3, "value"),
        ("run()", "Theme", "colorFor", 4, "call"),
        ("run()", "Theme.Palette", "colorFor", 4, "call"),
    ]
    assert _graph_links(root) == [
        ("palette", "references", "lib/Palette.qml", "Palette", "L3"),
        ("run()", "calls", "lib/Palette.qml", "colorFor()", "L4"),
    ]


def test_module_script_resolves_unqualified_qualified_and_directory_imports(tmp_path):
    root = tmp_path / "project"
    _write_helpers_module(root)
    _write(root, "Page.qml", """
        import QtQuick
        import Example.Helpers 1.1
        Item { Component.onCompleted: Theme.colorFor(1) }
    """)
    _write(root, "Named.qml", """
        import QtQuick
        import Example.Helpers 1.2 as App
        Item {
            property var callback: App.Theme.colorFor
            Component.onCompleted: App.Theme.colorFor(1)
        }
    """)
    _write(root, "Folder.qml", 'import "utils" as U\nItem { Component.onCompleted: U.Theme.colorFor(1) }')
    _write(root, "utils/Inside.qml", "Item { Component.onCompleted: Theme.colorFor(1) }")
    expected = sorted([
        ("Page", "calls", "utils/Theme.js", "colorFor()", "L3"),
        ("callback", "references", "utils/Theme.js", "colorFor()", "L4"),
        ("Named", "calls", "utils/Theme.js", "colorFor()", "L5"),
        ("Folder", "calls", "utils/Theme.js", "colorFor()", "L2"),
        ("Inside", "calls", "utils/Theme.js", "colorFor()", "L1"),
        ("colorFor()", "calls", "utils/colors.js", "pick()", "L3"),
    ])
    for reverse in (False, True, False):
        assert _graph_links(root, reverse) == expected


def test_relative_qmldir_script_preserves_event_context_and_module_exports(tmp_path):
    root = tmp_path / "project"
    _write(root, "lib/qmldir", "Theme helpers.mjs")
    _write(root, "lib/helpers.mjs", """
        function internal() {}
        function paint() {}
        export { paint as colorFor }
    """)
    _write(root, "Page.qml", """
        import "lib" as Helpers
        Item {
            onClicked: Helpers.Theme.colorFor
            property var callback: Helpers.Theme.colorFor
            function run() { Helpers.Theme.colorFor(); Helpers.Theme.internal() }
        }
    """)
    result = extract(collect_files(root), root=root, cache_root=tmp_path / "cache")
    graph = build_from_json(result, root=root, directed=True)
    assert {(graph.nodes[src]["label"], e["relation"], graph.nodes[dst]["label"], e["context"])
            for src, dst, e in graph.edges(data=True)
            if graph.nodes[src]["source_file"] == "Page.qml"
            and graph.nodes[dst]["source_file"] == "lib/helpers.mjs"} == {
        ("Page", "references", "paint()", "event"),
        ("callback", "references", "paint()", "value"),
        ("run()", "calls", "paint()", "call"),
    }


def test_module_script_needs_one_visible_versioned_export_and_an_unshadowed_name(tmp_path):
    root = tmp_path / "project"
    _write_helpers_module(root, "module Example.Helpers\nTheme 1.1 Theme.js\nMissing 1.0 Missing.js")
    _write(root, "Missing.js", "function colorFor(x) { return x }")
    _write(root, "other/qmldir", "module Example.Other\nTheme 1.0 Theme.js")
    _write(root, "other/Theme.js", "function colorFor(x) { return x }")
    _write(root, "style/qmldir", "module Example.Style\nsingleton Theme 1.0 Style.qml")
    _write(root, "style/Style.qml", "pragma Singleton\nQtObject { function colorFor(x) { return x } }")
    _write(root, "Older.qml", "import Example.Helpers 1.0\nItem { Component.onCompleted: Theme.colorFor(1) }")
    _write(root, "Absent.qml", "import Example.Helpers 1.1\nItem { Component.onCompleted: Missing.colorFor(1) }")
    _write(root, "Ambiguous.qml", """
        import Example.Helpers 1.1
        import Example.Other 1.0
        Item { Component.onCompleted: Theme.colorFor(1) }
    """)
    _write(root, "Collision.qml", """
        import Example.Helpers 1.1
        import Example.Style 1.0
        Item { Component.onCompleted: Theme.colorFor(1) }
    """)
    _write(root, "Aliased.qml", """
        import Example.Helpers 1.1 as App
        Item { Component.onCompleted: { Theme.colorFor(1); App.colorFor(1); App.Theme.hidden() } }
    """)
    _write(root, "Namespace.qml", """
        import Example.Helpers 1.1 as Theme
        import Example.Other 1.0
        Item { Component.onCompleted: Theme.colorFor(1) }
    """)
    _write(root, "Shadowed.qml", """
        import Example.Helpers 1.1
        Item {
            function param(Theme) { return Theme.colorFor(1) }
            function local() { const Theme = other; return Theme.colorFor(1) }
        }
    """)
    _write(root, "Inline.qml", """
        import Example.Helpers 1.1
        Item {
            component Theme: Item {}
            Component.onCompleted: Theme.colorFor(1)
        }
    """)
    _write(root, "Quoted.qml", """
        import Example.Helpers 1.1
        import "other/Theme.js" as Theme
        Item { Component.onCompleted: Theme.colorFor(1) }
    """)
    for reverse in (False, True):
        assert _graph_links(root, reverse) == sorted([
            ("Quoted", "calls", "other/Theme.js", "colorFor()", "L3"),
            ("colorFor()", "calls", "utils/colors.js", "pick()", "L3"),
        ])


def test_module_script_shadows_a_context_object_but_a_namespace_binds_neither(tmp_path):
    root = tmp_path / "project"
    _write_helpers_module(root)
    _write(root, "app.py", """
        from PySide6.QtCore import QObject, Slot
        from PySide6.QtQml import QQmlApplicationEngine
        class Palette(QObject):
            @Slot()
            def colorFor(self): pass
        engine = QQmlApplicationEngine()
        engine.rootContext().setContextProperty("Theme", Palette())
    """)
    _write(root, "Page.qml", "import Example.Helpers 1.1\nItem { Component.onCompleted: Theme.colorFor(1) }")
    _write(root, "Namespace.qml", """
        import Example.Helpers 1.1 as Theme
        Item { Component.onCompleted: Theme.colorFor(1) }
    """)
    _write(root, "Plain.qml", "Item { Component.onCompleted: Theme.colorFor(1) }")
    _write(root, "newer/qmldir", "module Later\nBase 1.0 Base.qml\nsingleton Theme 1.1 Palette.qml")
    _write(root, "newer/Base.qml", "Item {}")
    _write(root, "newer/Palette.qml", "pragma Singleton\nQtObject { function colorFor(x) { return x } }")
    _write(root, "Older.qml", "import Later 1.0\nItem { onClicked: Theme.colorFor(1) }")
    _write(root, "Current.qml", "import Later 1.1\nItem { onClicked: Theme.colorFor(1) }")
    _write(root, "missing/qmldir", "module Unavailable\nTheme 1.0 missing.js")
    _write(root, "Unavailable.qml", "import Unavailable 1.0\nItem { onClicked: Theme.colorFor(1) }")
    _write(root, "other/qmldir", "module Other\nTheme 1.0 other.js")
    _write(root, "other/other.js", "function colorFor(x) { return x }")
    _write(root, "Ambiguous.qml", """
        import Example.Helpers 1.1
        import Other 1.0
        Item { onClicked: Theme.colorFor(1) }
    """)
    for reverse in (False, True):
        assert _graph_links(root, reverse) == sorted([
            ("Page", "calls", "utils/Theme.js", "colorFor()", "L2"),
            ("Plain", "calls", "app.py", ".colorFor()", "L1"),
            ("Older", "calls", "app.py", ".colorFor()", "L2"),
            ("Current", "calls", "newer/Palette.qml", "colorFor()", "L2"),
            ("colorFor()", "calls", "utils/colors.js", "pick()", "L3"),
        ])
