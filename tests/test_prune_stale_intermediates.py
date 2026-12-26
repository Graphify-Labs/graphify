"""Regression tests for pruning stale skill-workflow intermediates on CLI update (#2330)."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from graphify.watch import (
    _is_foreign_abs_path,
    _norm_abs_for_root_check,
    _prune_stale_intermediates,
    _rebuild_code,
)


def _make_repo(tmp_path: Path, name: str = "repo") -> Path:
    repo = tmp_path / name
    repo.mkdir()
    (repo / "app.py").write_text("def hello():\n    return 1\n", encoding="utf-8")
    return repo


def test_rebuild_prunes_stale_intermediates_from_moved_repo(tmp_path: Path, capsys) -> None:
    repo = _make_repo(tmp_path, "new_repo")
    out = repo / "graphify-out"
    out.mkdir()

    old_root = tmp_path / "old_location" / "repo"
    (out / ".graphify_detect.json").write_text(
        json.dumps({"files": {"code": [str(old_root / "app.py")]}, "total_files": 1}),
        encoding="utf-8",
    )
    (out / ".graphify_incremental.json").write_text(
        json.dumps({"new_files": {"code": [str(old_root / "app.py")]}, "deleted_files": []}),
        encoding="utf-8",
    )
    (out / ".graphify_ast.json").write_text(
        json.dumps({"nodes": [{"id": "app", "label": "app.py", "source_file": str(old_root / "app.py")}], "edges": []}),
        encoding="utf-8",
    )
    (out / ".graphify_chunk_0.json").write_text(
        json.dumps({"nodes": [{"id": "n1", "source_file": str(old_root / "doc.md")}], "edges": []}),
        encoding="utf-8",
    )
    (out / ".graphify_uncached.txt").write_text(
        f"{old_root / 'docs' / 'guide.md'}\n",
        encoding="utf-8",
    )
    # Persistent community labels file must stay untouched.
    labels_file = out / ".graphify_labels.json"
    labels_file.write_text(json.dumps({"0": "Core"}), encoding="utf-8")

    assert _rebuild_code(repo) is True
    captured = capsys.readouterr().out

    for name in (
        ".graphify_detect.json",
        ".graphify_incremental.json",
        ".graphify_ast.json",
        ".graphify_chunk_0.json",
        ".graphify_uncached.txt",
    ):
        assert not (out / name).exists(), f"stale {name} should have been pruned"

    assert "Pruned 5 stale intermediate file(s)" in captured
    assert (out / "graph.json").is_file()
    assert json.loads(labels_file.read_text(encoding="utf-8")) == {"0": "Core"}


def test_rebuild_prunes_stale_intermediates_even_on_unchanged_fast_path(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path, "moved_repo")
    assert _rebuild_code(repo) is True

    out = repo / "graphify-out"
    stale = out / ".graphify_detect.json"
    stale.write_text(
        json.dumps({"files": {"code": [str(tmp_path / "other" / "checkout" / "app.py")]}}),
        encoding="utf-8",
    )

    # Second run hits the unchanged build-state fast path, yet still prunes stale scratch files.
    assert _rebuild_code(repo) is True
    assert not stale.exists()


def test_in_root_and_relative_intermediates_are_preserved(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path, "current_repo")
    out = repo / "graphify-out"
    out.mkdir()

    rel_detect = out / ".graphify_detect.json"
    rel_detect.write_text(
        json.dumps({"files": {"code": ["app.py"]}, "total_files": 1}),
        encoding="utf-8",
    )
    in_root_uncached = out / ".graphify_uncached.txt"
    in_root_uncached.write_text(f"{(repo / 'app.py').resolve()}\n", encoding="utf-8")

    # Non-path field starting with '/' must not trigger false pruning.
    ast_with_route_label = out / ".graphify_ast.json"
    ast_with_route_label.write_text(
        json.dumps({
            "nodes": [{"id": "route", "label": "/api/v1/users", "source_file": "app.py"}],
            "edges": [],
        }),
        encoding="utf-8",
    )

    pruned = _prune_stale_intermediates(out, repo.resolve(), watch_path=repo)
    assert pruned == []
    assert rel_detect.exists()
    assert in_root_uncached.exists()
    assert ast_with_route_label.exists()


def test_prefix_boundary_and_windows_cross_platform_matching() -> None:
    posix_roots = (_norm_abs_for_root_check("/tmp/repo"),)
    assert not _is_foreign_abs_path("/tmp/repo/src/a.py", posix_roots)
    assert not _is_foreign_abs_path("src/a.py", posix_roots)
    assert _is_foreign_abs_path("/tmp/repo_old/src/a.py", posix_roots)
    assert _is_foreign_abs_path("C:\\repo\\src\\a.py", posix_roots)

    win_roots = (_norm_abs_for_root_check("C:\\Users\\dev\\repo"),)
    assert not _is_foreign_abs_path("c:/Users/dev/repo/src/a.py", win_roots)
    assert _is_foreign_abs_path("C:\\Users\\dev\\repo_old\\src\\a.py", win_roots)
    assert _is_foreign_abs_path("D:\\Users\\dev\\repo\\src\\a.py", win_roots)
    assert _is_foreign_abs_path("/home/ci/repo/src/a.py", win_roots)


def test_symlink_intermediate_is_not_followed_or_removed(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path, "sym_repo")
    out = repo / "graphify-out"
    out.mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"files": {"code": ["/old/repo/app.py"]}}), encoding="utf-8")
    link = out / ".graphify_detect.json"
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this platform")

    pruned = _prune_stale_intermediates(out, repo.resolve(), watch_path=repo)
    assert pruned == []
    assert link.is_symlink()
    assert outside.exists()


def test_prune_skips_scratch_file_with_invalid_utf8(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    out = repo / "graphify-out"
    out.mkdir()
    bad = out / ".graphify_detect.json"
    bad.write_bytes(b'{"files": {"code": ["/old/\xff\xfe/app.py"]}}')

    assert _prune_stale_intermediates(out, repo) == []
    assert bad.exists()


def test_prune_skips_deeply_nested_scratch_file(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    out = repo / "graphify-out"
    out.mkdir()
    deep = out / ".graphify_detect.json"
    deep.write_text('{"files": ' + "[" * 100_000 + "]" * 100_000 + "}", encoding="utf-8")

    assert _prune_stale_intermediates(out, repo) == []
    assert deep.exists()


def test_prune_ignores_non_path_note_inside_path_field(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    out = repo / "graphify-out"
    out.mkdir()
    note = out / ".graphify_detect.json"
    note.write_text(
        json.dumps({"files": {"code": [str(repo / "app.py")], "note": "/usr/share/doc"}}),
        encoding="utf-8",
    )

    assert _prune_stale_intermediates(out, repo) == []
    assert note.exists()


def test_prune_removes_stale_bare_transcript_list(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    out = repo / "graphify-out"
    out.mkdir()
    stale = out / ".graphify_transcripts.json"
    stale.write_text(json.dumps([str(tmp_path / "old_location" / "repo" / "talk.txt")]), encoding="utf-8")
    fresh = out / ".graphify_detect.json"
    fresh.write_text(json.dumps({"files": {"code": [str(repo / "app.py")]}}), encoding="utf-8")

    assert _prune_stale_intermediates(out, repo) == [".graphify_transcripts.json"]
    assert not stale.exists()
    assert fresh.exists()


def test_prune_preserves_existing_out_of_root_transcript_path(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    out = repo / "graphify-out"
    out.mkdir()
    external_dir = tmp_path / "external_transcripts"
    external_dir.mkdir()
    live_transcript = external_dir / "talk.txt"
    live_transcript.write_text("transcript body\n", encoding="utf-8")

    sidecar = out / ".graphify_transcripts.json"
    sidecar.write_text(json.dumps([str(live_transcript)]), encoding="utf-8")

    assert _prune_stale_intermediates(out, repo.resolve(), watch_path=repo) == []
    assert sidecar.exists()


def test_prune_preserves_existing_out_of_root_path_and_prunes_missing(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    out = repo / "graphify-out"
    out.mkdir()
    external_file = tmp_path / "shared_doc.md"
    external_file.write_text("# Shared\n", encoding="utf-8")

    live = out / ".graphify_detect.json"
    live.write_text(
        json.dumps({"files": {"document": [str(external_file)]}}),
        encoding="utf-8",
    )
    stale = out / ".graphify_ast.json"
    stale.write_text(
        json.dumps({"nodes": [{"id": "n1", "source_file": str(tmp_path / "gone" / "app.py")}]}),
        encoding="utf-8",
    )

    assert _prune_stale_intermediates(out, repo.resolve(), watch_path=repo) == [".graphify_ast.json"]
    assert live.exists()
    assert not stale.exists()


def test_prune_allows_paths_inside_external_graphify_out(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    external_out = tmp_path / "shared_graphify_out"
    external_out.mkdir()
    sidecar = external_out / ".graphify_transcripts.json"
    sidecar.write_text(
        json.dumps([str(external_out / "transcripts" / "pending.txt")]),
        encoding="utf-8",
    )

    assert _prune_stale_intermediates(external_out, repo.resolve(), watch_path=repo) == []
    assert sidecar.exists()


def test_prune_preserves_uncheckable_windows_paths_on_posix(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(os, "name", "posix")
    repo = _make_repo(tmp_path)
    out = repo / "graphify-out"
    out.mkdir()

    win_detect = out / ".graphify_detect.json"
    win_detect.write_text(
        json.dumps({"files": {"code": ["C:\\Users\\dev\\repo\\app.py"]}}),
        encoding="utf-8",
    )
    win_unc = out / ".graphify_ast.json"
    win_unc.write_text(
        json.dumps({"nodes": [{"id": "n1", "source_file": "\\\\fileserver\\share\\repo\\app.py"}]}),
        encoding="utf-8",
    )

    assert _prune_stale_intermediates(out, repo.resolve(), watch_path=repo) == []
    assert win_detect.exists()
    assert win_unc.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX double-slash path semantics")
def test_prune_preserves_existing_double_slash_posix_path(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    out = repo / "graphify-out"
    out.mkdir()
    external_file = tmp_path / "external_doc.txt"
    external_file.write_text("hello\n", encoding="utf-8")

    double_slash = "/" + str(external_file)
    assert double_slash.startswith("//")
    assert Path(double_slash).exists()
    assert _norm_abs_for_root_check(double_slash)[1] is False

    sidecar = out / ".graphify_transcripts.json"
    sidecar.write_text(json.dumps([double_slash]), encoding="utf-8")

    assert _prune_stale_intermediates(out, repo.resolve(), watch_path=repo) == []
    assert sidecar.exists()


def test_prune_keeps_valid_entries_in_mixed_partial_sidecar(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    out = repo / "graphify-out"
    out.mkdir()
    in_root = str((repo / "app.py").resolve())
    stale = str(tmp_path / "old_location" / "repo" / "guide.md")
    partial = out / ".graphify_partial.txt"
    partial.write_text(f"{in_root}\n{stale}\n", encoding="utf-8")

    assert _prune_stale_intermediates(out, repo.resolve(), watch_path=repo) == [".graphify_partial.txt"]
    assert partial.read_text(encoding="utf-8") == f"{in_root}\n"
