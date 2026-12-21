"""C++ access to QML must be anchored to the loaded object tree."""
import json
from pathlib import Path
from textwrap import dedent

import pytest
import tree_sitter_cpp
from tree_sitter import Language, Parser

from graphify.build import build_from_json
from graphify.extract import _CPP_CONFIG, _extract_generic, collect_files, extract
from graphify.extractors.qt_access import resolve_qt_access


@pytest.fixture
def qml():
    nodes, edges = [], []
    for prefix, name in (("a", "Panel"), ("b", "Other")):
        path = f"qml/{name}.qml"
        for suffix, label in (("", f"{name}.qml"), ("_root", name), ("_box", "boxId"),
                              ("_run", "refresh()"), ("_count", "count"),
                              ("_box_run", "refresh()"), ("_box_count", "count"),
                              ("_signal", "changed()")):
            node = dict(id=prefix + suffix, label=label, source_file=path, source_location="L1")
            if suffix == "_box":
                node["_qml_object_name"] = "dial"
            nodes.append(node)
        for owner, target in (("", "_root"), ("_root", "_box"), ("_root", "_run"),
                              ("_root", "_count"), ("_root", "_signal"),
                              ("_box", "_box_run"), ("_box", "_box_count")):
            relation = "contains" if target in {"_root", "_box"} else "defines"
            edges.append(dict(source=prefix + owner, target=prefix + target, relation=relation,
                              source_file=path, context="signal" if target == "_signal" else ""))
    return nodes, edges


def _links(qml, cpp, *, resources=None, modules=None):
    source = dedent(cpp).strip().encode() + b"\n"
    tree = Parser(Language(tree_sitter_cpp.language())).parse(source)
    assert not tree.root_node.has_error
    path = Path("src/main.cpp")
    result = _extract_generic(path, _CPP_CONFIG, source_override=source, tree=tree)
    result = json.loads(json.dumps(result))
    nodes, edges = qml
    all_edges = result["edges"] + edges
    start = len(all_edges)
    if resources is None:
        resources = {"/ui/Foo.qml": {"a"}}
    resolve_qt_access([result], result["nodes"] + nodes, all_edges, resources, modules or {})
    access = all_edges[start:]
    assert all(e["source_file"] == str(path) and e["source"] == "src_main_main" for e in access)
    return {(e["relation"], e["target"], e["source_location"], e["confidence"]) for e in access}


@pytest.mark.parametrize("argument", [
    r'QUrl::fromLocalFile("C:\\app\\qml\\Panel.qml")',
    r'R"win(C:\app\qml\Panel.qml)win"',
    '"C:/app/qml/Panel.qml"',
])
def test_windows_drive_paths_resolve_from_cpp_literals(qml, argument):
    for node in qml[0]:
        node["source_file"] = "C:\\app\\" + node["source_file"].replace("/", "\\")
    assert _links(qml, f"""
        void main() {{
            QQmlApplicationEngine engine;
            engine.load({argument});
        }}
    """) == {("loads", "a", "L3", "EXTRACTED")}


@pytest.mark.parametrize("path", ["/opt/build:debug/Panel.qml", "ui/build:debug/Panel.qml",
                                  "build:debug/Panel.qml", "a:b/Panel.qml"])
def test_colons_in_posix_directories_are_local(qml, path):
    for node in qml[0]:
        if node["id"].startswith("a"):
            node["source_file"] = path
    assert _links(qml, f"""
        void main() {{
            QQmlApplicationEngine engine;
            engine.load(QUrl::fromLocalFile("{path}"));
            engine.load("https:/../{path}");
        }}
    """) == {("loads", "a", "L3", "EXTRACTED")}


def test_deep_find_child_chain_keeps_every_reference_and_final_property(qml):
    nodes, edges = qml
    parent = "a_root"
    lines = ['auto *root = engine.rootObjects().first();']
    expected = {("loads", "a", "L3", "EXTRACTED"), ("references", parent, "L4", "INFERRED")}
    receiver = "root"
    for i in range(12):
        child = f"child{i}"
        nodes.append(dict(id=child, label="Item", source_file="qml/Panel.qml", _qml_object_name=child))
        edges.append(dict(source=parent, target=child, relation="contains"))
        lines.append(f'auto *{child} = {receiver}->findChild<QObject *>("{child}");')
        expected.add(("references", child, f"L{i + 5}", "INFERRED"))
        parent = receiver = child
    nodes.append(dict(id="leaf", label="value", source_file="qml/Panel.qml"))
    edges.append(dict(source=parent, target="leaf", relation="defines"))
    lines.append(f'{receiver}->property("value");')
    expected.add(("reads_from", "leaf", "L17", "INFERRED"))
    cpp = ['void main() {', 'QQmlApplicationEngine engine;', 'engine.load(":/ui/Foo.qml");']
    assert _links(qml, "\n".join([*cpp, *lines, "}"])) == expected


def test_windows_drive_path_does_not_guess_different_drives_or_schemes(qml):
    for node in qml[0]:
        node["source_file"] = "C:/app/" + node["source_file"]
    assert not _links(qml, r"""
        void main() {
            QQmlApplicationEngine engine;
            engine.load("D:\\app\\qml\\Panel.qml");
            engine.load("C:app\\qml\\Panel.qml");
            engine.load("https://example.org/Panel.qml");
            engine.load("C:\\app\nqml\\Panel.qml");
        }
    """)


@pytest.mark.parametrize("load", [
    'load(QUrl("qrc:/views/Panel.qml"))',
    'loadFromModule("Example.Views", "Panel")',
    'load("View.qml")',
])
def test_public_extract_and_build_follow_loaded_component(tmp_path, load):
    pytest.importorskip("tree_sitter_qmljs")
    root = tmp_path / "app"
    root.mkdir()
    (root / "View.qml").write_text("""import QtQuick
Item {
    id: screen
    Item {
        id: child
        objectName: "dial"
        property int count: 1
        function refresh() {}
    }
    Item { objectName: dynamicName; function refresh() {} }
    component Unused: Item {
        objectName: "template"
        Item { objectName: "dial"; function refresh() {} }
    }
}
""")
    (root / "Other.qml").write_text('Item { objectName: "dial"; function refresh() {} }')
    (root / "qmldir").write_text("module Example.Views\nPanel 1.0 View.qml\n")
    (root / "views.qrc").write_text(
        '<RCC><qresource prefix="/views"><file alias="Panel.qml">View.qml</file></qresource></RCC>'
    )
    (root / "main.cpp").write_text(f"""int main() {{
    QQmlApplicationEngine engine;
    engine.{load};
    auto *root = engine.rootObjects().first();
    auto *dial = root->findChild<QObject *>("dial");
    QMetaObject::invokeMethod(dial, "refresh");
    const auto count = dial->property("count");
    dial->setProperty("count", 2);
    root->findChild<QObject *>("child")->property("count");
    root->findChild<QObject *>("template");
}}""")
    paths = collect_files(root)
    for inputs in (paths, paths[::-1]):
        result = extract(inputs, root=root, cache_root=tmp_path / "cache")
        graph = build_from_json(result, root=root, directed=True)
        links = [
            (edge["relation"], graph.nodes[tgt]["label"], edge["source_location"])
            for src, tgt, edge in graph.edges(data=True)
            if graph.nodes[src]["label"] == "main()" and graph.nodes[tgt]["source_file"] == "View.qml"
        ]
        assert sorted(links) == sorted([
            ("loads", "View.qml", "L3"), ("references", "View", "L4"),
            ("references", "child", "L5"), ("calls", "refresh()", "L6"),
            ("reads_from", "count", "L7"), ("writes_to", "count", "L8"),
        ])
        assert not any(graph.nodes[tgt]["source_file"] == "Other.qml"
                       for src, tgt in graph.edges() if graph.nodes[src]["label"] == "main()")


def test_literal_url_guarded_child_and_root_have_distinct_members(qml):
    assert _links(qml, """
        int main() {
            QQmlApplicationEngine engine;
            const QUrl url(QStringLiteral("qrc:/ui/Foo.qml"));
            engine.load(url);
            QObject *root = engine.rootObjects().first();
            QMetaObject::invokeMethod(root, "refresh");
            auto value = root->property("count").toInt();
            if (auto *child = root->findChild<QObject *>("dial")) {
                QMetaObject::invokeMethod(child, "refresh", Qt::DirectConnection);
                child->setProperty("count", value);
            }
        }
    """) == {
        ("loads", "a", "L4", "EXTRACTED"),
        ("references", "a_root", "L5", "INFERRED"),
        ("calls", "a_run", "L6", "INFERRED"),
        ("reads_from", "a_count", "L7", "INFERRED"),
        ("references", "a_box", "L8", "INFERRED"),
        ("calls", "a_box_run", "L9", "INFERRED"),
        ("writes_to", "a_box_count", "L10", "INFERRED"),
    }


def test_find_child_options_only_follow_recursive_lookups(qml):
    nodes, edges = qml
    nodes.append(dict(id="a_knob", label="Item", source_file="qml/Panel.qml", _qml_object_name="knob"))
    edges.append(dict(source="a_box", target="a_knob", relation="contains"))
    assert _links(qml, """
        void main() {
            QQmlApplicationEngine engine;
            engine.load(":/ui/Foo.qml");
            auto *root = engine.rootObjects().first();
            auto *knob = root->findChild<QObject *>("knob", Qt::FindChildrenRecursively);
            root->findChild<QObject *>("dial", Qt::FindChildOption::FindChildrenRecursively)->property("count");
            root->findChild<QObject *>("knob", Qt::FindDirectChildrenOnly);
            root->findChild<QObject *>("dial", options);
        }
    """) == {
        ("loads", "a", "L3", "EXTRACTED"),
        ("references", "a_root", "L4", "INFERRED"),
        ("references", "a_knob", "L5", "INFERRED"),
        ("references", "a_box", "L6", "INFERRED"),
        ("reads_from", "a_box_count", "L6", "INFERRED"),
    }


def test_separate_engines_bind_direct_chains_to_their_own_loads(qml):
    assert _links(qml, """
        void main(QQmlApplicationEngine &one, QQmlApplicationEngine *two) {
            one.loadFromModule("App.Ui", "Screen");
            two->load(QUrl(":/ui/Foo.qml"));
            QMetaObject::invokeMethod(one.rootObjects()[0], "refresh");
            two->rootObjects().at(0)->findChild<QObject *>("dial")->setProperty("count", 1);
        }
    """, modules={("App.Ui", "Screen"): {"b"}}) == {
        ("loads", "b", "L2", "EXTRACTED"),
        ("loads", "a", "L3", "EXTRACTED"),
        ("references", "b_root", "L4", "INFERRED"),
        ("calls", "b_run", "L4", "INFERRED"),
        ("references", "a_root", "L5", "INFERRED"),
        ("references", "a_box", "L5", "INFERRED"),
        ("writes_to", "a_box_count", "L5", "INFERRED"),
    }


@pytest.mark.parametrize("argument", [
    '"qrc:/ui/Foo.qml"', 'QUrl(QStringLiteral("qrc:/ui/Foo.qml"))',
    'QUrl::fromLocalFile("../qml/Panel.qml")', '"qml/Panel.qml"',
])
def test_concrete_load_paths(qml, argument):
    assert _links(qml, f"void main() {{ QQmlApplicationEngine e; e.load({argument}); }}") == {
        ("loads", "a", "L1", "EXTRACTED"),
    }


def test_qt6_literal_url_and_first_root_after_empty_guard(qml):
    assert _links(qml, """
        void main() {
            QQmlApplicationEngine engine;
            const auto url = QUrl{u"qrc:/ui/Foo.qml"_qs};
            engine.load(url);
            if (engine.rootObjects().isEmpty()) return;
            auto root = engine.rootObjects().front();
            QMetaObject :: invokeMethod(root, "refresh");
        }
    """) == {
        ("loads", "a", "L4", "EXTRACTED"),
        ("references", "a_root", "L6", "INFERRED"),
        ("calls", "a_run", "L7", "INFERRED"),
    }


def test_mutated_url_and_non_local_addresses_are_not_local_paths(qml):
    assert not _links(qml, """
        void main() {
            QQmlApplicationEngine e;
            QUrl url(":/ui/Foo.qml");
            url.setPath(nextPath());
            e.load(url);
            e.load(QUrl::fromLocalFile("qrc:/ui/Foo.qml"));
            e.load("https://example.invalid/../../qml/Panel.qml");
        }
    """)


@pytest.mark.parametrize("load", [
    'load("qrc:/missing/Panel.qml")', 'load(":/ambiguous.qml")', 'load(":/missing.qml")',
    'load(QUrl(path))', 'load("Panel.qml")', 'loadFromModule("Missing", "Panel")',
    'loadFromModule("App", "Panel")', 'loadFromModule("App", name)',
])
def test_unknown_ambiguous_or_dynamic_loads_do_not_fall_back_to_names(qml, load):
    assert not _links(qml, f"""
        void main() {{
            QQmlApplicationEngine engine;
            engine.{load};
            auto *root = engine.rootObjects().front();
            QMetaObject::invokeMethod(root, "refresh");
        }}
    """, resources={"/ambiguous.qml": {"a", "b"}, "/missing.qml": {"gone"}},
        modules={("App", "Panel"): {"a", "b"}})


def test_shadowing_reassignment_and_other_functions_cannot_supply_receivers(qml):
    assert _links(qml, """
        void main() {
            QQmlApplicationEngine engine;
            engine.load(":/ui/Foo.qml");
            auto *root = engine.rootObjects().first();
            { QObject *root = other(); root->property("count"); }
            { Other engine; engine.load(":/ui/Foo.qml"); engine.rootObjects().first(); }
            root->property("count");
            root = unknown();
            QMetaObject::invokeMethod(root, "refresh");
            engine.load(dynamic);
            engine.rootObjects().first()->property("count");
        }
        void unrelated(QQmlApplicationEngine &engine, QObject *root) {
            engine.rootObjects().first()->property("count");
            QMetaObject::invokeMethod(root, "refresh");
        }
    """) == {
        ("loads", "a", "L3", "EXTRACTED"),
        ("references", "a_root", "L4", "INFERRED"),
        ("reads_from", "a_count", "L7", "INFERRED"),
    }


@pytest.mark.parametrize("second", [
    'engine.load("qml/Other.qml");',
    'if (engine.rootObjects().isEmpty()) engine.load("qml/Other.qml");',
    'delete engine.rootObjects().first(); engine.load("qml/Other.qml");',
])
def test_a_second_load_makes_the_first_root_unknown(qml, second):
    """A failed first load or a destroyed root makes a later load the first root."""
    links = _links(qml, f"""
        void main() {{
            QQmlApplicationEngine engine;
            engine.load(":/ui/Foo.qml");
            {second}
            engine.rootObjects().first()->property("count");
        }}
    """)
    assert ("loads", "a", "L3", "EXTRACTED") in links
    assert not any(link[2] == "L5" for link in links)


def test_reloading_the_same_component_keeps_the_first_root(qml):
    assert _links(qml, """
        void main() {
            QQmlApplicationEngine engine;
            engine.load(":/ui/Foo.qml");
            engine.load(QUrl(":/ui/Foo.qml"));
            engine.rootObjects().first()->property("count");
        }
    """) == {
        ("loads", "a", "L3", "EXTRACTED"),
        ("loads", "a", "L4", "EXTRACTED"),
        ("references", "a_root", "L5", "INFERRED"),
        ("reads_from", "a_count", "L5", "INFERRED"),
    }


def test_reloading_the_same_component_in_a_wider_block_keeps_the_root(qml):
    assert _links(qml, """
        void main() {
            QQmlApplicationEngine engine;
            if (ready) { engine.load(":/ui/Foo.qml"); }
            engine.load(":/ui/Foo.qml");
            engine.rootObjects().first()->property("count");
        }
    """) == {
        ("loads", "a", "L3", "EXTRACTED"),
        ("loads", "a", "L4", "EXTRACTED"),
        ("references", "a_root", "L5", "INFERRED"),
        ("reads_from", "a_count", "L5", "INFERRED"),
    }


def test_lambdas_resolve_only_engines_they_own(qml):
    assert _links(qml, """
        void main() {
            QQmlApplicationEngine engine;
            engine.load("qml/Other.qml");
            auto captured = [&engine]() {
                engine.load(":/ui/Foo.qml");
                engine.rootObjects().first()->property("count");
            };
            auto owned = []() {
                QQmlApplicationEngine local;
                local.load(":/ui/Foo.qml");
                local.rootObjects().first()->property("count");
            };
            auto param = [](QQmlApplicationEngine &other) {
                other.load(":/ui/Foo.qml");
                QMetaObject::invokeMethod(other.rootObjects().first(), "refresh");
            };
        }
    """) == {
        ("loads", "b", "L3", "EXTRACTED"),
        ("loads", "a", "L5", "EXTRACTED"),
        ("loads", "a", "L10", "EXTRACTED"),
        ("references", "a_root", "L11", "INFERRED"),
        ("reads_from", "a_count", "L11", "INFERRED"),
        ("loads", "a", "L14", "EXTRACTED"),
        ("references", "a_root", "L15", "INFERRED"),
        ("calls", "a_run", "L15", "INFERRED"),
    }


def test_ambiguous_children_members_and_wrong_kinds_are_not_targets(qml):
    nodes, edges = qml
    nodes.extend([
        dict(id="second", label="Item", source_file="qml/Panel.qml", _qml_object_name="dial"),
        dict(id="duplicate", label="refresh()", source_file="qml/Panel.qml"),
        dict(id="enum", label="Mode", source_file="qml/Panel.qml"),
    ])
    edges.extend([
        dict(source="a_root", target="second", relation="contains"),
        dict(source="a_root", target="duplicate", relation="defines"),
        dict(source="a_root", target="enum", relation="defines"),
    ])
    assert _links(qml, """
        void main() {
            QQmlApplicationEngine e;
            e.load(":/ui/Foo.qml");
            auto *r = e.rootObjects().first();
            r->findChild<QObject *>("dial")->property("count");
            r->findChild<QObject *>("boxId")->property("count");
            r->property("refresh");
            r->property("Mode");
            r->setProperty("missing", 1);
            QMetaObject::invokeMethod(r, "count");
            QMetaObject::invokeMethod(r, "refresh");
            QMetaObject::invokeMethod(r, "changed");
            QMetaObject::invokeMethod(r, method);
        }
    """) == {
        ("loads", "a", "L3", "EXTRACTED"),
        ("references", "a_root", "L4", "INFERRED"),
    }
