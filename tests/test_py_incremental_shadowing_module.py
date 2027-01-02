"""An added Python module or package must re-resolve unchanged package importers.

When ``pkg/__init__.py`` already exists and ``b.py`` has ``from pkg import mod``,
a prior incremental run resolves ``b.py`` onto ``pkg/__init__.py`` with no
unresolved placeholder. Adding ``pkg/mod.py`` or ``pkg/sub/__init__.py`` (or
shadowing ``pkg.py`` with ``pkg/__init__.py``) therefore must widen unchanged
importers so incremental output matches a fresh full build (#5727).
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


def _run(project: Path, command: str) -> str:
    env = {k: v for k, v in os.environ.items() if k not in _LLM_ENV_KEYS}
    env["GRAPHIFY_BACKEND"] = "none"
    result = subprocess.run(
        [sys.executable, "-m", "graphify", *_COMMANDS[command]],
        cwd=project, capture_output=True, text=True, env=env,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def _shape(project: Path) -> tuple[set[str], set[tuple[str, str, str]]]:
    graph = json.loads((project / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    nodes = {node["id"] for node in graph["nodes"]}
    edges = {
        (edge["source"], edge["target"], edge["relation"])
        for edge in graph.get("links", graph.get("edges", []))
    }
    return nodes, edges


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root.joinpath(*rel.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


_CASES = {
    # Issue #5727 exact repro: from pkg import mod resolves to pkg/__init__.py until pkg/mod.py is added
    "submodule-in-package": (
        {
            "pkg/__init__.py": "",
            "b.py": "from pkg import mod\n\ndef g():\n    return mod.f()\n",
        },
        {"pkg/mod.py": "def f():\n    return 1\n"},
    ),
    # from pkg import sub resolves to pkg/__init__.py until pkg/sub/__init__.py is added
    "subpackage-in-package": (
        {
            "pkg/__init__.py": "",
            "b.py": "from pkg import sub\n\ndef g():\n    return sub.f()\n",
        },
        {"pkg/sub/__init__.py": "def f():\n    return 1\n"},
    ),
    # relative import inside package sibling
    "relative-import-in-package": (
        {
            "pkg/__init__.py": "",
            "pkg/a.py": "from . import mod\n\ndef g():\n    return mod.f()\n",
        },
        {"pkg/mod.py": "def f():\n    return 1\n"},
    ),
    # __init__.py itself importing a submodule added later (no self-import edge in stored graph)
    "init-imports-added-submodule": (
        {
            "pkg/__init__.py": "from . import mod\n\ndef g():\n    return mod.f()\n",
        },
        {"pkg/mod.py": "def f():\n    return 1\n"},
    ),
    # pkg/__init__.py shadows existing pkg.py module file
    "package-shadows-module-file": (
        {
            "pkg.py": "def f():\n    return 2\n",
            "b.py": "from pkg import f\n\ndef g():\n    return f()\n",
        },
        {"pkg/__init__.py": "def f():\n    return 1\n"},
    ),
    # nested package: from pkg.sub import mod resolves to pkg/sub/__init__.py until pkg/sub/mod.py is added
    "nested-submodule-in-subpackage": (
        {
            "pkg/__init__.py": "",
            "pkg/sub/__init__.py": "",
            "b.py": "from pkg.sub import mod\n\ndef g():\n    return mod.f()\n",
        },
        {"pkg/sub/mod.py": "def f():\n    return 1\n"},
    ),
}


@pytest.mark.parametrize("command", sorted(_COMMANDS))
@pytest.mark.parametrize("case", sorted(_CASES))
def test_importer_follows_added_python_module_or_package(
    tmp_path: Path, case: str, command: str
) -> None:
    before, added = _CASES[case]

    incremental = tmp_path / "incremental"
    _write(incremental, before)
    _run(incremental, command)
    _write(incremental, added)
    _run(incremental, command)

    full = tmp_path / "full"
    _write(full, {**before, **added})
    _run(full, command)

    inc_nodes, inc_edges = _shape(incremental)
    full_nodes, full_edges = _shape(full)
    assert inc_edges == full_edges, (
        f"only incremental: {sorted(inc_edges - full_edges)}; "
        f"only full build: {sorted(full_edges - inc_edges)}"
    )
    assert inc_nodes == full_nodes, (
        f"only incremental: {sorted(inc_nodes - full_nodes)}; "
        f"only full build: {sorted(full_nodes - inc_nodes)}"
    )


@pytest.mark.parametrize(
    ("added", "init_body", "stored_mod", "expected"),
    [
        ("pkg/mod.py", "", False, ["b.py"]),
        ("pkg/sub/__init__.py", "", False, ["b.py"]),
        ("pkg/mod.py", "from . import mod\n", False, ["b.py", "pkg/__init__.py"]),
        ("pkg/mod.py", "", True, []),  # already in stored graph -> ordinary edit
        ("other/mod.py", "", False, []),
        ("pkg/mod.ts", "", False, []),
        ("mod/__init__.py", "", False, ["plain.py"]),  # shadows mod.py
    ],
)
def test_py_shadowed_importers_selection(
    tmp_path: Path,
    added: str,
    init_body: str,
    stored_mod: bool,
    expected: list[str],
) -> None:
    from graphify.watch import _py_shadowed_importers

    root = tmp_path.resolve()
    files = {
        "pkg/__init__.py": init_body,
        "mod.py": "def m():\n    return 1\n",
        "b.py": "from pkg import mod\n",
        "plain.py": "from mod import m\n",
        added: "",
    }
    _write(root, files)

    def identity(source: str) -> str:
        path = Path(source)
        return (path if path.is_absolute() else root / path).resolve().as_posix()

    nodes = [
        {"id": "pkg_init", "source_file": "pkg/__init__.py"},
        {"id": "mod", "source_file": "mod.py"},
        {"id": "b", "source_file": "b.py"},
        {"id": "plain", "source_file": "plain.py"},
    ]
    if stored_mod:
        nodes.append({"id": "pkg_mod", "source_file": "pkg/mod.py"})

    edges = [
        {
            "source": "b",
            "target": "pkg_init",
            "relation": "imports_from",
            "source_file": "b.py",
        },
        {
            "source": "plain",
            "target": "mod",
            "relation": "imports_from",
            "source_file": "plain.py",
        },
    ]
    code_files = [root / rel for rel in sorted(files)]
    found = _py_shadowed_importers([root / added], code_files, nodes, edges, identity, set())
    assert sorted(path.relative_to(root).as_posix() for path in found) == expected


@pytest.mark.parametrize("command", sorted(_COMMANDS))
@pytest.mark.parametrize("edit", ["switch", "add", "remove", "nested", "other-package", "cycle"])
def test_changed_initializer_refreshes_unchanged_clients(
    tmp_path: Path, command: str, edit: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The importing file owns the call, even when only the package changed."""
    monkeypatch.delenv("GRAPHIFY_OUT", raising=False)
    monkeypatch.delenv("GRAPHIFY_FORCE", raising=False)
    package = "pkg/backend" if edit == "nested" else "pkg"
    init = f"{package}/__init__.py"
    before = {
        f"{package}/legacy.py": "def connect(): return 1\n",
        f"{package}/current.py": "def connect(): return 2\n",
        init: "" if edit == "add" else "from .legacy import connect\n",
        "client.py": "from pkg import connect\ndef run(): return connect()\n",
        "aliased.py": "from pkg import connect as use\ndef run(): return use()\n",
        "qualified.py": "import pkg\ndef run(): return pkg.connect()\n",
    }
    callers = {"client_run", "aliased_run", "qualified_run"}
    if edit == "switch":
        before["local.py"] = "def run():\n    from pkg import connect\n    return connect()\n"
        before["direct.py"] = "from pkg.legacy import connect\ndef run(): return connect()\n"
        callers.add("local_run")
    if edit == "nested":
        before["pkg/__init__.py"] = "from .backend import connect\n"
    change = {init: "# removed\n" if edit == "remove" else "from .current import connect\n"}
    if edit == "other-package":
        # The new target and a separate client import both cross unchanged packages.
        before["backend/__init__.py"] = "from pkg.current import connect\n"
        change[init] = "from backend import connect\n"
        before["other/__init__.py"] = "from .util import ping\n"
        before["other/util.py"] = "def ping(): return 3\n"
        before["client.py"] += "from other import ping\ndef check(): return ping()\n"
    if edit == "cycle":
        before[init] += "from other import ping\n"
        change[init] += "from other import ping\n"
        before["other/__init__.py"] = "from pkg import connect\ndef ping(): return 3\n"
        before["through.py"] = "from other import connect\ndef run(): return connect()\n"
        callers.add("through_run")
    inc, full = tmp_path / "incremental", tmp_path / "full"
    _write(inc, before)
    _run(inc, command)
    _write(inc, change)
    _run(inc, command)
    _write(full, {**before, **change})
    _run(full, command)

    expected = _shape(full)
    target = "pkg_backend_current_connect" if edit == "nested" else "pkg_current_connect"
    calls = {(src, dst) for src, dst, rel in expected[1] if src in callers and rel == "calls"}
    assert calls == (set() if edit == "remove" else {(src, target) for src in callers})
    if edit == "other-package":
        assert ("client_check", "other_util_ping", "calls") in expected[1]
    if edit == "switch":
        assert ("direct_run", "pkg_legacy_connect", "calls") in expected[1]
    assert _shape(inc) == expected


@pytest.mark.parametrize("command", sorted(_COMMANDS))
def test_changed_module_reexport_refreshes_unchanged_client(
    tmp_path: Path, command: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GRAPHIFY_OUT", raising=False)
    monkeypatch.delenv("GRAPHIFY_FORCE", raising=False)
    _write(tmp_path, {
        "core.py": "def target(): pass\n",
        "other.py": "def target(): pass\n",
        "relay.py": "from bridge import target as run\n",
        "app.py": "from relay import run\ndef start(): return run()\n",
        "bridge.py": "from core import target\n",
    })
    for changed, statement, expected in (
        ("bridge.py", "from core import target\n", {"core_target"}),
        ("bridge.py", "from other import target\n", {"other_target"}),
        ("bridge.py", "target = None\n", set()),
        ("bridge.py", "from core import target\n", {"core_target"}),
        ("core.py", "def target(): pass\ntarget = None\n", set()),
        ("core.py", "def target(): pass\n", {"core_target"}),
    ):
        _write(tmp_path, {changed: statement})
        _run(tmp_path, command)
        _, edges = _shape(tmp_path)
        assert {target for owner, target, rel in edges if owner == "app_start" and rel == "calls"} == expected


def test_module_reexport_refresh_uses_only_recorded_call_paths(tmp_path: Path) -> None:
    from graphify.watch import _py_shadowed_importers

    files = {name: "" for name in ("core.py", "bridge.py", "app.py", "direct.py", "consumer.py")}
    _write(tmp_path, files)
    nodes: list[dict] = [{"id": name, "source_file": name} for name in files]
    app_node = next(node for node in nodes if node["id"] == "app.py")
    app_node["_python_reexport_dependencies"] = ["bridge.py", "core.py"]
    edges = [
        {"source": src, "target": dest, "source_file": src, "relation": "imports_from", "context": "import"}
        for src, dest in (("bridge.py", "core.py"), ("app.py", "bridge.py"),
                          ("direct.py", "core.py"), ("consumer.py", "direct.py"))
    ]
    result = _py_shadowed_importers(
        [tmp_path / "core.py"], [tmp_path / name for name in files], nodes, edges,
        lambda path: (tmp_path / path).as_posix(), set(),
    )
    assert result == [tmp_path / "app.py"]


@pytest.mark.parametrize("wrapper_after", [True, False], ids=["alias-to-wrapper", "wrapper-to-alias"])
def test_update_retargets_unchanged_client_when_alias_becomes_wrapper_or_back(
    tmp_path: Path, wrapper_after: bool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Resolve the client's call again when only the package initializer changes."""
    for key in ("GRAPHIFY_OUT", "GRAPHIFY_FORCE", "GRAPHIFY_NO_CACHE"):
        monkeypatch.delenv(key, raising=False)

    alias = 'from .totals import order_total as calculate_total\n__all__ = ["calculate_total"]\n'
    wrapper = (
        'from .totals import order_total\n__all__ = ["calculate_total"]\n'
        "\n\ndef calculate_total(subtotal):\n    return order_total(subtotal)\n"
    )
    initializer = "billing/__init__.py"
    _write(tmp_path, {
        "app.py": (
            "from billing import calculate_total\n\ndef checkout(subtotal):\n"
            "    return calculate_total(subtotal)\n"
        ),
        initializer: alias if wrapper_after else wrapper,
        "billing/totals.py": (
            "from .discounts import apply_discount\n\ndef order_total(subtotal):\n"
            "    return apply_discount(subtotal, 0.1)\n"
        ),
        "billing/discounts.py": "def apply_discount(subtotal, rate):\n    return subtotal * (1 - rate)\n",
    })
    _run(tmp_path, "update")
    app = tmp_path / "app.py"
    original_app = app.read_bytes(), app.stat().st_mtime_ns
    wrapper_id = "billing_init_calculate_total"
    total_id = "billing_totals_order_total"
    checkout_id = "app_checkout"
    old_target, new_target = (
        (total_id, wrapper_id) if wrapper_after else (wrapper_id, total_id)
    )
    nodes, edges = _shape(tmp_path)
    assert (wrapper_id in nodes) is not wrapper_after
    assert (checkout_id, old_target, "calls") in edges
    assert (checkout_id, new_target, "calls") not in edges

    _write(tmp_path, {initializer: wrapper if wrapper_after else alias})
    output = _run(tmp_path, "update")

    assert "Incremental: re-extracting 1 of 4" in output
    assert (app.read_bytes(), app.stat().st_mtime_ns) == original_app
    nodes, edges = _shape(tmp_path)
    assert (wrapper_id in nodes) is wrapper_after
    assert (checkout_id, new_target, "calls") in edges
    assert (checkout_id, old_target, "calls") not in edges
    assert (total_id, "billing_discounts_apply_discount", "calls") in edges
    if wrapper_after:
        assert (wrapper_id, total_id, "calls") in edges
    else:
        assert all(wrapper_id not in (source, target) for source, target, _ in edges)


@pytest.mark.parametrize("command", sorted(_COMMANDS))
def test_local_import_survives_switch_from_wildcard_to_named_export(
    tmp_path: Path, command: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GRAPHIFY_OUT", raising=False)
    monkeypatch.delenv("GRAPHIFY_FORCE", raising=False)
    files = {
        "pkg/__init__.py": "from .legacy import *\n",
        "pkg/legacy.py": "def connect(): return 1\n",
        "pkg/current.py": "def connect(): return 2\n",
        "pkg/init.py": "# The file ID collides with pkg/__init__.py before disambiguation.\n",
        "other/__init__.py": "from .extras import *\nfrom .util import ping\n",
        "other/util.py": "def ping(): return 3\n",
        "other/extras.py": "def pong(): return 4\n",
        "client.py": (
            "from other import ping, pong\n"
            "def run():\n"
            "    from pkg import connect\n"
            "    return connect() + ping() + pong()\n"
        ),
    }
    inc, full = tmp_path / "incremental", tmp_path / "full"
    _write(inc, files)
    # Exercise both fresh IDs and the qualified labels saved by a previous run.
    for client_edit in (False, True):
        if client_edit:
            files["client.py"] += "# client-only edit\n"
            _write(inc, {"client.py": files["client.py"]})
        _run(inc, command)
        graph = json.loads((inc / "graphify-out/graph.json").read_text(encoding="utf-8"))
        package_id, = (
            n["id"] for n in graph["nodes"] if Path(n["source_file"]).as_posix() == "pkg/__init__.py"
        )
        dependencies = [
            (edge["source"], edge["source_location"], edge.get("deferred"))
            for edge in graph.get("links", graph.get("edges", []))
            if edge["target"] == package_id and edge["relation"] == "imports_from"
        ]
        assert dependencies == [("client_run", "L3", True)]
        assert ("client_run", "other_util_ping", "calls") in _shape(inc)[1]
    change = {"pkg/__init__.py": "from .current import connect\n"}
    _write(inc, change)
    _run(inc, command)
    _write(full, {**files, **change})
    _run(full, command)

    expected = _shape(full)
    assert ("client_run", "pkg_current_connect", "calls") in expected[1]
    assert ("client_run", "other_util_ping", "calls") in expected[1]
    assert _shape(inc) == expected


def test_reexport_refresh_stays_in_scope_and_stops_at_clients(tmp_path: Path) -> None:
    from graphify.watch import _py_shadowed_importers

    root = tmp_path.resolve()
    files = ["pkg/__init__.py", "api/__init__.py", "client.py", "consumer.py",
             "other/__init__.py", "other.py", "excluded.py", "doc.ts"]
    _write(root, {name: "" for name in files})
    nodes = [{"id": name, "source_file": name} for name in files]
    links = [
        ("api/__init__.py", "pkg/__init__.py"), ("pkg/__init__.py", "api/__init__.py"),
        ("client.py", "api/__init__.py"), ("consumer.py", "client.py"),
        ("other.py", "other/__init__.py"), ("excluded.py", "pkg/__init__.py"),
        ("doc.ts", "pkg/__init__.py"), ("absent.py", "pkg/__init__.py"),
    ]
    edges = [{"source": src, "target": dst, "source_file": src, "relation": "imports"}
             for src, dst in reversed(links)]
    found = _py_shadowed_importers(
        [root / files[0]], [root / p for p in files], nodes, edges,
        lambda p: (root / p).as_posix(), {root / "excluded.py"},
    )
    assert found == [root / "api/__init__.py", root / "client.py"]
