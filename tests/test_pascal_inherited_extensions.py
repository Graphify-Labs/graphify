"""Pascal inherited method calls use the same source language as the parser."""

from pathlib import Path

import pytest

from graphify.extract import extract


@pytest.mark.parametrize("base_ext, child_ext", [(".pas", ".PAS"), (".psrc", ".pas"), (".pas", ".psrc")])
def test_pascal_inherited_call_suffix(tmp_path: Path, base_ext: str, child_ext: str):
    (tmp_path / ".graphifyrc").write_text("language.psrc=.pas\n", encoding="utf-8")
    fixtures = Path(__file__).parent / "fixtures" / "pascal_cross_file"
    paths = []
    for name, ext in (("BaseGadget", base_ext), ("DerivedGadget", child_ext)):
        path = tmp_path / (name + ext)
        path.write_bytes((fixtures / (name + ".pas")).read_bytes())
        paths.append(path)

    result = extract(paths, root=tmp_path, cache_root=tmp_path / "out", parallel=False)
    labels = {node["id"]: node["label"] for node in result["nodes"]}
    calls = {
        (labels[e["source"]], labels[e["target"]])
        for e in result["edges"] if e["relation"] == "calls"
    }
    assert ("Run()", "Prepare()") in calls
