"""A re-extracted C# file must bind its types to declarations in unchanged files.

``_resolve_csharp_type_references`` and ``_resolve_cross_file_csharp_imports``
only saw the changed batch, so an incremental rebuild turned every base,
``using`` and type reference into an unchanged file into a sourceless stub.
Where a name has several definitions, the nearest one must win as in a full
build, which needs both sides' paths spelled the same way.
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


TWIN = {
    "Lib/Result.cs": (
        "namespace Acme.Lib;\n"
        "public class Result { public Result() { } public Result(int code) { } }\n"
        "public class Plain { }\n"
    ),
    "Lib/Log.cs": (
        "namespace Acme.Lib;\n"
        "public static class Log { public static void Write(int x) { } }\n"
        "public class Service { public void Work() { } }\n"
        "public enum Kind { Plain }\n"
    ),
    "App/RepoBase.cs": (
        "using Acme.Lib;\nnamespace Acme.App;\n"
        "public class RepoBase { protected Service inherited; protected void Audit(int x) { } }\n"
    ),
    "App/Repo.cs": (
        "using Acme.Lib;\nnamespace Acme.App;\n"
        "public class Repo : RepoBase {\n"
        "    private Service own;\n"
        "    public Result Save() {\n"
        "        Audit(1); Log.Write(1); own.Work(); inherited.Work();\n"
        "        var p = new Plain(); return new Result(1);\n"
        "    }\n"
        "}\n"
    ),
}


@pytest.mark.parametrize("checkout", ["repo", "repo-feature"])
def test_incremental_csharp_edges_stay_in_the_edited_checkout(tmp_path, monkeypatch, checkout):
    corpus = {f"{d}/{name}": text for d in ("repo", "repo-feature") for name, text in TWIN.items()}
    corpus["other/Result.cs"] = "namespace Other;\npublic class Result { }\n"
    edited = f"{checkout}/App/Repo.cs"
    change = {edited: corpus[edited] + "// edited\n"}
    full, inc = tmp_path / "full", tmp_path / "inc"
    _write(full, {**corpus, **change})
    monkeypatch.chdir(full)
    assert _rebuild_code(Path("."), force=True)

    _write(inc, corpus)
    monkeypatch.chdir(inc)
    assert _rebuild_code(Path("."), force=True)
    _write(inc, change)
    assert _rebuild_code(Path("."), changed_paths=[Path(edited)])

    expected = _edges(full)
    assert (("Repo.Save()", edited), "calls", ("Result", f"{checkout}/Lib/Result.cs")) in expected
    assert (("Repo", edited), "inherits", ("RepoBase", f"{checkout}/App/RepoBase.cs")) in expected
    assert _edges(inc) == expected


def test_decoy_members_in_a_remapped_extension_are_not_types(tmp_path, monkeypatch):
    corpus = {
        ".graphifyrc": "language.inc=.cs\n",
        "app/Decoys.inc": DECOYS, "lib/Lib.cs": LIB, "lib/Widget.cs": WIDGET, "zapp/User.cs": USER,
    }
    change = {"zapp/User.cs": USER + "// edited\n"}
    full, inc = tmp_path / "full", tmp_path / "inc"
    _write(full, {**corpus, **change})
    monkeypatch.chdir(full)
    assert _rebuild_code(Path("."), force=True)

    _write(inc, corpus)
    monkeypatch.chdir(inc)
    assert _rebuild_code(Path("."), force=True)
    _write(inc, change)
    assert _rebuild_code(Path("."), changed_paths=[Path("zapp/User.cs")])

    expected = _edges(full)
    assert (("User", "zapp/User.cs"), "references", ("Widget", "lib/Widget.cs")) in expected
    assert _edges(inc) == expected
