"""Regression coverage for Go method calls on composite-literal receivers."""

from __future__ import annotations

from pathlib import Path

from graphify.extract import extract


def test_go_composite_literal_calls_resolve_same_and_cross_package(tmp_path: Path) -> None:
    (tmp_path / "go.mod").write_text("module example.com/demo\ngo 1.21\n", encoding="utf-8")
    svc_dir = tmp_path / "svc"
    svc_dir.mkdir()
    svc_go = svc_dir / "svc.go"
    svc_go.write_text(
        "package svc\n"
        "type Svc struct{}\n"
        "func (Svc) Run() {}\n"
        "func (*Svc) PtrRun() {}\n",
        encoding="utf-8",
    )
    local_go = tmp_path / "local.go"
    local_go.write_text(
        "package main\n"
        "type Local struct{}\n"
        "func (Local) Ping() {}\n"
        "func (*Local) PtrPing() {}\n",
        encoding="utf-8",
    )
    main_go = tmp_path / "main.go"
    main_go.write_text(
        "package main\n"
        'import "example.com/demo/svc"\n'
        "func callCross() { svc.Svc{}.Run() }\n"
        "func callCrossPtr() { (&svc.Svc{}).PtrRun() }\n"
        "func callLocal() { Local{}.Ping() }\n"
        "func callLocalPtr() { (&Local{}).PtrPing() }\n"
        "func callMissingMethod() { svc.Svc{}.Missing() }\n"
        "func callUnimported() { unknown.Svc{}.Run() }\n",
        encoding="utf-8",
    )

    result = extract([svc_go, local_go, main_go], root=tmp_path, cache_root=tmp_path, parallel=False)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    calls = {
        (labels.get(e["source"]), labels.get(e["target"]))
        for e in result["edges"]
        if e.get("relation") == "calls"
    }
    assert ("callCross()", ".Run()") in calls
    assert ("callCrossPtr()", ".PtrRun()") in calls
    assert ("callLocal()", ".Ping()") in calls
    assert ("callLocalPtr()", ".PtrPing()") in calls
    assert ("callMissingMethod()", ".Run()") not in calls
    assert ("callUnimported()", ".Run()") not in calls
