"""Regression tests for CommonJS require() calls nested in expressions (#5731)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import networkx as nx
import pytest

from graphify.affected import affected_nodes
from graphify.build import build
from graphify.extract import _file_node_id, _file_stem, _make_id, collect_files, extract


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _extract_dir(tmp_path: Path, files: dict[str, str]) -> dict:
    paths = [_write(tmp_path / rel, body) for rel, body in files.items()]
    return extract(paths, cache_root=tmp_path / "cache", root=tmp_path, parallel=False)


def _imports_from(graph: dict, source_id: str | None = None) -> list[dict]:
    return [
        edge
        for edge in graph["edges"]
        if edge["relation"] == "imports_from"
        and (source_id is None or edge["source"] == source_id)
    ]


def _symbol_imports(graph: dict, source_id: str | None = None) -> list[dict]:
    return [
        edge
        for edge in graph["edges"]
        if edge["relation"] == "imports"
        and (source_id is None or edge["source"] == source_id)
    ]


def test_exact_issue_5731_reproduction_extract_update_path_affected(tmp_path: Path) -> None:
    """Exact #5731 repro: require() in array literal creates main.cjs -> b.cjs edge."""
    _write(tmp_path / "a.cjs", 'module.exports = { name: "a" };\n')
    _write(tmp_path / "b.cjs", 'module.exports = { name: "b" };\n')
    _write(
        tmp_path / "main.cjs",
        'const one = require("./a.cjs");\n\n'
        "const rules = [\n"
        '  require("./b.cjs"),\n'
        "];\n\n"
        "module.exports = { one, rules };\n",
    )

    files = collect_files(tmp_path)
    first = extract(files, cache_root=tmp_path / "cache", root=tmp_path, parallel=False)
    second = extract(files, cache_root=tmp_path / "cache", root=tmp_path, parallel=False)

    assert first["nodes"] == second["nodes"]
    assert first["edges"] == second["edges"]

    main_id = _file_node_id(Path("main.cjs"))
    b_id = _file_node_id(Path("b.cjs"))
    a_id = _file_node_id(Path("a.cjs"))

    nodes_by_id = {n["id"]: n for n in first["nodes"]}
    assert b_id in nodes_by_id
    assert nodes_by_id[b_id]["source_file"] == "b.cjs"

    edges_to_b = [e for e in _imports_from(first, main_id) if e["target"] == b_id]
    assert len(edges_to_b) == 1
    assert edges_to_b[0]["confidence"] == "EXTRACTED"
    assert edges_to_b[0]["source_file"] == "main.cjs"
    assert edges_to_b[0]["source_location"] == "L4"

    assert any(e["target"] == a_id for e in _imports_from(first, main_id))
    assert not _symbol_imports(first, main_id)

    # Also verify CLI `graphify update .`, path, and affected reachability.
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.endswith("_API_KEY") and k != "GRAPHIFY_BACKEND"
    }
    env["GRAPHIFY_BACKEND"] = "none"
    proc = subprocess.run(
        [sys.executable, "-m", "graphify", "update", "."],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout

    persisted = json.loads((tmp_path / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    b_links = [
        link
        for link in persisted["links"]
        if link["source"] == main_id and link["target"] == b_id
    ]
    assert len(b_links) == 1
    assert b_links[0]["relation"] == "imports_from"

    graph = build([first])
    assert nx.has_path(graph, main_id, b_id)
    hit_ids = {hit.node_id for hit in affected_nodes(graph, b_id, depth=2)}
    assert main_id in hit_ids


@pytest.mark.parametrize(
    "source_body",
    [
        'const x = [require("./a")];\n',
        'const x = [[require("./a")]];\n',
        'const x = { plugin: require("./a") };\n',
        'const x = { rules: [require("./a")] };\n',
        'const x = wrap(require("./a"));\n',
        'const x = (prepare(), require("./a"));\n',
        'const x = (require("./a"));\n',
        'const x = flag && require("./a");\n',
        'const x = [require(`./a`)];\n',
        'require("./a");\n',
        'module.exports = { plugin: require("./a") };\n',
        'export default [require("./a")];\n',
        'class Host { rules = [require("./a")]; }\n',
    ],
)
def test_nested_static_require_expressions_emit_module_edge(
    tmp_path: Path, source_body: str
) -> None:
    graph = _extract_dir(
        tmp_path,
        {
            "a.js": "module.exports = { ok: true };\n",
            "main.js": source_body,
        },
    )
    main_id = _file_node_id(Path("main.js"))
    a_id = _file_node_id(Path("a.js"))
    edges = [e for e in _imports_from(graph, main_id) if e["target"] == a_id]
    assert len(edges) == 1, f"expected 1 imports_from edge for {source_body!r}, got {edges}"
    assert not _symbol_imports(graph, main_id)


def test_typescript_nested_and_cast_require_expressions(tmp_path: Path) -> None:
    graph = _extract_dir(
        tmp_path,
        {
            "a.ts": "export const a = 1;\n",
            "b.ts": "export const b = 2;\n",
            "main.ts": (
                'const first = require("./a") as unknown;\n'
                'const rules = [require("./b")];\n'
            ),
        },
    )
    main_id = _file_node_id(Path("main.ts"))
    targets = {e["target"] for e in _imports_from(graph, main_id)}
    assert {_file_node_id(Path("a.ts")), _file_node_id(Path("b.ts"))} <= targets


def test_conditional_and_multiple_nested_requires_find_all_targets(tmp_path: Path) -> None:
    graph = _extract_dir(
        tmp_path,
        {
            "a.js": "module.exports = 1;\n",
            "b.js": "module.exports = 2;\n",
            "c.js": "module.exports = 3;\n",
            "main.js": (
                "const picked = flag ? require('./a') : require('./b');\n"
                "const registry = {\n"
                "  first: require('./a'),\n"
                "  nested: [require('./c')],\n"
                "};\n"
            ),
        },
    )
    main_id = _file_node_id(Path("main.js"))
    edges = _imports_from(graph, main_id)
    targets = {e["target"] for e in edges}
    assert targets == {
        _file_node_id(Path("a.js")),
        _file_node_id(Path("b.js")),
        _file_node_id(Path("c.js")),
    }
    locs_c = [e["source_location"] for e in edges if e["target"] == _file_node_id(Path("c.js"))]
    assert locs_c == ["L4"]


def test_direct_destructured_alias_and_accessor_compatibility(tmp_path: Path) -> None:
    graph = _extract_dir(
        tmp_path,
        {
            "mod.js": "exports.A = 1;\nexports.B = 2;\n",
            "direct.js": 'const mod = require("./mod");\n',
            "destr.js": 'const { A } = require("./mod");\n',
            "aliased.js": 'const { A: LocalA } = require("./mod");\n',
            "accessor.js": 'const B = require("./mod").B;\n',
        },
    )
    mod_id = _file_node_id(Path("mod.js"))
    mod_stem = _file_stem(Path("mod.js"))

    # Direct require: module edge only, no shadow node.
    direct_id = _file_node_id(Path("direct.js"))
    assert [e["target"] for e in _imports_from(graph, direct_id)] == [mod_id]
    assert not _symbol_imports(graph, direct_id)
    assert _make_id(_file_stem(Path("direct.js")), "mod") not in {
        n["id"] for n in graph["nodes"]
    }

    # Destructured require: module edge + symbol edge.
    destr_id = _file_node_id(Path("destr.js"))
    assert [e["target"] for e in _imports_from(graph, destr_id)] == [mod_id]
    assert [e["target"] for e in _symbol_imports(graph, destr_id)] == [_make_id(mod_stem, "A")]

    # Aliased destructuring: symbol edge targets exported `A`, not `LocalA`.
    aliased_id = _file_node_id(Path("aliased.js"))
    assert [e["target"] for e in _imports_from(graph, aliased_id)] == [mod_id]
    assert [e["target"] for e in _symbol_imports(graph, aliased_id)] == [_make_id(mod_stem, "A")]

    # Accessor require: module edge + property symbol edge.
    accessor_id = _file_node_id(Path("accessor.js"))
    assert [e["target"] for e in _imports_from(graph, accessor_id)] == [mod_id]
    assert [e["target"] for e in _symbol_imports(graph, accessor_id)] == [_make_id(mod_stem, "B")]


def test_wrapped_destructure_does_not_invent_symbol_import(tmp_path: Path) -> None:
    graph = _extract_dir(
        tmp_path,
        {
            "mod.js": "exports.A = 1;\n",
            "main.js": 'const { A } = wrap(require("./mod"));\n',
        },
    )
    main_id = _file_node_id(Path("main.js"))
    assert [e["target"] for e in _imports_from(graph, main_id)] == [_file_node_id(Path("mod.js"))]
    assert not _symbol_imports(graph, main_id)


@pytest.mark.parametrize(
    "source_body",
    [
        "const x = [require(modPath)];\n",
        'const x = [require("./" + name)];\n',
        "const x = [require(`./${name}`)];\n",
        'const x = [loader("./a")];\n',
        'const x = [object.require("./a")];\n',
        'const x = [require(modPath, "./a")];\n',
        '// const x = [require("./a")];\n',
        'const text = "require(\\"./a\\")";\n',
    ],
)
def test_dynamic_non_require_and_text_forms_do_not_emit_local_edges(
    tmp_path: Path, source_body: str
) -> None:
    graph = _extract_dir(
        tmp_path,
        {
            "a.js": "module.exports = 1;\n",
            "main.js": source_body,
        },
    )
    main_id = _file_node_id(Path("main.js"))
    assert _imports_from(graph, main_id) == []
    assert _symbol_imports(graph, main_id) == []


def test_missing_nested_relative_require_uses_portable_ref_target(tmp_path: Path) -> None:
    graph = _extract_dir(
        tmp_path,
        {
            "src/main.js": 'const rules = [require("./missing")];\n',
        },
    )
    main_id = _file_node_id(Path("src/main.js"))
    assert [e["target"] for e in _imports_from(graph, main_id)] == [_make_id("ref", "./missing")]
    checkout = _make_id(str(tmp_path))
    leaked = [
        endpoint
        for e in graph["edges"]
        for endpoint in (e["source"], e["target"])
        if checkout in endpoint
    ] + [n["id"] for n in graph["nodes"] if checkout in n["id"]]
    assert leaked == []


def test_scope_ownership_and_closure_boundaries(tmp_path: Path) -> None:
    graph = _extract_dir(
        tmp_path,
        {
            "eager.js": "module.exports = 1;\n",
            "lazy.js": "module.exports = 2;\n",
            "ret.js": "module.exports = 3;\n",
            "arr_cb.js": "module.exports = 4;\n",
            "arrow.js": "module.exports = 5;\n",
            "main.js": (
                'const rules = [require("./eager"), () => require("./arr_cb")];\n'
                'const fnRules = [function () { return require("./arr_cb"); }];\n'
                'const wrapped = wrap(require("./eager"), () => require("./lazy"));\n'
                "function load() {\n"
                '  return [require("./ret")];\n'
                "}\n"
                'const arrowLoad = () => require("./arrow");\n'
            ),
        },
    )
    main_id = _file_node_id(Path("main.js"))
    main_stem = _file_stem(Path("main.js"))
    wrapped_id = _make_id(main_stem, "wrapped")
    load_id = _make_id(main_stem, "load")
    arrow_id = _make_id(main_stem, "arrowLoad")

    eager_id = _file_node_id(Path("eager.js"))
    lazy_id = _file_node_id(Path("lazy.js"))
    ret_id = _file_node_id(Path("ret.js"))
    arr_cb_id = _file_node_id(Path("arr_cb.js"))
    arrow_target_id = _file_node_id(Path("arrow.js"))

    main_targets = {e["target"] for e in _imports_from(graph, main_id)}
    assert eager_id in main_targets
    assert lazy_id not in main_targets
    assert ret_id not in main_targets
    assert arr_cb_id not in main_targets
    assert arrow_target_id not in main_targets

    assert {e["target"] for e in _imports_from(graph, wrapped_id)} == {lazy_id}
    assert {e["target"] for e in _imports_from(graph, load_id)} == {ret_id}
    assert {e["target"] for e in _imports_from(graph, arrow_id)} == {arrow_target_id}


def test_top_level_anonymous_callback_and_function_body_no_duplicates(tmp_path: Path) -> None:
    graph = _extract_dir(
        tmp_path,
        {
            "a.js": "module.exports = 1;\n",
            "b.js": "module.exports = 2;\n",
            "main.js": (
                "register(() => {\n"
                '  const items = [require("./a")];\n'
                "  return items;\n"
                "});\n"
                "function fn() {\n"
                '  const items = [require("./b")];\n'
                "  return items;\n"
                "}\n"
            ),
        },
    )
    main_id = _file_node_id(Path("main.js"))
    fn_id = _make_id(_file_stem(Path("main.js")), "fn")
    a_id = _file_node_id(Path("a.js"))
    b_id = _file_node_id(Path("b.js"))

    assert [e["target"] for e in _imports_from(graph, main_id)] == [a_id]
    assert [e["target"] for e in _imports_from(graph, fn_id)] == [b_id]


def test_incremental_update_matches_clean_full_build(tmp_path: Path) -> None:
    inc_dir = tmp_path / "inc"
    full_dir = tmp_path / "full"
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.endswith("_API_KEY") and k != "GRAPHIFY_BACKEND"
    }
    env["GRAPHIFY_BACKEND"] = "none"

    for root in (inc_dir, full_dir):
        _write(root / "a.cjs", 'module.exports = { name: "a" };\n')
        _write(root / "b.cjs", 'module.exports = { name: "b" };\n')

    _write(
        inc_dir / "main.cjs",
        'const one = require("./a.cjs");\nconst rules = [];\nmodule.exports = { one, rules };\n',
    )
    first = subprocess.run(
        [sys.executable, "-m", "graphify", "update", "."],
        cwd=inc_dir,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert first.returncode == 0, first.stderr + first.stdout

    final_main = (
        'const one = require("./a.cjs");\n\n'
        "const rules = [\n"
        '  require("./b.cjs"),\n'
        "];\n\n"
        "module.exports = { one, rules };\n"
    )
    _write(inc_dir / "main.cjs", final_main)
    _write(full_dir / "main.cjs", final_main)

    second = subprocess.run(
        [sys.executable, "-m", "graphify", "update", "."],
        cwd=inc_dir,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert second.returncode == 0, second.stderr + second.stdout
    full = subprocess.run(
        [sys.executable, "-m", "graphify", "update", "."],
        cwd=full_dir,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert full.returncode == 0, full.stderr + full.stdout

    inc_graph = json.loads((inc_dir / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    full_graph = json.loads((full_dir / "graphify-out" / "graph.json").read_text(encoding="utf-8"))

    assert {n["id"] for n in inc_graph["nodes"]} == {n["id"] for n in full_graph["nodes"]}
    assert {
        (l["source"], l["target"], l["relation"], l.get("source_location"))
        for l in inc_graph["links"]
    } == {
        (l["source"], l["target"], l["relation"], l.get("source_location"))
        for l in full_graph["links"]
    }
