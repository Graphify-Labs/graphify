"""Twin checkouts under one scan root resolve C# types within their own copy.

A repo and its worktree hold identical files, so every type has two nodes. The
lowest source file wins the shared type index and ``-`` sorts before ``/``, so
``app-feature/...`` used to capture the references from ``app/...``.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

from graphify.extract import extract

_FILES = {
    "Core/IThing.cs": "namespace Acme.Core; public interface IThing { void Run(); }\n",
    "Infra/Thing.cs": (
        "using Acme.Core;\n"
        "namespace Acme.Infra;\n"
        "public class Thing : IThing { public void Run() {} }\n"
    ),
    "Infra/Consumer.cs": (
        "using Acme.Core;\n"
        "namespace Acme.Infra;\n"
        "public class Consumer { private readonly IThing _thing;\n"
        "  public Consumer(IThing thing) { _thing = thing; } }\n"
    ),
}


def _extract(tmp_path: Path, roots: list[str], extra: list[Path] = ()):
    names = list(extra)
    for root in roots:
        for rel, body in _FILES.items():
            p = tmp_path / root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body)
            names.append(Path(root) / rel)
    old = os.getcwd()
    try:
        os.chdir(tmp_path)
        return extract(names, cache_root=Path(tempfile.mkdtemp()))
    finally:
        os.chdir(old)


def _norm(path: object) -> str:
    return str(path).replace("\\", "/")


def _ithing(result, root: str) -> str:
    ids = [
        n["id"] for n in result["nodes"]
        if n.get("label") == "IThing" and _norm(n.get("source_file")).startswith(f"{root}/")
    ]
    assert len(ids) == 1, ids
    return ids[0]


def _targets(result, relation: str, root: str) -> set[str]:
    by_id = {n["id"]: n for n in result["nodes"]}
    return {
        e["target"] for e in result["edges"]
        if e["relation"] == relation
        and _norm((by_id.get(e["source"]) or {}).get("source_file")).startswith(f"{root}/")
        and (by_id.get(e["target"]) or {}).get("label") == "IThing"
    }


def test_twin_checkouts_bind_to_their_own_copy(tmp_path):
    result = _extract(tmp_path, ["app", "app-feature"])
    for root in ("app", "app-feature"):
        own = _ithing(result, root)
        assert _targets(result, "implements", root) == {own}
        assert _targets(result, "references", root) == {own}


def test_single_checkout_still_resolves(tmp_path):
    result = _extract(tmp_path, ["app"])
    own = _ithing(result, "app")
    assert _targets(result, "implements", "app") == {own}
    assert _targets(result, "references", "app") == {own}


def test_unrelated_folder_binds_to_the_canonical_copy(tmp_path):
    # Nothing nearer decides for a folder outside both copies, so the
    # canonical clone (``app``, not ``app-feature``) is the default.
    web = tmp_path / "web" / "Startup.cs"
    web.parent.mkdir(parents=True)
    web.write_text(
        "using Acme.Core;\n"
        "namespace Acme.Web;\n"
        "public class Startup { private readonly IThing _thing;\n"
        "  public Startup(IThing thing) { _thing = thing; } }\n"
    )
    result = _extract(tmp_path, ["app", "app-feature"], extra=[Path("web/Startup.cs")])
    assert _targets(result, "references", "web") == {_ithing(result, "app")}
