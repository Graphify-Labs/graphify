"""A re-extracted C# file must bind its types to declarations in unchanged files.

``_resolve_csharp_type_references`` and ``_resolve_cross_file_csharp_imports``
only saw the changed batch, so an incremental rebuild turned every base,
``using`` and type reference into an unchanged file into a sourceless stub.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from graphify.watch import _rebuild_code

LIB = (
    "namespace Acme.Lib;\n"
    "public interface IThing { void Run(); }\n"
    "public class Base { }\n"
    "public class Helper { public static void Go() {} public class Inner { } }\n"
)
# An enum case and a property that share a type's name must not pass for the type.
DECOYS = (
    "namespace Acme.Lib;\n"
    "public enum Kind { Helper, Widget }\n"
    "public class Holder { public int Widget { get; set; } }\n"
)
WIDGET = "namespace Acme.Lib;\npublic class Widget { }\n"
USER = (
    "using Acme.Lib;\n"
    "using Alias = Acme.Lib.Helper;\n"
    "namespace Acme.App;\n"
    "public class User : Base, IThing {\n"
    "    private Widget w; private Alias a; private Helper.Inner i;\n"
    "    public void Run() { Helper.Go(); }\n"
    "}\n"
)
ADDED = (
    "using Acme.Lib;\nnamespace Acme.App;\n"
    "public class Added : IThing { private Helper h; public void Run() { } }\n"
)
CORPUS = {
    "lib/Lib.cs": LIB, "lib/Decoys.cs": DECOYS, "lib/Widget.cs": WIDGET, "app/User.cs": USER,
}
RELATIONS = {"implements", "inherits", "references", "imports", "calls", "dispatches_to"}


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _edges(root: Path) -> set[tuple]:
    """Edges by endpoint label, with whether the target is a real definition.

    A namespace node belongs to whichever file was extracted last, so its
    source file is not compared.
    """
    graph = json.loads((root / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    nodes = {n["id"]: n for n in graph["nodes"]}

    def end(nid: str) -> tuple:
        node = nodes[nid]
        source = node.get("source_file") or "STUB"
        return node.get("label"), "namespace" if node.get("type") == "namespace" else source

    return {
        (end(e["source"]), e["relation"], end(e["target"]))
        for e in graph.get("links", graph.get("edges", []))
        if e["relation"] in RELATIONS
    }


@pytest.mark.parametrize("change", [
    {"app/User.cs": USER + "// edited\n"},
    {"app/Added.cs": ADDED},
    {"lib/Lib.cs": LIB + "// edited\n"},
], ids=["edit-user", "add-implementer", "edit-library"])
@pytest.mark.parametrize("incremental", [False, True], ids=["paths", "manifest"])
def test_incremental_csharp_edges_match_a_full_build(tmp_path, monkeypatch, change, incremental):
    full, inc = tmp_path / "full", tmp_path / "inc"
    _write(full, {**CORPUS, **change})
    monkeypatch.chdir(full)
    assert _rebuild_code(Path("."), force=True)

    _write(inc, CORPUS)
    monkeypatch.chdir(inc)
    assert _rebuild_code(Path("."), force=True)
    _write(inc, change)
    kwargs = {"incremental": True} if incremental else {"changed_paths": [Path(p) for p in change]}
    assert _rebuild_code(Path("."), **kwargs)

    expected = _edges(full)
    assert (("User", "app/User.cs"), "implements", ("IThing", "lib/Lib.cs")) in expected
    assert _edges(inc) == expected
