"""Rust associated function dispatch respects configured source extensions."""

from pathlib import Path

import pytest

from graphify.extract import extract


@pytest.mark.parametrize("caller_ext, impl_ext", [(".rsrc", ".rs"), (".rs", ".rsrc"), (".rsrc", ".rsrc")])
def test_remapped_rust_associated_calls(tmp_path: Path, caller_ext: str, impl_ext: str):
    (tmp_path / ".graphifyrc").write_text("language.rsrc=.rs\n", encoding="utf-8")
    src = tmp_path / "src"
    src.mkdir()
    caller = src / ("lib" + caller_ext)
    caller.write_text(
        "pub mod util;\n"
        "use crate::util::Boxed;\n"
        "pub fn call_qual() { crate::util::Boxed::make(); }\n"
        "pub fn call_bare() { Boxed::make(); }\n",
        encoding="utf-8",
    )
    impl = src / ("util" + impl_ext)
    impl.write_text(
        "pub struct Boxed;\nimpl Boxed {\n    pub fn make() -> Self { Boxed }\n}\n",
        encoding="utf-8",
    )
    result = extract([caller, impl], root=tmp_path, cache_root=tmp_path / "out", parallel=False)
    nodes = {n["id"]: n for n in result["nodes"]}
    methods = [
        edge["target"] for edge in result["edges"]
        if edge["relation"] == "method"
        and nodes[edge["source"]]["label"] == "Boxed"
        and nodes[edge["target"]]["label"] == ".make()"
        and Path(nodes[edge["target"]]["source_file"]).name == impl.name
    ]
    assert len(methods) == 1
    calls = {
        (nodes[e["source"]]["label"], e["target"])
        for e in result["edges"] if e["relation"] == "calls"
    }
    assert ("call_qual()", methods[0]) in calls
    assert ("call_bare()", methods[0]) in calls
