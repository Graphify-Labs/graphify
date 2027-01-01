"""PHP constructor lookup ignores method-name case without changing the label."""

from pathlib import Path

import pytest

from graphify.extract import extract


@pytest.mark.parametrize("name", ["__Construct", "__CONSTRUCT", "__construct"])
def test_php_constructor_spelling(tmp_path: Path, name):
    path = tmp_path / "box.php"
    path.write_text(
        "<?php\n"
        f"class Box {{ public function {name}($v) {{ check($v); }} }}\n"
        "function check($v) { return $v; }\n"
        "function make() { return new Box(1); }\n", encoding="utf-8",
    )
    calls = _calls(path)
    assert ("make()", f".{name}()") in calls
    assert ("make()", "Box") not in calls
    assert (f".{name}()", "check()") in calls


def test_python_constructor_stays_case_sensitive(tmp_path: Path):
    path = tmp_path / "box.py"
    path.write_text(
        "class Box:\n    def __INIT__(self): pass\n\ndef make(): return Box()\n",
        encoding="utf-8",
    )
    assert ("make()", "Box") in _calls(path)


def _calls(path):
    result = extract([path], root=path.parent, cache_root=path.parent / "out", parallel=False)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    return {(labels[e["source"]], labels[e["target"]])
            for e in result["edges"] if e["relation"] == "calls"}
