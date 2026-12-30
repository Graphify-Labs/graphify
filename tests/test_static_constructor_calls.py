"""A JavaScript static method named constructor is an ordinary method."""

from pathlib import Path

import pytest

from graphify.extract import extract


@pytest.mark.parametrize("suffix", ["js", "ts"])
def test_new_does_not_invoke_static_constructor(tmp_path: Path, suffix):
    path = tmp_path / f"box.{suffix}"
    path.write_text(
        "class Box { static constructor() { return 42 } }\n"
        "function make() { return new Box() }\n"
        "function direct() { return Box.constructor() }\n",
        encoding="utf-8",
    )
    result = extract([path], root=tmp_path, cache_root=tmp_path / "out", parallel=False)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    calls = {(labels[e["source"]], labels[e["target"]])
             for e in result["edges"] if e["relation"] == "calls"}
    assert ("make()", ".constructor()") not in calls
    assert ("make()", "Box") in calls
    assert ("direct()", ".constructor()") in calls
