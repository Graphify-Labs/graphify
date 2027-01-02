"""Folding a header/impl class pair must not drop edges of unrelated files.

When _merge_decl_def_classes folds an ObjC or C++ header/impl pair, it then
de-duplicates edges. That de-dup ran over every edge in the batch, keyed only on
(source, target, relation, context). Before disambiguation, two unrelated files
can still share raw ids (``sample.cu`` and ``sample.metal`` both define
``struct Vec3``), so one file's edges were dropped, and which one depended on
the order of the input paths. Every self-loop in the batch, such as a recursive
call, was dropped too. Only edges touching a merged id are twins.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from graphify.extract import extract

_HEADER = "@interface Widget\n- (void)render;\n@end\n"
_IMPL = '#import "Widget.h"\n\n@implementation Widget\n- (void)render {\n}\n@end\n'
_STRUCT = "struct Vec3 {\n    float x;\n    float y;\n};\n"


def _corpus(root: Path) -> list[Path]:
    (root / "objc").mkdir()
    (root / "objc" / "Widget.h").write_text(_HEADER, encoding="utf-8")
    (root / "objc" / "Widget.m").write_text(_IMPL, encoding="utf-8")
    (root / "shader.cu").write_text(_STRUCT, encoding="utf-8")
    (root / "shader.metal").write_text(_STRUCT, encoding="utf-8")
    (root / "rec.py").write_text(
        "def fact(n):\n    return 1 if n < 2 else n * fact(n - 1)\n", encoding="utf-8"
    )
    return sorted(p for p in root.rglob("*") if p.is_file())


def _edges(paths: list[Path], root: Path) -> set[tuple[str, str, str]]:
    result = extract(paths, cache_root=root)
    return {(e["source"], e["target"], e["relation"]) for e in result["edges"]}


@pytest.mark.parametrize("order", ["sorted", "reversed"])
def test_same_stem_files_keep_their_own_member_edges(tmp_path, order):
    paths = _corpus(tmp_path)
    if order == "reversed":
        paths = list(reversed(paths))
    edges = _edges(paths, tmp_path)
    for stem in ("shader_cu", "shader_metal"):
        owner = f"{stem}_shader_vec3"
        assert (owner, f"{owner}_x", "defines") in edges, stem
        assert (owner, f"{owner}_y", "defines") in edges, stem


def test_output_does_not_depend_on_input_order(tmp_path):
    paths = _corpus(tmp_path)
    assert _edges(paths, tmp_path) == _edges(list(reversed(paths)), tmp_path)


def test_recursive_call_survives_a_header_impl_fold(tmp_path):
    paths = _corpus(tmp_path)
    edges = _edges(paths, tmp_path)
    assert ("rec_fact", "rec_fact", "calls") in edges


def test_recursive_call_inside_a_merged_pair_survives(tmp_path):
    (tmp_path / "Widget.h").write_text(
        "class Widget {\n"
        "public:\n"
        "    int depth(int n) {\n"
        "        if (n <= 0) return 0;\n"
        "        return 1 + depth(n - 1);\n"
        "    }\n"
        "};\n",
        encoding="utf-8",
    )
    (tmp_path / "Widget.cpp").write_text(
        '#include "Widget.h"\n'
        "int Widget::depth(int n) {\n"
        "    if (n <= 0) return 0;\n"
        "    return 1 + depth(n - 1);\n"
        "}\n",
        encoding="utf-8",
    )
    paths = sorted(p for p in tmp_path.rglob("*") if p.is_file())
    result = extract(paths, cache_root=tmp_path / "cache", parallel=False)
    depth = next(n for n in result["nodes"] if n.get("label") == ".depth()")
    assert Path(depth["definition_file"]).name == "Widget.cpp"
    assert (depth["id"], depth["id"], "calls") in {
        (e["source"], e["target"], e["relation"]) for e in result["edges"]
    }


def test_header_impl_pair_is_still_folded_once(tmp_path):
    paths = _corpus(tmp_path)
    result = extract(paths, cache_root=tmp_path)
    widgets = [n for n in result["nodes"] if n.get("label") == "Widget"]
    assert len(widgets) == 1
    keys = [
        (e["source"], e["target"], e["relation"], e.get("context"))
        for e in result["edges"]
        if widgets[0]["id"] in (e["source"], e["target"])
    ]
    assert len(keys) == len(set(keys))


def test_merge_repoints_edges_from_other_files_to_dropped_objc_class_id():
    from graphify.extractors.resolution import _merge_decl_def_classes

    nodes = [
        {"id": "feature_h_feature", "label": "Feature.h", "file_type": "code",
         "source_file": "Feature.h"},
        {"id": "feature_feature", "label": "Feature", "file_type": "code",
         "source_file": "Feature.h"},
        {"id": "feature_feature_class", "label": "Feature", "file_type": "code",
         "source_file": "Feature.m", "_objc_class_base_id": "feature_feature"},
        {"id": "other_other", "label": "Other", "file_type": "code",
         "source_file": "Other.m"},
    ]
    edges = [
        {"source": "other_other", "target": "feature_feature_class",
         "relation": "references", "source_file": "Other.m"},
    ]
    _merge_decl_def_classes(nodes, edges)
    assert [n["id"] for n in nodes] == ["feature_h_feature", "feature_feature", "other_other"]
    assert edges[0]["target"] == "feature_feature"
    assert all("_objc_class_base_id" not in n for n in nodes)


def test_merge_keeps_edges_to_a_live_protocol_id():
    from graphify.extractors.resolution import _merge_decl_def_classes

    nodes = [
        {"id": "feature_h_feature", "label": "Feature.h", "file_type": "code",
         "source_file": "Feature.h"},
        {"id": "feature_feature", "label": "<Feature>", "file_type": "code",
         "source_file": "Feature.h"},
        {"id": "feature_feature_class", "label": "Feature", "file_type": "code",
         "source_file": "Feature.h", "_objc_class_base_id": "feature_feature"},
        {"id": "feature_feature_impl", "label": "Feature", "file_type": "code",
         "source_file": "Feature.m", "_objc_class_base_id": "feature_feature"},
        {"id": "other_other", "label": "Other", "file_type": "code",
         "source_file": "Other.m"},
    ]
    edges = [
        {"source": "other_other", "target": "feature_feature",
         "relation": "implements", "source_file": "Other.m"},
    ]
    _merge_decl_def_classes(nodes, edges)
    assert edges[0]["target"] == "feature_feature"
    protocol = next(n for n in nodes if n["id"] == "feature_feature")
    assert protocol["label"] == "<Feature>"
    cls = next(n for n in nodes if n["id"] == "feature_feature_class")
    assert Path(cls["definition_file"]).name == "Feature.m"
    assert all(n["id"] != "feature_feature_impl" for n in nodes)


def test_merge_keeps_live_protocol_id_when_dropped_impl_shares_it():
    from graphify.extractors.resolution import _merge_decl_def_classes

    nodes = [
        {"id": "feature_h_feature", "label": "Feature.h", "file_type": "code",
         "source_file": "Feature.h"},
        {"id": "feature_feature", "label": "<Feature>", "file_type": "code",
         "source_file": "Feature.h"},
        {"id": "feature_feature_class", "label": "Feature", "file_type": "code",
         "source_file": "Feature.h", "_objc_class_base_id": "feature_feature"},
        {"id": "feature_feature", "label": "Feature", "file_type": "code",
         "source_file": "Feature.m"},
        {"id": "other_other", "label": "Other", "file_type": "code",
         "source_file": "Other.m"},
    ]
    edges = [
        {"source": "other_other", "target": "feature_feature",
         "relation": "implements", "source_file": "Other.m"},
    ]
    _merge_decl_def_classes(nodes, edges)
    target = edges[0]["target"]
    assert target == "feature_feature"
    protocol = next(n for n in nodes if n["id"] == target)
    assert protocol["label"] == "<Feature>"
    cls = next(n for n in nodes if n["id"] == "feature_feature_class")
    assert Path(cls["definition_file"]).name == "Feature.m"


def test_mixed_container_does_not_claim_members_of_a_longer_class_name():
    from graphify.extractors.resolution import _merge_decl_def_classes

    nodes = [
        {"id": "foo", "label": "<Foo>", "file_type": "code", "source_file": "Foo.h"},
        {"id": "foo_class", "label": "Foo", "file_type": "code",
         "source_file": "Foo.h", "_objc_class_base_id": "foo"},
        {"id": "foo", "label": "Foo", "file_type": "code", "source_file": "Foo.m"},
        {"id": "foo_bar_render", "label": "-render", "file_type": "code",
         "source_file": "Foo.h", "_objc_container_id": "foo_bar"},
        {"id": "foo_bar_render", "label": "-render", "file_type": "code",
         "source_file": "Foo.m", "_objc_container_id": "foo_bar"},
    ]
    edges = [
        {"source": "foo_bar", "target": "foo_bar_render", "relation": "method",
         "source_file": "Foo.h"},
        {"source": "foo_bar", "target": "foo_bar_render", "relation": "method",
         "source_file": "Foo.m"},
    ]
    _merge_decl_def_classes(nodes, edges)
    renders = [n for n in nodes if n.get("label") == "-render"]
    assert len(renders) == 1
    assert Path(renders[0]["source_file"]).name == "Foo.h"
    assert Path(renders[0]["definition_file"]).name == "Foo.m"
    assert all("_objc_container_id" not in n for n in nodes)
