"""Tests for the QML extractor: object trees, id references, embedded-JS calls."""
from __future__ import annotations

import importlib.util as _ilu
import tempfile
import textwrap
from pathlib import Path

import pytest

from graphify.extract import extract, extract_qml

FIXTURES = Path(__file__).parent / "fixtures"

_needs_qml = pytest.mark.skipif(
    _ilu.find_spec("tree_sitter_qmljs") is None,
    reason="tree-sitter-qmljs not installed (optional [qml] extra)",
)


def _write(tmp_path: Path, name: str, code: str) -> Path:
    p = tmp_path / name
    p.write_text(textwrap.dedent(code), encoding="utf-8")
    return p


@_needs_qml
def test_anonymous_objects_in_same_named_files_stay_separate(tmp_path):
    from graphify.build import build_from_json

    files = []
    for folder in ("a", "b"):
        (tmp_path / folder).mkdir()
        files.append(_write(tmp_path / folder, "Item.qml",
                            "Item { Rectangle {} Behavior on width { NumberAnimation {} } }"))
    for paths in (files, files[::-1]):
        result = extract(paths, root=tmp_path, cache_root=tmp_path / "cache")
        graph = build_from_json(result, root=tmp_path, directed=True)
        for label in ("Rectangle", "Behavior", "NumberAnimation"):
            children = [nid for nid, n in graph.nodes(data=True) if n["label"] == label]
            assert sorted(graph.nodes[n]["source_file"] for n in children) == [
                "a/Item.qml", "b/Item.qml",
            ]
            for child in children:
                assert [graph.nodes[p]["source_file"] for p in graph.predecessors(child)
                        if graph[p][child]["relation"] == "contains"] == [graph.nodes[child]["source_file"]]


def _node(r, label):
    return next((n for n in r["nodes"] if n["label"] == label), None)


def _edges(r, relation=None):
    if relation is None:
        return r["edges"]
    return [e for e in r["edges"] if e["relation"] == relation]


def _label_by_id(r):
    return {n["id"]: n["label"] for n in r["nodes"]}


def _edge_labels(r, relation):
    by_id = _label_by_id(r)
    return {
        (by_id.get(e["source"], e["source"]), by_id.get(e["target"], e["target"]))
        for e in r["edges"] if e["relation"] == relation
    }


def _relations(r):
    return {e["relation"] for e in r["edges"]}


@_needs_qml
def test_qml_no_error_on_sample_fixture():
    r = extract_qml(FIXTURES / "sample.qml")
    assert r.get("error") is None
    assert r["nodes"]
    assert r["edges"]


@_needs_qml
def test_qml_file_and_component_nodes(tmp_path):
    path = _write(tmp_path, "Widget.qml", """
        Item {
            id: root
        }
    """)
    r = extract_qml(path)
    file_node = _node(r, "Widget.qml")
    assert file_node is not None
    assert file_node["source_file"] == str(path)

    # The root object is the file's own component, named after the file stem.
    component_node = _node(r, "Widget")
    assert component_node is not None
    assert component_node["source_file"] == str(path)
    assert (file_node["label"], component_node["label"]) in _edge_labels(r, "contains")


@_needs_qml
def test_qml_grouped_binding_is_not_a_child_object(tmp_path):
    """`anchors { ... }` and `font { ... }` are property groups, not real objects."""
    path = _write(tmp_path, "sample.qml", """
        Item {
            id: root
            anchors {
                left: parent.left
                right: parent.right
            }
            Text {
                id: label
                font {
                    pixelSize: 14
                }
            }
        }
    """)
    r = extract_qml(path)
    labels = [n["label"] for n in r["nodes"]]
    assert "anchors" not in labels
    assert "font" not in labels
    assert "label" in labels


@_needs_qml
def test_qml_behavior_on_produces_real_child_objects(tmp_path):
    """Unlike grouped bindings, `Behavior on <prop> { ... }` is always real."""
    path = _write(tmp_path, "sample.qml", """
        Item {
            id: root
            Behavior on width {
                NumberAnimation { duration: 120 }
            }
        }
    """)
    r = extract_qml(path)
    labels = [n["label"] for n in r["nodes"]]
    assert "Behavior" in labels
    assert "NumberAnimation" in labels
    contains = _edge_labels(r, "contains")
    # The root object's `id: root` is folded into the file's own component node
    # (named after the file stem, "sample"), not a separate "root" node.
    assert ("sample", "Behavior") in contains
    assert ("Behavior", "NumberAnimation") in contains


@_needs_qml
def test_qml_ids_become_nodes_keyed_by_id(tmp_path):
    """A non-root object's `id:` becomes its own node, keyed by that id."""
    path = _write(tmp_path, "sample.qml", """
        Item {
            id: root
            Text {
                id: label
                text: "hi"
            }
        }
    """)
    r = extract_qml(path)
    assert _node(r, "label") is not None
    # The root's `id: root` doesn't produce a separate "root" node -- it's
    # folded into the file's own component node (named "sample" after the
    # file stem). A reference to `root` should resolve there instead.
    assert _node(r, "root") is None
    assert _node(r, "sample") is not None


@_needs_qml
def test_qml_custom_component_gets_sourceless_stub(tmp_path):
    path = _write(tmp_path, "sample.qml", """
        Item {
            id: root
            CustomPanel {
                id: panel
            }
        }
    """)
    r = extract_qml(path)
    stub = _node(r, "CustomPanel")
    assert stub is not None
    assert stub["source_file"] == ""
    assert ("panel", "CustomPanel") in _edge_labels(r, "instantiates")


@_needs_qml
def test_qml_builtin_types_never_get_stubs(tmp_path):
    path = _write(tmp_path, "sample.qml", """
        Item {
            id: root
            Rectangle {
                id: box
            }
            ColumnLayout {
                id: col
            }
        }
    """)
    r = extract_qml(path)
    labels = [n["label"] for n in r["nodes"]]
    assert "Rectangle" not in labels
    assert "ColumnLayout" not in labels
    assert "instantiates" not in _relations(r)


@_needs_qml
def test_qml_member_call_does_not_cross_wire_same_named_methods(tmp_path):
    """Each qualified call must reach the named receiver's own method."""
    path = _write(tmp_path, "sample.qml", """
        Item {
            id: root
            function refresh() { }

            Item {
                id: other
                function refresh() { }
            }

            CustomPanel {
                id: panelA
                onClicked: other.refresh()
            }
            CustomPanel {
                id: panelB
                onPressed: root.refresh()
            }
        }
    """)
    r = extract_qml(path)
    by_id = _label_by_id(r)
    other_refresh_nid = next(
        e["target"] for e in _edges(r, "defines")
        if by_id.get(e["source"]) == "other" and by_id.get(e["target"]) == "refresh()"
    )
    calls = {(by_id.get(e["source"]), e["target"]) for e in _edges(r, "calls")}
    root_refresh_nid = next(
        e["target"] for e in _edges(r, "defines")
        if by_id.get(e["source"]) == "sample" and by_id.get(e["target"]) == "refresh()"
    )
    assert ("panelA", other_refresh_nid) in calls
    assert ("panelB", root_refresh_nid) in calls
    assert ("panelB", other_refresh_nid) not in calls
    assert ("panelA", root_refresh_nid) not in calls


@_needs_qml
def test_qml_unqualified_calls_and_references_use_the_enclosing_scope(tmp_path):
    r = extract_qml(_write(tmp_path, "Sample.qml", """
        Item {
            function refresh() {}
            function load() { refresh() }
            Item { id: child; onClicked: refresh() }
            Item {
                id: other
                function refresh() {}
                property int value: refresh()
            }
            Item { id: button; onClicked: refresh }
        }
    """))
    labels = _label_by_id(r)
    methods = {labels[e["source"]]: e["target"] for e in _edges(r, "defines")
               if labels[e["target"]] == "refresh()"}
    calls = {(labels[e["source"]], e["target"]) for e in _edges(r, "calls")}
    assert calls == {("load()", methods["Sample"]), ("child", methods["Sample"]),
                     ("value", methods["other"])}
    assert any(labels[e["source"]] == "button" and e["target"] == methods["Sample"]
               for e in _edges(r, "references"))


@_needs_qml
def test_qml_bare_calls_do_not_bind_globally_or_through_shadowing_properties(tmp_path):
    main = _write(tmp_path, "Main.qml", """
        Timer {
            function reset() {}
            Component.onCompleted: start()
            Item { id: shadow; property var reset; onClicked: reset() }
            Item { id: valid; onClicked: reset() }
        }
    """)
    other = _write(tmp_path, "Other.qml", "QtObject { property int start: 0 }")
    result = extract([main, other], root=tmp_path, cache_root=tmp_path / "cache")
    assert _edge_labels(result, "calls") == {("valid", "reset()")}


@_needs_qml
def test_qml_signals_methods_and_properties_keep_distinct_spellings(tmp_path):
    result = extract_qml(_write(tmp_path, "Page.qml", """
        Item {
            signal changed()
            function _changed() {}
            property string userName: ""
            function username() {}
            function run() { changed(); _changed(); username() }
        }
    """))
    assert _edge_labels(result, "calls") == {
        ("run()", "changed()"), ("run()", "_changed()"), ("run()", "username()"),
    }
    assert ("Page", "userName") in _edge_labels(result, "defines")


@_needs_qml
def test_duplicate_qml_ids_and_callables_do_not_supply_a_guessed_target(tmp_path):
    result = extract_qml(_write(tmp_path, "Page.qml", """
        Item {
            signal save()
            function save() {}
            Item { id: repeated; function load() {} }
            Item { id: repeated }
            Item { id: real; function run() {} }
            Item { id: button; onClicked: { repeated.load(); save(); real.run() } }
        }
    """))
    assert _edge_labels(result, "calls") == {("button", "run()")}
    assert _edge_labels(result, "references") == {("button", "real")}


@_needs_qml
def test_qml_scan_chained_receivers_without_calling_unrelated_methods(tmp_path):
    r = extract_qml(_write(tmp_path, "Sample.qml", """
        Item {
            id: root
            property string title: "hello"
            function toUpperCase() {}
            function getTitle() { return title }
            Text { id: label; text: root.title.toUpperCase() }
            Text { id: nested; text: root.getTitle().trim() }
        }
    """))
    assert ("label", "Sample") in _edge_labels(r, "references")
    assert ("label", "toUpperCase()") not in _edge_labels(r, "calls")
    assert ("nested", "getTitle()") in _edge_labels(r, "calls")


@_needs_qml
def test_qml_list_property_preserves_child_objects(tmp_path):
    r = extract_qml(_write(tmp_path, "Sample.qml", """
        Item {
            property list<Item> panels: [CustomPanel { id: one }, CustomPanel { id: two }]
        }
    """))
    assert {("Sample", "one"), ("Sample", "two")} <= _edge_labels(r, "contains")
    assert {("one", "CustomPanel"), ("two", "CustomPanel")} <= _edge_labels(r, "instantiates")


@_needs_qml
def test_qml_anonymous_siblings_on_same_line_stay_distinct(tmp_path):
    """Two same-typed, id-less siblings starting on the same source line must
    not collapse into a single node (a line-only fallback id would merge them)."""
    path = _write(tmp_path, "sample.qml", """
        Item {
            id: root
            states: [ State { name: "a" }, State { name: "b" } ]
        }
    """)
    r = extract_qml(path)
    state_ids = {n["id"] for n in r["nodes"] if n["label"] == "State"}
    assert len(state_ids) == 2, f"expected 2 distinct State nodes, got {state_ids}"


@_needs_qml
def test_qml_bare_function_reference_without_call_parens(tmp_path):
    """`onClicked: doSomething` (no call parens, function assigned by
    reference) must still produce an edge to the function, not silently drop it."""
    path = _write(tmp_path, "sample.qml", """
        Item {
            id: root
            function doSomething() { }
            CustomPanel {
                id: panel
                onClicked: doSomething
            }
        }
    """)
    r = extract_qml(path)
    do_something = _node(r, "doSomething()")
    assert do_something is not None
    refs = _edges(r, "references")
    assert any(e["target"] == do_something["id"] for e in refs)


@_needs_qml
def test_qml_property_alias_references_target_id(tmp_path):
    path = _write(tmp_path, "sample.qml", """
        Item {
            id: root
            property alias labelText: label.text
            Text {
                id: label
                text: "hi"
            }
        }
    """)
    r = extract_qml(path)
    alias_node = _node(r, "labelText")
    label_node = _node(r, "label")
    assert alias_node is not None and label_node is not None
    refs = _edges(r, "references")
    assert any(e["source"] == alias_node["id"] and e["target"] == label_node["id"] for e in refs)


@_needs_qml
def test_qml_function_calls_local_function(tmp_path):
    path = _write(tmp_path, "sample.qml", """
        Item {
            id: root
            function refresh() {
                helper()
            }
            function helper() {}
        }
    """)
    r = extract_qml(path)
    calls = _edge_labels(r, "calls")
    assert ("refresh()", "helper()") in calls


@_needs_qml
def test_qml_event_handler_calls_and_references(tmp_path):
    path = _write(tmp_path, "sample.qml", """
        Item {
            id: root
            function refresh() {}
            CustomPanel {
                id: panel
                onClicked: root.refresh()
            }
        }
    """)
    r = extract_qml(path)
    by_id = _label_by_id(r)
    # `root`'s id: root folds into the file's own component node ("sample").
    event_refs = [
        e for e in _edges(r, "references")
        if e.get("context") == "event" and by_id.get(e["target"]) == "sample"
    ]
    assert event_refs, "expected an event-context reference edge from the handler to `root` (the component node)"
    assert ("panel", "refresh()") in _edge_labels(r, "calls")


@_needs_qml
def test_qml_object_array_children_are_real_objects(tmp_path):
    """`states: [ State { ... } ]` -- children of a `ui_object_array` value are real objects."""
    path = _write(tmp_path, "sample.qml", """
        Item {
            id: root
            states: [
                State { name: "open" },
                State { name: "closed" }
            ]
        }
    """)
    r = extract_qml(path)
    labels = [n["label"] for n in r["nodes"]]
    assert labels.count("State") == 2


@_needs_qml
def test_qml_imports_produce_imports_from_edges(tmp_path):
    path = _write(tmp_path, "sample.qml", """
        import QtQuick 2.15
        import "../common" as CommonJs

        Item {
            id: root
        }
    """)
    r = extract_qml(path)
    imports = _edge_labels(r, "imports_from")
    assert ("sample.qml", "QtQuick") in imports
    assert ("sample.qml", "common") in imports


@_needs_qml
def test_qml_inline_component(tmp_path):
    path = _write(tmp_path, "sample.qml", """
        Item {
            id: root
            component InlineBadge: Rectangle {
                id: badge
                color: "red"
                function paint() {}
                Item { id: inside; visible: badge.visible }
            }
            CustomUser {
                id: outside
                target: badge
            }
        }
    """)
    r = extract_qml(path)
    badge_node = _node(r, "InlineBadge")
    assert badge_node is not None
    # `id: badge` on the inline component's own object folds into the
    # InlineBadge node (same convention as the file-root object), rather than
    # creating a separate "badge" node.
    assert _node(r, "badge") is None
    assert _node(r, "paint()") is not None
    contains = _edge_labels(r, "contains")
    assert ("sample", "InlineBadge") in contains
    assert ("InlineBadge", "paint()") in _edge_labels(r, "defines")
    assert ("inside", "InlineBadge") in _edge_labels(r, "references")
    assert ("outside", "InlineBadge") not in _edge_labels(r, "references")


@_needs_qml
def test_attached_handlers_keep_event_context(tmp_path):
    result = extract_qml(_write(tmp_path, "Sample.qml", """
        Item {
            id: root
            Item { id: press; Keys.onPressed: root.title }
            Item { id: complete; Component.onCompleted: root.visible }
            Item { id: ordinary; anchors.left: root.left }
        }
    """))
    names = _label_by_id(result)
    assert {(names[e["source"]], e["context"]) for e in _edges(result, "references")} == {
        ("press", "event"), ("complete", "event"), ("ordinary", "value")
    }


def test_qml_javascript_links_share_a_runtime():
    from graphify.analyze import _cross_language

    assert not _cross_language("View.qml", "helpers.js")
    assert not _cross_language("helpers.mjs", "View.qml")
    assert _cross_language("View.qml", "app.py")


def test_qml_grammar_is_opt_in_for_development():
    import tomllib

    project = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8"))
    extras = project["project"]["optional-dependencies"]
    for deps in (project["project"]["dependencies"], project["dependency-groups"]["dev"]):
        assert not any(dep.startswith("tree-sitter-qmljs") for dep in deps)
    assert extras["qml"] == ["tree-sitter-qmljs>=0.3.1"]
    assert not any(dep.startswith("tree-sitter-qmljs") for dep in extras["all"])


def test_qml_missing_grammar_reports_error(monkeypatch, tmp_path):
    """When tree-sitter-qmljs isn't installed, extract_qml degrades to an explicit error, not a crash."""
    import graphify.extractors.qml as qmlmod
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "tree_sitter_qmljs":
            raise ImportError("no module named tree_sitter_qmljs")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    path = _write(tmp_path, "sample.qml", "Item { id: root }")
    r = qmlmod.extract_qml(path)
    assert r["nodes"] == []
    assert r["edges"] == []
    assert r.get("error")
