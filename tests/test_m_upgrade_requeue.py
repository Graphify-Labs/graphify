"""Schema-67 upgrade: a pre-PR manifest stamp on a `.m` file carries no
MATLAB/ObjC dispatch coverage, so `graphify update` must requeue it once
even though its bytes are unchanged. Other unchanged files stay put.
"""
import json
from pathlib import Path

from graphify.detect import detect_incremental, load_manifest, save_manifest


def _queued(result):
    return sorted(f for files in result["new_files"].values() for f in files)


def test_old_m_stamp_without_ast_coverage_is_requeued_once(tmp_path):
    (tmp_path / "Controller.m").write_text(
        "classdef Controller\nend\n", encoding="utf-8"
    )
    (tmp_path / "main.py").write_text("x = 1\n", encoding="utf-8")
    manifest_path = str(tmp_path / "graphify-out" / "manifest.json")
    Path(manifest_path).parent.mkdir(parents=True)
    files = {
        "code": [str(tmp_path / "Controller.m"), str(tmp_path / "main.py")]
    }
    save_manifest(files, manifest_path, kind="both", root=tmp_path)

    # Simulate the pre-upgrade stamp: written before `.m` dispatch existed,
    # so the row proves bytes were seen but carries no AST coverage marker.
    raw = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    for row in raw.values():
        if isinstance(row, dict):
            row.pop("ast_schema", None)
    Path(manifest_path).write_text(json.dumps(raw), encoding="utf-8")

    result = detect_incremental(tmp_path, manifest_path, kind="ast")
    assert _queued(result) == [str(tmp_path / "Controller.m")]

    # Semantic-only incremental must not be disturbed by AST coverage.
    semantic = detect_incremental(tmp_path, manifest_path, kind="semantic")
    assert _queued(semantic) == []

    # After the requeued file is extracted and stamped, the next update is
    # a no-op again (no forever-requeue).
    save_manifest(files, manifest_path, kind="ast", root=tmp_path)
    again = detect_incremental(tmp_path, manifest_path, kind="ast")
    assert _queued(again) == []
    assert load_manifest(manifest_path, root=tmp_path)  # sanity: readable


def test_unknown_ast_schema_requeues_m_only(tmp_path, monkeypatch):
    from graphify import detect

    (tmp_path / "Controller.m").write_text(
        "classdef Controller\nend\n", encoding="utf-8"
    )
    (tmp_path / "main.py").write_text("x = 1\n", encoding="utf-8")
    manifest_path = str(tmp_path / "graphify-out" / "manifest.json")
    Path(manifest_path).parent.mkdir(parents=True)
    files = {
        "code": [str(tmp_path / "Controller.m"), str(tmp_path / "main.py")]
    }
    save_manifest(files, manifest_path, kind="both", root=tmp_path)

    # Schema import failure: coverage unknown. Fail closed for `.m` only on
    # first encounter; other files and semantic stay on the normal path.
    # The save stamps a sentinel so the broken-import state cannot
    # requeue the same unchanged file every run.
    monkeypatch.setattr(detect, "_current_ast_schema", lambda: None)
    result = detect_incremental(tmp_path, manifest_path, kind="ast")
    assert _queued(result) == [str(tmp_path / "Controller.m")]

    semantic = detect_incremental(tmp_path, manifest_path, kind="semantic")
    assert _queued(semantic) == []

    save_manifest(files, manifest_path, kind="ast", root=tmp_path)
    raw = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    m_key = next(k for k in raw if k.endswith("Controller.m"))
    assert raw[m_key]["ast_schema"] == detect._AST_SCHEMA_UNKNOWN

    again = detect_incremental(tmp_path, manifest_path, kind="ast")
    assert _queued(again) == []
    semantic = detect_incremental(tmp_path, manifest_path, kind="semantic")
    assert _queued(semantic) == []


def test_schema_recovery_after_sentinel_requeues_m_once(tmp_path, monkeypatch):
    from graphify import detect

    real_schema = detect._current_ast_schema
    assert real_schema is not None
    (tmp_path / "Controller.m").write_text(
        "classdef Controller\nend\n", encoding="utf-8"
    )
    manifest_path = str(tmp_path / "graphify-out" / "manifest.json")
    Path(manifest_path).parent.mkdir(parents=True)
    files = {"code": [str(tmp_path / "Controller.m")]}

    # Attempted under broken import: sentinel stamp. `both` so the
    # semantic hash is stamped too and semantic stays quiet throughout.
    monkeypatch.setattr(detect, "_current_ast_schema", lambda: None)
    save_manifest(files, manifest_path, kind="both", root=tmp_path)
    assert _queued(detect_incremental(tmp_path, manifest_path, kind="ast")) == []

    # Schema recovers: sentinel row is changed once, then stamped, then quiet.
    monkeypatch.setattr(detect, "_current_ast_schema", real_schema)
    assert _queued(detect_incremental(tmp_path, manifest_path, kind="ast")) == [
        str(tmp_path / "Controller.m")
    ]
    assert _queued(
        detect_incremental(tmp_path, manifest_path, kind="semantic")
    ) == []

    save_manifest(files, manifest_path, kind="ast", root=tmp_path)
    raw = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    m_key = next(k for k in raw if k.endswith("Controller.m"))
    assert raw[m_key]["ast_schema"] == real_schema()
    assert _queued(detect_incremental(tmp_path, manifest_path, kind="ast")) == []


def test_blank_m_row_honors_unstamped_is_changed(tmp_path):

    from graphify.detect import classify_manifest_files
    f = tmp_path / "Controller.m"
    f.write_text("classdef Controller\nend\n", encoding="utf-8")
    row = {"mtime": f.stat().st_mtime, "ast_hash": "", "semantic_hash": ""}

    buckets = {"code": [str(f)]}
    changed, unchanged = classify_manifest_files(
        buckets, {str(f): row}, kind="ast", unstamped_is_changed=False
    )
    assert changed == {"code": []}
    assert unchanged == buckets
    changed, unchanged = classify_manifest_files(
        buckets, {str(f): row}, kind="ast", unstamped_is_changed=True
    )
    assert changed == buckets
    assert unchanged == {"code": []}


def test_old_schema_m_row_requeues_for_kind_both(tmp_path):
    from graphify.detect import _md5_file, classify_manifest_files

    f = tmp_path / "Controller.m"
    f.write_text("classdef Controller\nend\n", encoding="utf-8")
    buckets = {"code": [str(f)]}
    row = {
        "mtime": f.stat().st_mtime,
        "ast_hash": _md5_file(f),
        "semantic_hash": _md5_file(f),
        # No ast_schema: pre-dispatch stamp.
    }
    changed, unchanged = classify_manifest_files(buckets, {str(f): row}, kind="both")
    assert changed == buckets
    assert unchanged == {"code": []}
