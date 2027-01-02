"""An explicit `@protocol(Name)` literal links its method to the protocol (#6304).

The ObjC extractor already mints a node for a complete `@protocol Feature`
declaration and for the enclosing method, but a method that requests the
runtime protocol object with `@protocol(Feature)` had no edge between them.
Only a unique, complete, unconditional same-file protocol definition is a safe
target: forward-only declarations, colliding class/enum identities, duplicate
declarations and preprocessor conditional branches all fail closed.
"""

from pathlib import Path

import pytest

from graphify.extract import extract, extract_objc


def _refs(result: dict) -> list[tuple[str, str, str, str]]:
    labels = {n["id"]: n.get("label", "") for n in result["nodes"]}
    return [
        (labels.get(e["source"], ""), labels.get(e["target"], ""),
         e.get("source_location", ""), e.get("context", ""))
        for e in result["edges"]
        if e.get("relation") == "references"
    ]


def _extract_objc(tmp_path: Path, text: str, name: str = "Reader.m") -> dict:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    result = extract_objc(path)
    assert "error" not in result
    return result


_ISSUE_SAMPLE = """@protocol Feature
- (void)show;
@end
__attribute__((objc_root_class))
@interface Reader
@end
@implementation Reader
- (Protocol *)feature { return @protocol(Feature); }
- (Protocol *)other { /* @protocol(Feature) */ return (Protocol *)0; }
- (const char *)text { return "@protocol(Feature)"; }
@end
"""


@pytest.mark.parametrize("name", ["Reader.m", "Reader.mm"])
def test_protocol_literal_links_enclosing_method_to_same_file_protocol(tmp_path, name):
    result = _extract_objc(tmp_path, _ISSUE_SAMPLE, name=name)
    assert _refs(result) == [("-feature", "<Feature>", "L8", "value")]
    edge = next(e for e in result["edges"] if e["relation"] == "references")
    assert edge["confidence"] == "EXTRACTED"


def test_protocol_literal_edge_survives_corpus_extract(tmp_path):
    path = tmp_path / "Reader.m"
    path.write_text(_ISSUE_SAMPLE, encoding="utf-8")
    result = extract([path], root=tmp_path, cache_root=tmp_path / "cache", parallel=False)
    assert _refs(result) == [("-feature", "<Feature>", "L8", "value")]


def test_forward_only_protocol_declaration_adds_no_edge(tmp_path):
    result = _extract_objc(tmp_path, """@protocol Feature;
@implementation Reader
- (Protocol *)feature { return @protocol(Feature); }
@end
""")
    assert _refs(result) == []


def test_duplicate_protocol_declarations_add_no_edge(tmp_path):
    result = _extract_objc(tmp_path, """@protocol Feature
@end
@protocol Feature
@end
@implementation Reader
- (Protocol *)feature { return @protocol(Feature); }
@end
""")
    assert _refs(result) == []


@pytest.mark.parametrize("conditional_first", [True, False])
def test_conditional_redeclaration_marks_protocol_ambiguous(tmp_path, conditional_first):
    unconditional = "@protocol Feature\n@end\n"
    conditional = "#ifdef X\n@protocol Feature\n@end\n#endif\n"
    order = conditional + unconditional if conditional_first else unconditional + conditional
    result = _extract_objc(tmp_path, order + """@implementation Reader
- (Protocol *)feature { return @protocol(Feature); }
@end
""")
    assert _refs(result) == []


@pytest.mark.parametrize(
    "guard",
    [
        "#ifndef FEATURE_H\n#define FEATURE_H\n",
        "#if !defined(FEATURE_H)\n#define FEATURE_H\n",
    ],
)
def test_include_guarded_protocol_is_linked(tmp_path, guard):
    result = _extract_objc(tmp_path, f"""{guard}@protocol Feature
- (void)show;
@end
@interface Reader
@end
@implementation Reader
- (Protocol *)feature {{ return @protocol(Feature); }}
@end
#endif
""")
    assert _refs(result) == [("-feature", "<Feature>", "L9", "value")]


def test_include_guard_after_import_is_linked(tmp_path):
    result = _extract_objc(tmp_path, """#import <Foundation/Foundation.h>
#ifndef FEATURE_H
#define FEATURE_H
@protocol Feature
@end
@implementation Reader
- (Protocol *)feature { return @protocol(Feature); }
@end
#endif
""")
    assert _refs(result) == [("-feature", "<Feature>", "L7", "value")]


def test_partial_conditional_protocol_is_not_linked(tmp_path):
    result = _extract_objc(tmp_path, """#ifndef FEATURE_H
#define FEATURE_H
@protocol Feature
@end
#endif
@implementation Reader
- (Protocol *)feature { return @protocol(Feature); }
@end
""")
    assert _refs(result) == []


def test_whole_file_conditional_without_guard_define_is_not_linked(tmp_path):
    result = _extract_objc(tmp_path, """#ifdef DEBUG
@protocol Feature
@end
@implementation Reader
- (Protocol *)feature { return @protocol(Feature); }
@end
#endif
""")
    assert _refs(result) == []


def test_whole_file_ifdef_with_matching_define_is_not_linked(tmp_path):
    result = _extract_objc(tmp_path, """#ifdef FEATURE
#define FEATURE
@protocol Feature
@end
@implementation Reader
- (Protocol *)feature { return @protocol(Feature); }
@end
#endif
""")
    assert _refs(result) == []


@pytest.mark.parametrize("protocol_first", [True, False])
def test_class_protocol_name_collision_adds_no_edge(tmp_path, protocol_first):
    protocol = "@protocol Feature\n@end\n"
    interface = "@interface Feature\n@end\n"
    order = protocol + interface if protocol_first else interface + protocol
    result = _extract_objc(tmp_path, order + """@implementation Reader
- (Protocol *)feature { return @protocol(Feature); }
@end
""")
    assert _refs(result) == []


@pytest.mark.parametrize("protocol_first", [True, False])
def test_enum_protocol_name_collision_adds_no_edge(tmp_path, protocol_first):
    protocol = "@protocol Feature\n@end\n"
    enum = "enum Feature { One };\n"
    order = protocol + enum if protocol_first else enum + protocol
    result = _extract_objc(tmp_path, order + """@implementation Reader
- (Protocol *)feature { return @protocol(Feature); }
@end
""")
    assert _refs(result) == []


@pytest.mark.parametrize(
    "body",
    [
        "#ifdef X\n  return @protocol(Feature);\n#endif\n  return nil;",
        "#if X\n  return @protocol(Feature);\n#else\n  return @protocol(Feature);\n#endif",
    ],
)
def test_preprocessor_conditional_branch_adds_no_edge(tmp_path, body):
    result = _extract_objc(tmp_path, f"""@protocol Feature
@end
@implementation Reader
- (Protocol *)feature {{
{body}
}}
@end
""")
    assert _refs(result) == []


def test_runtime_conditional_branch_keeps_the_edge(tmp_path):
    result = _extract_objc(tmp_path, """@protocol Feature
@end
@implementation Reader
- (Protocol *)feature {
  if (ready) { return @protocol(Feature); }
  return nil;
}
@end
""")
    assert _refs(result) == [("-feature", "<Feature>", "L5", "value")]


def test_unknown_protocol_literal_adds_no_edge(tmp_path):
    result = _extract_objc(tmp_path, """@implementation Reader
- (Protocol *)feature { return @protocol(Missing); }
@end
""")
    assert _refs(result) == []


def test_other_at_expression_adds_no_edge(tmp_path):
    result = _extract_objc(tmp_path, """@protocol Feature
@end
@implementation Reader
- (const char *)name { return @encode(Feature); }
@end
""")
    assert _refs(result) == []


def test_cross_file_protocol_literal_adds_no_edge(tmp_path):
    (tmp_path / "Feature.h").write_text("@protocol Feature\n- (void)show;\n@end\n", encoding="utf-8")
    result = _extract_objc(tmp_path, """#import "Feature.h"
@implementation Reader
- (Protocol *)feature { return @protocol(Feature); }
@end
""")
    assert _refs(result) == []


def test_sibling_header_class_does_not_steal_the_protocol_target(tmp_path):
    (tmp_path / "Reader.h").write_text("@interface Feature\n@end\n", encoding="utf-8")
    (tmp_path / "Reader.m").write_text("""@protocol Feature
@end
@implementation Reader
- (Protocol *)feature { return @protocol(Feature); }
@end
""", encoding="utf-8")
    result = extract(sorted(tmp_path.glob("*")), root=tmp_path,
                     cache_root=tmp_path / "cache", parallel=False)
    assert _refs(result) == [("-feature", "<Feature>", "L4", "value")]
    labels = {n.get("label") for n in result["nodes"]}
    assert {"Feature", "<Feature>"} <= labels


def test_mixed_class_and_protocol_collision_still_merges_protocol_pair(tmp_path):
    (tmp_path / "Feature.h").write_text("@protocol Feature\n- (void)show;\n@end\n", encoding="utf-8")
    (tmp_path / "Feature.m").write_text("@protocol Feature\n- (void)hide;\n@end\n", encoding="utf-8")
    (tmp_path / "Feature.mm").write_text("@interface Feature\n@end\n@implementation Feature\n@end\n", encoding="utf-8")
    result = extract(sorted(tmp_path.glob("*")), root=tmp_path,
                     cache_root=tmp_path / "cache", parallel=False)
    protocols = [n for n in result["nodes"] if n.get("label") == "<Feature>"]
    classes = [n for n in result["nodes"] if n.get("label") == "Feature"]
    assert len(protocols) == 1
    assert Path(protocols[0]["source_file"]).name == "Feature.h"
    assert Path(protocols[0]["definition_file"]).name == "Feature.m"
    assert protocols[0]["definition_location"] == "L1"
    assert len(classes) == 1
    assert Path(classes[0]["source_file"]).name == "Feature.mm"


def test_protocol_and_class_with_same_selector_keep_their_own_method_edges(tmp_path):
    (tmp_path / "Feature.h").write_text("@protocol Feature\n- (void)show;\n@end\n", encoding="utf-8")
    (tmp_path / "Feature.m").write_text("@implementation Feature\n- (void)show {}\n@end\n", encoding="utf-8")
    result = extract(sorted(tmp_path.glob("*")), root=tmp_path,
                     cache_root=tmp_path / "cache", parallel=False)
    protocol = next(n for n in result["nodes"] if n.get("label") == "<Feature>")
    cls = next(n for n in result["nodes"] if n.get("label") == "Feature")
    methods = {n["id"]: n for n in result["nodes"] if n.get("label") == "-show"}
    assert len(methods) == 2
    edges = {(e["source"], e["target"]) for e in result["edges"] if e.get("relation") == "method"}
    protocol_method = next(i for i, n in methods.items() if Path(n["source_file"]).name == "Feature.h")
    class_method = next(i for i, n in methods.items() if Path(n["source_file"]).name == "Feature.m")
    assert (protocol["id"], protocol_method) in edges
    assert (cls["id"], class_method) in edges


def test_mixed_protocol_merge_keeps_class_method_edge(tmp_path):
    (tmp_path / "Feature.h").write_text("@protocol Feature\n- (void)show;\n@end\n", encoding="utf-8")
    (tmp_path / "Feature.m").write_text("@protocol Feature\n- (void)show;\n@end\n", encoding="utf-8")
    (tmp_path / "Feature.mm").write_text("@interface Feature\n@end\n@implementation Feature\n- (void)show {}\n@end\n", encoding="utf-8")
    result = extract(sorted(tmp_path.glob("*")), root=tmp_path,
                     cache_root=tmp_path / "cache", parallel=False)
    protocol = next(n for n in result["nodes"] if n.get("label") == "<Feature>")
    cls = next(n for n in result["nodes"] if n.get("label") == "Feature")
    methods = {n["id"]: n for n in result["nodes"] if n.get("label") == "-show"}
    assert len(methods) == 2
    edges = {(e["source"], e["target"]) for e in result["edges"] if e.get("relation") == "method"}
    protocol_method = next(i for i, n in methods.items() if Path(n["source_file"]).name == "Feature.h")
    class_method = next(i for i, n in methods.items() if Path(n["source_file"]).name == "Feature.mm")
    assert (protocol["id"], protocol_method) in edges
    assert (cls["id"], class_method) in edges


def test_class_method_in_shared_protocol_file_is_not_folded_into_protocol(tmp_path):
    (tmp_path / "Feature.h").write_text("@protocol Feature\n- (void)hide;\n@end\n", encoding="utf-8")
    (tmp_path / "Feature.m").write_text(
        "@protocol Feature\n- (void)show;\n@end\n"
        "@implementation Feature\n- (void)hide {}\n@end\n",
        encoding="utf-8",
    )
    result = extract(sorted(tmp_path.glob("*")), root=tmp_path,
                     cache_root=tmp_path / "cache", parallel=False)
    protocol = next(n for n in result["nodes"] if n.get("label") == "<Feature>")
    cls = next(n for n in result["nodes"] if n.get("label") == "Feature")
    hides = {n["id"]: n for n in result["nodes"] if n.get("label") == "-hide"}
    assert len(hides) == 2
    protocol_hide = next(i for i, n in hides.items() if Path(n["source_file"]).name == "Feature.h")
    class_hide = next(i for i, n in hides.items() if Path(n["source_file"]).name == "Feature.m")
    assert hides[protocol_hide].get("definition_file") is None
    edges = {(e["source"], e["target"]) for e in result["edges"] if e.get("relation") == "method"}
    assert (protocol["id"], protocol_hide) in edges
    assert (cls["id"], class_hide) in edges


def test_class_methods_link_when_protocol_and_class_share_a_header(tmp_path):
    (tmp_path / "Feature.h").write_text(
        "@protocol Feature\n- (void)show;\n@end\n"
        "@interface Feature\n- (void)hide;\n@end\n",
        encoding="utf-8",
    )
    (tmp_path / "Feature.m").write_text(
        "@implementation Feature\n- (void)hide {}\n@end\n", encoding="utf-8"
    )
    result = extract(sorted(tmp_path.glob("*")), root=tmp_path,
                     cache_root=tmp_path / "cache", parallel=False)
    protocol = next(n for n in result["nodes"] if n.get("label") == "<Feature>")
    cls = next(n for n in result["nodes"] if n.get("label") == "Feature")
    assert Path(cls["source_file"]).name == "Feature.h"
    assert Path(cls["definition_file"]).name == "Feature.m"
    hides = [n for n in result["nodes"] if n.get("label") == "-hide"]
    assert len(hides) == 1
    assert Path(hides[0]["definition_file"]).name == "Feature.m"
    edges = {(e["source"], e["target"]) for e in result["edges"] if e.get("relation") == "method"}
    assert (cls["id"], hides[0]["id"]) in edges
    assert all(src != protocol["id"] for src, tgt in edges if tgt == hides[0]["id"])


def test_salted_class_methods_link_when_protocol_and_class_share_a_header(tmp_path):
    (tmp_path / "Feature.h").write_text(
        "@protocol Feature\n- (void)show;\n@end\n"
        "@interface Feature\n- (void)render;\n- (void)_render;\n@end\n",
        encoding="utf-8",
    )
    (tmp_path / "Feature.m").write_text(
        "@implementation Feature\n- (void)render { [self _render]; }\n- (void)_render {}\n@end\n",
        encoding="utf-8",
    )
    result = extract(sorted(tmp_path.glob("*")), root=tmp_path,
                     cache_root=tmp_path / "cache", parallel=False)
    cls = next(n for n in result["nodes"] if n.get("label") == "Feature")
    renders = [n for n in result["nodes"] if n.get("label") in ("-render", "-_render")]
    assert len(renders) == 2
    render = next(n for n in renders if n["label"] == "-render")
    private = next(n for n in renders if n["label"] == "-_render")
    assert Path(render["definition_file"]).name == "Feature.m"
    assert Path(private["definition_file"]).name == "Feature.m"
    edges = {(e["source"], e["target"], e.get("relation")) for e in result["edges"]}
    assert (cls["id"], render["id"], "method") in edges
    assert (cls["id"], private["id"], "method") in edges
    assert (render["id"], private["id"], "calls") in edges


def test_multiple_literals_keep_each_location(tmp_path):
    result = _extract_objc(tmp_path, """@protocol Feature
@end
@implementation Reader
- (Protocol *)feature {
  Protocol *first = @protocol(Feature);
  return @protocol(Feature);
}
@end
""")
    assert _refs(result) == [
        ("-feature", "<Feature>", "L5", "value"),
        ("-feature", "<Feature>", "L6", "value"),
    ]


def test_protocol_id_stays_on_protocol_when_impl_shares_its_plain_id(tmp_path):
    (tmp_path / "Feature.h").write_text(
        "@protocol Feature\n@end\n"
        "@interface Feature : NSObject\n@end\n",
        encoding="utf-8",
    )
    (tmp_path / "Feature.m").write_text(
        "@implementation Feature\n@end\n",
        encoding="utf-8",
    )
    result = extract(sorted(tmp_path.glob("*")), root=tmp_path,
                     cache_root=tmp_path / "cache", parallel=False)
    protocols = [n for n in result["nodes"] if n.get("label") == "<Feature>"]
    classes = [n for n in result["nodes"] if n.get("label") == "Feature"]
    assert len(protocols) == 1
    assert len(classes) == 1
    protocol, cls = protocols[0], classes[0]
    assert cls["id"] != protocol["id"]
    assert Path(cls["source_file"]).name == "Feature.h"
    assert Path(cls["definition_file"]).name == "Feature.m"
    impl_contains = [
        e for e in result["edges"]
        if e.get("relation") == "contains" and Path(e.get("source_file", "")).name == "Feature.m"
    ]
    assert [e["target"] for e in impl_contains] == [cls["id"]]
