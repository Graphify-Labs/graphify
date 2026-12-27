"""Regression coverage for Kotlin chained factory receiver calls (`Builder.make().run()`, `this.helper().ping()`)."""

from __future__ import annotations

from pathlib import Path

from graphify.extract import extract


def _owner_calls(result: dict) -> set[tuple[str, str]]:
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    owners = {e["target"]: labels[e["source"]] for e in result["edges"] if e["relation"] == "method"}
    return {
        (labels[e["source"]], f"{owners[e['target']]}{labels[e['target']]}" if e["target"] in owners else labels[e["target"]])
        for e in result["edges"]
        if e.get("relation") == "calls"
    }


def test_kotlin_chained_factory_and_this_method_bind_exact_owner(tmp_path: Path) -> None:
    app_kt = tmp_path / "App.kt"
    app_kt.write_text(
        "class Product {\n"
        "    fun run() {}\n"
        "}\n"
        "class Other {\n"
        "    fun run() {}\n"
        "}\n"
        "object Builder {\n"
        "    fun make(): Product {\n"
        "        return Product()\n"
        "    }\n"
        "}\n"
        "class Helper {\n"
        "    fun ping() {}\n"
        "}\n"
        "class Noise {\n"
        "    fun ping() {}\n"
        "}\n"
        "class Svc {\n"
        "    fun helper(): Helper = Helper()\n"
        "    fun go() {\n"
        "        this.helper().ping()\n"
        "    }\n"
        "}\n"
        "fun caller() {\n"
        "    Builder.make().run()\n"
        "}\n",
        encoding="utf-8",
    )

    result = extract([app_kt], root=tmp_path, cache_root=tmp_path, parallel=False)
    calls = _owner_calls(result)
    assert ("caller()", "Product.run()") in calls
    assert ("caller()", "Other.run()") not in calls
    assert ("caller()", "Builder.make()") in calls
    assert (".go()", "Helper.ping()") in calls
    assert (".go()", "Noise.ping()") not in calls
    assert (".go()", "Svc.helper()") in calls


def test_kotlin_unresolved_chained_receiver_fails_closed(tmp_path: Path) -> None:
    app_kt = tmp_path / "App.kt"
    app_kt.write_text(
        "class Other {\n"
        "    fun run() {}\n"
        "}\n"
        "fun caller() {\n"
        "    external().run()\n"
        "}\n",
        encoding="utf-8",
    )

    result = extract([app_kt], root=tmp_path, cache_root=tmp_path, parallel=False)
    calls = _owner_calls(result)
    assert ("caller()", "Other.run()") not in calls


def test_kotlin_overloaded_factory_receiver_fails_closed(tmp_path: Path) -> None:
    app_kt = tmp_path / "App.kt"
    app_kt.write_text(
        "class Product {\n"
        "    fun run() {}\n"
        "}\n"
        "class Other {\n"
        "    fun run() {}\n"
        "}\n"
        "object Builder {\n"
        "    fun make(): Product = Product()\n"
        "    fun make(flag: Boolean): Other = Other()\n"
        "}\n"
        "fun caller() {\n"
        "    Builder.make().run()\n"
        "}\n",
        encoding="utf-8",
    )

    result = extract([app_kt], root=tmp_path, cache_root=tmp_path, parallel=False)
    calls = _owner_calls(result)
    assert ("caller()", "Other.run()") not in calls
    assert ("caller()", "Product.run()") not in calls


def test_kotlin_chained_factory_resolves_inherited_method_on_return_type(tmp_path: Path) -> None:
    app_kt = tmp_path / "App.kt"
    app_kt.write_text(
        "open class Base {\n"
        "    fun inherited() {}\n"
        "}\n"
        "class Product : Base()\n"
        "class Other {\n"
        "    fun inherited() {}\n"
        "}\n"
        "object Builder {\n"
        "    fun make(): Product = Product()\n"
        "}\n"
        "fun caller() {\n"
        "    Builder.make().inherited()\n"
        "}\n",
        encoding="utf-8",
    )

    result = extract([app_kt], root=tmp_path, cache_root=tmp_path, parallel=False)
    calls = _owner_calls(result)
    assert ("caller()", "Base.inherited()") in calls
    assert ("caller()", "Other.inherited()") not in calls
