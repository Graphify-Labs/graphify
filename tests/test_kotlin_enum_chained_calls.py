"""Regression coverage for Kotlin chained calls on enum constants (`KStatus.OK.builder().build()`)."""

from __future__ import annotations

from pathlib import Path

from graphify.extract import extract


def test_kotlin_enum_constant_chained_calls_resolve_and_fail_closed(tmp_path: Path) -> None:
    builder = tmp_path / "Builder.kt"
    builder.write_text("class Builder {\n    fun build() {}\n}\n", encoding="utf-8")
    status = tmp_path / "KStatus.kt"
    status.write_text(
        "enum class KStatus {\n"
        "    OK;\n"
        "    fun builder(): Builder = Builder()\n"
        "}\n",
        encoding="utf-8",
    )
    main = tmp_path / "KMain.kt"
    main.write_text(
        "fun runEnum() { KStatus.OK.builder().build() }\n"
        "fun runBadConst() { KStatus.NOPE.builder().build() }\n"
        "fun runMissingEnum() { Missing.OK.builder().build() }\n",
        encoding="utf-8",
    )

    result = extract([builder, status, main], root=tmp_path, cache_root=tmp_path, parallel=False)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    calls = {
        (labels.get(e["source"]), labels.get(e["target"]))
        for e in result["edges"]
        if e.get("relation") == "calls"
    }
    assert ("runEnum()", ".builder()") in calls
    assert ("runEnum()", ".build()") in calls
    assert ("runBadConst()", ".build()") not in calls
    assert ("runMissingEnum()", ".build()") not in calls
