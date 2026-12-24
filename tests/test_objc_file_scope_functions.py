"""File-scope C function definitions in Objective-C and Objective-C++ files (#6251).

A common ObjC pattern keeps file-private C helpers next to the class that uses
them. Those definitions were missing from the graph even though the same
functions in a C file already had nodes. This first change emits the definition
nodes and the file `contains` edges; call resolution stays out of scope.
"""
from __future__ import annotations

from pathlib import Path

from graphify.extract import extract, extract_objc


MIXED_M = """\
static int localProbe(int x) { return x + 1; }
static int localCaller(void) { return localProbe(1); }
int exportedHelper(void) { return localCaller(); }
__attribute__((objc_root_class))
@interface Box
@end
@implementation Box
- (int)value { return localCaller(); }
@end
"""

CLASS_ONLY_M = """\
__attribute__((objc_root_class))
@interface Box
@end
@implementation Box
- (int)value { return 1; }
@end
"""

MIXED_MM = """\
static int localProbe(int x) { return x + 1; }
int exportedHelper(void) { return localProbe(1); }
__attribute__((objc_root_class))
@interface Box
@end
@implementation Box
- (int)value { return localProbe(1); }
@end
void Foo::bar() {}
template<typename T> void tmpl(T x) {}
int operator+(int x) { return x; }
"""

POINTER_M = """\
static int *make_ptr(void) { return 0; }
static const char *name_ptr(void) { return "x"; }
__attribute__((objc_root_class))
@interface PtrBox
@end
@implementation PtrBox
- (int)value { return 0; }
@end
"""

STATIC_HELPER_M = """\
static int sharedHelper(void) { return 1; }
__attribute__((objc_root_class))
@interface HelperBox
@end
@implementation HelperBox
- (int)value { return sharedHelper(); }
@end
"""

PROTO_M = """\
static int proto_only(int x);
int ext_proto(void);
static int defined_helper(int x) { return x; }
__attribute__((objc_root_class))
@interface ProtoBox
@end
@implementation ProtoBox
- (int)value { return defined_helper(1); }
@end
"""

WRAPPER_M = """\
#if 1
static int ifHelper(void) { return 1; }
#ifdef FOO
static int ifdefHelper(void) { return 2; }
#else
static int elseHelper(void) { return 3; }
#endif
#elif 0
static int elifHelper(void) { return 4; }
#endif
#ifndef BAR
static int ifndefHelper(void) { return 5; }
#endif
extern "C" {
static int externHelper(void) { return 6; }
}
__attribute__((objc_root_class))
@interface WrapBox
@end
@implementation WrapBox
- (int)value { return 0; }
@end
"""


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _extract(tmp_path: Path, files: dict[str, str]) -> dict:
    paths = [_write(tmp_path / name, body) for name, body in files.items()]
    return extract(paths, cache_root=tmp_path / "graphify-out", parallel=False)


def _nodes_labelled(result: dict, label: str) -> list[dict]:
    return [n for n in result["nodes"] if n.get("label") == label]


def _one(result: dict, label: str) -> dict:
    matches = _nodes_labelled(result, label)
    assert len(matches) == 1, (label, [n.get("label") for n in result["nodes"]])
    return matches[0]


def _contains(result: dict) -> set[tuple[str, str]]:
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    return {
        (labels.get(e["source"], e["source"]), labels.get(e["target"], e["target"]))
        for e in result["edges"]
        if e["relation"] == "contains"
    }


def _file_contains(result: dict, filename: str, label: str) -> bool:
    return (filename, label) in _contains(result)


def test_mixed_m_extracts_file_scope_c_helpers_beside_objc_class(tmp_path: Path) -> None:
    mixed_path = tmp_path / "Mixed.m"
    class_only = extract_objc(_write(mixed_path, CLASS_ONLY_M))
    mixed = extract_objc(_write(mixed_path, MIXED_M))

    class_ids = {n["label"]: n["id"] for n in class_only["nodes"]}
    mixed_ids = {n["label"]: n["id"] for n in mixed["nodes"]}
    assert mixed_ids["Box"] == class_ids["Box"]
    assert mixed_ids["-value"] == class_ids["-value"]
    assert mixed_ids["Box"].endswith("_mixed_box")
    assert mixed_ids["-value"].endswith("_mixed_box_value")

    for label in ("localProbe()", "localCaller()", "exportedHelper()"):
        helper = _one(mixed, label)
        assert helper.get("_callable") is True
        assert helper["id"].endswith("_mixed_" + label[:-2].lower())
        assert _file_contains(mixed, "Mixed.m", label)

    corpus = _extract(tmp_path / "corpus", {"Mixed.m": MIXED_M})
    assert _one(corpus, "Box")["id"].endswith("_mixed_box")
    assert _one(corpus, "-value")["id"].endswith("_mixed_box_value")
    for label in ("localProbe()", "localCaller()", "exportedHelper()"):
        helper = _one(corpus, label)
        assert helper.get("_callable") is True
        assert _file_contains(corpus, "Mixed.m", label)


def test_mixed_mm_extracts_helpers_and_skips_cpp_declarators(tmp_path: Path) -> None:
    mixed_path = tmp_path / "Mixed.mm"
    class_only = extract_objc(_write(mixed_path, CLASS_ONLY_M))
    mixed = extract_objc(_write(mixed_path, MIXED_MM))

    class_ids = {n["label"]: n["id"] for n in class_only["nodes"]}
    mixed_ids = {n["label"]: n["id"] for n in mixed["nodes"]}
    assert mixed_ids["Box"] == class_ids["Box"]
    assert mixed_ids["-value"] == class_ids["-value"]

    labels = {n["label"] for n in mixed["nodes"]}
    assert "localProbe()" in labels
    assert "exportedHelper()" in labels
    assert "bar()" not in labels
    assert "tmpl()" not in labels
    assert "operator()" not in labels
    assert not any("Foo::" in label or label.startswith("operator") for label in labels)

    helper = _one(mixed, "localProbe()")
    assert helper.get("_callable") is True
    file_nid = _one(mixed, "Mixed.mm")["id"]
    assert any(
        e["source"] == file_nid and e["target"] == helper["id"] and e["relation"] == "contains"
        for e in mixed["edges"]
    )


def test_pointer_return_types_are_extracted(tmp_path: Path) -> None:
    result = extract_objc(_write(tmp_path / "Ptr.m", POINTER_M))
    for label, suffix in (("make_ptr()", "_ptr_make_ptr"), ("name_ptr()", "_ptr_name_ptr")):
        helper = _one(result, label)
        assert helper.get("_callable") is True
        assert helper["id"].endswith(suffix)
        file_nid = _one(result, "Ptr.m")["id"]
        assert any(
            e["source"] == file_nid and e["target"] == helper["id"] and e["relation"] == "contains"
            for e in result["edges"]
        )
    assert _one(result, "-value")["id"].endswith("_ptr_ptrbox_value")


def test_same_static_helper_name_in_two_files_gets_distinct_ids(tmp_path: Path) -> None:
    result = _extract(tmp_path, {"A.m": STATIC_HELPER_M, "B.m": STATIC_HELPER_M})
    helpers = _nodes_labelled(result, "sharedHelper()")
    assert len(helpers) == 2, helpers
    ids = {n["id"] for n in helpers}
    assert len(ids) == 2
    files = {n["label"]: n["id"] for n in result["nodes"] if n["label"] in {"A.m", "B.m"}}
    contains = {(e["source"], e["target"]) for e in result["edges"] if e["relation"] == "contains"}
    helper_by_file = {n["source_file"]: n["id"] for n in helpers}
    assert len(helper_by_file) == 2
    for helper in helpers:
        owner = next(
            label for label in files
            if str(helper.get("source_file", "")).endswith(label)
        )
        assert (files[owner], helper["id"]) in contains

    mm_ids = set()
    for name in ("A.mm", "B.mm"):
        extracted = extract_objc(_write(tmp_path / name, STATIC_HELPER_M))
        mm_ids.add(_one(extracted, "sharedHelper()")["id"])
    assert len(mm_ids) == 2


def test_standalone_prototypes_emit_no_function_definition(tmp_path: Path) -> None:
    result = extract_objc(_write(tmp_path / "Proto.m", PROTO_M))
    labels = {n["label"] for n in result["nodes"]}
    assert "defined_helper()" in labels
    assert "proto_only()" not in labels
    assert "ext_proto()" not in labels
    assert "proto_only" not in labels
    assert "ext_proto" not in labels


COMMENT_HEADER_MM = """\
int /* operator */ operatorCommentHelper(void) { return 1; }
int /* Foo::bar */ qualifiedCommentHelper(void) { return 2; }
int // template<int>
lineCommentHelper(void) { return 3; }
__attribute__((objc_root_class))
@interface Box
@end
@implementation Box
- (int)value { return 0; }
@end
void Foo::bar() {}
template<typename T> void tmpl(T x) {}
int operator+(int x) { return x; }
"""


QUALIFIED_TYPE_MM = """\
void logMessage(const std::string &m) {}
std::string formatTag(int x) { return {}; }
int /* operator */ operatorCommentHelper(void) { return 1; }
int /* Foo::bar */ qualifiedCommentHelper(void) { return 2; }
int // template<int>
lineCommentHelper(void) { return 3; }
__attribute__((objc_root_class))
@interface Box
@end
@implementation Box
- (int)value { return 0; }
@end
void Foo::bar(int x) {}
template<typename T> void tmpl(T x) {}
int operator+(int x) { return x; }
"""


def test_mm_helpers_with_namespace_qualified_types_are_extracted(tmp_path: Path) -> None:
    result = extract_objc(_write(tmp_path / "Qualified.mm", QUALIFIED_TYPE_MM))
    file_nid = _one(result, "Qualified.mm")["id"]
    for label in (
        "logMessage()",
        "formatTag()",
        "operatorCommentHelper()",
        "qualifiedCommentHelper()",
        "lineCommentHelper()",
    ):
        helper = _one(result, label)
        assert helper.get("_callable") is True
        assert any(
            e["source"] == file_nid and e["target"] == helper["id"] and e["relation"] == "contains"
            for e in result["edges"]
        )
    labels = {n["label"] for n in result["nodes"]}
    assert "bar()" not in labels
    assert "tmpl()" not in labels
    assert "operator()" not in labels
    assert _one(result, "-value")["id"].endswith("_qualified_box_value")


def test_header_comments_do_not_hide_file_scope_c_helpers(tmp_path: Path) -> None:
    result = extract_objc(_write(tmp_path / "Comments.mm", COMMENT_HEADER_MM))
    file_nid = _one(result, "Comments.mm")["id"]
    for label in (
        "operatorCommentHelper()",
        "qualifiedCommentHelper()",
        "lineCommentHelper()",
    ):
        helper = _one(result, label)
        assert helper.get("_callable") is True
        assert any(
            e["source"] == file_nid and e["target"] == helper["id"] and e["relation"] == "contains"
            for e in result["edges"]
        )
    labels = {n["label"] for n in result["nodes"]}
    assert "bar()" not in labels
    assert "tmpl()" not in labels
    assert "operator()" not in labels
    assert _one(result, "-value")["id"].endswith("_comments_box_value")


def test_file_scope_helpers_inside_preproc_and_extern_c_are_extracted(tmp_path: Path) -> None:
    result = extract_objc(_write(tmp_path / "Wrap.m", WRAPPER_M))
    file_nid = _one(result, "Wrap.m")["id"]
    for label in (
        "ifHelper()",
        "ifdefHelper()",
        "elseHelper()",
        "elifHelper()",
        "ifndefHelper()",
        "externHelper()",
    ):
        helper = _one(result, label)
        assert helper.get("_callable") is True
        assert any(
            e["source"] == file_nid and e["target"] == helper["id"] and e["relation"] == "contains"
            for e in result["edges"]
        )
    assert _one(result, "WrapBox")["id"].endswith("_wrap_wrapbox")
    assert _one(result, "-value")["id"].endswith("_wrap_wrapbox_value")
