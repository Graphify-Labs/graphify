"""A sourceless type stub must keep a full build's id on an incremental run.

A type no file defines (Swift ``Int``, Scala ``String``) is a sourceless stub.
When two files reference it, a full build salts one copy per file
(``a_swift_int``, ``b_swift_int``); a single referencing file keeps the bare
``int``. An incremental run re-extracted the edited file alone, so its copy
went back to ``int`` while the other file stayed salted, and deleting one of
two holders left the survivor salted (#5797). The stored stub has no
``source_file``, so the id-collision partner search never saw it. Each
end-to-end test compares the incremental graph with a fresh full build of the
same tree.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_LLM_ENV_KEYS = (
    "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
    "MOONSHOT_API_KEY", "DEEPSEEK_API_KEY", "OLLAMA_BASE_URL",
    "AWS_PROFILE", "AWS_REGION", "AWS_DEFAULT_REGION", "AWS_ACCESS_KEY_ID",
)

_COMMANDS = {
    "update": ["update", "."],
    "extract": ["extract", ".", "--code-only", "--no-cluster"],
}


def _run(project: Path, command: str) -> None:
    env = {k: v for k, v in os.environ.items() if k not in _LLM_ENV_KEYS}
    env["GRAPHIFY_BACKEND"] = "none"
    result = subprocess.run(
        [sys.executable, "-m", "graphify", *_COMMANDS[command]],
        cwd=project, capture_output=True, text=True, env=env,
    )
    assert result.returncode == 0, result.stderr


def _shape(project: Path, command: str) -> tuple[set[str], set[tuple[str, str, str]]]:
    graph = json.loads((project / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    edges = {
        (edge["source"], edge["target"], edge["relation"])
        for edge in graph.get("links", graph.get("edges", []))
    }
    nodes = {node["id"] for node in graph["nodes"]}
    if command == "extract":
        # A repeated `graphify extract` keeps a sourceless stub nothing references
        # any more (#5726), here the old copy of a deleted or re-salted stub. That
        # is not what these tests are about, so such orphans are left out.
        linked = {end for source, target, _ in edges for end in (source, target)}
        nodes -= {
            node["id"] for node in graph["nodes"]
            if not node.get("source_file") and node["id"] not in linked
        }
    return nodes, edges


def _apply(root: Path, files: "dict[str, str | None]") -> None:
    """Write ``files``; a ``None`` value deletes the file."""
    for rel, text in files.items():
        path = root.joinpath(*rel.split("/"))
        if text is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


_SWIFT_A = "class A { func a(x: String) -> Int { return 1 } }\n"
_SWIFT_B = "class B { func b(x: String) -> Int { return 2 } }\n"
_SWIFT_C = "class C { func c(x: String) -> Int { return 3 } }\n"
_SCALA_A = "class A { def a(x: String): Int = 1 }\n"
_SCALA_B = "class B { def b(x: String): Int = 2 }\n"

# name -> (initial tree, change). The change edits, adds (new key) or deletes (None).
_CASES: "dict[str, tuple[dict[str, str], dict[str, str | None]]]" = {
    # The reported case: one of two holders is edited and still references the types.
    "swift-edit-one-of-two": (
        {"A.swift": _SWIFT_A, "B.swift": _SWIFT_B},
        {"A.swift": _SWIFT_A + "// edited\n"},
    ),
    "scala-edit-one-of-two": (
        {"A.scala": _SCALA_A, "B.scala": _SCALA_B},
        {"A.scala": _SCALA_A + "// edited\n"},
    ),
    # One of two holders is deleted: the survivor is the only one left, so bare.
    "swift-delete-one-of-two": (
        {"A.swift": _SWIFT_A, "B.swift": _SWIFT_B},
        {"B.swift": None},
    ),
    # The edited file stops referencing the types: the other holder goes bare.
    "swift-edit-drops-the-reference": (
        {"A.swift": _SWIFT_A, "B.swift": _SWIFT_B},
        {"A.swift": "class A { func a() { } }\n"},
    ),
    # Same edit with two other holders: both stay salted, neither is re-extracted.
    "swift-edit-drops-the-reference-two-remain": (
        {"A.swift": _SWIFT_A, "B.swift": _SWIFT_B, "C.swift": _SWIFT_C},
        {"A.swift": "class A { func a() { } }\n"},
    ),
    # One of three is deleted: the two left stay salted.
    "swift-delete-one-of-three": (
        {"A.swift": _SWIFT_A, "B.swift": _SWIFT_B, "C.swift": _SWIFT_C},
        {"C.swift": None},
    ),
    # A third file joins two salted holders: its copy is salted as well.
    "swift-add-a-third-holder": (
        {"A.swift": _SWIFT_A, "B.swift": _SWIFT_B},
        {"C.swift": _SWIFT_C},
    ),
    # B is re-extracted as the last other holder of Int; its String stub, which
    # the untouched C also holds, must stay salted.
    "swift-partner-keeps-its-other-stubs": (
        {
            "A.swift": "class A { func a() -> Int { return 1 } }\n",
            "B.swift": _SWIFT_B,
            "C.swift": "class C { func c(x: String) { } }\n",
        },
        {"A.swift": None},
    ),
    # A.swift's own stub is the bare id of a type named `A_Swift_Int`, which only
    # looks like a salted `Int`: B.swift is the single holder of `Int`, so bare.
    "swift-type-name-that-looks-salted": (
        {
            "A.swift": "class A { func a() -> A_Swift_Int { fatalError() } }\n",
            "B.swift": "class B { func b() -> Int { return 2 } }\n",
        },
        {"B.swift": "class B { func b() -> Int { return 2 } }\n// edited\n"},
    ),
    # A type the project does not define, in languages whose built-ins are not stubs.
    "rust-edit-one-of-two": (
        {
            "src/a.rs": "pub fn a(x: Foo) -> Bar { todo!() }\n",
            "src/b.rs": "pub fn b(x: Foo) -> Bar { todo!() }\n",
        },
        {"src/a.rs": "pub fn a(x: Foo) -> Bar { todo!() }\n// edited\n"},
    ),
    "go-delete-one-of-two": (
        {
            "go.mod": "module ex\n\ngo 1.21\n",
            "a.go": "package main\n\nfunc a(x Foo) Bar { return Bar{} }\n",
            "b.go": "package main\n\nfunc b(x Foo) Bar { return Bar{} }\n",
        },
        {"b.go": None},
    ),
}


@pytest.mark.parametrize("command", sorted(_COMMANDS))
@pytest.mark.parametrize("case", sorted(_CASES))
def test_type_stub_ids_match_a_full_build(tmp_path: Path, case: str, command: str) -> None:
    before, change = _CASES[case]

    incremental = tmp_path / "incremental"
    _apply(incremental, before)
    _run(incremental, command)
    _apply(incremental, change)
    _run(incremental, command)

    full = tmp_path / "full"
    _apply(full, {rel: text for rel, text in {**before, **change}.items() if text is not None})
    _run(full, command)

    inc_nodes, inc_edges = _shape(incremental, command)
    full_nodes, full_edges = _shape(full, command)
    assert inc_edges == full_edges, (
        f"only incremental: {sorted(inc_edges - full_edges)}; "
        f"only full build: {sorted(full_edges - inc_edges)}"
    )
    assert inc_nodes == full_nodes, (
        f"only incremental: {sorted(inc_nodes - full_nodes)}; "
        f"only full build: {sorted(full_nodes - inc_nodes)}"
    )


def _identity(root: Path):
    def identity(source: str) -> "str | None":
        if not source:
            return None
        path = Path(source)
        if not path.is_absolute():
            path = root / path
        return Path(os.path.abspath(path)).as_posix()
    return identity


def _stored(*files: str) -> tuple[list[dict], list[dict]]:
    """A stored graph where each of ``files`` holds a salted ``Int`` stub."""
    from graphify.ids import make_id

    nodes: list[dict] = []
    edges: list[dict] = []
    for rel in files:
        owner = "fn_of_" + make_id(rel)  # not path-prefixed: only the stub is salted
        stub = make_id(rel) + "_int"
        nodes.append({"id": owner, "label": ".fn()", "source_file": rel})
        nodes.append({"id": stub, "label": "Int", "source_file": ""})
        edges.append({"source": owner, "target": stub, "relation": "references", "source_file": rel})
    return nodes, edges


def test_salted_stub_holders_reads_the_owner_from_the_stubs_edges(tmp_path: Path) -> None:
    from graphify.watch import _salted_stub_holders

    root = tmp_path.resolve()
    nodes, edges = _stored("A.swift", "sub/B.swift")
    # A bare stub two files reference, a sourceless node whose id looks prefixed
    # but is referenced from another file, and a bare stub of a type whose own
    # name starts like its file's path: none of them is salted.
    nodes += [
        {"id": "string", "label": "String", "source_file": ""},
        {"id": "a_swift_other", "label": "Other", "source_file": ""},
        {"id": "a_swift_widget", "label": "A_Swift_Widget", "source_file": ""},
    ]
    edges += [
        {"source": "fn_of_a_swift", "target": "string", "relation": "references",
         "source_file": "A.swift"},
        {"source": "fn_of_sub_b_swift", "target": "string", "relation": "references",
         "source_file": "sub/B.swift"},
        {"source": "fn_of_sub_b_swift", "target": "a_swift_other", "relation": "references",
         "source_file": "sub/B.swift"},
        {"source": "fn_of_a_swift", "target": "a_swift_widget", "relation": "references",
         "source_file": "A.swift"},
    ]

    holders = _salted_stub_holders(nodes, edges, _identity(root), root)

    assert holders == {
        "int": {(root / "A.swift").as_posix(), (root / "sub/B.swift").as_posix()},
    }


@pytest.mark.parametrize(
    ("holders", "target", "deleted", "expected"),
    [
        (["A.swift", "B.swift"], "A.swift", [], ["B.swift"]),             # last other holder
        (["A.swift", "B.swift", "C.swift"], "A.swift", [], []),           # two others remain
        (["A.swift", "B.swift"], "D.swift", ["B.swift"], ["A.swift"]),    # deleted holder
        (["A.swift", "B.swift"], "D.swift", [], []),                      # target holds no stub
    ],
)
def test_collision_partners_join_only_the_last_other_stub_holder(
    tmp_path: Path, holders: list[str], target: str, deleted: list[str], expected: list[str]
) -> None:
    from graphify.watch import _id_collision_partners

    root = tmp_path.resolve()
    live = [rel for rel in {*holders, target} if rel not in deleted]
    _apply(root, {rel: "" for rel in live})
    nodes, edges = _stored(*holders)

    partners = _id_collision_partners(
        [root / target],
        {(root / rel).as_posix() for rel in deleted},
        [root / rel for rel in sorted(live)],
        nodes,
        _identity(root),
        root,
        set(),
        edges,
    )

    assert [p.relative_to(root).as_posix() for p in partners] == expected


def test_context_stub_id_salts_a_lone_batch_stub_but_not_a_real_definition(tmp_path: Path) -> None:
    from graphify.extractors.resolution import _disambiguate_colliding_node_ids

    a = str(tmp_path / "A.swift")
    nodes = [
        {"id": "a_fn", "label": ".fn()", "source_file": a},
        {"id": "int", "label": "Int", "source_file": "", "origin_file": a},
        {"id": "string", "label": "String", "source_file": "", "origin_file": a},
        {"id": "real", "label": "Real", "source_file": a},
    ]
    edges = [
        {"source": "a_fn", "target": "int", "relation": "references", "source_file": a},
        {"source": "a_fn", "target": "string", "relation": "references", "source_file": a},
        {"source": "a_fn", "target": "real", "relation": "references", "source_file": a},
    ]

    _disambiguate_colliding_node_ids(
        nodes, edges, [], tmp_path, context_stub_ids={"int", "real"},
    )

    # `int` is held salted outside the batch; `string` is not; `real` is a
    # source-backed definition, never a stub.
    assert [n["id"] for n in nodes] == ["a_fn", "a_swift_int", "string", "real"]
    assert [e["target"] for e in edges] == ["a_swift_int", "string", "real"]
