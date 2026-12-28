"""A property read and a message send to one getter are distinct observations (#6250)."""

import pytest

from graphify.extract import extract, extract_objc


_READ = "(void)self.value;"
_SEND = "[self value];"


@pytest.mark.parametrize(
    "body, expected",
    [
        (f"{_READ}\n{_SEND}", {"accesses": "L4", "calls": "L5"}),
        (f"{_SEND}\n{_READ}", {"calls": "L4", "accesses": "L5"}),
        (f"{_READ} {_SEND}", {"accesses": "L4", "calls": "L4"}),
        (f"{_READ}\n{_READ}", {"accesses": "L4"}),
        (f"{_SEND}\n{_SEND}", {"calls": "L4"}),
    ],
)
def test_getter_keeps_first_location_per_relation(tmp_path, body, expected):
    path = tmp_path / "View.m"
    path.write_text(f"""@implementation View
- (int)value {{ return 1; }}
- (void)read {{
{body}
}}
@end
""")
    for result in (extract_objc(path), extract([path], root=tmp_path, cache_root=tmp_path, parallel=False)):
        ids = {n["label"]: n["id"] for n in result["nodes"]}
        observed = [
            (e["relation"], e["source_location"])
            for e in result["edges"]
            if e["source"] == ids["-read"] and e["target"] == ids["-value"]
        ]
        assert sorted(observed) == sorted(expected.items())
