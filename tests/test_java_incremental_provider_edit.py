"""Java provider edits must refresh recorded importers' call resolution."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


def _run(root: Path, output: Path, mode: str) -> tuple[list[tuple[str, str]], str]:
    project = Path(__file__).resolve().parents[1]
    env = {
        key: value for key, value in os.environ.items()
        if not any(part in key for part in ("API_KEY", "GRAPHIFY_", "OLLAMA", "AWS_", "PYTHONPATH"))
    }
    env.update(
        GRAPHIFY_BACKEND="none", GRAPHIFY_OUT=str(output / "graphify-out"),
        PYTHONPATH=str(project), PYTHONHASHSEED="0",
    )
    command = ["extract", str(root), "--code-only", "--no-cluster", "--out", str(output)]
    if mode == "update":
        command = ["update", str(root), "--no-cluster"]
    result = subprocess.run(
        [sys.executable, "-m", "graphify", *command], cwd=project, env=env,
        text=True, capture_output=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    graph = json.loads((output / "graphify-out/graph.json").read_text(encoding="utf-8"))
    nodes = {node["id"]: node for node in graph["nodes"]}
    calls = sorted(
        (nodes[edge["target"]]["source_file"], nodes[edge["target"]]["label"])
        for edge in graph.get("links", graph.get("edges", []))
        if edge.get("relation") == "calls"
        and nodes[edge["source"]].get("source_file") == "app/Use.java"
    )
    return calls, result.stdout + result.stderr


@pytest.mark.parametrize("mode", ["extract", "update"])
@pytest.mark.parametrize("dependency", ["direct", "transitive", "same-package"])
def test_static_method_hiding_matches_fresh_graph(
    tmp_path: Path, mode: str, dependency: str,
) -> None:
    root = tmp_path / "src"
    provider = "package lib;\npublic class Sub extends Base {}\n"
    owner = "Facade" if dependency == "transitive" else "Sub"
    imported = "bridge.Facade" if dependency == "transitive" else "lib.Sub"
    header = "package lib;\n" if dependency == "same-package" else f"package app;\nimport {imported};\n"
    files = {
        "lib/Base.java": "package lib;\npublic class Base { public static int leaf() { return 1; } }\n",
        "lib/Sub.java": provider,
        "app/Use.java": (
            header + f"public class Use {{ public static int run() {{ return {owner}.leaf(); }} }}\n"
        ),
    }
    if dependency == "transitive":
        files["bridge/Facade.java"] = (
            "package bridge;\nimport lib.Sub;\npublic class Facade extends Sub {}\n"
        )
    for name, source in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")

    warm = tmp_path / "warm"
    assert _run(root, warm, mode)[0] == [("lib/Base.java", ".leaf()")]
    (root / "lib/Sub.java").write_text(
        "package lib;\npublic class Sub extends Base { public static int leaf() { return 2; } }\n",
        encoding="utf-8",
    )
    incremental = _run(root, warm, mode)[0]
    fresh = _run(root, tmp_path / "cold-added", mode)[0]
    assert fresh == [("lib/Sub.java", ".leaf()")]
    assert incremental == fresh

    (root / "lib/Sub.java").write_text(provider, encoding="utf-8")
    assert _run(root, warm, mode)[0] == _run(root, tmp_path / "cold-removed", mode)[0]
    calls, log = _run(root, warm, mode)
    assert calls == [("lib/Base.java", ".leaf()")]
    assert "AST extraction on" not in log


@pytest.mark.parametrize(
    "changed, excluded, expected",
    [
        ("lib/Sub.java", False, ["app/Use.java"]),
        ("lib/Sub.java", True, []),
        ("other.py", False, []),
    ],
)
def test_provider_edit_selection_stays_with_eligible_importers(
    tmp_path: Path, changed: str, excluded: bool, expected: list[str],
) -> None:
    from graphify.watch import _incremental_partners

    names = ["lib/Sub.java", "app/Use.java", "app/Unrelated.java", "other.py"]
    paths = {name: tmp_path / name for name in names}
    for path in paths.values():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
    nodes = [{"id": name, "source_file": name, "label": name} for name in names]
    edges = [{
        "source": "app/Use.java", "target": "lib/Sub.java", "relation": "imports",
        "source_file": "app/Use.java", "_origin": "ast",
    }]

    def identity(source: str) -> str | None:
        if not source:
            return None
        path = Path(source)
        return (path if path.is_absolute() else tmp_path / path).resolve().as_posix()

    partners = _incremental_partners(
        [paths[changed]], set(), list(paths.values()), {"nodes": nodes, "edges": edges},
        identity, tmp_path, {paths["app/Use.java"]} if excluded else set(),
    )
    assert partners == [paths[name] for name in expected]


@pytest.mark.parametrize("package", ["lib", ""])
@pytest.mark.parametrize("excluded", [False, True])
def test_package_peers_use_recorded_membership(
    tmp_path: Path, package: str, excluded: bool,
) -> None:
    from graphify.watch import _incremental_partners

    names = ["lib/Sub.java", "elsewhere/Use.java", "lib/Unrelated.java"]
    paths = {name: tmp_path / name for name in names}
    for path in paths.values():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
    nodes = [
        {"id": name, "source_file": name, "label": name,
         "_java_type": {"package": "other" if name.endswith("Unrelated.java") else package}}
        for name in names
    ]

    def identity(source: str) -> str | None:
        if not source:
            return None
        path = Path(source)
        return (path if path.is_absolute() else tmp_path / path).resolve().as_posix()

    partners = _incremental_partners(
        [paths["lib/Sub.java"]], set(), list(paths.values()), {"nodes": nodes, "edges": []},
        identity, tmp_path, {paths["elsewhere/Use.java"]} if excluded else set(),
    )
    assert partners == ([] if excluded else [paths["elsewhere/Use.java"]])
