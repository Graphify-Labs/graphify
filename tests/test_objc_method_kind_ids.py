"""ObjC class and instance methods are distinct method identities (#6233).

``+refresh`` and ``-refresh`` in one class are different methods, as are
compound selectors whose pieces concatenate to the same string
(``-moveLayout:intoGroupType:`` vs ``-moveLayoutintoGroupType:``). They used to
share one node id, so one declaration overwrote the other, its calls were
credited to its twin, and a header declaration linked to whichever
implementation happened to win. Method ids now distinguish method kind and
complete selector while keeping plain ids for non-colliding methods.
"""
from __future__ import annotations

from pathlib import Path

from graphify.extract import extract


def _write(tmp_path: Path, sources: dict[str, str]) -> list[Path]:
    files = []
    for name, text in sources.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        files.append(path)
    return sorted(files)


def _extract(tmp_path: Path, sources: dict[str, str]) -> dict:
    return extract(
        _write(tmp_path, sources), root=tmp_path, cache_root=tmp_path / "cache", parallel=False
    )


def _labels(result: dict) -> dict[str, str]:
    return {n["id"]: n["label"] for n in result["nodes"]}


def _calls(result: dict) -> set[tuple[str, str, str]]:
    labels = _labels(result)
    return {
        (labels.get(e["source"], e["source"]), labels.get(e["target"], e["target"]),
         str(e.get("confidence", "")))
        for e in result["edges"]
        if e["relation"] == "calls"
    }


def _method_nodes(result: dict) -> list[dict]:
    return [
        n for n in result["nodes"]
        if isinstance(n.get("metadata"), dict) and n["metadata"].get("objc_method_kind")
    ]


def test_header_declaration_links_to_the_matching_implementation_not_its_twin(tmp_path: Path):
    header = """__attribute__((objc_root_class))
@interface Cache
+ (void)refresh;
@end
"""
    impl = """#import "Cache.h"
@implementation Cache
- (void)refresh {}
+ (void)refresh {}
@end
"""
    result = _extract(tmp_path, {"Cache.h": header, "Cache.m": impl})

    refresh_nodes = [n for n in _method_nodes(result) if n.get("label") in ("+refresh", "-refresh")]
    by_label = {n["label"]: n for n in refresh_nodes}
    assert set(by_label) == {"+refresh", "-refresh"}, refresh_nodes
    assert by_label["+refresh"]["id"] != by_label["-refresh"]["id"]

    # The header declares +refresh at L3; its implementation is the +refresh at
    # Cache.m L4, not the -refresh at L3.
    header_node = by_label["+refresh"]
    assert header_node["source_file"].endswith("Cache.h")
    assert header_node["source_location"] == "L3"
    assert str(header_node.get("definition_file", "")).endswith("Cache.m")
    assert header_node.get("definition_location") == "L4"

    instance_node = by_label["-refresh"]
    assert str(instance_node["source_file"]).endswith("Cache.m")
    assert instance_node["source_location"] == "L3"
    assert not instance_node.get("definition_file")


def test_class_and_instance_refresh_keep_their_own_calls_in_either_order(tmp_path: Path):
    head = """@implementation Cache
- (void)refresh {
    [self instanceHelper];
}
+ (void)refresh {
    [self classHelper];
}
"""
    tail = """- (void)instanceHelper {}
+ (void)classHelper {}
- (void)run {
    [self refresh];
}
+ (void)runClass {
    [self refresh];
}
@end
"""
    for order in ("instance-first", "class-first"):
        if order == "instance-first":
            impl = head + tail
        else:
            impl = (
                "@implementation Cache\n"
                "+ (void)refresh {\n    [self classHelper];\n}\n"
                "- (void)refresh {\n    [self instanceHelper];\n}\n"
                + tail
            )
        root = tmp_path / order
        result = _extract(root, {"Cache.m": impl})
        calls = _calls(result)
        nodes = [n for n in _method_nodes(result) if n.get("label") in ("+refresh", "-refresh")]
        assert {n["label"] for n in nodes} == {"+refresh", "-refresh"}, (order, nodes)
        assert len({n["id"] for n in nodes}) == 2, (order, nodes)

        assert ("-refresh", "-instanceHelper", "EXTRACTED") in calls, (order, calls)
        assert ("+refresh", "+classHelper", "EXTRACTED") in calls, (order, calls)
        assert ("-run", "-refresh", "EXTRACTED") in calls, (order, calls)
        assert ("+runClass", "+refresh", "EXTRACTED") in calls, (order, calls)
        assert ("+runClass", "-refresh", "EXTRACTED") not in calls, (order, calls)
        assert ("-run", "+refresh", "EXTRACTED") not in calls, (order, calls)


def test_selector_part_boundaries_keep_both_methods_and_link_the_header(tmp_path: Path):
    header = """#import <Foundation/Foundation.h>
@interface Layout : NSObject
- (void)moveLayout:(int)x intoGroupType:(int)y;
@end
"""
    impl = """#import "Layout.h"
@implementation Layout
- (void)moveLayout:(int)x intoGroupType:(int)y {
    [self hit];
}
- (void)moveLayoutintoGroupType:(int)x {
    [self hit];
}
- (void)hit {}
@end
"""
    result = _extract(tmp_path, {"Layout.h": header, "Layout.m": impl})

    nodes = [
        n for n in _method_nodes(result)
        if n.get("metadata", {}).get("objc_selector") in (
            "moveLayout:intoGroupType:", "moveLayoutintoGroupType:"
        )
    ]
    by_selector = {n["metadata"]["objc_selector"]: n for n in nodes}
    assert set(by_selector) == {"moveLayout:intoGroupType:", "moveLayoutintoGroupType:"}
    assert by_selector["moveLayout:intoGroupType:"]["id"] != by_selector["moveLayoutintoGroupType:"]["id"]

    # The header's compound selector links to the compound implementation (L3),
    # not the concatenated-selector implementation (L6).
    compound = by_selector["moveLayout:intoGroupType:"]
    assert str(compound["source_file"]).endswith("Layout.h")
    assert str(compound.get("definition_file", "")).endswith("Layout.m")
    assert compound.get("definition_location") == "L3"
    assert by_selector["moveLayoutintoGroupType:"]["source_location"] == "L6"

    calls = {(e["source"], e["relation"], e["target"]) for e in result["edges"]}
    hit_nodes = [n["id"] for n in result["nodes"] if n.get("label") == "-hit"]
    assert len(hit_nodes) == 1
    hit = hit_nodes[0]
    # Each method body keeps its own calls to -hit (distinct sources).
    sources_to_hit = {
        s for s, rel, t in calls if rel == "calls" and t == hit
    }
    assert {compound["id"], by_selector["moveLayoutintoGroupType:"]["id"]} == sources_to_hit


def test_cross_file_message_kind_selects_the_matching_class_or_instance_method(tmp_path: Path):
    header = """#import <Foundation/Foundation.h>
@interface Cache : NSObject
+ (void)refresh;
@end
"""
    impl = """#import "Cache.h"
@implementation Cache
- (void)refresh {}
+ (void)refresh {}
@end
"""
    caller = """#import "Cache.h"
@implementation Caller
+ (void)goClass {
    [Cache refresh];
}
- (void)goInstance {
    Cache *c = [[Cache alloc] init];
    [c refresh];
}
@end
"""
    result = _extract(tmp_path, {"Cache.h": header, "Cache.m": impl, "Caller.m": caller})
    calls = _calls(result)
    assert ("+goClass", "+refresh", "EXTRACTED") in calls, calls
    assert ("-goInstance", "-refresh", "INFERRED") in calls, calls
    assert all(not (src == "+goClass" and tgt == "-refresh") for src, tgt, _ in calls), calls
    assert all(not (src == "-goInstance" and tgt == "+refresh") for src, tgt, _ in calls), calls


def test_non_colliding_methods_keep_plain_ids(tmp_path: Path):
    impl = """@implementation Plain
- (void)work {}
+ (void)build {}
@end
"""
    result = _extract(tmp_path, {"Plain.m": impl})
    ids = {n["label"]: n["id"] for n in _method_nodes(result)}
    assert ids["-work"].endswith("_plain_work")
    assert ids["+build"].endswith("_plain_build")
