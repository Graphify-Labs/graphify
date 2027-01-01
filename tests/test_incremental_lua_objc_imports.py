"""Updating only the importer must keep its Lua or Objective-C import on the real file."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from graphify.watch import _rebuild_code

HEADER = "@interface Store : NSObject\n- (int)load;\n@end\n"
IMPL = '#import "Store.h"\n@implementation Store\n- (int)load { return 1; }\n@end\n'
PAGE = '#import "Store.h"\n@implementation Page\n@end\n'
MODULE = "local M = {}\nfunction M.load() return 1 end\nreturn M\n"


def _build(root: Path, files: dict[str, str], **kwargs) -> tuple[set, set]:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    assert _rebuild_code(root, no_cluster=True, **kwargs)
    graph = json.loads((root / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    return (
        {(n["id"], n.get("source_file")) for n in graph["nodes"]},
        {(e["source"], e["relation"], e["target"])
         for e in graph.get("links", graph.get("edges", []))},
    )


@pytest.mark.parametrize("files, importer, comment", [
    ({"lib/store.lua": MODULE, "page.lua": 'local store = require("lib.store")\n'},
     "page.lua", "-- edited\n"),
    ({"lib/store/init.lua": MODULE, "app/page.lua": 'local store = require("lib.store")\n'},
     "app/page.lua", "-- edited\n"),
    ({"Store.h": HEADER, "Page.m": PAGE}, "Page.m", "// edited\n"),
    ({"Store.h": HEADER, "Store.m": IMPL, "Page.m": PAGE}, "Page.m", "// edited\n"),
], ids=["lua", "lua-init", "objc-header", "objc-header-and-impl"])
def test_updated_importer_keeps_its_import(tmp_path, files, importer, comment):
    changed = {importer: files[importer] + comment}
    _build(tmp_path / "update", files)
    update = _build(tmp_path / "update", changed, incremental=True)
    full = _build(tmp_path / "full", {**files, **changed})

    assert any(relation == "imports" for _, relation, _ in full[1])
    assert update == full
