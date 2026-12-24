"""A resolver input can change imports in a file whose bytes did not change."""

import json

import pytest

from graphify import extract as extract_mod
from graphify.watch import _rebuild_code


@pytest.mark.parametrize("change", ["edit", "remove", "add"])
def test_update_refreshes_unchanged_typescript_importers(tmp_path, change):
    source = tmp_path / "main.ts"
    source.write_text('import { target } from "@app/target";\nexport function run() { return target(); }\n',
                      encoding="utf-8")
    for name in ("old", "new"):
        directory = tmp_path / name
        directory.mkdir()
        (directory / "target.ts").write_text(f'export function target() {{ return "{name}"; }}\n',
                                            encoding="utf-8")
    config = tmp_path / "tsconfig.json"

    def write_config(target):
        config.write_text(json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {
            "@app/*": [f"./{target}/*"],
        }}}), encoding="utf-8")

    graph = tmp_path / "graphify-out" / "graph.json"

    def local_imports():
        data = json.loads(graph.read_text(encoding="utf-8"))
        nodes = {node["id"]: node for node in data["nodes"]}
        return {
            nodes[link["target"]].get("source_file", "").replace("\\", "/")
            for link in data["links"]
            if link["relation"] == "imports_from"
            and nodes[link["source"]].get("source_file") == "main.ts"
        } & {"old/target.ts", "new/target.ts"}

    if change != "add":
        write_config("old")
    assert _rebuild_code(tmp_path, no_cluster=True)
    assert local_imports() == (set() if change == "add" else {"old/target.ts"})

    if change == "remove":
        config.unlink()
    else:
        write_config("new")
    assert _rebuild_code(tmp_path, incremental=True, no_cluster=True)

    assert local_imports() == (set() if change == "remove" else {"new/target.ts"})


def test_update_rechecks_importers_after_lockfile_only_change(tmp_path, monkeypatch):
    source = tmp_path / "main.ts"
    source.write_text('import "external";\nexport function run() {}\n', encoding="utf-8")
    lockfile = tmp_path / "pnpm-lock.yaml"
    lockfile.write_text("lockfileVersion: '9.0'\n", encoding="utf-8")
    assert _rebuild_code(tmp_path, no_cluster=True)

    actual_extract = extract_mod.extract
    batches = []

    def record_extract(paths, **kwargs):
        batches.append(list(paths))
        return actual_extract(paths, **kwargs)

    monkeypatch.setattr(extract_mod, "extract", record_extract)
    lockfile.write_text("lockfileVersion: '9.0'\nimporters: {}\n", encoding="utf-8")
    assert _rebuild_code(tmp_path, incremental=True, no_cluster=True)
    assert batches == [[source]]

    assert _rebuild_code(tmp_path, incremental=True, no_cluster=True)
    assert batches == [[source]]


def _record_extracted(tmp_path, monkeypatch, action):
    from pathlib import Path

    actual_extract = extract_mod.extract
    batches: list[list[Path]] = []

    def record_extract(paths, **kwargs):
        batches.append(list(paths))
        return actual_extract(paths, **kwargs)

    monkeypatch.setattr(extract_mod, "extract", record_extract)
    action()
    assert _rebuild_code(tmp_path, incremental=True, no_cluster=True)

    root = tmp_path.resolve()
    return {
        Path(p).resolve().relative_to(root).as_posix()
        for batch in batches
        for p in batch
    }


def test_update_scopes_resolution_input_change_to_enclosing_root(tmp_path, monkeypatch):
    for name in ("repo-a", "repo-b"):
        repo = tmp_path / name
        repo.mkdir()
        (repo / "package.json").write_text(json.dumps({"name": name}), encoding="utf-8")
        (repo / "package-lock.json").write_text('{"lockfileVersion": 3}\n', encoding="utf-8")
        (repo / "index.ts").write_text("export function run() {}\n", encoding="utf-8")

    assert _rebuild_code(tmp_path, no_cluster=True)

    extracted = _record_extracted(
        tmp_path,
        monkeypatch,
        lambda: (tmp_path / "repo-a" / "package.json").write_text(
            json.dumps({"name": "repo-a", "version": "1.0.0"}), encoding="utf-8"
        ),
    )
    assert "repo-a/index.ts" in extracted
    assert "repo-a/package.json" in extracted
    assert "repo-b/index.ts" not in extracted
    assert "repo-b/package.json" not in extracted


def test_update_scopes_monorepo_nested_package_to_workspace_root(tmp_path, monkeypatch):
    mono = tmp_path / "monorepo"
    (mono / "packages" / "pkg-a").mkdir(parents=True)
    (mono / "packages" / "pkg-b").mkdir(parents=True)
    (mono / "pnpm-workspace.yaml").write_text("packages:\n  - 'packages/*'\n", encoding="utf-8")
    (mono / "packages" / "pkg-a" / "package.json").write_text(
        json.dumps({"name": "pkg-a"}), encoding="utf-8"
    )
    (mono / "packages" / "pkg-b" / "index.ts").write_text(
        "export const b = 1;\n", encoding="utf-8"
    )
    other = tmp_path / "other-repo"
    other.mkdir()
    (other / "package-lock.json").write_text('{"lockfileVersion": 3}\n', encoding="utf-8")
    (other / "index.ts").write_text("export const o = 1;\n", encoding="utf-8")

    assert _rebuild_code(tmp_path, no_cluster=True)

    extracted = _record_extracted(
        tmp_path,
        monkeypatch,
        lambda: (mono / "packages" / "pkg-a" / "package.json").write_text(
            json.dumps({"name": "pkg-a", "version": "2.0.0"}), encoding="utf-8"
        ),
    )
    assert "monorepo/packages/pkg-a/package.json" in extracted
    assert "monorepo/packages/pkg-b/index.ts" in extracted
    assert "other-repo/index.ts" not in extracted


@pytest.mark.parametrize("link_key", ["extends", "references"])
def test_update_falls_back_on_cross_root_tsconfig_dep(tmp_path, monkeypatch, link_key):
    repo_a = tmp_path / "repo-a"
    repo_b = tmp_path / "repo-b"
    repo_a.mkdir()
    repo_b.mkdir()
    for repo in (repo_a, repo_b):
        (repo / "package-lock.json").write_text('{"lockfileVersion": 3}\n', encoding="utf-8")
        (repo / "index.ts").write_text("export const x = 1;\n", encoding="utf-8")
    (repo_a / "tsconfig.base.json").write_text('{"compilerOptions": {}}\n', encoding="utf-8")
    cfg = (
        {"extends": "../repo-a/tsconfig.base.json"}
        if link_key == "extends"
        else {"references": [{"path": "../repo-a/tsconfig.base.json"}]}
    )
    (repo_b / "tsconfig.json").write_text(json.dumps(cfg), encoding="utf-8")

    assert _rebuild_code(tmp_path, no_cluster=True)

    extracted = _record_extracted(
        tmp_path,
        monkeypatch,
        lambda: (repo_a / "tsconfig.base.json").write_text(
            '{"compilerOptions": {"baseUrl": "."}}\n', encoding="utf-8"
        ),
    )
    assert "repo-a/index.ts" in extracted
    assert "repo-b/index.ts" in extracted


def test_update_falls_back_when_no_enclosing_root_marker(tmp_path, monkeypatch):
    for name in ("repo-a", "repo-b"):
        repo = tmp_path / name
        repo.mkdir()
        (repo / "package.json").write_text(json.dumps({"name": name}), encoding="utf-8")
        (repo / "index.ts").write_text("export const x = 1;\n", encoding="utf-8")

    assert _rebuild_code(tmp_path, no_cluster=True)

    extracted = _record_extracted(
        tmp_path,
        monkeypatch,
        lambda: (tmp_path / "repo-a" / "package.json").write_text(
            json.dumps({"name": "repo-a", "version": "1.0.0"}), encoding="utf-8"
        ),
    )
    assert "repo-a/index.ts" in extracted
    assert "repo-b/index.ts" in extracted


def test_update_scoped_resolution_keeps_unrelated_non_js_edits(tmp_path, monkeypatch):
    for name in ("repo-a", "repo-b"):
        repo = tmp_path / name
        repo.mkdir()
        (repo / "package.json").write_text(json.dumps({"name": name}), encoding="utf-8")
        (repo / "package-lock.json").write_text('{"lockfileVersion": 3}\n', encoding="utf-8")
        (repo / "index.ts").write_text("export function run() {}\n", encoding="utf-8")
    helper = tmp_path / "repo-b" / "helper.py"
    helper.write_text("def greet():\n    return 1\n", encoding="utf-8")

    assert _rebuild_code(tmp_path, no_cluster=True)

    def edit_both():
        (tmp_path / "repo-a" / "package.json").write_text(
            json.dumps({"name": "repo-a", "version": "1.0.0"}), encoding="utf-8"
        )
        helper.write_text("def greet():\n    return 2\n", encoding="utf-8")

    extracted = _record_extracted(tmp_path, monkeypatch, edit_both)
    assert "repo-a/package.json" in extracted
    assert "repo-a/index.ts" in extracted
    assert "repo-b/helper.py" in extracted
    assert "repo-b/index.ts" not in extracted
