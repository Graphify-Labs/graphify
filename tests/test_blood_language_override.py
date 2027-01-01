"""Qualified Blood calls should also resolve with project-defined extensions."""

from pathlib import Path

import pytest

from graphify.extract import extract
from graphify.rcfile import get_language_overrides, set_language_overrides


@pytest.mark.parametrize(("definition", "caller"), [
    ("shop.blsrc", "app.blood"),
    ("shop.blood", "app.blsrc"),
    ("shop.blsrc", "app.blsrc"),
])
def test_remapped_blood_dispatch(tmp_path: Path, definition: str, caller: str):
    pytest.importorskip("tree_sitter_blood")
    (tmp_path / ".graphifyrc").write_text("language.blsrc=.blood\n", encoding="utf-8")
    shop = tmp_path / definition
    shop.write_text(
        "namespace shop\n"
        "struct Cart { total: u64 }\n"
        "fn Cart.new(n: u64) -> Cart { Cart { total: n } }\n"
        "fn by_key(x: u64) -> u64 { x }\n",
        encoding="utf-8",
    )
    app = tmp_path / caller
    app.write_text(
        "namespace app\n"
        "fn run() -> u64 {\n"
        "  let a = shop.Cart.new(2)\n"
        "  let b = shop.by_key(5)\n"
        "  b\n}\n",
        encoding="utf-8",
    )
    previous = get_language_overrides()
    try:
        result = extract([shop, app], root=tmp_path, cache_root=tmp_path / "out", parallel=False)
    finally:
        set_language_overrides(previous)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    targets = {labels[e["target"]] for e in result["edges"]
               if e["relation"] == "calls" and labels[e["source"]] == "run()"}
    assert targets == {".new()", "by_key()"}
