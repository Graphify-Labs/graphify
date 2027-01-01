"""A TS/JS static-factory receiver must resolve on an incremental run too.

`const s = Svc.create(); s.go()` types `s` through what `Svc.create` returns.
That return type was read from the declaring file's per-file result
(`ts_type_table.static_returns`) only, so a changed-files run that re-extracted
`use.ts` but not `svc.ts` never saw it and dropped the `run -> Svc.go` call a
full build keeps. The class node now carries the same facts
(`_ts_static_returns`), and the incremental paths carry that node into the
resolution context the way they already carry `_ts_fields`.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from graphify.extract import extract

_COMMANDS = {
    "update": ["update", "."],
    "extract": ["extract", ".", "--code-only", "--no-cluster"],
}


def _env() -> dict[str, str]:
    # No ambient LLM credentials and no GRAPHIFY_* switch (GRAPHIFY_FORCE would
    # turn every incremental run into a full build).
    env = {
        k: v for k, v in os.environ.items()
        if not k.startswith("GRAPHIFY_") and not k.endswith("_API_KEY")
        and not k.startswith("AWS_") and k != "OLLAMA_BASE_URL"
    }
    env["GRAPHIFY_BACKEND"] = "none"
    return env


def _run(project: Path, command: str) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "graphify", *_COMMANDS[command]],
        cwd=project, capture_output=True, text=True, env=_env(),
    )
    assert result.returncode == 0, result.stderr


def _graph(project: Path) -> dict:
    return json.loads((project / "graphify-out" / "graph.json").read_text(encoding="utf-8"))


def _edges(graph: dict) -> set[tuple[str, str, str, str]]:
    return {
        (e["source"], e["target"], e["relation"], str(e.get("confidence")))
        for e in graph.get("links", graph.get("edges", []))
    }


def _write(root: Path, files: "dict[str, str]") -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


_SVC_TS = (
    "export class Svc {\n"
    "  static create(): Svc { return new Svc(); }\n"
    "  go(): number { return 1; }\n"
    "}\n"
)
_USE_TS = (
    "import { Svc } from './svc';\n\n"
    "export function run() {\n"
    "  const s = Svc.create();\n"
    "  return s.go();\n"
    "}\n"
)
_SVC_JS = "export class Svc {\n  static create() { return new Svc(); }\n  go() { return 1; }\n}\n"
_USE_JS = _USE_TS.replace("'./svc'", "'./svc.js'")

# case -> (files before, files after, the factory call a full build resolves)
_CASES: "dict[str, tuple[dict[str, str], dict[str, str], bool]]" = {
    "ts-annotated-touch-use": ({"svc.ts": _SVC_TS, "use.ts": _USE_TS},
                               {"use.ts": _USE_TS + "// edit\n"}, True),
    "ts-inferred-touch-use": ({"svc.ts": _SVC_TS.replace("create(): Svc", "create()"), "use.ts": _USE_TS},
                              {"use.ts": _USE_TS + "// edit\n"}, True),
    "js-touch-use": ({"svc.js": _SVC_JS, "use.js": _USE_JS},
                     {"use.js": _USE_JS + "// edit\n"}, True),
    "ts-add-use": ({"svc.ts": _SVC_TS}, {"use.ts": _USE_TS}, True),
    "ts-touch-svc": ({"svc.ts": _SVC_TS, "use.ts": _USE_TS},
                     {"svc.ts": _SVC_TS + "// edit\n"}, True),
    # Fail closed: once `create` no longer names one class, neither build types `s`.
    "ts-return-untyped": ({"svc.ts": _SVC_TS, "use.ts": _USE_TS},
                          {"svc.ts": _SVC_TS.replace("create(): Svc { return new Svc(); }",
                                                     "create(): any { return null; }"),
                           "use.ts": _USE_TS + "// edit\n"}, False),
}


@pytest.mark.parametrize("command", sorted(_COMMANDS))
@pytest.mark.parametrize("case", sorted(_CASES))
def test_factory_receiver_matches_a_full_build(tmp_path: Path, case: str, command: str) -> None:
    before, change, resolves = _CASES[case]

    incremental = tmp_path / "incremental"
    _write(incremental, before)
    _run(incremental, command)
    _write(incremental, change)
    _run(incremental, command)

    full = tmp_path / "full"
    _write(full, {**before, **change})
    _run(full, command)

    full_graph = _graph(full)
    ids = {n["id"] for n in full_graph["nodes"]}
    # The fixtures parse: the caller, the class and its method all exist.
    assert {"use_run", "svc_svc", "svc_svc_go"} <= ids
    factory_call = {(s, t, r) for s, t, r, _ in _edges(full_graph)} & {("use_run", "svc_svc_go", "calls")}
    assert bool(factory_call) is resolves

    inc_edges, full_edges = _edges(_graph(incremental)), _edges(full_graph)
    assert inc_edges == full_edges, (
        f"only incremental: {sorted(inc_edges - full_edges)}; "
        f"only full build: {sorted(full_edges - inc_edges)}"
    )


@pytest.mark.parametrize("command", sorted(_COMMANDS))
@pytest.mark.parametrize("suffix", ["js", "ts"])
def test_static_constructor_survives_caller_edit(tmp_path: Path, command: str, suffix: str) -> None:
    def make_targets() -> set[str]:
        return {t for s, t, r, _ in _edges(_graph(tmp_path)) if s == "use_make" and r == "calls"}

    # Only the caller changes. Both method declarations come from the saved graph.
    module = "./box.js" if suffix == "js" else "./box"
    imports = f"import {{ Box, Plain }} from '{module}';\n"
    caller = f"use.{suffix}"
    _write(tmp_path, {
        f"box.{suffix}": (
            "export class Box { static constructor() { return 42 } }\n"
            "export class Plain { constructor() {} }\n"
        ),
        caller: imports + "export function make() { return new Box() }\n",
    })
    _run(tmp_path, command)
    assert make_targets() == {"box_box"}

    _write(tmp_path, {caller: imports + "export function make() { return [new Box(), new Plain()] }\n"})
    _run(tmp_path, command)

    assert make_targets() == {"box_box", "box_plain_constructor"}


def _class_node(result: dict, label: str) -> dict:
    return next(n for n in result["nodes"] if n.get("label") == label)


def test_class_node_carries_its_static_returns(tmp_path: Path) -> None:
    (tmp_path / "svc.ts").write_text(
        _SVC_TS
        + "export class Other {\n  static make() { return new Svc(); }\n  static none() { return 1; }\n}\n"
        + "export function svc() { return 1; }\n",
        encoding="utf-8",
    )
    result = extract([tmp_path / "svc.ts"], cache_root=tmp_path, parallel=False)

    assert _class_node(result, "Svc").get("_ts_static_returns") == {"Svc": {"create": "Svc"}}
    assert _class_node(result, "Other").get("_ts_static_returns") == {"Other": {"make": "Svc"}}
    # Methods and functions are not types and carry nothing, even when their
    # label folds to a class name (`svc()` and `Svc`).
    for node in result["nodes"]:
        if node.get("label") not in ("Svc", "Other"):
            assert "_ts_static_returns" not in node, node


def test_context_class_node_types_the_factory_receiver(tmp_path: Path) -> None:
    # What an incremental run does: re-extract only use.ts, with the unchanged
    # svc.ts's nodes and edges from the stored graph as resolution context.
    _write(tmp_path, {"svc.ts": _SVC_TS, "use.ts": _USE_TS})
    full = extract([tmp_path / "svc.ts", tmp_path / "use.ts"], cache_root=tmp_path, parallel=False)
    full_call = [e for e in full["edges"]
                 if (e["source"], e["target"], e["relation"]) == ("use_run", "svc_svc_go", "calls")]
    assert len(full_call) == 1

    context_nodes = [n for n in full["nodes"] if n.get("source_file", "").endswith("svc.ts")]
    context_edges = [e for e in full["edges"] if e.get("source_file", "").endswith("svc.ts")]
    assert any(n.get("_ts_static_returns") for n in context_nodes)

    def calls(nodes: list[dict]) -> list[dict]:
        result = extract([tmp_path / "use.ts"], cache_root=tmp_path, parallel=False,
                         resolution_context_nodes=nodes, resolution_context_edges=context_edges)
        return [e for e in result["edges"]
                if (e["source"], e["target"], e["relation"]) == ("use_run", "svc_svc_go", "calls")]

    inc_call = calls(context_nodes)
    assert len(inc_call) == 1
    assert inc_call[0].get("confidence") == full_call[0].get("confidence")

    # Without the marker the context says nothing about `create`: no edge.
    stripped = [{k: v for k, v in n.items() if k != "_ts_static_returns"} for n in context_nodes]
    assert calls(stripped) == []
