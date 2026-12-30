"""Regression coverage for C# `new Type()` disambiguation across namespaces in the same file."""

from __future__ import annotations

from pathlib import Path

from graphify.extract import extract


def _new_calls(result: dict) -> set[tuple[str, str]]:
    return {
        (e["source"], e["target"])
        for e in result["edges"]
        if e.get("relation") == "calls"
    }


def test_csharp_same_namespace_new_binds_own_type_in_initializer_and_method(tmp_path: Path) -> None:
    app_cs = tmp_path / "App.cs"
    app_cs.write_text(
        "namespace Alpha {\n"
        "    public class Service {\n"
        "        public static Service Instance { get; } = new Service();\n"
        "        public void Create() { var s = new Service(); }\n"
        "    }\n"
        "}\n"
        "namespace Beta {\n"
        "    public class Service {\n"
        "        public static Service Instance { get; } = new Service();\n"
        "        public void Create() { var s = new Service(); }\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )

    result = extract([app_cs], root=tmp_path, cache_root=tmp_path, parallel=False)
    calls = _new_calls(result)
    assert ("app_alpha_service", "app_beta_service") not in calls
    assert ("app_alpha_service_create", "app_alpha_service") in calls
    assert ("app_alpha_service_create", "app_beta_service") not in calls
    assert ("app_beta_service_create", "app_beta_service") in calls


def test_csharp_enclosing_namespace_and_qualified_new_resolve_exact_type(tmp_path: Path) -> None:
    app_cs = tmp_path / "App.cs"
    app_cs.write_text(
        "namespace Alpha {\n"
        "    public class Service {}\n"
        "    namespace Sub {\n"
        "        public class Child {\n"
        "            public void Make() { var s = new Service(); }\n"
        "        }\n"
        "    }\n"
        "}\n"
        "namespace Beta {\n"
        "    public class Service {}\n"
        "}\n"
        "namespace Other {\n"
        "    public class Caller {\n"
        "        public void MakeAlpha() { var s = new Alpha.Service(); }\n"
        "        public void MakeBeta() { var s = new Beta.Service(); }\n"
        "        public void MakeAmbig() { var s = new Service(); }\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )

    result = extract([app_cs], root=tmp_path, cache_root=tmp_path, parallel=False)
    calls = _new_calls(result)
    assert ("app_alpha_sub_child_make", "app_alpha_service") in calls
    assert ("app_alpha_sub_child_make", "app_beta_service") not in calls
    assert ("app_other_caller_makealpha", "app_alpha_service") in calls
    assert ("app_other_caller_makealpha", "app_beta_service") not in calls
    assert ("app_other_caller_makebeta", "app_beta_service") in calls
    assert ("app_other_caller_makebeta", "app_alpha_service") not in calls
    assert ("app_other_caller_makeambig", "app_alpha_service") not in calls
    assert ("app_other_caller_makeambig", "app_beta_service") not in calls
