"""An explicit Python import must not fall back to an unrelated local name (#5229)."""
from __future__ import annotations

from pathlib import Path

import pytest

from graphify.build import edge_lines
from graphify.extract import extract


def _write(root: Path, name: str, source: str) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return path


def _calls(result: dict, context_nodes: list[dict] | None = None) -> set[tuple[str, str, str, str]]:
    nodes = {node["id"]: node for node in [*(context_nodes or []), *result["nodes"]]}
    return {
        (
            nodes[edge["source"]]["label"],
            nodes[edge["target"]]["label"],
            nodes[edge["target"]]["source_file"],
            edge["confidence"],
        )
        for edge in result["edges"]
        if edge["relation"] == "calls"
    }


@pytest.mark.parametrize(
    ("declaration", "callee", "definition"),
    [
        ("from sqlalchemy import text", "text", "def text(*args): pass\n"),
        ("from sqlalchemy import text as render", "render", "def render(*args): pass\n"),
        ("from rdflib import Graph", "Graph", "class Graph: pass\n"),
    ],
)
@pytest.mark.parametrize("relative_paths", [False, True])
def test_external_import_does_not_call_same_named_local_symbol(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, relative_paths: bool,
    declaration: str, callee: str, definition: str,
) -> None:
    caller = _write(
        tmp_path, "app/migrate.py",
        f"{declaration}\n\ndef check():\n    return {callee}()\n",
    )
    target = _write(tmp_path, "tools/convert.py", definition)
    paths = [caller, target]
    if relative_paths:
        monkeypatch.chdir(tmp_path)
        paths = [path.relative_to(tmp_path) for path in paths]
    options = {"root": tmp_path, "cache_root": tmp_path / "out", "parallel": False}

    # Resolution must obey the import on both a cold extraction and a warm AST hit.
    for _ in range(2):
        result = extract(paths, **options)
        assert any(node["source_file"] == "tools/convert.py" for node in result["nodes"])
        assert not _calls(result)


def test_importing_another_symbol_from_decoy_module_is_not_call_evidence(tmp_path: Path) -> None:
    caller = _write(
        tmp_path, "app/migrate.py",
        "from sqlalchemy import text\n"
        "from tools.convert import helper\n\n"
        "def check():\n    return text()\n",
    )
    target = _write(
        tmp_path, "tools/convert.py",
        "def text(): pass\ndef helper(): pass\n",
    )

    result = extract([caller, target], root=tmp_path, cache_root=tmp_path / "out", parallel=False)

    assert not _calls(result)


def test_external_import_does_not_bind_to_an_unchanged_symbol(tmp_path: Path) -> None:
    caller = _write(
        tmp_path, "app/migrate.py",
        "from sqlalchemy import text\ndef check():\n    return text()\n",
    )
    target = _write(tmp_path, "tools/convert.py", "def text(): pass\n")
    options = {"root": tmp_path, "cache_root": tmp_path / "out", "parallel": False}
    original = extract([caller, target], **options)

    result = extract(
        [caller], **options,
        resolution_context_nodes=original["nodes"],
        resolution_context_edges=original["edges"],
    )

    assert not _calls(result, original["nodes"])


@pytest.mark.parametrize("alias", ["text", "render"])
def test_internal_import_still_resolves_to_its_declared_module(tmp_path: Path, alias: str) -> None:
    caller = _write(
        tmp_path, "app/migrate.py",
        f"from tools.convert import text as {alias}\ndef check():\n    return {alias}()\n",
    )
    target = _write(tmp_path, "tools/convert.py", "def text(): pass\n")
    decoy = _write(tmp_path, "other.py", f"def {alias}(): pass\n")

    result = extract([caller, target, decoy], root=tmp_path, cache_root=tmp_path / "out", parallel=False)

    assert _calls(result) == {("check()", "text()", "tools/convert.py", "EXTRACTED")}


@pytest.mark.parametrize(("app_source", "caller"), [
    ("from bridge import target\ndef start(): return target()\n", "start()"),
    ("def start(): return target()\nfrom bridge import target\n", "start()"),
    ("class App:\n    async def start(self): return target()\nfrom bridge import target\n", ".start()"),
], ids=["early-import", "late-import", "late-import-method"])
def test_python_call_through_plain_module_reexport(tmp_path: Path, app_source: str, caller: str) -> None:
    app = _write(tmp_path, "app.py", app_source)
    bridge = _write(tmp_path, "bridge.py", "from core import target\n")
    core = _write(tmp_path, "core.py", "def target(): pass\n")
    decoy = _write(tmp_path, "other.py", "def target(): pass\n")
    options = {"root": tmp_path, "cache_root": tmp_path / "out", "parallel": False}
    for _ in range(2):
        result = extract([app, bridge, core, decoy], **options)
        assert _calls(result) == {(caller, "target()", "core.py", "EXTRACTED")}

    incremental = extract(
        [app], **options,
        resolution_context_nodes=result["nodes"],
        resolution_context_edges=result["edges"],
    )
    assert _calls(incremental, result["nodes"]) == _calls(result)


@pytest.mark.parametrize(("source", "resolves"), [
    ("def start(): return target()\nstart()\nfrom bridge import target\n", False),
    ("def start(): return target()\nresult = start()\nfrom bridge import target\n", False),
    ("def start(): return forwarded()\nstart()\nfrom bridge import target as forwarded\n", False),
    ("def start(): return target()\nstart()\nfrom bridge import target\nstart()\n", False),
    ("def start(): return target()\nstr(start())\nfrom bridge import target\n", False),
    ("def start(): return target()\nclass Runner:\n    def use(self, value): pass\n"
     "runner = Runner()\nrunner.use(start())\nfrom bridge import target\n", False),
    ("def start(): return target()\n[start()]\nfrom bridge import target\n", False),
    ("def start(): return target()\nstart() and False\nfrom bridge import target\n", False),
    ("def start(): return target()\ncafé = 1; start(); from bridge import target\n", False),
    ("def start():\n    x = 1\n    return x + target()\nstart()\nfrom bridge import target\n", False),
    ("def start(): return target()\ndef other(x=start()): pass\nfrom bridge import target\n", False),
    ("def start(): return target()\n@start()\ndef other(): pass\nfrom bridge import target\n", False),
    ("def start(): return target()\nfrom bridge import target\nstart()\n", True),
    ("def start(): return target()\ncallback = start\nfrom bridge import target\n", True),
    ("def start(): return target()\nif flag: start()\nfrom bridge import target\n", True),
    ("def start(): return target()\nif start(): pass\nfrom bridge import target\n", False),
    ("def start(): return target()\nif (start() and False): pass\nfrom bridge import target\n", False),
    ("def start(): return target()\nif True and start(): pass\nfrom bridge import target\n", False),
    ("def start(): return target()\nif ((False)) or start(): pass\nfrom bridge import target\n", False),
    ("def start(): return target()\nif True and True and start(): pass\nfrom bridge import target\n", False),
    ("def start(): return target()\nif False or False or start(): pass\nfrom bridge import target\n", False),
    ("def start(): return target()\nif not False and start(): pass\nfrom bridge import target\n", False),
    ("def start(): return target()\nif (True # literal\n) and start(): pass\nfrom bridge import target\n", False),
    ("def start(): return target()\nif not False: start()\nfrom bridge import target\n", False),
    ("def start(): return target()\nif True and False and start(): pass\nfrom bridge import target\n", True),
    ("def start(): return target()\nif False or True or start(): pass\nfrom bridge import target\n", True),
    ("def start(): return target()\nflag = True\nif not flag and start(): pass\nfrom bridge import target\n", True),
    ("def start(): return target()\nif (True) or start(): pass\nfrom bridge import target\n", True),
    ("def start(): return target()\nflag = False\nif flag and start(): pass\nfrom bridge import target\n", True),
    ("def start(): return target()\nflag = True\nif flag or start(): pass\nfrom bridge import target\n", True),
    ("def start(): return target()\nif False and start(): pass\nfrom bridge import target\n", True),
    ("def start(): return target()\nfrom bridge import target\nif start(): pass\n", True),
    ("def start(): return target()\nFalse and start()\nfrom bridge import target\n", True),
    ("def start():\n    if flag: return 0\n    return target()\nstart()\nfrom bridge import target\n", True),
    ("def start(): return target()\ntry: start()\nexcept NameError: pass\nfrom bridge import target\nstart()\n", True),
    ("def start():\n    try: return target()\n    except NameError: pass\nstart()\nfrom bridge import target\n", True),
    ("async def start(): return target()\npending = start()\nfrom bridge import target\n", True),
    ("def start():\n    target()\n    yield 1\npending = start()\nfrom bridge import target\n", True),
    ("target = lambda: None\ndef start(): return target()\nstart()\nfrom bridge import target\n", True),
    ("def start(x): return target()\nstart(target := lambda: None)\nfrom bridge import target\n", True),
], ids=[
    "eager-call", "eager-assignment", "eager-alias", "unreachable-later-call", "eager-argument",
    "qualified-call-argument", "list-display", "eager-boolean-operand", "same-line-import",
    "straight-line-body", "eager-default", "eager-decorator", "invoke-after-import",
    "deferred-reference", "conditional-invocation", "eager-if-condition", "eager-if-left-operand",
    "boolean-rhs-true-and", "boolean-rhs-parenthesized-false-or",
    "boolean-constant-and-chain", "boolean-constant-or-chain", "boolean-constant-negation",
    "boolean-constant-comment", "boolean-constant-if-branch", "boolean-constant-skipped-and",
    "boolean-constant-skipped-or", "boolean-constant-unknown-negation",
    "boolean-rhs-short-circuited-or", "boolean-rhs-unknown-and", "boolean-rhs-unknown-or",
    "short-circuited-if-condition", "if-condition-after-import", "short-circuit", "conditional-body",
    "caught-invocation", "caught-body", "async", "generator", "prior-binding", "binding-in-argument",
])
def test_plain_module_reexport_respects_eager_invocation(tmp_path: Path, source: str, resolves: bool) -> None:
    app = _write(tmp_path, "app.py", source)
    bridge = _write(tmp_path, "bridge.py", "from core import target\n")
    core = _write(tmp_path, "core.py", "def target(): pass\n")
    result = extract([app, bridge, core], root=tmp_path, cache_root=tmp_path / "out", parallel=False)
    expected = {("start()", "target()", "core.py", "EXTRACTED")} if resolves else set()
    assert _calls(result) == expected


@pytest.mark.parametrize(("statement", "resolves"), [
    ("if True:\n    start()\n", False),
    ("if False:\n    pass\nelse:\n    start()\n", False),
    ("if True:\n    pass\nelse:\n    start()\n", True),
    ("if False:\n    start()\n", True),
    ("if False:\n    pass\nelif flag:\n    pass\nelse:\n    start()\n", True),
    ("class App:\n    value = start()\n", False),
    ("class App:\n    start = lambda: 1\n    value = start()\n", True),
    ("class App:\n    global target\n    target = lambda: 1\n    value = start()\n", True),
    ("class App:\n    def later(self): return start()\n", True),
    ("class Meta(type):\n    @classmethod\n"
     "    def __prepare__(cls, name, bases): return {'start': lambda: 1}\n"
     "class App(metaclass=Meta):\n    value = start()\n", True),
    ("run = start\nrun()\n", False),
    ("run = start\nstart = lambda: 1\nrun()\n", False),
    ("run = start\nrun = lambda: 1\nrun()\n", True),
], ids=[
    "literal-true", "literal-else", "skip-else", "skip-false", "else-after-elif",
    "plain-class", "class-shadow", "class-global", "method-body", "custom-metaclass",
    "single-alias", "captured-before-rebinding", "alias-rebound",
])
def test_plain_module_reexport_eager_literal_branch_class_and_alias(
    tmp_path: Path, statement: str, resolves: bool,
) -> None:
    app = _write(tmp_path, "app.py", "def start(): return target()\n" + statement + "from bridge import target\n")
    bridge = _write(tmp_path, "bridge.py", "from core import target\n")
    core = _write(tmp_path, "core.py", "def target(): pass\n")
    result = extract([app, bridge, core], root=tmp_path, cache_root=tmp_path / "out", parallel=False)
    expected = {("start()", "target()", "core.py", "EXTRACTED")} if resolves else set()
    assert {call for call in _calls(result) if call[2] == "core.py"} == expected


@pytest.mark.parametrize(("source", "resolves"), [
    pytest.param("def start(): return target()\nflag = True\nif flag: start()\n", False, id="preceding"),
    pytest.param("def start(): return target()\nflag = False\nif not flag: start()\n", False, id="negated"),
    pytest.param("def start(): return target()\nflag = (True)\nif (flag): start()\n", False, id="grouped"),
    pytest.param("def start(): return target()\nflag = True\nif flag and start(): pass\n", False, id="eager-and"),
    pytest.param("def start(): return target()\nflag = False\nif flag or start(): pass\n", False, id="eager-or"),
    pytest.param(
        "def start(): return target()\ndef reset():\n    global flag\n    flag = False\n    return True\n"
        "flag = True\nif reset() and flag and start(): pass\n", True, id="unknown-left-mutation",
    ),
    pytest.param(
        "def start(): return target()\ndef reset():\n    global flag\n    flag = False\n"
        "flag = True\nif (reset(), flag and start()): pass\n", True, id="guard-tuple-mutation",
    ),
    pytest.param("flag = True\ndef start(): return target()\nif flag: start()\n", False, id="before-definition"),
    pytest.param("def start(): return target()\nflag = False\nif flag: pass\nelse: start()\n", False, id="false-else"),
    pytest.param("def start(): return target()\nflag = False\nif flag: start()\n", True, id="dead-branch"),
    pytest.param("def start(): return target()\nflag = True\nflag = False\nif flag: start()\n", True, id="rebound"),
    pytest.param(
        "def start(): return target()\ndef reset():\n    global flag\n    flag = False\n"
        "flag = True\nreset()\nif flag: start()\n", True, id="intervening-invocation",
    ),
    pytest.param(
        "def reset():\n    global flag\n    flag = False\nflag = True\n"
        "def start(default=reset()): return target()\nif flag: start()\n", True, id="eager-default",
    ),
    pytest.param("def start(): return target()\nflag = bool(0)\nif flag: start()\n", True, id="unknown"),
    pytest.param(
        "def start(): return target()\nflag = True\n"
        "class App:\n    flag = False\n    if flag: start()\n", True, id="class-shadow",
    ),
])
def test_plain_module_reexport_eager_module_flag(tmp_path: Path, source: str, resolves: bool) -> None:
    app = _write(tmp_path, "app.py", source + "from bridge import target\n")
    bridge = _write(tmp_path, "bridge.py", "from core import target\n")
    core = _write(tmp_path, "core.py", "def target(): pass\n")
    result = extract([app, bridge, core], root=tmp_path, cache_root=tmp_path / "out", parallel=False)
    expected = {("start()", "target()", "core.py", "EXTRACTED")} if resolves else set()
    assert {call for call in _calls(result) if call[2] == "core.py"} == expected


@pytest.mark.parametrize(("definition", "invocation", "lines"), [
    pytest.param("def start():\n    def helper():\n        return target()\n    return helper()\n",
                 "start()\n", [], id="direct-helper"),
    pytest.param('def start():\n    """A plain docstring."""\n    def helper():\n'
                 '        return target()\n    return helper()\n', "start()\n", [], id="leading-docstring"),
    pytest.param('def reset():\n    global target\n    target = lambda: 1\n'
                 'def start():\n    f"""{reset()}"""\n    def helper():\n'
                 '        return target()\n    return helper()\n', "start()\n", [7], id="leading-f-string"),
    pytest.param("def start():\n    def helper():\n        return target()\n    return helper()\n",
                 "", [3], id="late-helper"),
    pytest.param("def start():\n    def helper(value):\n        return target()\n    return str(helper(1))\n",
                 "start()\n", [], id="argument"),
    pytest.param("def start():\n    def helper():\n        return target()\n    value = helper()\n",
                 "start()\n", [], id="assignment"),
    pytest.param("def start():\n    def helper():\n        return target()\n    helper()\n    helper()\n",
                 "start()\n", [], id="repeated"),
    pytest.param("def start():\n    def helper():\n        return target()\n    return False and helper()\n",
                 "start()\n", [3], id="short-circuit"),
    pytest.param("def start():\n    def helper():\n        yield 0\n    return target()\n",
                 "start()\n", [], id="unused-generator-then-direct-call"),
    pytest.param("def start():\n    def helper():\n        return target()\n    return helper\n",
                 "saved = start()\n", [3], id="deferred-reference"),
    pytest.param("def start():\n    def helper():\n        return target()\n"
                 "    saved = helper\n    helper = lambda: 0\n    helper()\n    return saved\n",
                 "saved = start()\n", [3], id="rebound"),
    pytest.param("def start():\n    async def helper():\n        return target()\n    return helper()\n",
                 "saved = start()\n", [3], id="async"),
    pytest.param("def start():\n    def helper():\n        yield target()\n    return helper()\n",
                 "saved = start()\n", [3], id="generator"),
    pytest.param("def start():\n    def helper(value=(yield 0)):\n        return target()\n    return helper()\n",
                 "saved = start()\n", [3], id="yield-in-signature"),
    pytest.param("def reset():\n    global target\n    target = lambda: 1\n"
                 "def start():\n    def helper():\n        return target()\n    return (reset(), helper())\n",
                 "start()\n", [6], id="earlier-call-binds-target"),
    pytest.param("def skip(fn): return lambda: None\ndef start():\n    @skip\n    def helper():\n"
                 "        return target()\n    return helper()\n", "start()\n", [5], id="decorated"),
])
def test_plain_module_reexport_eager_nested_helper(
    tmp_path: Path, definition: str, invocation: str, lines: list[int],
) -> None:
    app = _write(tmp_path, "app.py", definition + invocation + "from bridge import target\n")
    bridge = _write(tmp_path, "bridge.py", "from core import target\n")
    core = _write(tmp_path, "core.py", "def target(): pass\n")
    result = extract([app, bridge, core], root=tmp_path, cache_root=tmp_path / "out", parallel=False)
    calls = [edge for edge in result["edges"] if edge["relation"] == "calls" and edge["target"] == "core_target"]
    assert sorted({line for call in calls for line in edge_lines(call)}) == lines


@pytest.mark.parametrize(("helper_body", "line"), [
    pytest.param("        reset()\n        return target()\n", 8, id="separate-statements"),
    pytest.param("        return (reset(), target())\n", 7, id="tuple"),
])
def test_plain_module_reexport_preserves_call_after_helper_mutation(
    tmp_path: Path, helper_body: str, line: int,
) -> None:
    app = _write(tmp_path, "app.py", (
        "def reset():\n"
        "    global target\n"
        "    if 'target' not in globals():\n"
        "        target = lambda: 0\n"
        "def start():\n"
        "    def helper():\n"
        f"{helper_body}"
        "    return helper()\n"
        "start()\n"
        "from bridge import target\n"
        "start()\n"
    ))
    bridge = _write(tmp_path, "bridge.py", "from core import target\n")
    core = _write(tmp_path, "core.py", "def target(): pass\n")
    result = extract([app, bridge, core], root=tmp_path, cache_root=tmp_path / "out", parallel=False)
    call, = (edge for edge in result["edges"] if edge["relation"] == "calls" and edge["target"] == "core_target")
    assert edge_lines(call) == [line]


@pytest.mark.parametrize(("global_name", "setup", "lines"), [
    pytest.param("target", "reset()\n", [6], id="same-name"),
    pytest.param("unrelated", "reset()\n", [], id="unrelated-name"),
    pytest.param("target", "", [], id="uncalled-reset"),
])
def test_plain_module_reexport_preserves_prebound_global(
    tmp_path: Path, global_name: str, setup: str, lines: list[int],
) -> None:
    app = _write(tmp_path, "app.py", (
        "def reset():\n"
        f"    global {global_name}\n"
        f"    {global_name} = lambda: 0\n"
        "def start():\n"
        "    def helper():\n"
        "        return target()\n"
        "    return helper()\n"
        f"{setup}"
        "start()\n"
        "from bridge import target\n"
        "start()\n"
    ))
    bridge = _write(tmp_path, "bridge.py", "from core import target\n")
    core = _write(tmp_path, "core.py", "def target(): pass\n")
    result = extract([app, bridge, core], root=tmp_path, cache_root=tmp_path / "out", parallel=False)
    calls = [edge for edge in result["edges"] if edge["relation"] == "calls" and edge["target"] == "core_target"]
    assert sorted({line for call in calls for line in edge_lines(call)}) == lines


def test_plain_module_reexport_eager_call_invalidates_incremental_binding(tmp_path: Path) -> None:
    app = _write(tmp_path, "app.py", "def start(): return target()\nfrom bridge import target\n")
    bridge = _write(tmp_path, "bridge.py", "from core import target\n")
    core = _write(tmp_path, "core.py", "def target(): pass\n")
    options = {"root": tmp_path, "cache_root": tmp_path / "out", "parallel": False}
    original = extract([app, bridge, core], **options)
    assert _calls(original) == {("start()", "target()", "core.py", "EXTRACTED")}

    _write(tmp_path, "app.py", "def start(): return target()\nstart()\nfrom bridge import target\n")
    result = extract(
        [app], **options,
        resolution_context_nodes=original["nodes"],
        resolution_context_edges=original["edges"],
    )
    assert not _calls(result, original["nodes"])


def test_plain_module_reexport_keeps_each_call_site(tmp_path: Path) -> None:
    app = _write(tmp_path, "app.py", (
        "from bridge import target\n"
        "def start():\n"
        "    target(); target()\n"
        "    return target()\n"
    ))
    bridge = _write(tmp_path, "bridge.py", "from core import target\n")
    core = _write(tmp_path, "core.py", "def target(): pass\n")
    options = {"root": tmp_path, "cache_root": tmp_path / "out", "parallel": False}
    full = extract([app, bridge, core], **options)
    warm = extract([app, bridge, core], **options)
    incremental = extract(
        [app], **options,
        resolution_context_nodes=full["nodes"],
        resolution_context_edges=full["edges"],
    )
    for result in (full, warm, incremental):
        call, = (edge for edge in result["edges"] if edge["relation"] == "calls")
        assert (call["source"], call["target"], call["confidence"]) == ("app_start", "core_target", "EXTRACTED")
        assert edge_lines(call) == [3, 4]
        assert len(call["also_seen"]) == 1


def test_python_call_through_aliased_module_reexport_chain(tmp_path: Path) -> None:
    paths = [
        _write(tmp_path, "core.py", "def target(): pass\n"),
        _write(tmp_path, "relay.py", "from core import target as relay\n"),
        _write(tmp_path, "bridge.py", "from relay import relay as public\n"),
        _write(tmp_path, "app.py", "from bridge import public as run\ndef start(): return run()\n"),
    ]
    result = extract(paths, root=tmp_path, cache_root=tmp_path / "out", parallel=False)
    assert _calls(result) == {("start()", "target()", "core.py", "EXTRACTED")}
    assert not any(edge["relation"] == "re_exports" for edge in result["edges"])


@pytest.mark.parametrize("bridge_source", [
    "from outside import target\n",
    "from core import target\ntarget = None\n",
    "from core import target\ndel target\n",
    "def setup():\n    from core import target\n",
    "class Scope:\n    from core import target\n",
    "from core import *\n",
    "from core import target\nfrom app import *\n",
    "from core import target\nif flag:\n    from app import *\n",
    "if flag:\n    from core import target\nelse:\n    from other import target\n",
    "from app import target\n",
])
def test_plain_module_reexport_needs_an_unambiguous_module_binding(tmp_path: Path, bridge_source: str) -> None:
    paths = [
        _write(tmp_path, "core.py", "def target(): pass\n"),
        _write(tmp_path, "other.py", "def target(): pass\n"),
        _write(tmp_path, "bridge.py", bridge_source),
        _write(tmp_path, "app.py", "from bridge import target\ndef start(): return target()\n"),
    ]
    result = extract(paths, root=tmp_path, cache_root=tmp_path / "out", parallel=False)
    assert not _calls(result)


@pytest.mark.parametrize(("core_source", "app_body", "expected"), [
    ("def target(): pass\ntarget = None\n", "def start(): return target()\n", set()),
    ("class Scope:\n    def target(self): pass\n", "def start(): return target()\n", set()),
    ("def target(): pass\n", "def start(target): return target()\n", set()),
    ("def target(): pass\n", "def start():\n    target = None\n    return target()\n", set()),
    ("def target(): pass\n", "def start():\n    from other import target\n    return target()\n",
     {("start()", "target()", "other.py", "EXTRACTED")}),
])
@pytest.mark.parametrize("late_import", [False, True], ids=["early-import", "late-import"])
def test_plain_module_reexport_respects_lexical_bindings(
    tmp_path: Path, core_source: str, app_body: str, expected: set[tuple[str, str, str, str]],
    late_import: bool,
) -> None:
    import_line = "from bridge import target\n"
    paths = [
        _write(tmp_path, "core.py", core_source),
        _write(tmp_path, "other.py", "def target(): pass\n"),
        _write(tmp_path, "bridge.py", "from core import target\n"),
        _write(tmp_path, "app.py", app_body + import_line if late_import else import_line + app_body),
    ]
    result = extract(paths, root=tmp_path, cache_root=tmp_path / "out", parallel=False)
    assert _calls(result) == expected


def test_local_definition_can_shadow_external_import(tmp_path: Path) -> None:
    caller = _write(
        tmp_path, "app/migrate.py",
        "from sqlalchemy import text\n"
        "def check():\n"
        "    def text(): return 1\n"
        "    return text()\n",
    )
    decoy = _write(tmp_path, "other.py", "def text(): pass\n")

    result = extract([caller, decoy], root=tmp_path, cache_root=tmp_path / "out", parallel=False)

    assert _calls(result) == {("check()", "text()", "app/migrate.py", "EXTRACTED")}


def test_internal_import_in_classmethod_is_preserved(tmp_path: Path) -> None:
    caller = _write(
        tmp_path, "app/migrate.py",
        "from tools.convert import text as render\n"
        "class Runner:\n"
        "    @classmethod\n"
        "    def check(cls):\n"
        "        return render()\n",
    )
    target = _write(tmp_path, "tools/convert.py", "def text(): pass\n")

    result = extract([caller, target], root=tmp_path, cache_root=tmp_path / "out", parallel=False)

    assert _calls(result) == {(".check()", "text()", "tools/convert.py", "EXTRACTED")}


def test_function_local_import_shadows_module_alias(tmp_path: Path) -> None:
    caller = _write(
        tmp_path, "app/migrate.py",
        "from original import text as render\n"
        "def check():\n    from replacement import text as render\n    return render()\n",
    )
    original = _write(tmp_path, "original.py", "def text(): pass\n")
    replacement = _write(tmp_path, "replacement.py", "def text(): pass\n")

    result = extract(
        [caller, original, replacement], root=tmp_path, cache_root=tmp_path / "out", parallel=False,
    )

    assert _calls(result) == {("check()", "text()", "replacement.py", "EXTRACTED")}


def test_nested_function_call_does_not_bind_to_same_file_definition(tmp_path: Path) -> None:
    # Review of #5428: a call inside a nested function, to a name its enclosing function
    # imported, must not bind to the same-named definition in this file.
    _write(tmp_path, "pkg/__init__.py", "")
    helper = _write(tmp_path, "pkg/helper.py", "def run(): pass\n")
    module = _write(
        tmp_path, "pkg/mod.py",
        "def run(): pass\n\n"
        "def outer():\n"
        "    from .helper import run\n"
        "    def inner():\n"
        "        run()\n"
        "    return inner\n",
    )

    result = extract([module, helper], root=tmp_path, cache_root=tmp_path / "out", parallel=False)

    calls = _calls(result)
    assert any(target == "run()" and path == "pkg/helper.py" for _, target, path, _ in calls)
    assert not any(target == "run()" and path == "pkg/mod.py" for _, target, path, _ in calls)


def test_function_local_import_is_not_a_package_reexport(tmp_path: Path) -> None:
    # Review of #5428: an import inside a function in __init__.py must not re-export the name.
    init = _write(tmp_path, "pkg/__init__.py", "def setup():\n    from .helper import run\n    return run\n")
    helper = _write(tmp_path, "pkg/helper.py", "def run(): pass\n")
    consumer = _write(tmp_path, "app.py", "from pkg import run\ndef main():\n    run()\n")

    result = extract([consumer, helper, init], root=tmp_path, cache_root=tmp_path / "out", parallel=False)

    assert _calls(result) == set()


@pytest.mark.parametrize(
    ("declaration", "target"),
    [
        ("from fastapi import Request", ""),
        ("from fastapi import Incoming as Request", ""),
        ("from models import Request", "models.py"),
        ("", "models.py"),
    ],
)
def test_annotation_respects_import(tmp_path: Path, declaration: str, target: str) -> None:
    app = _write(
        tmp_path, "app.py",
        f"{declaration}\ndef handler(req: Request) -> list[Request]: pass\n",
    )
    models = _write(tmp_path, "models.py", "class Request: pass\n")
    local = _write(tmp_path, "local.py", "from models import Request\ndef make() -> Request: pass\n")
    for _ in range(2):  # Cold and warm AST cache.
        result = extract([app, models, local], root=tmp_path, parallel=False, cache_root=tmp_path / "out")
        files = {node["id"]: Path(node["source_file"]).name for node in result["nodes"]}
        refs = {
            (edge["source"], edge["context"], files[edge["target"]]) for edge in result["edges"]
            if edge["relation"] == "references"
        }
        assert refs == {
            ("app_handler", "parameter_type", target),
            ("app_handler", "generic_arg", target),
            ("local_make", "return_type", "models.py"),
        }


def test_annotation_finds_package_under_another_source_root(tmp_path: Path) -> None:
    app = _write(tmp_path, "app.py", "from pkg import Request\ndef handle(req: Request): pass\n")
    package = _write(tmp_path, "lib/pkg/__init__.py", "class Request: pass\n")
    result = extract([app, package], root=tmp_path, parallel=False, cache_root=tmp_path / "out")
    files = {n["id"]: n["source_file"] for n in result["nodes"]}
    targets = [Path(files[e["target"]]) for e in result["edges"] if e["relation"] == "references"]
    assert targets == [package.relative_to(tmp_path)]


@pytest.mark.parametrize("forward", [True, False])
def test_annotation_respects_local_class_after_import(tmp_path: Path, forward: bool) -> None:
    definition = "class Request: pass\n"
    handler = "def handle(req: Request): pass\n"
    app = _write(
        tmp_path, "app.py",
        "from __future__ import annotations\nfrom fastapi import Request\n"
        + (handler + definition if forward else definition + handler),
    )
    result = extract([app], root=tmp_path, parallel=False, cache_root=tmp_path / "out")
    assert [e["target"] for e in result["edges"] if e["relation"] == "references"] == ["app_request"]


@pytest.mark.parametrize(
    ("binding", "target"),
    [
        ("def Config(): pass", "app_config"),
        ("if True:\n    class Config: pass", "app_config"),
        ("import models\nConfig = models.Config", "models_config"),
        ("from models import Local\nConfig = Local", "models_local"),
    ],
)
def test_deferred_annotation_follows_module_rebinding(tmp_path: Path, binding: str, target: str) -> None:
    app = _write(
        tmp_path, "app.py",
        "from __future__ import annotations\nfrom ext import Config\n"
        f"def handle(c: Config): pass\n{binding}\n",
    )
    paths = [app]
    if "models" in binding:
        paths.append(_write(tmp_path, "models.py", "class Config: pass\nclass Local: pass\n"))
    result = extract(paths, root=tmp_path, parallel=False, cache_root=tmp_path / "out")
    assert [e["target"] for e in result["edges"] if e["relation"] == "references"] == [target]


def test_namespace_submodule_clears_only_its_own_binding(tmp_path: Path) -> None:
    from graphify.extractors.resolution import _collect_python_facts_for_path

    app = _write(tmp_path, "app.py", "from nspkg import models as m, missing\ndef f(x: m.Response): pass\n")
    models = _write(tmp_path, "nspkg/models.py", "class Response: pass\n")
    facts, _, _ = _collect_python_facts_for_path(app, tmp_path, set())
    assert facts.python_unresolved_imports[app.resolve()] == {"missing": "nspkg"}
    result = extract([app, models], root=tmp_path, parallel=False, cache_root=tmp_path / "out")
    assert [e["target"] for e in result["edges"] if e["relation"] == "references"] == ["nspkg_models_response"]


@pytest.mark.parametrize(
    ("declaration", "name"),
    [("import requests", "requests"), ("import requests as r", "r"), ("from ext import api as r", "r")],
)
def test_qualified_annotations_keep_distinct_modules(tmp_path: Path, declaration: str, name: str) -> None:
    app = _write(
        tmp_path, "app.py",
        f"{declaration}\nimport models as local\n"
        f"def handle(x: {name}.Response, y: local.Response) -> list[{name}.Response]: pass\n",
    )
    models = _write(tmp_path, "models.py", "class Response: pass\n")
    for _ in range(2):
        result = extract([app, models], root=tmp_path, parallel=False, cache_root=tmp_path / "out")
        files = {n["id"]: n["source_file"] for n in result["nodes"]}
        refs = sorted(
            (e["context"], files[e["target"]]) for e in result["edges"]
            if e["relation"] == "references"
        )
        assert refs == [("generic_arg", ""), ("parameter_type", ""), ("parameter_type", "models.py")]


def test_class_supersedes_earlier_annotation_alias(tmp_path: Path) -> None:
    app = _write(
        tmp_path, "app.py",
        "from ext import Config\nfrom models import Local\nConfig = Local\n"
        "class Config: pass\ndef handle(c: Config): pass\n",
    )
    models = _write(tmp_path, "models.py", "class Local: pass\n")
    result = extract([app, models], root=tmp_path, parallel=False, cache_root=tmp_path / "out")
    assert [e["target"] for e in result["edges"] if e["relation"] == "references"] == ["app_config"]
