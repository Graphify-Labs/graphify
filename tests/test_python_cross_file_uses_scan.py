"""Cross-file Python `uses` edges: who owns a reference, and how imports find stems.

`_resolve_cross_file_imports` resolves each `from X import Name`, then credits
every later reference to `Name` to the outermost local class or function that
contains it, at the first line it appears there. The edges must not depend on
how the file is traversed, and an absolute import's suffix lookup must not scan
every module stem in the corpus once per import.
"""
from __future__ import annotations

from pathlib import Path

from graphify.extract import extract
from graphify.extractors import resolution

_MODELS = "class Response:\n    pass\n\n\nclass Request:\n    pass\n\n\nclass Session:\n    pass\n"

_AUTH = """\
from .models import Response as Resp, Request
from pkg.models import Session


def build():
    return Resp()


class DigestAuth:
    def handle(self):
        def inner():
            return Request()
        token = Resp()
        return inner, token

    def again(self):
        return Request(), Resp()


if True:
    def guarded():
        return Session()


def lazy():
    from .models import Request
    return 1
"""


def _extract(root: Path, files: dict[str, str]) -> dict:
    paths = []
    for name, body in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        paths.append(path)
    return extract(paths, root=root, cache_root=root / "graphify-out", parallel=False)


def _uses(result: dict) -> list[tuple[str, str, str]]:
    labels = {node["id"]: node["label"] for node in result["nodes"]}
    return [
        (labels[edge["source"]], labels[edge["target"]], edge["source_location"])
        for edge in result["edges"]
        if edge["relation"] == "uses" and edge.get("confidence") == "INFERRED"
    ]


def test_references_credit_the_outermost_local_symbol_at_its_first_line(tmp_path):
    result = _extract(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/models.py": _MODELS,
        "pkg/auth.py": _AUTH,
    })

    # Edges follow import order, then the order the owners appear in the file.
    # `inner()` is a local symbol too, but it sits inside DigestAuth, which keeps
    # the reference. A definition under module-level `if` still owns its body.
    # The import inside `lazy()` is not itself a use, so `lazy()` gets no edge.
    assert _uses(result) == [
        ("build()", "Response", "L6"),
        ("DigestAuth", "Response", "L13"),
        ("DigestAuth", "Request", "L12"),
        ("guarded()", "Session", "L22"),
    ]


def test_absolute_imports_do_not_scan_every_stem(tmp_path, monkeypatch):
    """A src layout misses the exact stem, so every import takes the suffix path."""
    count = 40
    files = {"src/pkg/__init__.py": ""}
    for i in range(count):
        nxt = (i + 1) % count
        files[f"src/pkg/m{i}.py"] = (
            f"from pkg.m{nxt} import C{nxt}\n\n\nclass C{i}:\n    def run(self):\n        return C{nxt}()\n"
        )

    endswith_calls = 0

    class CountingStem(str):
        def endswith(self, *args):
            nonlocal endswith_calls
            endswith_calls += 1
            return super().endswith(*args)

    real_file_stem = resolution._file_stem
    monkeypatch.setattr(resolution, "_file_stem", lambda path: CountingStem(real_file_stem(path)))

    result = _extract(tmp_path, files)

    assert sorted(_uses(result)) == sorted(
        (f"C{i}", f"C{(i + 1) % count}", "L6") for i in range(count)
    )
    # Scanning compared every stem against every import (count * count here).
    assert endswith_calls < count, endswith_calls
