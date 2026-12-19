"""Regression coverage for TypeScript namespace call resolution (`Util.add()`)."""

from __future__ import annotations

from pathlib import Path

from graphify.extract import extract


def test_ts_namespace_calls_resolve_and_fail_closed(tmp_path: Path) -> None:
    util_ts = tmp_path / "util.ts"
    util_ts.write_text(
        "export namespace Util {\n"
        "  export function add(a: number, b: number) { return a + b; }\n"
        "}\n",
        encoding="utf-8",
    )
    ambig_ts = tmp_path / "ambig.ts"
    ambig_ts.write_text(
        "export namespace A { export function dup() {} }\n"
        "export namespace B { export function dup() {} }\n",
        encoding="utf-8",
    )
    unimported_ts = tmp_path / "other.ts"
    unimported_ts.write_text(
        "export namespace Hidden { export function secret() {} }\n",
        encoding="utf-8",
    )
    app_ts = tmp_path / "app.ts"
    app_ts.write_text(
        'import { Util } from "./util";\n'
        'import { A } from "./ambig";\n'
        "namespace LocalNs { export function ping() {} }\n"
        "export function run() {\n"
        "  Util.add(1, 2);\n"
        "  LocalNs.ping();\n"
        "  A.dup();\n"
        "  Hidden.secret();\n"
        "}\n",
        encoding="utf-8",
    )

    files = [util_ts, ambig_ts, unimported_ts, app_ts]
    result = extract(files, root=tmp_path, cache_root=tmp_path, parallel=False)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    calls = {
        (labels.get(e["source"]), labels.get(e["target"]))
        for e in result["edges"]
        if e.get("relation") == "calls"
    }
    assert ("run()", "add()") in calls
    assert ("run()", "ping()") in calls
    assert ("run()", "dup()") not in calls
    assert ("run()", "secret()") not in calls
