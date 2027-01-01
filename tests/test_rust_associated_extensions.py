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
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    calls = {
        (labels[e["source"]], labels[e["target"]])
        for e in result["edges"] if e["relation"] == "calls"
    }
    assert ("call_qual()", ".make()") in calls
    assert ("call_bare()", ".make()") in calls
