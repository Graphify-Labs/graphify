"""Rust module-path rewiring must cost per distinct file, not per graph node.

`_rewire_unique_stub_nodes` follows `use crate::a::b`, `super::`, `self::` and
workspace-crate paths to the module file they name. Each lookup used to scan
every node and resolve its path, so a large crate paid nodes x use edges
filesystem calls. The lookups now share indexes built once per pass.
"""
from __future__ import annotations

from pathlib import Path

import graphify.extract as extract_module
from graphify.extract import extract


def _manifest(name: str) -> str:
    return f'[package]\nname = "{name}"\nversion = "0.1.0"\nedition = "2021"\n'


def _write_workspace(root: Path, filler_functions: int, importers: int) -> list[Path]:
    filler = "".join(f"pub fn filler_{index}() {{}}\n" for index in range(filler_functions))
    files = {
        "app/Cargo.toml": _manifest("app"),
        "app/src/lib.rs": "pub mod net;\npub mod store;\npub mod filler;\n",
        "app/src/filler.rs": filler,
        "app/src/net/mod.rs": "pub mod http;\npub mod tls;\n",
        "app/src/net/tls.rs": "use super::http::{self};\n",
        "app/src/net/http.rs": (
            "use crate::store::cache::{self};\nuse super::{self};\npub struct Client;\n"
        ),
        "app/src/store.rs": "pub mod cache;\nuse self::cache::{self};\npub struct Store;\n",
        "app/src/store/cache.rs": "pub struct Cache;\n",
        "app/src/main.rs": "use app::net::http::{self};\nuse util::fmt::{self};\nfn main() {}\n",
        "util/Cargo.toml": _manifest("util"),
        "util/src/lib.rs": "pub mod fmt;\n",
        "util/src/fmt.rs": "pub struct Formatter;\n",
        "loose/src/lib.rs": "pub mod dev;\n",
        "loose/src/dev.rs": "pub struct Runner;\n",
        "loose/src/bin/b.rs": (
            "use crate::dev::{self};\nuse loose::dev::{self};\nuse crate::{self};\n"
        ),
    }
    for index in range(importers):
        files[f"app/src/users/user_{index}.rs"] = "use crate::store::cache::{self};\n"
    for relative, body in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return sorted(root / relative for relative in files if relative.endswith(".rs"))


def _module_import_targets(result: dict) -> dict[tuple[str, str], str]:
    """(importing file, source line) -> target label, for every `imports_from` edge."""
    labels = {node["id"]: node.get("label", "") for node in result["nodes"]}
    files = {
        node["id"]: node["source_file"]
        for node in result["nodes"]
        if node.get("source_file") and node.get("label") == Path(node["source_file"]).name
    }
    return {
        (Path(files[edge["source"]]).as_posix(), str(edge.get("source_location"))):
            labels.get(edge["target"], edge["target"])
        for edge in result["edges"]
        if edge.get("relation") == "imports_from" and edge["source"] in files
    }


class _CountingList(list):
    """A node list that counts full passes over itself."""

    passes = 0

    def __iter__(self):
        type(self).passes += 1
        return super().__iter__()


def _run(root: Path, filler_functions: int, importers: int, monkeypatch):
    """Extract the workspace; count resolve() calls and node-list passes in the rewire."""
    paths = _write_workspace(root, filler_functions, importers)
    calls = {"resolve": 0, "node_passes": 0}
    active = {"on": False}
    original_resolve = Path.resolve
    original_rewire = extract_module._rewire_unique_stub_nodes

    def counting_resolve(self, *args, **kwargs):
        if active["on"]:
            calls["resolve"] += 1
        return original_resolve(self, *args, **kwargs)

    def tracked_rewire(nodes, *args, **kwargs):
        counted = _CountingList(nodes)
        _CountingList.passes = 0
        active["on"] = True
        try:
            return original_rewire(counted, *args, **kwargs)
        finally:
            active["on"] = False
            calls["node_passes"] += _CountingList.passes
            nodes[:] = list.__iter__(counted)  # the pass prunes nodes in place

    with monkeypatch.context() as patch:
        patch.setattr(Path, "resolve", counting_resolve)
        patch.setattr(extract_module, "_rewire_unique_stub_nodes", tracked_rewire)
        result = extract(paths, root=root, cache_root=root / "graphify-out", parallel=False)
    return result, calls["resolve"], calls["node_passes"]


def test_rust_module_lookup_resolves_scale_with_files_not_nodes(
    tmp_path: Path, monkeypatch,
) -> None:
    # One project root, so only filler.rs changes between the two extractions.
    small, small_resolves, _ = _run(tmp_path, 5, 0, monkeypatch)
    large, large_resolves, _ = _run(tmp_path, 400, 0, monkeypatch)

    assert len(large["nodes"]) > len(small["nodes"]) + 300
    # Same files and `use` edges: extra nodes in one file add no resolve() work.
    assert large_resolves == small_resolves

    targets = _module_import_targets(large)
    assert targets == _module_import_targets(small)
    assert targets == {
        ("app/src/net/http.rs", "L1"): "cache.rs",
        ("app/src/net/http.rs", "L2"): "mod.rs",
        ("app/src/net/tls.rs", "L1"): "http.rs",
        ("app/src/store.rs", "L2"): "cache.rs",
        ("app/src/main.rs", "L1"): "http.rs",
        ("app/src/main.rs", "L2"): "fmt.rs",
        ("loose/src/bin/b.rs", "L1"): "dev.rs",
        ("loose/src/bin/b.rs", "L2"): "dev.rs",
        ("loose/src/bin/b.rs", "L3"): "lib.rs",
    }


def test_rust_module_lookups_do_not_rescan_nodes_per_use_edge(
    tmp_path: Path, monkeypatch,
) -> None:
    few, _, few_passes = _run(tmp_path, 5, 1, monkeypatch)
    many, _, many_passes = _run(tmp_path, 5, 40, monkeypatch)

    # Each extra `use crate::store::cache::{self}` is one more module lookup; the
    # node list is still walked a fixed number of times per pass.
    assert many_passes == few_passes

    targets = _module_import_targets(many)
    assert targets[("app/src/users/user_0.rs", "L1")] == "cache.rs"
    assert targets[("app/src/users/user_39.rs", "L1")] == "cache.rs"
    assert _module_import_targets(few)[("app/src/users/user_0.rs", "L1")] == "cache.rs"
