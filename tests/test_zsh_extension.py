"""`.zsh` files are recognised as shell source like `.sh`/`.bash` (#2825)."""
from pathlib import Path

from graphify.detect import CODE_EXTENSIONS, detect
from graphify.extract import _DISPATCH, collect_files, extract
from graphify.extractors.bash import extract_bash


def test_zsh_is_dispatched_to_bash_extractor(tmp_path: Path) -> None:
    assert ".zsh" in CODE_EXTENSIONS
    assert _DISPATCH[".zsh"] is extract_bash


def test_zsh_file_is_detected_collected_and_extracted(tmp_path: Path) -> None:
    source = tmp_path / "plugin.zsh"
    source.write_text(
        "#!/usr/bin/env zsh\n"
        "hello() {\n"
        "  print 'hi'\n"
        "}\n"
        "hello\n",
        encoding="utf-8",
    )

    assert source in [Path(p) for p in detect(tmp_path)["files"]["code"]]
    assert source in collect_files(tmp_path)

    result = extract([source], root=tmp_path, cache_root=tmp_path, parallel=False)
    labels = {node["label"] for node in result["nodes"]}
    assert "hello()" in labels
    calls = [edge for edge in result["edges"] if edge["relation"] == "calls"]
    assert any(edge["target"] == "plugin_hello" for edge in calls)
