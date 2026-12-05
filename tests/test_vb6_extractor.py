"""Tests for the classic Visual Basic 6 (.frm, .bas, .cls) extractor."""
from __future__ import annotations

from pathlib import Path

from graphify.detect import classify_file, detect
from graphify.extract import _get_extractor, extract
from graphify.extractors.apex import extract_apex
from graphify.extractors.vb6 import extract_vb6, resolve_vb6_calls

FIXTURES = Path(__file__).parent / "fixtures" / "vb6"


def test_detect_and_dispatch_vb6_and_preserve_apex_cls():
    assert classify_file(FIXTURES / "MainForm.frm") == "code"
    assert classify_file(FIXTURES / "Helper.bas") == "code"
    assert classify_file(FIXTURES / "Account.cls") == "code"
    assert classify_file(FIXTURES / "ApexService.cls") == "code"

    assert _get_extractor(FIXTURES / "MainForm.frm") is extract_vb6
    assert _get_extractor(FIXTURES / "Helper.bas") is extract_vb6
    assert _get_extractor(FIXTURES / "Account.cls") is extract_vb6
    assert _get_extractor(FIXTURES / "ApexService.cls") is extract_apex


def test_extract_vb6_form_controls_events_and_local_calls():
    res = extract_vb6(FIXTURES / "MainForm.frm")
    labels = {n["label"]: n for n in res["nodes"]}
    assert labels["MainForm"]["metadata"]["kind"] == "form"
    assert labels["cmdRun"]["metadata"]["kind"] == "control"
    assert labels["txtInput"]["metadata"]["kind"] == "control"
    assert labels["Form_Load"]["metadata"]["kind"] == "sub"
    assert labels["InitForm"]["metadata"]["kind"] == "sub"
    assert labels["cmdRun_Click"]["metadata"]["kind"] == "sub"

    # Local Call InitForm inside Form_Load produces direct calls edge.
    calls = {(e["source"], e["target"], e["relation"]) for e in res["edges"]}
    assert (labels["Form_Load"]["id"], labels["InitForm"]["id"], "calls") in calls


def test_extract_vb6_bas_declare_const_and_ignores_comments():
    res = extract_vb6(FIXTURES / "Helper.bas")
    labels = {n["label"]: n for n in res["nodes"]}
    assert labels["Helper"]["metadata"]["kind"] == "module"
    assert labels["GetTickCount"]["metadata"]["kind"] == "declare"
    assert labels["GetTickCount"]["metadata"]["lib"] == "kernel32"
    assert labels["MAX_ITEMS"]["metadata"]["kind"] == "const"
    assert labels["RunWorker"]["metadata"]["kind"] == "sub"
    assert labels["Compute"]["metadata"]["kind"] == "function"

    # FakeCall inside `' Commented out: Call FakeCall` must not appear.
    raw_targets = {c["target"] for c in res["vb6_calls"]}
    assert "FakeCall" not in raw_targets
    calls = {(e["source"], e["target"], e["relation"]) for e in res["edges"]}
    assert (labels["RunWorker"]["id"], labels["GetTickCount"]["id"], "calls") in calls
    assert (labels["RunWorker"]["id"], labels["Compute"]["id"], "calls") in calls


def test_extract_vb6_cls_properties_and_methods():
    res = extract_vb6(FIXTURES / "Account.cls")
    kinds = [(n["label"], n["metadata"]["kind"]) for n in res["nodes"]]
    assert ("Account", "class") in kinds
    assert kinds.count(("Balance", "property")) == 2
    assert ("Deposit", "sub") in kinds


def test_extract_end_to_end_and_ambiguous_bare_call_fails_closed(tmp_path, monkeypatch):
    (tmp_path / "ModA.bas").write_text(
        'Attribute VB_Name = "ModA"\nPublic Sub Shared()\nEnd Sub\n',
        encoding="utf-8",
    )
    (tmp_path / "ModB.bas").write_text(
        'Attribute VB_Name = "ModB"\nPublic Sub Shared()\nEnd Sub\n',
        encoding="utf-8",
    )
    (tmp_path / "Caller.bas").write_text(
        'Attribute VB_Name = "Caller"\nPublic Sub Run()\n    Shared\n    ModA.Shared\nEnd Sub\n',
        encoding="utf-8",
    )
    ext_a = extract_vb6(tmp_path / "ModA.bas")
    ext_b = extract_vb6(tmp_path / "ModB.bas")
    ext_c = extract_vb6(tmp_path / "Caller.bas")

    # Bare `Shared` is ambiguous (ModA & ModB) -> fail closed; qualified `ModA.Shared` resolves.
    resolved = resolve_vb6_calls([ext_a, ext_b, ext_c])
    assert len(resolved) == 1
    mod_a_shared_id = next(n["id"] for n in ext_a["nodes"] if n["label"] == "Shared")
    assert resolved[0]["target"] == mod_a_shared_id

    # End-to-end detect() + extract() on VB6 fixtures (isolated CWD avoids repo AST cache)
    proj = tmp_path / "proj"
    proj.mkdir()
    fixture_names = ("MainForm.frm", "Helper.bas", "Account.cls", "ApexService.cls")
    for name in fixture_names:
        (proj / name).write_text((FIXTURES / name).read_text(encoding="utf-8"), encoding="utf-8")

    monkeypatch.chdir(proj)
    detected = detect(proj)
    assert detected["total_files"] >= 4
    full = extract([proj / name for name in fixture_names])
    node_labels = {n["label"] for n in full["nodes"]}
    assert {"MainForm", "Helper", "Account", "ApexService", "RunWorker", "Compute"}.issubset(
        node_labels
    )
    id_by_label = {n["label"]: n["id"] for n in full["nodes"]}
    edge_triples = {(e["source"], e["target"], e["relation"]) for e in full["edges"]}
    assert (id_by_label["cmdRun_Click"], id_by_label["RunWorker"], "calls") in edge_triples
    assert (id_by_label["cmdRun_Click"], id_by_label["Compute"], "calls") in edge_triples
