import pytest

from graphify.extract import extract


def test_deprecated_enumerator_with_value_keeps_member_locations(tmp_path):
    path = tmp_path / "Mode.h"
    path.write_text("""@protocol Observer
@end
typedef NS_ENUM(int, Mode) {
    Old __attribute__((deprecated("legacy"))) = 1,
    Other __attribute__((deprecated(
        "use Current"))) = 2,
    Current = 3,
};
""")
    result = extract([path], cache_root=tmp_path, parallel=False)
    assert extract([path], cache_root=tmp_path, parallel=False)["edges"] == result["edges"]
    nodes = {n["id"]: n for n in result["nodes"]}
    cases = {(nodes[e["target"]]["label"], nodes[e["target"]]["source_location"]) for e in result["edges"]
             if e["relation"] == "case_of" and nodes[e["source"]]["label"] == "Mode"}
    assert cases == {("Old", "L4"), ("Other", "L5"), ("Current", "L7")}


@pytest.mark.parametrize("invalid", ["Broken = ,", "Broken Next,"])
def test_attribute_does_not_mask_invalid_enum_body(tmp_path, invalid):
    path = tmp_path / "Mode.h"
    path.write_text("""@protocol Observer
@end
typedef NS_ENUM(int, Mode) {
    Old __attribute__((deprecated("legacy"))) = 1,
    INVALID
};
""".replace("INVALID", invalid))
    result = extract([path], cache_root=tmp_path, parallel=False)
    assert not any(e["relation"] == "case_of" for e in result["edges"])
