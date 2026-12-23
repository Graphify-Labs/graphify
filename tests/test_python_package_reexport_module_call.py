"""`import pkg` + `pkg.Name()` resolves through a re-export in `pkg/__init__.py`.

Packages commonly expose their API by re-exporting names in `__init__.py`
(`from .core import Engine`) rather than defining them there. The module arm
of `_resolve_python_member_calls` looked the callee up only among the
package's own `contains` children, so `pkg.Engine()` got no edge. Python binds
the re-exported name in the package namespace under its local name, so the
call resolves to the defining symbol, and an `as` alias is the only name
bound. A function-local import in `__init__.py` binds nothing at package level.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from graphify.extract import extract

_CORE = (
    "class Engine:\n    pass\n\n\n"
    "def helper():\n    return 1\n"
)


def _calls(tmp_path: Path, init: str, main: str, extra: dict[str, str] | None = None) -> list[tuple[str, str]]:
    files = {"pkg/__init__.py": init, "pkg/core.py": _CORE, "main.py": main, **(extra or {})}
    for rel, body in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    result = extract(sorted(tmp_path / rel for rel in files), root=tmp_path,
                     cache_root=tmp_path / "graphify-out", parallel=False)
    node = {n["id"]: n for n in result["nodes"]}
    return sorted(
        (node[e["target"]]["label"], Path(node[e["target"]]["source_file"]).name)
        for e in result["edges"]
        if e["relation"] == "calls" and node.get(e["source"], {}).get("label") == "go()"
        and e["target"] in node
    )


def test_a_reexported_class_resolves_to_its_definition(tmp_path: Path):
    calls = _calls(tmp_path, "from .core import Engine\n",
                   "import pkg\n\n\ndef go():\n    return pkg.Engine()\n")
    assert calls == [("Engine", "core.py")]


def test_a_reexported_function_resolves_to_its_definition(tmp_path: Path):
    calls = _calls(tmp_path, "from pkg.core import helper\n",
                   "import pkg\n\n\ndef go():\n    return pkg.helper()\n")
    assert calls == [("helper()", "core.py")]


def test_a_reexport_chain_resolves_to_the_defining_module(tmp_path: Path):
    calls = _calls(
        tmp_path, "from .inner import deep\n",
        "import pkg\n\n\ndef go():\n    return pkg.deep()\n",
        {"pkg/inner/__init__.py": "from .impl import deep\n",
         "pkg/inner/impl.py": "def deep():\n    return 2\n"},
    )
    assert calls == [("deep()", "impl.py")]


def test_an_aliased_reexport_resolves_only_through_its_alias(tmp_path: Path):
    init = "from .core import helper as assist\n"
    assert _calls(tmp_path / "a", init, "import pkg\n\n\ndef go():\n    return pkg.assist()\n") == [
        ("helper()", "core.py")]
    # `helper` is not bound in pkg's namespace: fail closed.
    assert _calls(tmp_path / "b", init, "import pkg\n\n\ndef go():\n    return pkg.helper()\n") == []


@pytest.mark.parametrize("init", [
    "from .core import helper\nfrom .core import helper as assist\n",
    "from .core import helper as assist, helper\n",
])
def test_a_symbol_reexported_under_two_names_resolves_through_both(tmp_path: Path, init: str):
    for name in ("helper", "assist"):
        assert _calls(tmp_path / name, init, f"import pkg\n\n\ndef go():\n    return pkg.{name}()\n") == [
            ("helper()", "core.py")]


def test_an_exact_reexport_beats_a_definition_differing_only_in_case(tmp_path: Path):
    # The module lookup folds case, so `engine` also finds the package's own Engine.
    init = "from .impl import engine\n\n\nclass Engine:\n    pass\n"
    impl = {"pkg/impl.py": "def engine():\n    return 1\n"}
    assert _calls(tmp_path / "a", init, "import pkg\n\n\ndef go():\n    return pkg.engine()\n", impl) == [
        ("engine()", "impl.py")]
    assert _calls(tmp_path / "b", init, "import pkg\n\n\ndef go():\n    return pkg.Engine()\n", impl) == [
        ("Engine", "__init__.py")]


_DEF = "def helper():\n    return 0\n"
_IMPORT = "from .core import helper\n"
_TYPING = "from typing import TYPE_CHECKING\n\n"


@pytest.mark.parametrize(("init", "expected"), [
    (_DEF + "\n\n" + _IMPORT, ["core.py"]),
    (_IMPORT + "\n\n" + _DEF, ["__init__.py"]),
    # The `except` definition is the fallback for a failed import, not a rebinding.
    ("try:\n    " + _IMPORT + "except ImportError:\n    def helper():\n        return 0\n", ["core.py"]),
    (_DEF + "\n\ntry:\n    " + _IMPORT + "except ImportError:\n    pass\n", ["core.py"]),
    ("try:\n    " + _IMPORT + "except ImportError:\n    helper = None\n", ["core.py"]),
    # An assignment rebinds the name too, to something this pass does not follow.
    (_IMPORT + "\nhelper = print\n", []),
    (_IMPORT + "\nversion, helper = 1, print\n", []),
    ("helper = None\n" + _IMPORT, ["core.py"]),
    (_IMPORT + "\nhelper: object\n", ["core.py"]),
    # An import for type checkers never runs, so it neither binds nor rebinds.
    (_TYPING + "if TYPE_CHECKING:\n    " + _IMPORT, []),
    (_TYPING + "\n" + _DEF + "\n\nif TYPE_CHECKING:\n    " + _IMPORT, ["__init__.py"]),
    # ...while its `else` branch does.
    (_TYPING + "if TYPE_CHECKING:\n    helper = None\nelse:\n    " + _IMPORT, ["core.py"]),
    # A class body is its own namespace.
    ("class Box:\n    " + _IMPORT, []),
    # Every other module-level binding rebinds the name too (#6030 follow-up)...
    (_IMPORT + "import json as helper\n", []),
    (_IMPORT + "from . import alt as helper\n", []),
    (_IMPORT + "for helper in []:\n    pass\n", []),
    (_IMPORT + "with open(__file__) as helper:\n    pass\n", []),
    (_IMPORT + "try:\n    pass\nexcept Exception as helper:\n    pass\n", []),
    (_IMPORT + "del helper\n", []),
    (_IMPORT + "if (helper := None):\n    pass\n", []),
    (_IMPORT + "names = [(helper := v) for v in []]\n", []),
    (_IMPORT + "helper += 1\n", []),
    (_IMPORT + "first, *helper = [1, 2]\n", []),
    (_IMPORT + "match 1:\n    case helper:\n        pass\n", []),
    (_IMPORT + "match 1:\n    case [first, *helper]:\n        pass\n", []),
    (_IMPORT + "match 1:\n    case {'k': helper}:\n        pass\n", []),
    (_IMPORT + "match 1:\n    case Box(size=helper):\n        pass\n", []),
    (_IMPORT + "match 1:\n    case 1 as helper:\n        pass\n", []),
    # ...and a later import of it is what the package leaves bound.
    (_IMPORT + "from .alt import helper\n", ["alt.py"]),
    # Not a module-level binding: a comprehension variable, a lambda's `:=`, a
    # function's or a class's own name, nor one that only type checkers see.
    (_IMPORT + "names = [helper for helper in []]\n", ["core.py"]),
    (_IMPORT + "f = lambda: (helper := 1)\n", ["core.py"]),
    (_IMPORT + "def setup():\n    helper = 1\n    return helper\n", ["core.py"]),
    (_IMPORT + "class Box:\n    helper = None\n", ["core.py"]),
    (_TYPING + _IMPORT + "if TYPE_CHECKING:\n    from .alt import helper\n", ["core.py"]),
    (_IMPORT + "import os.helper\n", ["core.py"]),  # binds `os`
    # A class name, a dotted value and `_` in a `case` pattern capture nothing.
    (_IMPORT + "match 1:\n    case helper():\n        pass\n", ["core.py"]),
    (_IMPORT + "match 1:\n    case Color.helper | _:\n        pass\n", ["core.py"]),
    # An import in the `except` clause is the fallback for the one in `try`.
    ("try:\n    " + _IMPORT + "except ImportError:\n    from .alt import helper\n", ["core.py"]),
    # Only one branch of an `if` or `match` runs, so imports in two of them are both
    # what the package may leave bound: the call is ambiguous. A later import outside
    # the branches, or in a loop's `else`, still rebinds it.
    ("import sys\nif sys.platform == 'win32':\n    " + _IMPORT + "else:\n    from .alt import helper\n", []),
    ("import sys\nif sys.platform == 'win32':\n    " + _IMPORT + "elif sys.platform == 'darwin':\n"
     "    from .alt import helper\n", []),
    ("import sys\nmatch sys.platform:\n    case 'win32':\n        " + _IMPORT + "    case _:\n"
     "        from .alt import helper\n", []),
    # msgpack's layout: the pure-Python module in one branch, a compiled one (no .py
    # here) with that same fallback in the other.
    ("import os\nif os.environ.get('PURE'):\n    from .alt import helper\nelse:\n    try:\n"
     "        from ._speedups import helper\n    except ImportError:\n        from .alt import helper\n",
     ["alt.py"]),
    ("import sys\nif sys.platform == 'win32':\n    " + _IMPORT + "from .alt import helper\n", ["alt.py"]),
    ("for _ in []:\n    " + _IMPORT + "else:\n    from .alt import helper\n", ["alt.py"]),
    # A guard that `and`s TYPE_CHECKING never runs either; one that `or`s it can.
    (_TYPING + "DEBUG = True\nif TYPE_CHECKING and DEBUG:\n    " + _IMPORT, []),
    (_TYPING + "DEBUG = True\nif TYPE_CHECKING or DEBUG:\n    " + _IMPORT, ["core.py"]),
])
def test_a_name_resolves_to_what_the_package_leaves_it_bound_to(
    tmp_path: Path, init: str, expected: list[str],
):
    # `pkg.load()` is the control: go()'s other call through the package resolves.
    main = "import pkg\n\n\ndef go():\n    pkg.load()\n    return pkg.helper()\n"
    calls = _calls(tmp_path, init + "\n\ndef load():\n    return 2\n", main,
                   extra={"pkg/alt.py": "def helper():\n    return 3\n"})
    assert calls == sorted([("helper()", f) for f in expected] + [("load()", "__init__.py")])


@pytest.mark.parametrize("alias", ["type helper = list\n", "type helper[T] = list[T]\n"])
def test_a_type_alias_rebinds_a_reexport(tmp_path: Path, alias: str):
    # `type` defines the name in the package, as a `def` would: the call links to
    # the alias (labelled without parentheses), not to core.helper.
    calls = _calls(tmp_path, _IMPORT + alias, "import pkg\n\n\ndef go():\n    return pkg.helper()\n")
    assert calls == [("helper", "__init__.py")]


def test_a_function_local_import_in_init_is_not_a_reexport(tmp_path: Path):
    # `setup` is the control: go()'s other call through the same package resolves.
    init = ("def load():\n    from .core import helper\n    return helper()\n\n\n"
            "def setup():\n    return 1\n")
    main = "import pkg\n\n\ndef go():\n    pkg.setup()\n    return pkg.helper()\n"
    assert _calls(tmp_path, init, main) == [("setup()", "__init__.py")]


@pytest.mark.parametrize("update", ["cli", "watch"])
def test_an_incremental_rebuild_of_the_caller_keeps_the_reexport_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, update: str,
):
    """Only main.py changes: the unchanged __init__.py's re-exports come back from
    graph.json as resolution context, so both incremental paths match a full build."""
    monkeypatch.delenv("GRAPHIFY_OUT", raising=False)
    project = tmp_path / "proj"
    files = {
        "pkg/__init__.py": "from .core import Engine, helper\nfrom .core import helper as assist\n",
        "pkg/core.py": _CORE,
        "main.py": "import pkg\n\n\ndef go():\n    pkg.assist()\n    return pkg.Engine()\n",
    }
    for rel, body in files.items():
        path = project / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]))
    command = [sys.executable, "-m", "graphify", "extract", str(project), "--code-only", "--no-cluster"]

    def calls() -> list[tuple[str, str]]:
        graph = json.loads((project / "graphify-out/graph.json").read_text(encoding="utf-8"))
        links = graph.get("links", graph.get("edges", []))
        return sorted((e["source"], e["target"]) for e in links if e["relation"] == "calls")

    before = subprocess.run(command, env=env, cwd=tmp_path, text=True, capture_output=True)
    assert before.returncode == 0, before.stdout + before.stderr
    full = calls()
    assert full == [("main_go", "pkg_core_engine"), ("main_go", "pkg_core_helper")]
    changed = project / "main.py"
    changed.write_text(files["main.py"] + "# edited\n", encoding="utf-8")
    if update == "watch":
        # In its own process: graphify.paths reads GRAPHIFY_OUT once, on import.
        command = [sys.executable, "-c", (
            "import sys; from pathlib import Path; from graphify.watch import _rebuild_code; "
            "sys.exit(not _rebuild_code(Path(sys.argv[1]), changed_paths=[Path(sys.argv[2])], "
            "no_cluster=True, acquire_lock=False))"
        ), str(project), str(changed)]
    after = subprocess.run(command, env=env, cwd=tmp_path, text=True, capture_output=True)
    assert after.returncode == 0, after.stdout + after.stderr
    assert calls() == full


def test_a_function_defined_in_init_still_resolves(tmp_path: Path):
    """The existing path is unchanged: a function defined in __init__.py still resolves."""
    calls = _calls(tmp_path, "from .core import Engine\n\n\ndef setup():\n    return 1\n",
                   "import pkg\n\n\ndef go():\n    return pkg.setup()\n")
    assert calls == [("setup()", "__init__.py")]
