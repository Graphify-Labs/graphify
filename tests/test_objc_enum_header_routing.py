import pytest

from graphify.extract import _get_extractor, extract, extract_c, extract_cpp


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


def test_cpp_header_keeps_its_class(tmp_path):
    header = tmp_path / "Api.h"
    header.write_text("class Api {};\ntypedef NS_ENUM(int, State) { Open };\n")
    assert _get_extractor(header) is extract_cpp
