"""A definition in an unchanged file must survive a same-id stub on an incremental run.

`v1.Node` in an edited file mints a sourceless stub whose id, `v1_node`, is also
the id of `Node` declared in the unchanged `v1/types.go`. A full build keeps the
definition. The incremental merge let the fresh stub replace it, so the type
lost its source file and its own edges pointed at a placeholder. The stub also hid
the definition from the resolvers, so a call through a field of that type was lost.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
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
}


def _run(project: Path, command: str) -> None:
    env = {k: v for k, v in os.environ.items() if k not in _LLM_ENV_KEYS}
    env["GRAPHIFY_BACKEND"] = "none"
    result = subprocess.run(
        [sys.executable, "-m", "graphify", *_COMMANDS[command]],
        cwd=project, capture_output=True, text=True, env=env,
    )
    assert result.returncode == 0, result.stderr


def _shape(project: Path, command: str) -> tuple[set[tuple[str, str]], set[tuple[str, str, str]]]:
    graph = json.loads((project / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    edges = {
        (edge["source"], edge["target"], edge["relation"])
        for edge in graph.get("links", graph.get("edges", []))
    }
    # The id survives either way; what is lost is the source file.
    nodes = {(node["id"], node.get("source_file") or "") for node in graph["nodes"]}
    if command == "extract":
        # A repeated `graphify extract` keeps a sourceless stub nothing references
        # any more (#5726), here the old copy of a deleted or re-salted stub. That
        # is not what these tests are about, so such orphans are left out.
        linked = {end for source, target, _ in edges for end in (source, target)}
        nodes -= {
            (node["id"], "") for node in graph["nodes"]
            if not node.get("source_file") and node["id"] not in linked
        }
    return nodes, edges


def _apply(root: Path, files: "dict[str, str | None]") -> None:
    """Write ``files``; a ``None`` value deletes the file."""
    for rel, text in files.items():
        path = root.joinpath(*rel.split("/"))
        if text is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


_KUBELET = (
    'package kubelet\n\nimport "ex/v1"\n\n'
    "type Kubelet struct{ node *v1.Node }\n"
)

_CALLER = (
    'package kubelet\n\nimport "ex/alloc"\n\n'
    "type Kubelet struct {\n\tmgr alloc.Manager\n}\n\n"
    "func (kl *Kubelet) Run() int {\n\treturn kl.mgr.Get()\n}\n"
)

_SECRET = 'package kubelet\n\nimport "ex/secret"\n\ntype Kubelet struct{ m secret.Manager }\n'
_EVENT_GEN = "package core\n\nfunc (e *Event) Reset() {}\n"
_GEN = "package v1\n\nfunc (m *Time) Reset() {}\n"
_APP = 'package app\n\nimport "ex/v1"\n\ntype A struct{ t v1.Time }\n'

_CASES: "dict[str, tuple[dict[str, str], dict[str, str | None]]]" = {
    "go-edit-referencing-file": (
        {
            "go.mod": "module ex\n\ngo 1.21\n",
            "v1/types.go": "package v1\n\ntype Node struct{ Name string }\n",
            "kubelet/kubelet.go": _KUBELET,
        },
        {"kubelet/kubelet.go": _KUBELET + "// edited\n"},
    ),
    # The stub also hid the definition from the member-call resolver, so the
    # call through the typed field was lost.
    "go-member-call-through-field": (
        {
            "go.mod": "module ex\n\ngo 1.21\n",
            "alloc/types.go": "package alloc\n\ntype Manager interface {\n\tGet() int\n}\n",
            "kubelet/kubelet.go": _CALLER,
        },
        {"kubelet/kubelet.go": _CALLER + "// edited\n"},
    ),
    # gen.go only declares a method on Time, so it mints Time's id too. A full
    # build folds that copy into clock.go's declaration; re-extracting gen.go
    # alone must do the same, or the reference from app.go is left ambiguous.
    # Hidden from the stub rewire, `secret.Manager` was matched to the struct
    # `secretManager` instead, whose name folds to the same letters.
    "go-stub-rewire-sees-the-definition": (
        {
            "go.mod": "module ex\n\ngo 1.21\n",
            "secret/types.go": (
                "package secret\n\ntype Manager interface{ Get() }\n\n"
                "type secretManager struct{}\n\nfunc (secretManager) Get() {}\n"
            ),
            "kubelet/kubelet.go": _SECRET,
        },
        {"kubelet/kubelet.go": _SECRET + "// edited\n"},
    ),
    # Same, with the declaration salted: y/core also declares `Event`.
    "go-method-file-salted-declaration": (
        {
            "go.mod": "module ex\n\ngo 1.21\n",
            "x/core/types.go": "package core\n\ntype Event struct{ s int }\n",
            "x/core/gen.go": _EVENT_GEN,
            "y/core/event.go": "package core\n\ntype Event struct{}\n",
        },
        {"x/core/gen.go": _EVENT_GEN + "// edited\n"},
    ),
    "go-method-file-without-declaring-file": (
        {
            "go.mod": "module ex\n\ngo 1.21\n",
            "v1/clock.go": "package v1\n\ntype Time struct{ s int }\n",
            "v1/gen.go": _GEN,
            "app/app.go": _APP,
        },
        {"v1/gen.go": _GEN + "// edited\n", "app/app.go": _APP + "// edited\n"},
    ),
}


@pytest.mark.parametrize("command", sorted(_COMMANDS))
@pytest.mark.parametrize("case", sorted(_CASES))
def test_definition_survives_a_same_id_stub(tmp_path: Path, case: str, command: str) -> None:
    before, change = _CASES[case]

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
    assert inc_nodes == full_nodes, (
        f"only incremental: {sorted(inc_nodes - full_nodes)}; "
        f"only full build: {sorted(full_nodes - inc_nodes)}"
    )
