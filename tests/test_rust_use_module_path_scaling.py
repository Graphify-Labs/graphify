"""#5710: resolving a Rust `use` module path must not rescan every node per edge."""
import copy
import os
import posixpath
from pathlib import Path

import pytest

import graphify.extract as ex

pytest.importorskip("tree_sitter_rust")


class _CountingList(list):
    """A node list that counts full passes over it."""

    def __init__(self, *args):
        super().__init__(*args)
        self.passes = 0

    def __iter__(self):
        self.passes += 1
        return super().__iter__()


def _crate(tmp_path: Path, k: int, use_line: str) -> Path:
    root = tmp_path / f"k{k}"
    (root / "src").mkdir(parents=True)
    (root / "Cargo.toml").write_text('[package]\nname = "u"\nversion = "0.1.0"\n')
    mods = ["b"] + [f"f{i}" for i in range(k)]
    (root / "src/lib.rs").write_text("".join(f"pub mod {m};\n" for m in mods))
    (root / "src/b.rs").write_text("pub struct B;\n")
    # Every filler module carries the use line, so use edges grow with k.
    for i in range(k):
        (root / f"src/f{i}.rs").write_text(f"{use_line}\npub struct F{i};\n")
    return root


def _rewire_inputs(root: Path, monkeypatch) -> tuple[list, list, Path]:
    captured: dict = {}
    real = ex._rewire_unique_stub_nodes

    def spy(nodes, edges, root=None, *args, **kwargs):
        captured.update(nodes=copy.deepcopy(nodes), edges=copy.deepcopy(edges), root=root)
        return real(nodes, edges, root, *args, **kwargs)

    monkeypatch.setattr(ex, "_rewire_unique_stub_nodes", spy)
    ex.extract(sorted(root.rglob("*.rs")), root=root, parallel=False)
    monkeypatch.setattr(ex, "_rewire_unique_stub_nodes", real)
    return captured["nodes"], captured["edges"], captured["root"]


@pytest.mark.parametrize("use_line", [
    "use crate::b;",
    "use super::b;",
    "use crate::b::{self};",
    "use super::{self as up};",
])
def test_node_passes_do_not_grow_with_use_edges(tmp_path, monkeypatch, use_line):
    passes = []
    for k in (5, 40):
        nodes, edges, root = _rewire_inputs(_crate(tmp_path, k, use_line), monkeypatch)
        counted = _CountingList(nodes)
        ex._rewire_unique_stub_nodes(counted, edges, root=root)
        passes.append(counted.passes)
    assert passes[0] == passes[1], f"node passes grew with use edges: {passes}"


def test_super_self_resolves_each_path_a_bounded_number_of_times(tmp_path, monkeypatch):
    nodes, edges, root = _rewire_inputs(
        _crate(tmp_path, 40, "use super::{self as up};"), monkeypatch)
    calls = 0
    real = posixpath.realpath

    def counting(path, *args, **kwargs):
        nonlocal calls
        calls += 1
        return real(path, *args, **kwargs)

    monkeypatch.setattr(posixpath, "realpath", counting)
    monkeypatch.setattr(os.path, "realpath", counting)
    ex._rewire_unique_stub_nodes(nodes, edges, root=root)
    # Each node's path resolved about once, plus a constant per edge.
    use_edges = sum(1 for e in edges if e.get("_rust_use_module_path"))
    assert calls <= len(nodes) + 4 * use_edges + 10, (calls, len(nodes), use_edges)


def test_module_path_targets_unchanged(tmp_path):
    """Pin #5398 behaviour so an index refactor cannot change resolutions."""
    root = tmp_path / "pin"
    (root / "src").mkdir(parents=True)
    (root / "Cargo.toml").write_text('[package]\nname = "pin"\nversion = "0.1.0"\n')
    (root / "src/lib.rs").write_text("pub mod a;\npub mod b;\n")
    (root / "src/b.rs").write_text("pub struct B;\n")
    (root / "src/a.rs").write_text(
        "use crate::b;\nuse super::b as bb;\nuse crate::b::{self};\npub struct A;\n")
    g = ex.extract(sorted(root.rglob("*.rs")), root=root, parallel=False)
    by_id = {n["id"]: n for n in g["nodes"]}
    targets = {
        by_id[e["target"]]["label"]
        for e in g["edges"]
        if e.get("relation") == "imports_from"
        and str(e.get("source_file", "")).endswith("a.rs")
        and e["target"] in by_id
    }
    assert "b.rs" in targets, targets


def _distinct_crate(tmp_path: Path, k: int, use_template: str) -> Path:
    """k sibling modules; module i imports module i+1, so no two use lines share a target."""
    root = tmp_path / f"distinct{k}"
    (root / "src").mkdir(parents=True)
    (root / "Cargo.toml").write_text('[package]\nname = "d"\nversion = "0.1.0"\n')
    (root / "src/lib.rs").write_text("".join(f"pub mod m{i};\n" for i in range(k)))
    for i in range(k):
        use_line = use_template.format(target=f"m{(i + 1) % k}")
        (root / f"src/m{i}.rs").write_text(f"{use_line}\npub struct S{i};\n")
    return root


@pytest.mark.parametrize("use_template", [
    "use crate::{target};",
    "use super::{target};",
    "use crate::{target}::{{self}};",
])
def test_node_passes_do_not_grow_with_distinct_module_targets(
    tmp_path, monkeypatch, use_template,
):
    """A per-key memo still scans once per distinct module; only an index stays flat."""
    passes = []
    for k in (5, 40):
        nodes, edges, root = _rewire_inputs(
            _distinct_crate(tmp_path, k, use_template), monkeypatch)
        counted = _CountingList(nodes)
        ex._rewire_unique_stub_nodes(counted, edges, root=root)
        passes.append(counted.passes)
    assert passes[0] == passes[1], f"node passes grew with distinct targets: {passes}"


@pytest.mark.parametrize("use_line", [
    "use crate::b;",
    "use super::b;",
    "use crate::b::{self};",
])
def test_repeated_module_target_is_resolved_once(tmp_path, monkeypatch, use_line):
    """Every file importing the same module must not walk the filesystem for it again."""
    counts = []
    for k in (5, 40):
        nodes, edges, root = _rewire_inputs(_crate(tmp_path, k, use_line), monkeypatch)
        calls = 0
        real = posixpath.realpath

        def counting(path, *args, **kwargs):
            nonlocal calls
            calls += 1
            return real(path, *args, **kwargs)

        monkeypatch.setattr(posixpath, "realpath", counting)
        monkeypatch.setattr(os.path, "realpath", counting)
        ex._rewire_unique_stub_nodes(nodes, edges, root=root)
        monkeypatch.undo()
        use_edges = sum(1 for e in edges if e.get("_rust_use_module_path"))
        counts.append((use_edges, calls))
    (few_edges, few_calls), (many_edges, many_calls) = counts
    # Each new importing file adds its own path; the shared target adds nothing.
    assert many_calls - few_calls <= 1.5 * (many_edges - few_edges), counts
