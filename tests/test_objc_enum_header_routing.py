import pytest

from graphify.extract import _get_extractor, extract, extract_c, extract_cpp, extract_objc


@pytest.mark.parametrize("macro", ["NS_ENUM", "NS_OPTIONS", "NS_CLOSED_ENUM"])
def test_foundation_enum_header_without_other_objc_markers(tmp_path, macro):
    header = tmp_path / "State.h"
    header.write_text(f"""#ifndef STATE_H
#define STATE_H
typedef {macro}(unsigned, State) {{
    StateOpen,
    StateIdle,
}};
#endif
""")
    result = extract([header], cache_root=tmp_path, parallel=False)
    assert extract([header], cache_root=tmp_path, parallel=False)["edges"] == result["edges"]
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    cases = {(labels[e["source"]], labels[e["target"]]) for e in result["edges"] if e["relation"] == "case_of"}
    assert cases == {("State", "StateOpen"), ("State", "StateIdle")}


@pytest.mark.parametrize("text", [
    "/*\ntypedef NS_ENUM(int, State) { Open };\n*/",
    "// typedef NS_ENUM(int, State) { Open };",
    '#define EXAMPLE "typedef NS_ENUM(int, State) { Open };"',
    "#define EXAMPLE \\\ntypedef NS_ENUM(int, State) { Open };",
    "typedef NS_ENUM(int, State);",
    "typedef enum { Open } State;",
    "typedef NS_ENUM(int, State) { Open };",
])
def test_c_header_stays_c(tmp_path, text):
    header = tmp_path / "Api.h"
    header.write_text(text + "\nint api(void);\n")
    assert _get_extractor(header) is extract_c


@pytest.mark.parametrize("intro", [b"// The class uses a template\n", b"#pragma once\r"])
def test_comment_and_directive_do_not_hide_enum(tmp_path, intro):
    header = tmp_path / "State.h"
    header.write_bytes(intro + b"typedef NS_ENUM(int, State) { Open };\r")
    assert _get_extractor(header) is extract_objc
    result = extract([header], cache_root=tmp_path, parallel=False)
    assert any(e["relation"] == "case_of" and e["source_location"] == "L2" for e in result["edges"])


def test_cpp_header_keeps_its_class(tmp_path):
    header = tmp_path / "Api.h"
    header.write_text("class Api {};\ntypedef NS_ENUM(int, State) { Open };\n")
    assert _get_extractor(header) is extract_cpp


def test_unterminated_block_comment_in_header_sample(tmp_path):
    header = tmp_path / "Api.h"
    comment = b"/* " * 4096
    typedef = b"typedef NS_ENUM(int, State) { Open };"
    header.write_bytes(comment + typedef)
    assert _get_extractor(header) is extract_c
    header.write_bytes(typedef + comment)
    assert _get_extractor(header) is extract_objc


@pytest.mark.parametrize("suffix", [".m", ".mm"])
def test_cr_only_implementation_keeps_lines_after_import(tmp_path, suffix):
    source = tmp_path / ("Example" + suffix)
    source.write_bytes(b'#import "Example.h"\r@implementation Example\r- (void)run {}\r@end\r')
    result = extract([source], cache_root=tmp_path, parallel=False)
    locations = {n["label"]: n["source_location"] for n in result["nodes"]}
    assert locations["Example"] == "L2"
    assert locations["-run"] == "L3"


@pytest.mark.parametrize(("wrap", "suffix"), [
    (True, ""),
    (False, " API_AVAILABLE(macos(10.10), ios(13.0))"),
    (False, " NS_SWIFT_NAME(SwiftState)"),
    (False, " /* since */ API_AVAILABLE(macos(11.2.3)) /* name */ NS_SWIFT_NAME(Swift.State)"),
    (True, " API_AVAILABLE(ios(13.0)) NS_SWIFT_NAME(SwiftState)"),
])
def test_foundation_enum_annotations_keep_members_and_lines(tmp_path, wrap, suffix):
    header = tmp_path / "State.h"
    text = "typedef NS_ENUM(int, State) {\n    StateOpen,\n    StateIdle\n}" + suffix + ";\n"
    if wrap:
        text = "NS_ASSUME_NONNULL_BEGIN\n" + text + "NS_ASSUME_NONNULL_END\n"
    header.write_text(text)
    assert _get_extractor(header) is extract_objc
    result = extract([header], cache_root=tmp_path, parallel=False)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    cases = {(labels[e["source"]], labels[e["target"]], e["source_location"])
             for e in result["edges"] if e["relation"] == "case_of"}
    assert cases == {
        ("State", "StateOpen", "L3" if wrap else "L2"),
        ("State", "StateIdle", "L4" if wrap else "L3"),
    }


@pytest.mark.parametrize("text", [
    "NS_ASSUME_NONNULL_BEGIN_EXTRA\ntypedef NS_ENUM(int, State) { Open };\nNS_ASSUME_NONNULL_END",
    "NS_ASSUME_NONNULL_BEGIN\ntypedef NS_ENUM(int, State) { Open };\nint api(void);\nNS_ASSUME_NONNULL_END",
    "typedef NS_ENUM(int, State) { Open } OTHER_NAME(State);",
    "typedef NS_ENUM(int, State) { Open } API_AVAILABLE(ios(13.0);",
    "typedef NS_ENUM(int, State) { Open } NS_SWIFT_NAME(SwiftState); int api(void);",
])
def test_annotation_lookalikes_and_mixed_headers_stay_c(tmp_path, text):
    header = tmp_path / "Api.h"
    header.write_text(text)
    assert _get_extractor(header) is extract_c
