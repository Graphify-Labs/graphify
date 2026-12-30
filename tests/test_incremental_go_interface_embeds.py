"""Go interface dispatch must match a full build on an incremental run.

An interface that embeds another requires the embedded methods too. The
incremental resolver context carried no `embeds` edges, so an unchanged
interface counted only its own methods and matched types a full build rejects.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest

_LLM_ENV_KEYS = (
    "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
    "MOONSHOT_API_KEY", "DEEPSEEK_API_KEY", "OLLAMA_BASE_URL",
    "AWS_PROFILE", "AWS_REGION", "AWS_DEFAULT_REGION", "AWS_ACCESS_KEY_ID",
)

_COMMANDS = {
    "update": ["update", "."],
    "extract": ["extract", ".", "--code-only", "--no-cluster"],
    "clustered": ["extract", ".", "--code-only"],
}


def _run(project: Path, command: str) -> None:
    env = {k: v for k, v in os.environ.items() if k not in _LLM_ENV_KEYS}
    env["GRAPHIFY_BACKEND"] = "none"
    result = subprocess.run(
        [sys.executable, "-m", "graphify", *_COMMANDS[command]],
        cwd=project, capture_output=True, text=True, env=env,
    )
    assert result.returncode == 0, result.stderr


def _shape(project: Path, command: str) -> tuple[set[str], set[tuple[str, str, str]]]:
    graph = json.loads((project / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    edges = {
        (edge["source"], edge["target"], edge["relation"])
        for edge in graph.get("links", graph.get("edges", []))
    }
    nodes = {node["id"] for node in graph["nodes"]}
    if command == "extract":
        # A repeated `graphify extract` keeps a sourceless stub nothing references
        # any more (#5726), here the old copy of a deleted or re-salted stub. That
        # is not what these tests are about, so such orphans are left out.
        linked = {end for source, target, _ in edges for end in (source, target)}
        nodes -= {
            node["id"] for node in graph["nodes"]
            if not node.get("source_file") and node["id"] not in linked
        }
    return nodes, edges


def _apply(root: Path, files: Mapping[str, str | None]) -> None:
    """Write ``files``; a ``None`` value deletes the file."""
    for rel, text in files.items():
        path = root.joinpath(*rel.split("/"))
        if text is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


_TREE: dict[str, str] = {
    "go.mod": "module ex\n\ngo 1.21\n",
    "iface.go": (
        "package ex\n\ntype Reader interface{ Read() }\n\n"
        "type ReadWriter interface {\n\tReader\n\tWrite()\n}\n"
    ),
    "w.go": "package ex\n\ntype OnlyWrite struct{}\n\nfunc (OnlyWrite) Write() {}\n",
    "rw.go": (
        "package ex\n\ntype Both struct{}\n\n"
        "func (Both) Read() {}\n\nfunc (Both) Write() {}\n"
    ),
}

_CASES: "dict[str, tuple[dict[str, str], dict[str, str | None]]]" = {
    # Only the signature changes. The unchanged side must still supply its signature.
    "go-change-implementer-arity": (
        _TREE,
        {"rw.go": _TREE["rw.go"].replace("Read()", "Read(int)")},
    ),
    "go-change-interface-result": (
        _TREE,
        {"iface.go": _TREE["iface.go"].replace("Read()", "Read() int")},
    ),
    "go-repair-implementer-signature": (
        {**_TREE, "rw.go": _TREE["rw.go"].replace("Read()", "Read(int)")},
        {"rw.go": _TREE["rw.go"]},
    ),
    "go-edit-implementer-file": (
        _TREE,
        {"w.go": "package ex\n\ntype OnlyWrite struct{}\n\nfunc (OnlyWrite) Write() {}\n// edited\n"},
    ),
    # The edit makes OnlyWrite satisfy ReadWriter through the embedded Reader.
    "go-implementer-gains-embedded-method": (
        _TREE,
        {"w.go": (
            "package ex\n\ntype OnlyWrite struct{}\n\n"
            "func (OnlyWrite) Read() {}\n\nfunc (OnlyWrite) Write() {}\n"
        )},
    ),
    # The edit drops the embedded method, so Both no longer satisfies ReadWriter.
    "go-implementer-loses-embedded-method": (
        _TREE,
        {"rw.go": "package ex\n\ntype Both struct{}\n\nfunc (Both) Write() {}\n"},
    ),
}


@pytest.mark.parametrize("command", sorted(_COMMANDS))
@pytest.mark.parametrize("case", sorted(_CASES))
def test_go_dispatch_matches_a_full_build(tmp_path: Path, case: str, command: str) -> None:
    before, change = _CASES[case]

    # Go ids fold in the package directory name, so both trees use one.
    incremental = tmp_path / "incremental" / "ex"
    _apply(incremental, before)
    _run(incremental, command)
    _apply(incremental, change)
    _run(incremental, command)

    full = tmp_path / "full" / "ex"
    _apply(full, {rel: text for rel, text in {**before, **change}.items() if text is not None})
    _run(full, command)

    inc_nodes, inc_edges = _shape(incremental, command)
    full_nodes, full_edges = _shape(full, command)
    assert inc_edges == full_edges, (
        f"only incremental: {sorted(inc_edges - full_edges)}; "
        f"only full build: {sorted(full_edges - inc_edges)}"
    )
    assert inc_nodes == full_nodes


@pytest.mark.parametrize("command", sorted(_COMMANDS))
@pytest.mark.parametrize("missing", ["legacy", "incomplete"])
def test_interface_edit_retires_dispatch_without_saved_shape(tmp_path, command, missing):
    # An incomplete parameter list still yields a method, but no signature.
    params = "x int,," if missing == "incomplete" else "x int"
    _apply(tmp_path, {
        "iface.go": "package ex\ntype Reader interface { Read(int) }\n",
        "impl.go": f"package ex\ntype T struct{{}}\nfunc (T) Read({params}) {{}}\n",
    })
    _run(tmp_path, command)
    _, edges = _shape(tmp_path, command)
    assert sum(rel == "dispatches_to" for _, _, rel in edges) == 1

    path = tmp_path / "graphify-out" / "graph.json"
    graph = json.loads(path.read_text(encoding="utf-8"))
    impl = next(n for n in graph["nodes"] if n["label"] == ".Read()" and n["source_file"].endswith("impl.go"))
    if missing == "legacy":
        impl.pop("_go_method_shape")
        path.write_text(json.dumps(graph), encoding="utf-8")
    assert "_go_method_shape" not in impl

    # Read still exists, but T no longer satisfies Reader. Only the interface changed.
    _apply(tmp_path, {"iface.go": "package ex\ntype Reader interface { Read(int); Close() }\n"})
    _run(tmp_path, command)
    _, edges = _shape(tmp_path, command)
    assert not any(rel == "dispatches_to" for _, _, rel in edges)


@pytest.mark.parametrize("command", sorted(_COMMANDS))
def test_type_only_edits_retire_and_restore_dispatch(tmp_path, command):
    interface = "package ex\ntype Reader interface { Read(int) int }\n"
    impl = "package ex\ntype T struct{}\nfunc (T) Read(x int) int { return x }\n"
    for files, count in [
        ({"iface.go": interface, "impl.go": impl}, 1),
        ({"iface.go": interface.replace("Read(int)", "Read(string)")}, 0),
        ({"iface.go": interface}, 1),
        ({"impl.go": impl.replace("int { return x }", 'string { return "" }')}, 0),
    ]:
        _apply(tmp_path, files)
        _run(tmp_path, command)
        _, edges = _shape(tmp_path, command)
        assert sum(rel == "dispatches_to" for _, _, rel in edges) == count


@pytest.mark.parametrize("command", sorted(_COMMANDS))
def test_sibling_alias_shadows_a_predeclared_type_across_rebuilds(tmp_path, command):
    interface = "package api\ntype Reader interface { Read(int) }\n"
    _apply(tmp_path, {
        "api/iface.go": interface,
        "impl/impl.go": "package impl\ntype T struct{}\nfunc (T) Read(string) {}\n",
    })
    for files, count in [
        ({}, 0),
        ({"api/alias.go": "package api\ntype int = string\n"}, 1),
        ({"api/iface.go": interface + "// edited\n"}, 1),
        ({"api/alias.go": "package api\ntype ID = string\n"}, 0),
    ]:
        _apply(tmp_path, files)
        _run(tmp_path, command)
        _, edges = _shape(tmp_path, command)
        assert sum(rel == "dispatches_to" for _, _, rel in edges) == count


@pytest.mark.parametrize("command", sorted(_COMMANDS))
def test_adding_a_compatible_method_can_cross_the_dispatch_cap(tmp_path, command):
    from graphify.go_dispatch import _MAX_IMPLICIT_IMPLEMENTERS

    methods = "".join(
        f"type T{i} struct{{}}\nfunc (T{i}) Read() {{}}\n" for i in range(_MAX_IMPLICIT_IMPLEMENTERS)
    )
    extra = "package ex\ntype Extra struct{}\nfunc (Extra) Read(int) {}\n"
    _apply(tmp_path, {
        "reader.go": "package ex\ntype Reader interface { Read() }\n" + methods,
        "extra.go": extra,
    })
    for source, count in [(extra, _MAX_IMPLICIT_IMPLEMENTERS), (extra.replace("Read(int)", "Read()"), 0),
                          (extra, _MAX_IMPLICIT_IMPLEMENTERS)]:
        _apply(tmp_path, {"extra.go": source})
        _run(tmp_path, command)
        _, edges = _shape(tmp_path, command)
        assert sum(rel == "dispatches_to" for _, _, rel in edges) == count
