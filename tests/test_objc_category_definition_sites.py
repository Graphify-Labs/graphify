"""A class folded from several category impls keeps every impl site.

`_merge_decl_def_classes` records one `definition_file` / `definition_location`
on the surviving header node. When an ObjC class's members span several
category implementation files (`Foo+A.m`, `Foo+B.m`), the other impl files used
to be dropped with their duplicate nodes. Every impl site is now recorded in
`metadata["definition_sites"]`, like the C++ `cpp_declaration_sites` records.

The category header to keep was also picked by stem alone, so two category
headers sharing a stem with different extensions tied on input order.
"""
from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from graphify.build import build_from_json
from graphify.extract import extract
from graphify.extractors.resolution import _merge_decl_def_classes


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _category_corpus(root: Path) -> list[Path]:
    src = root / "src"
    _write(src / "Foo.h", "@interface Foo : NSObject\n- (void)base;\n@end\n")
    _write(src / "Foo.m", '#import "Foo.h"\n@implementation Foo\n- (void)base {}\n@end\n')
    _write(src / "Foo+A.m", '#import "Foo.h"\n@implementation Foo (A)\n- (void)a {}\n@end\n')
    _write(src / "Foo+B.m", '#import "Foo.h"\n@implementation Foo (B)\n- (void)b {}\n@end\n')
    return sorted(p for p in src.glob("*") if p.is_file())


def test_every_category_implementation_site_is_recorded(tmp_path: Path):
    paths = _category_corpus(tmp_path)
    result = extract(paths, cache_root=tmp_path / "cache", root=tmp_path, parallel=False)
    keepers = [n for n in result["nodes"] if n.get("label") == "Foo"]
    assert len(keepers) == 1
    keeper = keepers[0]
    assert keeper["source_file"] == "src/Foo.h"
    assert keeper["definition_file"] == "src/Foo+A.m"
    sites = keeper["metadata"]["definition_sites"]
    assert [s["source_file"] for s in sites] == ["src/Foo+A.m", "src/Foo+B.m", "src/Foo.m"]
    assert all(s["source_location"].startswith("L") for s in sites)


def test_build_normalizes_category_definition_sites(tmp_path: Path):
    impl = tmp_path / "src" / "Foo+A.m"
    impl.parent.mkdir()
    impl.write_text("#import \"Foo.h\"\n@implementation Foo (A)\n@end\n", encoding="utf-8")
    G = build_from_json({
        "nodes": [{"id": "n", "label": "Foo", "file_type": "code",
                   "source_file": str(tmp_path / "src" / "Foo.h"),
                   "definition_file": str(impl),
                   "metadata": {"definition_sites": [
                       {"source_file": str(impl), "source_location": "L2"}]}}],
        "edges": [], "hyperedges": [],
    }, root=str(tmp_path))
    d = G.nodes["n"]
    assert str(d["definition_file"]).replace("\\", "/") == "src/Foo+A.m"
    assert d["metadata"]["definition_sites"][0]["source_file"].replace("\\", "/") == "src/Foo+A.m"


def _header_node(source_file: str, location: str) -> dict:
    return {"id": "foo", "label": "Foo", "file_type": "code",
            "source_file": source_file, "source_location": location}


@pytest.mark.parametrize("order", ["sorted", "reversed"])
def test_category_header_tie_break_is_deterministic(order: str):
    files = ["src/Foo+Cat.h", "src/Foo+Cat.hpp"]
    if order == "reversed":
        files = list(reversed(files))
    nodes = [_header_node(sf, "L1") for sf in files]
    _merge_decl_def_classes(nodes, [])
    keeper = next(n for n in nodes if n.get("label") == "Foo")
    assert keeper["source_file"] == "src/Foo+Cat.h"
