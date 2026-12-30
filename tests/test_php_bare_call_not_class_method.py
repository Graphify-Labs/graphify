"""Regression coverage: PHP bare function calls must not bind to class methods."""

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


def test_php_bare_call_does_not_bind_to_class_method(tmp_path: Path) -> None:
    app_php = tmp_path / "app.php"
    app_php.write_text(
        "<?php\n"
        "class Service {\n"
        "    public function fetch() {}\n"
        "}\n"
        "class Other {\n"
        "    public function run() {\n"
        "        fetch();\n"
        "    }\n"
        "}\n"
        "function caller() {\n"
        "    fetch();\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([app_php], root=tmp_path, cache_root=tmp_path, parallel=False)
    calls = _owner_calls(result)
    assert ("caller()", "Service.fetch()") not in calls
    assert (".run()", "Service.fetch()") not in calls


def test_php_bare_call_prefers_free_function_over_later_method(tmp_path: Path) -> None:
    app_php = tmp_path / "app.php"
    app_php.write_text(
        "<?php\n"
        "function fetch() {}\n"
        "class Service {\n"
        "    public function fetch() {}\n"
        "    public function useSelf() {\n"
        "        $this->fetch();\n"
        "        self::fetch();\n"
        "    }\n"
        "}\n"
        "function caller() {\n"
        "    fetch();\n"
        "    Service::fetch();\n"
        "    new Service();\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([app_php], root=tmp_path, cache_root=tmp_path, parallel=False)
    calls = _owner_calls(result)
    assert ("caller()", "fetch()") in calls
    assert ("caller()", "Service") in calls
    assert (".useSelf()", "Service.fetch()") in calls
    # Verify the bare call on line 11 did not link to Service.fetch()
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    owners = {e["target"]: labels[e["source"]] for e in result["edges"] if e["relation"] == "method"}
    l11_method_targets = [
        e["target"]
        for e in result["edges"]
        if e.get("relation") == "calls"
        and e.get("source_location") == "L11"
        and e["target"] in owners
    ]
    assert l11_method_targets == []


def test_php_cross_file_bare_call_does_not_bind_to_class_method(tmp_path: Path) -> None:
    svc = tmp_path / "service.php"
    svc.write_text(
        "<?php\n"
        "class Service {\n"
        "    public function fetch_remote() {}\n"
        "}\n",
        encoding="utf-8",
    )
    caller = tmp_path / "caller.php"
    caller.write_text(
        "<?php\n"
        "function caller() {\n"
        "    fetch_remote();\n"
        "}\n",
        encoding="utf-8",
    )
    result = extract([svc, caller], root=tmp_path, cache_root=tmp_path, parallel=False)
    calls = _owner_calls(result)
    assert ("caller()", "Service.fetch_remote()") not in calls
