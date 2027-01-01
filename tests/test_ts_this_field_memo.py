"""The `const {x} = this` memo must not leak between files.

`_ts_field_destructured_from_this` scans a function body for `const { field } = this`
so that `field.m()` is read like `this.field.m()`. The scan result is memoized per
(body byte range, name) for one file; two files with the SAME byte layout but a
different destructured name are the case that catches a missing per-file clear.
"""
from __future__ import annotations

from pathlib import Path

from graphify import extract as E


def _source(field: str) -> str:
    # Both variants are the same length, so every byte range matches.
    return (
        "class A {\n"
        "  m() {\n"
        f"    const {{ {field} }} = this;\n"
        f"    {field}.run();\n"
        "  }\n"
        "}\n"
    )


def _receivers(path: Path) -> set[str]:
    extractor = E._get_extractor(path)
    assert extractor is not None
    result = extractor(path)
    return {
        rc.get("receiver")
        for rc in result.get("raw_calls", [])
        if rc.get("ts_this_field")
    }


def test_this_field_memo_is_per_file(tmp_path: Path) -> None:
    a = tmp_path / "a.ts"
    b = tmp_path / "b.ts"
    a.write_text(_source("foo"), encoding="utf-8")
    b.write_text(_source("bar"), encoding="utf-8")
    assert a.read_bytes().replace(b"foo", b"bar") == b.read_bytes()

    assert _receivers(a) == {"foo"}
    # With a stale memo this would still answer "foo" (same byte ranges).
    assert _receivers(b) == {"bar"}
    assert _receivers(a) == {"foo"}


def test_arrow_function_keeps_outer_this(tmp_path: Path) -> None:
    path = tmp_path / "arrow.ts"
    path.write_text(
        "class A {\n"
        "  m() {\n"
        "    const { svc } = this;\n"
        "    const go = () => svc.go();\n"
        "  }\n"
        "}\n",
        encoding="utf-8",
    )
    assert "svc" in _receivers(path)
