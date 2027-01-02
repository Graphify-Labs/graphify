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


def test_zsh_script_invocation_emits_entry_call(tmp_path: Path) -> None:
    helper = tmp_path / "helper.zsh"
    helper.write_text("#!/usr/bin/env zsh\nhelper() { echo hi; }\n", encoding="utf-8")
    main = tmp_path / "main.zsh"
    main.write_text(
        "#!/usr/bin/env zsh\n"
        "zsh ./helper.zsh\n"
        "./helper.zsh\n"
        '"$SCRIPT_DIR/helper.zsh"\n'
        "./missing.zsh\n",
        encoding="utf-8",
    )

    result = extract([helper, main], root=tmp_path, cache_root=tmp_path / "cache", parallel=False)
    node_ids = {node["id"] for node in result["nodes"]}
    invocations = {
        (edge["source"], edge["target"], edge.get("source_location"))
        for edge in result["edges"]
        if edge["relation"] == "calls" and edge.get("context") == "script_invocation"
    }
    assert invocations == {
        ("main_zsh__entry", "helper_zsh__entry", "L2"),
        ("main_zsh__entry", "helper_zsh__entry", "L3"),
        ("main_zsh__entry", "helper_zsh__entry", "L4"),
    }
    assert "helper_zsh__entry" in node_ids


def test_interpreter_variable_invoking_zsh_targets_entry_node(tmp_path: Path) -> None:
    helper = tmp_path / "helper.zsh"
    helper.write_text("#!/usr/bin/env zsh\nhelper() { echo hi; }\n", encoding="utf-8")
    main = tmp_path / "main.zsh"
    main.write_text("#!/usr/bin/env zsh\n$RUNNER ./helper.zsh\n", encoding="utf-8")

    result = extract([helper, main], root=tmp_path, cache_root=tmp_path / "cache", parallel=False)
    node_ids = {node["id"] for node in result["nodes"]}
    invocations = [
        (edge["source"], edge["relation"], edge["target"], edge.get("source_location"))
        for edge in result["edges"]
        if edge.get("context") == "script_invocation"
    ]
    assert invocations == [("main_zsh__entry", "invokes", "helper_zsh__entry", "L2")]
    assert "helper_zsh__entry" in node_ids


def test_bash_script_invocation_emits_entry_call(tmp_path: Path) -> None:
    helper = tmp_path / "helper.bash"
    helper.write_text("#!/usr/bin/env bash\nhelper() { echo hi; }\n", encoding="utf-8")
    main = tmp_path / "main.bash"
    main.write_text("#!/usr/bin/env bash\nbash ./helper.bash\n", encoding="utf-8")

    result = extract([helper, main], root=tmp_path, cache_root=tmp_path / "cache", parallel=False)
    node_ids = {node["id"] for node in result["nodes"]}
    invocations = [
        (edge["source"], edge["target"], edge.get("source_location"))
        for edge in result["edges"]
        if edge["relation"] == "calls" and edge.get("context") == "script_invocation"
    ]
    assert invocations == [("main_bash__entry", "helper_bash__entry", "L2")]
    assert "helper_bash__entry" in node_ids


def test_extensionless_zsh_shebang_script_invocation(tmp_path: Path) -> None:
    tool = tmp_path / "tool"
    tool.write_text("#!/usr/bin/env zsh\necho ok\n", encoding="utf-8")
    py_tool = tmp_path / "py_tool"
    py_tool.write_text("#!/usr/bin/env python3\nprint('ok')\n", encoding="utf-8")
    main = tmp_path / "main.zsh"
    main.write_text("#!/usr/bin/env zsh\n./tool\n./py_tool\n", encoding="utf-8")

    result = extract([tool, py_tool, main], root=tmp_path, cache_root=tmp_path / "cache", parallel=False)
    node_ids = {node["id"] for node in result["nodes"]}
    invocations = [
        (edge["source"], edge["target"], edge.get("source_location"))
        for edge in result["edges"]
        if edge["relation"] == "calls" and edge.get("context") == "script_invocation"
    ]
    assert invocations == [("main_zsh__entry", "tool__entry", "L2")]
    assert "tool__entry" in node_ids
