"""Swift extensions must merge into the declared type, in full builds and in updates."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from graphify.watch import _rebuild_code

BASE = "class Store { func load() -> Int { return 1 } }\n"
RESET = "extension Store { func reset() -> Int { return load() } }\n"
CLEAR = "extension Store { func clear() -> Int { return reset() } }\n"
CALLER = "func run(s: Store) -> Int { return s.reset() }\n"


def _build(root: Path, files: dict[str, str], **kwargs) -> tuple[set, set]:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    assert _rebuild_code(root, no_cluster=True, **kwargs)
    graph = json.loads((root / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    return (
        {(n["id"], n["label"], n.get("source_file")) for n in graph["nodes"]},
        {(e["source"], e["relation"], e["target"], e.get("source_file"))
         for e in graph.get("links", graph.get("edges", []))},
    )


def _update_and_full(tmp_path: Path, files: dict[str, str], changed: dict[str, str]):
    _build(tmp_path / "update", files)
    update = _build(tmp_path / "update", changed, incremental=True)
    return update, _build(tmp_path / "full", {**files, **changed})


@pytest.mark.parametrize("files", [
    {"lib/Store.swift": BASE, "lib/Reset.swift": RESET, "lib/Clear.swift": CLEAR},
    {"lib/Store.swift": BASE, "lib/Reset.swift": RESET, "app/Run.swift": CALLER},
    {"lib/Store.swift": BASE.replace("class", "struct"), "lib/Reset.swift": RESET,
     "app/Run.swift": CALLER},
    {"lib/Store.swift": "protocol Store { func load() -> Int }\n", "lib/Reset.swift": RESET,
     "app/Run.swift": CALLER},
    {"lib/Store.h": "@interface Store : NSObject\n- (int)load;\n@end\n",
     "lib/Store.m": '#import "Store.h"\n@implementation Store\n- (int)load { return 1; }\n@end\n',
     "lib/Reset.swift": RESET},
    {"lib/Store.swift": BASE + "extension Store { func own() {} }\n", "lib/Reset.swift": RESET,
     "app/Run.swift": CALLER},
], ids=["two-extensions", "class", "struct", "protocol", "objc-class", "own-extension"])
def test_updated_extension_stays_merged(tmp_path, files):
    update, full = _update_and_full(tmp_path, files, {"lib/Reset.swift": RESET + "// edited\n"})

    assert sum(label == "Store" and bool(source) for _, label, source in update[0]) == 1
    assert update == full


def test_types_extended_in_their_own_file_are_not_merged_together(tmp_path):
    # Two unrelated types share a name; one also has an extension next to it.
    nodes, edges = _build(tmp_path, {
        "a/Store.swift": BASE + "extension Store { func own() {} }\n", "b/Store.swift": BASE,
    })

    assert {source for _, label, source in nodes if label == "Store"} == {
        "a/Store.swift", "b/Store.swift",
    }
    assert ("a_store_store", "method", "a_store_store_own", "a/Store.swift") in edges


def test_added_extension_merges_into_an_unchanged_type(tmp_path):
    update, full = _update_and_full(
        tmp_path, {"lib/Store.swift": BASE, "lib/Reset.swift": RESET}, {"lib/Clear.swift": CLEAR},
    )

    assert update == full


def test_extensions_of_an_external_type_stay_apart(tmp_path):
    # Nothing declares UIView, so neither file's extension is the type.
    one, two = (f"extension UIView {{ func {name}() {{}} }}\n" for name in ("one", "two"))
    update, full = _update_and_full(
        tmp_path, {"a/One.swift": one, "b/Two.swift": two}, {"a/One.swift": one + "// edited\n"},
    )

    assert sum(label == "UIView" for _, label, _ in update[0]) == 2
    assert update == full


def test_ambiguous_or_foreign_type_is_not_merged(tmp_path):
    for case, files in {
        "ambiguous": {"a/Store.swift": BASE, "b/Store.swift": BASE},
        "foreign": {"web/Store.ts": "export class Store { load() { return 1; } }\n"},
    }.items():
        files["lib/Reset.swift"] = RESET
        update, full = _update_and_full(
            tmp_path / case, files, {"lib/Reset.swift": RESET + "// edited\n"},
        )
        assert update == full, case


def test_graph_saved_without_the_type_mark_is_left_alone(tmp_path):
    # A graph from an older version cannot say which node is the type.
    root = tmp_path / "old"
    one, two = (f"extension UIView {{ func {name}() {{}} }}\n" for name in ("one", "two"))
    _build(root, {"a/One.swift": one, "b/Two.swift": two, "lib/Store.swift": BASE})
    saved = root / "graphify-out" / "graph.json"
    graph = json.loads(saved.read_text(encoding="utf-8"))
    for node in graph["nodes"]:
        node.pop("_swift_type", None)
    saved.write_text(json.dumps(graph), encoding="utf-8")

    nodes, _ = _build(root, {"a/One.swift": one + "// edited\n"}, incremental=True)
    assert sum(label == "UIView" for _, label, _ in nodes) == 2
