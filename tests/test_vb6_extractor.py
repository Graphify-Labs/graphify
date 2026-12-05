"""Tests for the classic Visual Basic 6 (.frm, .bas, .cls) extractor."""
from __future__ import annotations

from pathlib import Path

from graphify.build import build_from_json
from graphify.detect import classify_file, detect
from graphify.extract import _get_extractor, extract
from graphify.extractors.apex import extract_apex
from graphify.extractors.vb6 import extract_vb6, is_vb6_class_bytes, resolve_vb6_calls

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


def test_parameterless_procedures_without_parentheses_are_extracted(tmp_path):
    bas = tmp_path / "NoParens.bas"
    bas.write_text(
        'Attribute VB_Name = "NoParens"\n'
        "Public Sub Entry\n"
        "    HelperNoArgs\n"
        "    CalcValue\n"
        "End Sub\n"
        "Private Sub HelperNoArgs\n"
        "End Sub\n"
        "Public Function CalcValue As Long\n"
        "    CalcValue = 42\n"
        "End Function\n",
        encoding="utf-8",
    )
    res = extract_vb6(bas)
    by_label = {n["label"]: n["id"] for n in res["nodes"]}
    assert {"Entry", "HelperNoArgs", "CalcValue"}.issubset(by_label)
    calls = {(e["source"], e["target"]) for e in res["edges"] if e["relation"] == "calls"}
    assert (by_label["Entry"], by_label["HelperNoArgs"]) in calls
    assert (by_label["Entry"], by_label["CalcValue"]) in calls


def test_incremental_resolve_vb6_calls_indexes_all_nodes(tmp_path):
    (tmp_path / "UnchangedMod.bas").write_text(
        'Attribute VB_Name = "UnchangedMod"\n'
        "Public Sub UnchangedTarget()\n"
        "End Sub\n",
        encoding="utf-8",
    )
    (tmp_path / "ChangedCaller.bas").write_text(
        'Attribute VB_Name = "ChangedCaller"\n'
        "Public Sub DoWork()\n"
        "    UnchangedMod.UnchangedTarget\n"
        "End Sub\n",
        encoding="utf-8",
    )
    unchanged_ext = extract_vb6(tmp_path / "UnchangedMod.bas")
    changed_ext = extract_vb6(tmp_path / "ChangedCaller.bas")

    # Simulate incremental build: only ChangedCaller is in extractions; UnchangedMod is in all_nodes.
    all_edges: list[dict] = []
    resolved = resolve_vb6_calls([changed_ext], all_nodes=unchanged_ext["nodes"], all_edges=all_edges)
    assert len(resolved) == 1
    target_id = next(n["id"] for n in unchanged_ext["nodes"] if n["label"] == "UnchangedTarget")
    caller_id = next(n["id"] for n in changed_ext["nodes"] if n["label"] == "DoWork")
    assert resolved[0]["source"] == caller_id
    assert resolved[0]["target"] == target_id
    assert len(all_edges) == 1


def test_property_accessor_calls_attributed_to_exact_accessor(tmp_path):
    (tmp_path / "Audit.bas").write_text(
        'Attribute VB_Name = "Audit"\n'
        "Public Sub ReadAudit()\n"
        "End Sub\n"
        "Public Sub WriteAudit()\n"
        "End Sub\n",
        encoding="utf-8",
    )
    (tmp_path / "Wallet.cls").write_text(
        "VERSION 1.0 CLASS\n"
        "BEGIN\n"
        "  MultiUse = -1  'True\n"
        "END\n"
        'Attribute VB_Name = "Wallet"\n'
        "Public Property Get Balance() As Long\n"
        "    Audit.ReadAudit\n"
        "End Property\n"
        "Public Property Let Balance(ByVal v As Long)\n"
        "    Audit.WriteAudit\n"
        "End Property\n",
        encoding="utf-8",
    )
    audit_ext = extract_vb6(tmp_path / "Audit.bas")
    wallet_ext = extract_vb6(tmp_path / "Wallet.cls")

    resolved = resolve_vb6_calls([audit_ext, wallet_ext])
    prop_get_id = next(
        n["id"]
        for n in wallet_ext["nodes"]
        if n["label"] == "Balance" and n["metadata"]["vb6_kind"] == "property get"
    )
    prop_let_id = next(
        n["id"]
        for n in wallet_ext["nodes"]
        if n["label"] == "Balance" and n["metadata"]["vb6_kind"] == "property let"
    )
    read_id = next(n["id"] for n in audit_ext["nodes"] if n["label"] == "ReadAudit")
    write_id = next(n["id"] for n in audit_ext["nodes"] if n["label"] == "WriteAudit")
    triples = {(e["source"], e["target"]) for e in resolved}
    assert (prop_get_id, read_id) in triples
    assert (prop_let_id, write_id) in triples
    assert (prop_get_id, write_id) not in triples


def test_apex_cls_with_vb6_header_in_comments_routes_to_apex(tmp_path, monkeypatch):
    apex_doc = tmp_path / "DocumentedApex.cls"
    apex_doc.write_text(
        "/*\n"
        "VERSION 1.0 CLASS\n"
        'Attribute VB_Name = "NotActuallyVB6"\n'
        "*/\n"
        '// VERSION 1.0 CLASS\n'
        '// Attribute VB_Name = "StillComment"\n'
        "public class DocumentedApex {\n"
        "    public void runBatch() {}\n"
        "}\n",
        encoding="utf-8",
    )
    assert not is_vb6_class_bytes(apex_doc.read_bytes())
    monkeypatch.chdir(tmp_path)
    res = extract([apex_doc])
    labels = {n["label"] for n in res["nodes"]}
    assert "DocumentedApex" in labels
    assert ".runBatch()" in labels


def test_resolve_vb6_calls_ignores_non_vb6_callables(tmp_path):
    caller = tmp_path / "Caller.bas"
    caller.write_text(
        'Attribute VB_Name = "Caller"\n'
        "Public Sub Run()\n"
        "    SharedHelper\n"
        "End Sub\n",
        encoding="utf-8",
    )
    caller_ext = extract_vb6(caller)
    non_vb6_nodes = [
        {
            "id": "app_py_sharedhelper",
            "label": "SharedHelper",
            "source_file": "app.py",
            "_callable": True,
            "metadata": {"kind": "function"},
        },
        {
            "id": "apex_cls_sharedhelper",
            "label": "SharedHelper",
            "source_file": "Service.cls",
            "_callable": True,
            "metadata": {"kind": "method"},
        },
    ]
    resolved = resolve_vb6_calls([caller_ext], all_nodes=non_vb6_nodes)
    assert resolved == []


def test_private_procedures_not_resolved_across_modules(tmp_path):
    (tmp_path / "ModSecret.bas").write_text(
        'Attribute VB_Name = "ModSecret"\n'
        "Private Sub SecretOnly()\n"
        "End Sub\n"
        "Public Sub Entry()\n"
        "    SecretOnly\n"
        "End Sub\n",
        encoding="utf-8",
    )
    (tmp_path / "Caller.bas").write_text(
        'Attribute VB_Name = "Caller"\n'
        "Public Sub Run()\n"
        "    SecretOnly\n"
        "    ModSecret.SecretOnly\n"
        "End Sub\n",
        encoding="utf-8",
    )
    secret_ext = extract_vb6(tmp_path / "ModSecret.bas")
    caller_ext = extract_vb6(tmp_path / "Caller.bas")

    # Local call inside ModSecret to Private Sub SecretOnly still resolves locally
    local_calls = {(e["source"], e["target"]) for e in secret_ext["edges"] if e["relation"] == "calls"}
    entry_id = next(n["id"] for n in secret_ext["nodes"] if n["label"] == "Entry")
    secret_id = next(n["id"] for n in secret_ext["nodes"] if n["label"] == "SecretOnly")
    assert (entry_id, secret_id) in local_calls

    # Cross-module calls from Caller.bas must NOT resolve to Private Sub SecretOnly
    assert resolve_vb6_calls([secret_ext, caller_ext]) == []


def test_build_from_json_preserves_vb6_cross_module_cls_and_bas_calls(tmp_path, monkeypatch):
    (tmp_path / "Account.cls").write_text(
        (FIXTURES / "Account.cls").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (tmp_path / "Runner.bas").write_text(
        'Attribute VB_Name = "Runner"\n'
        "Public Sub RunAccount()\n"
        "    Account.Deposit 10\n"
        "End Sub\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    extraction = extract([tmp_path / "Account.cls", tmp_path / "Runner.bas"])
    G = build_from_json(extraction)
    id_by_label = {data.get("label"): nid for nid, data in G.nodes(data=True)}
    assert "RunAccount" in id_by_label
    assert "Deposit" in id_by_label
    assert G.has_edge(id_by_label["RunAccount"], id_by_label["Deposit"])
