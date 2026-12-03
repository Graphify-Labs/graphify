"""Tests for #5658: Python enclosing-scope variable shadowing and nested-def
cross-file reachability in `indirect_call` resolution.

1. A variable bound in any enclosing Python function scope (parameter, local
   assignment, `for` target, `with ... as`, `except ... as`, walrus `:=`)
   captures by LEGB lexical scope, so referencing that bare name inside a nested
   function or lambda is a local value — never a corpus-wide `indirect_call`
   to a same-named callable (even a top-level function in another module).
2. A callable nested inside another non-class function (`a.<locals>.b`) cannot
   be imported or referenced by bare name from another module (nor from an
   unrelated top-level function in the same file), on both full and incremental
   builds.
"""

from __future__ import annotations

from pathlib import Path

from graphify.extract import extract


def _extract(tmp_path: Path, files: dict[str, str]) -> dict:
    paths = []
    for rel, body in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
        paths.append(p)
    return extract(sorted(paths), cache_root=tmp_path / ".cache", root=tmp_path, parallel=False)


def _indirect_pairs(result: dict) -> set[tuple[str, str]]:
    return {
        (e["source"], e["target"])
        for e in result["edges"]
        if e.get("relation") == "indirect_call"
    }


def _node_by_label(result: dict, label: str) -> list[dict]:
    return [n for n in result["nodes"] if n.get("label") == label]


def test_repro_5658_captured_variable_emits_no_indirect_call_to_nested_def(
    tmp_path: Path,
) -> None:
    """Exact #5658 repro: captured `source` variable must not match nested `def source()`."""
    result = _extract(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/cli.py": (
                "def placeholder(graph):\n"
                "    def source(record):\n"
                '        return record.get("source_file", "")\n'
                "    return [n for n in graph if source(n)]\n"
            ),
            "pkg/walker.py": (
                "def read_text(node, source):\n"
                "    return source[node.start:node.end]\n\n"
                "def extract_file(path):\n"
                "    source = path.read_bytes()\n"
                "    def walk(node):\n"
                "        return read_text(node, source)\n"
                "    return walk\n"
            ),
        },
    )
    walk_nid = _node_by_label(result, "walk()")[0]["id"]
    source_nid = _node_by_label(result, "source()")[0]["id"]
    assert (walk_nid, source_nid) not in _indirect_pairs(result)


def test_captured_variable_emits_no_indirect_call_to_top_level_module_fn(
    tmp_path: Path,
) -> None:
    """Enclosing local variable capture must also shadow a single top-level callable."""
    result = _extract(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/top_level.py": "def source(arg):\n    return arg\n",
            "pkg/walker.py": (
                "def read_text(node, source):\n"
                "    return source[node.start:node.end]\n\n"
                "def extract_file(path):\n"
                "    source = path.read_bytes()\n"
                "    def walk(node):\n"
                "        return read_text(node, source)\n"
                "    return walk\n"
            ),
        },
    )
    walk_nid = _node_by_label(result, "walk()")[0]["id"]
    source_nid = _node_by_label(result, "source()")[0]["id"]
    assert (walk_nid, source_nid) not in _indirect_pairs(result)


def test_enclosing_param_for_with_except_and_deep_nesting_shadow(tmp_path: Path) -> None:
    """All Python enclosing bindings shadow cross-file bare-name callbacks across nesting."""
    result = _extract(
        tmp_path,
        {
            "callbacks.py": "def target(x):\n    return x\n",
            "cases.py": (
                "def use(cb):\n    return cb\n\n"
                "def by_param(target):\n"
                "    def inner():\n"
                "        return use(target)\n"
                "    return inner\n\n"
                "def by_for(xs):\n"
                "    for target in xs:\n"
                "        def inner():\n"
                "            return use(target)\n"
                "        inner()\n\n"
                "def by_with(ctx):\n"
                "    with ctx() as target:\n"
                "        def inner():\n"
                "            return use(target)\n"
                "        inner()\n\n"
                "def by_except():\n"
                "    try:\n"
                "        pass\n"
                "    except Exception as target:\n"
                "        def inner():\n"
                "            return use(target)\n"
                "        inner()\n\n"
                "def deep_nested(seq):\n"
                "    target = seq[0]\n"
                "    def middle():\n"
                "        def inner():\n"
                "            return (lambda _x: use(target))(0)\n"
                "        return inner\n"
                "    return middle\n"
            ),
        },
    )
    target_nid = _node_by_label(result, "target()")[0]["id"]
    assert all(tgt != target_nid for _, tgt in _indirect_pairs(result))


def test_unreachable_nested_def_blocked_cross_file_and_on_incremental(tmp_path: Path) -> None:
    """Even an unshadowed bare reference in another file cannot bind to `outer.<locals>.inner`."""
    files = {
        "owner.py": (
            "def placeholder():\n"
            "    def hidden_source(x):\n"
            "        return x\n"
            "    return hidden_source\n\n"
            "def unrelated_in_owner(forward):\n"
            "    return forward(hidden_source)\n"
        ),
        "caller.py": (
            "def forward(fn):\n    return fn\n\n"
            "def use_unshadowed():\n"
            "    return forward(hidden_source)\n"
        ),
    }
    full = _extract(tmp_path, files)
    nested_nid = _node_by_label(full, "hidden_source()")[0]["id"]
    placeholder_nid = _node_by_label(full, "placeholder()")[0]["id"]
    unrelated_nid = _node_by_label(full, "unrelated_in_owner()")[0]["id"]
    caller_nid = _node_by_label(full, "use_unshadowed()")[0]["id"]
    full_ind = _indirect_pairs(full)
    # The enclosing function returning its own nested helper IS valid:
    assert (placeholder_nid, nested_nid) in full_ind
    # Neither another module nor an unrelated top-level fn in owner.py may reach it:
    assert (caller_nid, nested_nid) not in full_ind
    assert (unrelated_nid, nested_nid) not in full_ind

    # Same invariant when the defining file is unchanged (only in resolution_context_*).
    owner_nodes = [n for n in full["nodes"] if n.get("source_file") == "owner.py"]
    owner_edges = [e for e in full["edges"] if e.get("source_file") == "owner.py"]
    incr = extract(
        [tmp_path / "caller.py"],
        cache_root=tmp_path / ".cache_incr",
        root=tmp_path,
        parallel=False,
        resolution_context_nodes=owner_nodes,
        resolution_context_edges=owner_edges,
    )
    assert (caller_nid, nested_nid) not in _indirect_pairs(incr)


def test_unshadowed_imported_callback_in_nested_fn_still_resolves(tmp_path: Path) -> None:
    """Positive control: a genuinely imported module callback referenced inside a nested fn
    (while unrelated enclosing vars are bound) still emits `indirect_call`."""
    result = _extract(
        tmp_path,
        {
            "handlers.py": "def on_event(x):\n    return x\n",
            "mod.py": (
                "from handlers import on_event\n\n"
                "def outer(pool, payload):\n"
                "    unrelated = payload\n"
                "    def walk(item):\n"
                "        pool.submit(on_event)\n"
                "        return unrelated\n"
                "    return walk\n"
            ),
        },
    )
    walk_nid = _node_by_label(result, "walk()")[0]["id"]
    on_event_nid = _node_by_label(result, "on_event()")[0]["id"]
    assert (walk_nid, on_event_nid) in _indirect_pairs(result)


def test_same_file_outer_passing_own_nested_def_and_sibling_scope_isolation(
    tmp_path: Path,
) -> None:
    """Outer passing its own nested def keeps its edge, and a sibling binding does not shadow."""
    result = _extract(
        tmp_path,
        {
            "callbacks.py": "def on_ready(x):\n    return x\n",
            "mod.py": (
                "from callbacks import on_ready\n\n"
                "def sibling():\n"
                "    on_ready = 42\n"
                "    return on_ready\n\n"
                "def dispatcher(pool):\n"
                "    def local_cb(v):\n"
                "        return v\n"
                "    pool.submit(local_cb)\n"
                "    def inner():\n"
                "        pool.submit(on_ready)\n"
                "    return inner\n"
            ),
        },
    )
    ind = _indirect_pairs(result)
    disp_nid = _node_by_label(result, "dispatcher()")[0]["id"]
    local_cb_nid = _node_by_label(result, "local_cb()")[0]["id"]
    inner_nid = _node_by_label(result, "inner()")[0]["id"]
    on_ready_nid = _node_by_label(result, "on_ready()")[0]["id"]
    assert (disp_nid, local_cb_nid) in ind
    assert (inner_nid, on_ready_nid) in ind


def test_inner_local_import_overrides_enclosing_parameter_binding(tmp_path: Path) -> None:
    """An inner function's own import/global beats an outer param for both calls and indirect_call."""
    result = _extract(
        tmp_path,
        {
            "lib.py": "def handler(x=None):\n    return x\n",
            "caller.py": (
                "def outer(handler):\n"
                "    def inner(pool):\n"
                "        from lib import handler\n"
                "        pool.submit(handler)\n"
                "        return handler()\n"
                "    return inner\n"
            ),
        },
    )
    inner_nid = _node_by_label(result, "inner()")[0]["id"]
    handler_nid = _node_by_label(result, "handler()")[0]["id"]
    calls = {(e["source"], e["target"]) for e in result["edges"] if e.get("relation") == "calls"}
    assert (inner_nid, handler_nid) in calls
    assert (inner_nid, handler_nid) in _indirect_pairs(result)
