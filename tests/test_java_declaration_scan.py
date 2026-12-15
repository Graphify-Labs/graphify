"""Java import resolution finds every package and import declaration without
visiting each syntax node from Python."""
from __future__ import annotations

import sys
from pathlib import Path

from graphify.extract import extract
from graphify.extractors import resolution


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _two_handlers(tmp_path: Path) -> list[Path]:
    return [
        _write(
            tmp_path / f"src/com/{pkg}/handler/AIResponseHandler.java",
            f"package com.{pkg}.handler;\npublic interface AIResponseHandler {{}}\n",
        )
        for pkg in ("a", "b")
    ]


def test_import_below_the_root_still_disambiguates(tmp_path: Path) -> None:
    # The grammar accepts an import as a block statement, so it is not always a
    # child of the root; both Java passes must still see it.
    impl = _write(
        tmp_path / "src/com/x/service/Impl.java",
        "package com.x.service;\n"
        "class Holder { void f() { import com.a.handler.AIResponseHandler; } }\n"
        "public class Impl implements AIResponseHandler {}\n",
    )
    result = extract([*_two_handlers(tmp_path), impl], cache_root=tmp_path)
    nodes = {n["id"]: n for n in result["nodes"]}

    implements = [e for e in result["edges"] if e["relation"] == "implements"]
    assert len(implements) == 1
    assert "com/a/handler" in nodes[implements[0]["target"]]["source_file"]

    imports = [
        e for e in result["edges"]
        if e["relation"] == "imports" and e["source_file"].endswith("Impl.java")
        and nodes.get(e["target"], {}).get("source_file")
    ]
    assert [nodes[e["target"]]["source_file"] for e in imports] == [
        "src/com/a/handler/AIResponseHandler.java"
    ]
    assert imports[0]["source_location"] == "L2"


def _resolution_calls(fn) -> int:
    """Python function calls made inside graphify/extractors/resolution.py while fn runs."""
    calls = 0

    def profile(frame, event, arg) -> None:
        nonlocal calls
        if event == "call" and frame.f_code.co_filename == resolution.__file__:
            calls += 1

    previous = sys.getprofile()
    sys.setprofile(profile)
    try:
        fn()
    finally:
        sys.setprofile(previous)
    return calls


def test_scan_cost_does_not_grow_with_file_body(tmp_path: Path) -> None:
    header = (
        "package com.x.service;\n"
        "import com.a.handler.AIResponseHandler;\n"
        "import static com.a.handler.Helpers.call;\n"
        "import java.util.*;\n"
    )
    body = "".join(f"  int f{i}(int a) {{ return a * {i} + (a - {i}); }}\n" for i in range(300))
    calls = []
    for name, text in (("Small", ""), ("Large", body)):
        path = _write(
            tmp_path / name / "Impl.java",
            f"{header}public class Impl implements AIResponseHandler {{\n{text}}}\n",
        )
        per_file = [{"nodes": [{"id": "impl", "label": "Impl", "source_file": str(path)}]}]

        def resolve() -> None:
            resolution._resolve_java_type_references(per_file, [path], [], [])
            resolution._resolve_cross_file_java_imports(per_file, [path])

        resolve()  # warm caches so both measured runs do the same one-off work
        calls.append(_resolution_calls(resolve))

    small, large = calls
    assert large == small
