"""MoonBit extraction through the CLI's dispatch and cross-package resolver.

The fixture project lives in tests/fixtures/moonbit_packages/ and is copied into
tmp_path so node IDs and the AST cache never depend on the checkout location.
Tests that parse .mbt/.mbti need a tree-sitter-moonbit grammar new enough for
the extractor; the manifest, routing and grammar-failure tests always run.
"""
import json
import os
import shutil
import subprocess
import sys
import types
from pathlib import Path, PurePosixPath

import pytest

import graphify.extractors.moonbit as moonbit
from graphify.detect import FileType, classify_file
from graphify.extract import _lang_family, extract, extract_moonbit
from graphify.moonbit_resolution import _folder, _scopes_for, resolve_moonbit
from graphify.rcfile import effective_suffix

FIXTURE = Path(__file__).parent / "fixtures" / "moonbit_packages"


def _grammar_ok() -> bool:
    try:
        moonbit._moonbit_language()
    except (ImportError, moonbit.GrammarUnavailable):
        return False
    return True


needs_moonbit = pytest.mark.skipif(
    not _grammar_ok(), reason="compatible tree-sitter-moonbit grammar not installed"
)


@pytest.fixture
def project(tmp_path):
    shutil.copytree(FIXTURE, tmp_path, dirs_exist_ok=True)
    return sorted(p for p in tmp_path.rglob("*") if p.is_file())


@pytest.fixture
def fresh_grammar_cache():
    moonbit._moonbit_language.cache_clear()
    yield
    moonbit._moonbit_language.cache_clear()


def _write(root: Path, files: dict[str, str]) -> list[Path]:
    paths = []
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        paths.append(path)
    return paths


def _edges(graph: dict) -> set:
    return {(e["source"], e["relation"], e["target"])
            for e in graph.get("links", graph.get("edges", []))}


def _extract_tree(root: Path) -> dict:
    paths = sorted(p for p in root.rglob("*") if p.is_file())
    return extract(paths, root=root, cache_root=root, parallel=False)


def test_moonbit_routing(project):
    for path in project:
        assert classify_file(path) == FileType.CODE
        assert _lang_family(str(path)) == "moonbit"


@needs_moonbit
def test_moonbit_packages(tmp_path, project):
    graph = extract(project, root=tmp_path, cache_root=tmp_path, parallel=False)
    nodes = graph["nodes"]
    edges = _edges(graph)
    assert ("app_main_run", "calls", "lib_math_read") in edges
    assert ("app_main_make", "calls", "lib_math_box_zero") in edges
    assert ("app_main_make", "references", "lib_math_box") in edges
    assert not any(s == "app_main_unrelated" and r == "calls" for s, r, _ in edges)
    assert any(r == "implements" and t == "lib_math_value" for _, r, t in edges)
    assert ("app_moon_pkg_package", "imports", "lib_moon_pkg_package") in edges
    assert {n["moonbit_kind"] for n in nodes} >= {
        "fn", "method", "struct", "enum", "type", "trait", "impl",
        "test", "let", "const", "package", "module", "file",
    }
    assert any(n["source_file"].endswith(".mbti") and n["moonbit_name"] == "read" for n in nodes)
    assert not any(k.startswith("_moonbit") for n in nodes for k in n)
    assert len(nodes) == 26
    assert len(graph["edges"]) == 34


@needs_moonbit
def test_current_manifests(tmp_path, project):
    """moon.pkg / moon.mod (the non-JSON manifest DSL) resolve the same aliases."""
    for path in project:
        if path.name.endswith(".json"):
            target = path.with_suffix("")
            path.rename(target)
            target.write_text({"moon.mod": 'name = "example/game"',
                               "moon.pkg": 'import { "example/game/lib" @math, }'
                               if target.parent.name == "app" else ""}[target.name])
    graph = _extract_tree(tmp_path)
    assert ("app_main_run", "calls", "lib_math_read") in _edges(graph)


@needs_moonbit
def test_crlf_source_matches_lf(tmp_path, project):
    """The grammar rejects CRLF between items; CRLF files must extract the same."""
    path = tmp_path / "app" / "main.mbt"
    lf_bytes = path.read_bytes().replace(b"\r\n", b"\n")  # whatever the checkout did
    path.write_bytes(lf_bytes)
    lf = extract_moonbit(path)
    path.write_bytes(lf_bytes.replace(b"\n", b"\r\n"))
    assert extract_moonbit(path) == lf


@needs_moonbit
def test_pattern_bindings_shadow_globals(tmp_path):
    """Names bound by patterns, match arms, loops and `is` tests are locals in
    their scope; a call through them must not bind to a global of that name."""
    _write(tmp_path, {
        "lib/moon.pkg.json": "{}",
        "lib/a.mbt": """pub fn read() -> Int { 1 }
fn pair() -> (() -> Int, Int) { (fn() { 2 }, 0) }
fn tuple_bound() -> Int {
  let (read, _) = pair()
  read()
}
fn match_bound(x : (() -> Int)?) -> Int {
  match x {
    Some(read) => read()
    None => 0
  }
}
fn loop_bound(xs : Array[() -> Int]) -> Int {
  for read in xs {
    ignore(read())
  }
  0
}
fn is_bound(x : (() -> Int)?) -> Int {
  if x is Some(read) { read() } else { 0 }
}
fn after_scope(x : Int?) -> Int {
  let n = match x {
    Some(read) => read
    None => 0
  }
  n + read()
}
""",
    })
    calls = {(s, t) for s, r, t in _edges(_extract_tree(tmp_path)) if r == "calls"}
    for caller in ("tuple_bound", "match_bound", "loop_bound", "is_bound"):
        assert (f"lib_a_{caller}", "lib_a_read") not in calls, caller
    assert ("lib_a_after_scope", "lib_a_read") in calls


@needs_moonbit
def test_condition_bindings_follow_branches(tmp_path):
    """`is` bindings hold in the condition and the then-branch (also inside
    parentheses and `&&`), not in the else-branch; `guard ... is` binds for the
    rest of the block but not in its own else."""
    _write(tmp_path, {
        "lib/moon.pkg.json": "{}",
        "lib/a.mbt": """pub fn read() -> Int { 1 }
fn paren_then(x : (() -> Int)?) -> Int {
  if (x is Some(read)) { read() } else { 0 }
}
fn paren_else(x : (() -> Int)?) -> Int {
  if (x is Some(read)) { 0 } else { read() }
}
fn and_then(x : (() -> Int)?, a : Bool) -> Int {
  if a && x is Some(read) { read() } else { 0 }
}
fn and_condition(x : (() -> Int)?) -> Bool {
  if x is Some(read) && read() > 0 { true } else { false }
}
fn guard_after(x : (() -> Int)?) -> Int {
  guard x is Some(read) else { return 0 }
  read()
}
fn guard_else(x : (() -> Int)?) -> Int {
  guard x is Some(_) else { return read() }
  0
}
fn while_body(x : (() -> Int)?) -> Unit {
  while x is Some(read) { ignore(read()) }
}
fn guard_and(x : (() -> Int)?) -> Int {
  guard x is Some(read) && read() > 0 else { return 0 }
  read()
}
fn comment_then(x : (() -> Int)?) -> Int {
  if x is Some(read) /* note */ { read() } else { 0 }
}
fn comment_else(x : (() -> Int)?) -> Int {
  if x is Some(read) /* note */ { 0 } else { read() }
}
""",
    })
    calls = {s for s, r, t in _edges(_extract_tree(tmp_path)) if r == "calls" and t == "lib_a_read"}
    for shadowed in ("paren_then", "and_then", "and_condition", "guard_after", "while_body",
                     "guard_and", "comment_then"):
        assert f"lib_a_{shadowed}" not in calls, shadowed
    for unshadowed in ("paren_else", "guard_else", "comment_else"):
        assert f"lib_a_{unshadowed}" in calls, unshadowed


@needs_moonbit
def test_generic_method_expression_is_not_bound(tmp_path):
    """`T::read(x)` on a type parameter `T` dispatches at the call site, even
    when the package also has a concrete `T` with `T::read`; only a call
    outside the generic scope binds to the concrete method."""
    _write(tmp_path, {
        "lib/moon.pkg.json": "{}",
        "lib/a.mbt": "pub trait Reader { read(Self) -> Int }\n"
                     "pub struct T { v : Int }\n"
                     "pub fn T::read(self : T) -> Int { self.v }\n"
                     "fn[T : Reader] generic(x : T) -> Int { T::read(x) }\n"
                     "fn concrete(x : T) -> Int { T::read(x) }\n",
    })
    calls = {(s, t) for s, r, t in _edges(_extract_tree(tmp_path)) if r == "calls"}
    assert ("lib_a_concrete", "lib_a_t_read") in calls
    assert not any(s == "lib_a_generic" for s, _ in calls)


@needs_moonbit
def test_test_declarations_stay_in_their_compilation(tmp_path):
    """Production code never binds to a declaration that only a test file has;
    white-box tests see the package plus other white-box files; black-box
    tests (a separate package) see only black-box files by bare name."""
    _write(tmp_path, {
        "lib/moon.pkg.json": "{}",
        "lib/a.mbt": "pub fn read() -> Int { 1 }\n"
                     "fn uses_bb() -> Int { bb_helper() }\n"
                     "fn uses_wb() -> Int { wb_helper() }\n",
        "lib/a_test.mbt": "fn bb_helper() -> Int { 2 }\n"
                          "fn bb_user() -> Int { bb_helper() + read() }\n",
        "lib/b_test.mbt": "fn bb_other() -> Int { bb_helper() }\n",
        "lib/a_wbtest.mbt": "fn wb_helper() -> Int { read() }\n",
        "lib/b_wbtest.mbt": "fn wb_user() -> Int { wb_helper() + bb_helper() }\n",
    })
    calls = {(s, t) for s, r, t in _edges(_extract_tree(tmp_path)) if r == "calls"}
    # production
    assert not any(s in {"lib_a_uses_bb", "lib_a_uses_wb"} for s, _ in calls)
    # white-box: the package and white-box files, not black-box ones
    assert ("lib_a_wbtest_wb_helper", "lib_a_read") in calls
    assert ("lib_b_wbtest_wb_user", "lib_a_wbtest_wb_helper") in calls
    assert ("lib_b_wbtest_wb_user", "lib_a_test_bb_helper") not in calls
    # black-box: other black-box files only
    assert ("lib_b_test_bb_other", "lib_a_test_bb_helper") in calls
    assert ("lib_a_test_bb_user", "lib_a_test_bb_helper") in calls
    assert ("lib_a_test_bb_user", "lib_a_read") not in calls


@needs_moonbit
@pytest.mark.parametrize("order", ["sorted", "reversed"])
@pytest.mark.parametrize("agree", [True, False])
def test_coexisting_manifests_merge_in_any_order(tmp_path, order, agree):
    """moon.pkg and moon.pkg.json in one directory: agreeing bindings bind,
    conflicting ones bind nothing, whatever order the files arrive in."""
    other = "lib" if agree else "other"
    _write(tmp_path, _two_packages({
        "app/moon.pkg.json": '{"import": [{"path": "example/game/lib", "alias": "math"}]}',
        "app/moon.pkg": f'import {{ "example/game/{other}" @math, }}\n',
    }))
    paths = sorted(p for p in tmp_path.rglob("*") if p.is_file())
    if order == "reversed":
        paths.reverse()
    graph = extract(paths, root=tmp_path, cache_root=tmp_path, parallel=False)
    calls = {(s, t) for s, r, t in _edges(graph) if r == "calls"}
    assert (("app_main_run", "lib_lib_read") in calls) is agree
    assert ("app_main_run", "other_other_read") not in calls


@needs_moonbit
def test_same_file_call_checks_whole_package(tmp_path):
    """A same-file match is not enough when another file of the package
    declares the same name."""
    _write(tmp_path, {
        "lib/moon.pkg.json": "{}",
        "lib/a.mbt": "pub fn read() -> Int { 1 }\nfn use_it() -> Int { read() }\n",
        "lib/b.mbt": "pub fn read() -> Int { 2 }\n",
    })
    calls = {(s, t) for s, r, t in _edges(_extract_tree(tmp_path)) if r == "calls"}
    assert not any(s == "lib_a_use_it" for s, _ in calls)


def _two_packages(extra: dict[str, str]) -> dict[str, str]:
    return {
        "moon.mod.json": '{"name": "example/game"}',
        "lib/moon.pkg.json": "{}",
        "lib/lib.mbt": "pub fn read() -> Int { 1 }\n",
        "other/moon.pkg.json": "{}",
        "other/other.mbt": "pub fn read() -> Int { 2 }\n",
        "app/main.mbt": "fn run() -> Int { @math.read() }\n",
        **extra,
    }


@needs_moonbit
def test_test_imports_do_not_override_production(tmp_path):
    _write(tmp_path, _two_packages({
        "app/moon.pkg.json": json.dumps({
            "import": [{"path": "example/game/lib", "alias": "math"}],
            "test-import": [{"path": "example/game/other", "alias": "math"}],
        }),
        "app/main_test.mbt": 'test "t" { ignore(@math.read()) }\n',
    }))
    calls = {(s, t) for s, r, t in _edges(_extract_tree(tmp_path)) if r == "calls"}
    assert ("app_main_run", "lib_lib_read") in calls
    assert ("app_main_run", "other_other_read") not in calls
    # The black-box test sees both bindings of `math`: conflicting, so no edge.
    assert not any(s.startswith("app_main_test") for s, _ in calls)


@needs_moonbit
def test_dsl_test_imports_are_scoped(tmp_path):
    _write(tmp_path, _two_packages({
        "app/moon.pkg": 'import { "example/game/lib" @math, }\n'
                        'import { "example/game/other" @math, } for "test"\n',
    }))
    calls = {(s, t) for s, r, t in _edges(_extract_tree(tmp_path)) if r == "calls"}
    assert ("app_main_run", "lib_lib_read") in calls


@needs_moonbit
def test_dsl_alias_with_slashes(tmp_path):
    """`"a/b/lib" @immut/lib` binds `@immut/lib.f`, as MoonBit core writes it."""
    files = _two_packages({
        "app/moon.pkg": 'import { "example/game/lib" @immut/math }\n',
    })
    files = {k: v.replace("@math.", "@immut/math.") if k.endswith(".mbt") else v
             for k, v in files.items()}
    assert any("@immut/math." in v for v in files.values())
    _write(tmp_path, files)
    calls = {(s, t) for s, r, t in _edges(_extract_tree(tmp_path)) if r == "calls"}
    assert ("app_main_run", "lib_lib_read") in calls


@pytest.mark.parametrize("alias", ["@immut/", "@/math"])
def test_dsl_malformed_slashed_alias(tmp_path, alias):
    path = tmp_path / "moon.pkg"
    path.write_text(f'import {{ "a/b" {alias} }}\n')
    assert "malformed import block" in extract_moonbit(path)["error"]


@needs_moonbit
def test_dsl_qualifier_needs_no_space(tmp_path):
    """`for"test"` is still a test qualifier: production code gets no edge."""
    _write(tmp_path, _two_packages({
        "app/moon.pkg": 'import { "example/game/lib" @math } for"test"\n',
    }))
    calls = {(s, t) for s, r, t in _edges(_extract_tree(tmp_path)) if r == "calls"}
    assert ("app_main_run", "lib_lib_read") not in calls


@needs_moonbit
def test_conflicting_alias_gives_no_edge(tmp_path):
    _write(tmp_path, _two_packages({
        "app/moon.pkg.json": json.dumps({"import": [
            {"path": "example/game/lib", "alias": "math"},
            {"path": "example/game/other", "alias": "math"},
        ]}),
    }))
    calls = {(s, t) for s, r, t in _edges(_extract_tree(tmp_path)) if r == "calls"}
    assert not any(s == "app_main_run" for s, _ in calls)


@needs_moonbit
def test_unbound_alias_is_not_guessed(tmp_path):
    """`@util` binds only through the caller's manifest, never by matching a
    package's full name."""
    _write(tmp_path, {
        "moon.mod.json": '{"name": "util"}',
        "moon.pkg.json": "{}",
        "util.mbt": "pub fn read() -> Int { 1 }\n",
        "app/moon.pkg.json": '{"import": []}',
        "app/main.mbt": "fn run() -> Int { @util.read() }\n",
    })
    calls = {(s, t) for s, r, t in _edges(_extract_tree(tmp_path)) if r == "calls"}
    assert not any(s == "app_main_run" for s, _ in calls)


@needs_moonbit
def test_uppercase_suffix_resolves_and_leaves_no_scratch_keys(tmp_path):
    """`.MBT` dispatches, so it must also wake the resolver, and the resolver's
    in-memory directory keys must never reach the returned nodes."""
    _write(tmp_path, {"A.MBT": "pub fn read() -> Int { 1 }\nfn run() -> Int { read() }\n"})
    graph = _extract_tree(tmp_path)
    assert ("a_run", "calls", "a_read") in _edges(graph)
    assert not any(k.startswith("_moonbit") for n in graph["nodes"] for k in n)


def test_windows_context_rebuild_mixed_language():
    """An incremental run on Windows: unchanged MoonBit files arrive as context
    nodes anchored by the CLI/watch builders (``C:/src/lib``), re-extracted ones
    carry native ``C:\\src\\app`` paths, and a Python node shares the list.
    They must meet in one directory form, and no scratch key may survive."""
    context = [
        {"id": "moon_mod_module", "source_file": "moon.mod.json", "moonbit_kind": "module",
         "moonbit_name": "example/game", "moonbit_source": "", "_moonbit_ctx_dir": "C:/src"},
        {"id": "lib_moon_pkg_package", "source_file": "lib/moon.pkg.json", "moonbit_kind": "package",
         "moonbit_name": "", "moonbit_imports": {}, "_moonbit_ctx_dir": "C:/src/lib"},
        {"id": "lib_math_read", "source_file": "lib/math.mbt", "moonbit_kind": "fn",
         "moonbit_name": "read", "_moonbit_ctx_dir": "C:/src/lib"},
    ]
    python = {"id": "tool_main", "source_file": "C:\\src\\tool.py", "label": "main()"}
    fresh = [
        {"id": "app_moon_pkg_package", "source_file": "C:\\src\\app\\moon.pkg.json",
         "moonbit_kind": "package", "moonbit_name": "",
         "moonbit_imports": {"import": {"math": ["example/game/lib"]}}},
        {"id": "app_main_run", "source_file": "C:\\src\\app\\main.mbt", "moonbit_kind": "fn",
         "moonbit_name": "run", "moonbit_refs": [["calls", "@math.read", 1]]},
    ]
    nodes = [python, *context, *fresh]
    edges: list[dict] = []
    resolve_moonbit([{"nodes": fresh}], nodes, edges)
    found = {(e["source"], e["relation"], e["target"]) for e in edges}
    assert ("app_main_run", "calls", "lib_math_read") in found
    assert ("app_moon_pkg_package", "imports", "lib_moon_pkg_package") in found
    # The fresh package sits under the context module: C:\\src\\app -> C:/src/app.
    assert fresh[0]["label"] == "example/game/app"
    assert ("moon_mod_module", "contains", "app_moon_pkg_package") in found
    assert not any(e["source"] == "tool_main" or e["target"] == "tool_main" for e in edges)
    assert not any(k.startswith("_moonbit") for n in nodes for k in n)


def test_windows_style_paths():
    assert _folder({"source_file": "app\\main.mbt"}) == PurePosixPath("app")
    assert _scopes_for("app\\main_test.MBT") == ("import", "test")
    assert _scopes_for("C:\\src\\app\\main_wbtest.mbt") == ("import", "wbtest")
    assert _scopes_for("app/main.mbt") == ("import",)


@needs_moonbit
def test_syntax_error_is_a_failed_extraction(tmp_path):
    path = tmp_path / "a.mbt"
    path.write_text("pub fn read(\n", encoding="utf-8")
    result = extract_moonbit(path)
    assert result["nodes"] == []
    assert "syntax error near line 1" in result["error"]


@pytest.mark.usefixtures("project", "fresh_grammar_cache")
def test_manifests_without_grammar(tmp_path, monkeypatch):
    """Manifests do not need the grammar; source files report it as missing."""
    monkeypatch.setitem(sys.modules, "tree_sitter_moonbit", None)
    manifest = extract_moonbit(tmp_path / "app" / "moon.pkg.json")
    assert "error" not in manifest
    assert any(n["moonbit_kind"] == "package" for n in manifest["nodes"])
    source = extract_moonbit(tmp_path / "app" / "main.mbt")
    assert source["nodes"] == []
    assert "not installed" in source["error"]


@pytest.mark.usefixtures("project", "fresh_grammar_cache")
def test_incompatible_grammar_fails_closed(tmp_path, monkeypatch):
    """A grammar without the expected nodes (PyPI 1.0.0) is an error, not an empty file."""
    pytest.importorskip("tree_sitter")
    stub = types.ModuleType("tree_sitter_moonbit")
    setattr(stub, "language", _python_grammar)
    monkeypatch.setitem(sys.modules, "tree_sitter_moonbit", stub)
    result = extract_moonbit(tmp_path / "lib" / "math.mbt")
    assert result["nodes"] == []
    assert "failed to load" in result["error"]
    assert "import_declaration" in result["error"]


def _python_grammar():
    import tree_sitter_python

    return tree_sitter_python.language()


def test_non_moonbit_unchanged(tmp_path):
    assert effective_suffix(Path("unrelated.pkg.json")) == ".json"
    assert effective_suffix(Path("unrelated.mod")) == ".mod"
    path = tmp_path / "example.py"
    path.write_text("def hello(): return 42\n")
    result = extract([path], root=tmp_path, cache_root=tmp_path, parallel=False)
    assert any(n["id"] == "example_hello" for n in result["nodes"])
    assert all("moonbit_kind" not in n for n in result["nodes"])


def test_bad_manifest(tmp_path):
    path = tmp_path / "moon.pkg.json"
    path.write_text("{")
    assert extract_moonbit(path)["error"]


# --- incremental runs -------------------------------------------------------

_COMMANDS = {
    "extract": ["extract", "--code-only", "--no-cluster"],
    "update": ["update"],
}
_LIB2 = {
    "lib2/moon.pkg.json": '{"import": []}',
    "lib2/other.mbt": "pub fn read() -> Int { 7 }\n",
}


def _drop_read(proj: Path) -> None:
    math = proj / "lib" / "math.mbt"
    text = math.read_text(encoding="utf-8")
    math.write_text(text.replace("pub fn read() -> Int { 42 }\n", ""), encoding="utf-8")


def _append(proj: Path, rel: str, text: str) -> None:
    path = proj / rel
    path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")


RUN_READ = ("app_main_run", "calls", "lib_math_read")

# name: (setup before the first build, dependency edit before the incremental
# run, {edge: (present before the edit, present after it)})
_SCENARIOS = {
    "alias_removed": (
        None,
        lambda p: _write(p, {"app/moon.pkg.json": '{"import": []}'}),
        {RUN_READ: (True, False)},
    ),
    "alias_added": (
        lambda p: _write(p, {"app/moon.pkg.json": '{"import": []}'}),
        lambda p: _write(p, {"app/moon.pkg.json": (FIXTURE / "app" / "moon.pkg.json").read_text()}),
        {RUN_READ: (False, True)},
    ),
    "alias_redirected": (
        lambda p: _write(p, _LIB2),
        lambda p: _write(p, {"app/moon.pkg.json":
                             '{"import": [{"path": "example/game/lib2", "alias": "math"}]}'}),
        {RUN_READ: (True, False), ("app_main_run", "calls", "lib2_other_read"): (False, True)},
    ),
    "manifest_conflict": (
        lambda p: _write(p, _LIB2),
        lambda p: _write(p, {"app/moon.pkg": 'import { "example/game/lib2" @math, }\n'}),
        {RUN_READ: (True, False), ("app_main_run", "calls", "lib2_other_read"): (False, False)},
    ),
    "package_deleted": (
        None,
        lambda p: (p / "lib" / "moon.pkg.json").unlink(),
        {RUN_READ: (True, False), ("app_moon_pkg_package", "imports", "lib_moon_pkg_package"): (True, False)},
    ),
    "declaration_added": (
        lambda p: _append(p, "app/main.mbt", "fn later() -> Int { @math.extra() }\n"),
        lambda p: _append(p, "lib/math.mbt", "pub fn extra() -> Int { 1 }\n"),
        {("app_main_later", "calls", "lib_math_extra"): (False, True)},
    ),
    "declaration_deleted": (
        None,
        _drop_read,
        {RUN_READ: (True, False), ("app_main_run", "calls", "lib_pkg_generated_read"): (False, True)},
    ),
    "ambiguity_created": (
        None,
        lambda p: _write(p, {"lib/more.mbt": "pub fn read() -> Int { 1 }\n"}),
        {RUN_READ: (True, False)},
    ),
    "ambiguity_removed": (
        lambda p: _write(p, {"lib/more.mbt": "pub fn read() -> Int { 1 }\n"}),
        lambda p: (p / "lib" / "more.mbt").unlink(),
        {RUN_READ: (False, True)},
    ),
}


def _isolated_env(tmp_path: Path) -> dict[str, str]:
    """Only what a subprocess needs to start: no API keys, user config or rc files."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "TMPDIR", "TEMP", "TMP") if k in os.environ}
    env.update(HOME=str(home), USERPROFILE=str(home), PYTHONNOUSERSITE="1")
    return env


def _run(command: str, proj: Path, env: dict[str, str]) -> subprocess.CompletedProcess:
    args = [sys.executable, "-m", "graphify", _COMMANDS[command][0], str(proj), *_COMMANDS[command][1:]]
    return subprocess.run(args, cwd=proj.parent, capture_output=True, text=True, env=env)


def _graph(proj: Path) -> dict:
    return json.loads((proj / "graphify-out" / "graph.json").read_text(encoding="utf-8"))


@needs_moonbit
@pytest.mark.parametrize("command", sorted(_COMMANDS))
@pytest.mark.parametrize("scenario", sorted(_SCENARIOS))
def test_incremental_matches_clean_build(tmp_path, command, scenario):
    """After a dependency edit (manifest alias, declaration set, ambiguity), an
    incremental run must give the graph a clean build of the same tree gives."""
    setup, edit, expected = _SCENARIOS[scenario]
    env = _isolated_env(tmp_path)
    proj = tmp_path / "inc" / "proj"
    shutil.copytree(FIXTURE, proj)
    if setup:
        setup(proj)
    first = _run(command, proj, env)
    assert first.returncode == 0, first.stderr
    before = _edges(_graph(proj))
    edit(proj)
    second = _run(command, proj, env)
    assert second.returncode == 0, second.stderr
    after = _edges(_graph(proj))
    for edge, (was, now) in expected.items():
        assert (edge in before, edge in after) == (was, now), edge

    clean = tmp_path / "clean" / "proj"
    shutil.copytree(proj, clean, ignore=shutil.ignore_patterns("graphify-out"))
    full = _run(command, clean, env)
    assert full.returncode == 0, full.stderr
    incremental, rebuilt = _graph(proj), _graph(clean)
    assert {n["id"] for n in incremental["nodes"]} == {n["id"] for n in rebuilt["nodes"]}
    assert _edges(incremental) == _edges(rebuilt)


@needs_moonbit
@pytest.mark.parametrize("command", sorted(_COMMANDS))
def test_partners_are_read_from_the_cache(tmp_path, command):
    """Only the edited file is reparsed; the other MoonBit files are re-resolved
    from their AST cache entries."""
    env = _isolated_env(tmp_path)
    proj = tmp_path / "proj"
    shutil.copytree(FIXTURE, proj)
    assert _run(command, proj, env).returncode == 0
    _append(proj, "lib/math.mbt", "pub fn extra() -> Int { 1 }\n")
    second = _run(command, proj, env)
    assert second.returncode == 0, second.stderr
    assert "AST cache: 5/6 files served from cache" in second.stdout + second.stderr


@needs_moonbit
@pytest.mark.parametrize("command", sorted(_COMMANDS))
def test_package_deletion_reads_importers_from_the_cache(tmp_path, command):
    """Deleting a package manifest re-resolves its importers without reparsing them."""
    env = _isolated_env(tmp_path)
    proj = tmp_path / "proj"
    shutil.copytree(FIXTURE, proj)
    assert _run(command, proj, env).returncode == 0
    (proj / "lib" / "moon.pkg.json").unlink()
    second = _run(command, proj, env)
    assert second.returncode == 0, second.stderr
    assert "AST cache: 5/5 files served from cache" in second.stdout + second.stderr


def _links(graph: dict) -> list[dict]:
    return graph.get("links", graph.get("edges", []))


@needs_moonbit
@pytest.mark.parametrize("command", sorted(_COMMANDS))
def test_manifest_edit_keeps_mixed_language_collision_ids(tmp_path, command):
    """app/main.mbt and app/main.py both declare `run`, so a full build salts
    both ids. Editing only app/moon.pkg re-resolves main.mbt from the cache; its
    id-collision partner must join the batch, or the MoonBit `run` turns bare
    and a saved semantic edge points at a node that no longer exists."""
    env = _isolated_env(tmp_path)
    proj = tmp_path / "inc" / "proj"
    shutil.copytree(FIXTURE, proj)
    (proj / "app" / "moon.pkg.json").unlink()
    _write(proj, {"app/moon.pkg": 'import { "example/game/lib" @math, }\n',
                  "app/main.py": "def run():\n    return 1\n"})
    assert _run(command, proj, env).returncode == 0
    graph = _graph(proj)
    ids = {n["id"] for n in graph["nodes"]}
    mbt_run, py_run = "app_main_mbt_app_main_run", "app_main_py_app_main_run"
    assert {mbt_run, py_run} <= ids
    py_file = next(n["source_file"] for n in graph["nodes"] if n["id"] == py_run)
    semantic = {"source": py_run, "target": mbt_run, "relation": "semantically_similar_to",
                "confidence": "INFERRED", "confidence_score": 0.8, "weight": 0.8,
                "source_file": py_file, "_origin": "semantic"}
    _links(graph).append(semantic)
    (proj / "graphify-out" / "graph.json").write_text(json.dumps(graph), encoding="utf-8")

    _write(proj, {"app/moon.pkg": 'import { "example/game/lib" @math, "example/game/lib" @m2, }\n'})
    second = _run(command, proj, env)
    assert second.returncode == 0, second.stderr
    incremental = _graph(proj)
    node_ids = {n["id"] for n in incremental["nodes"]}
    assert all(e["source"] in node_ids and e["target"] in node_ids for e in _links(incremental))

    clean = tmp_path / "clean" / "proj"
    shutil.copytree(proj, clean, ignore=shutil.ignore_patterns("graphify-out"))
    assert _run(command, clean, env).returncode == 0
    rebuilt = _graph(clean)
    assert node_ids == {n["id"] for n in rebuilt["nodes"]}
    semantic_edge = (py_run, "semantically_similar_to", mbt_run)
    assert _edges(incremental) - {semantic_edge} == _edges(rebuilt)
    if command == "update":
        assert semantic_edge in _edges(incremental)


@needs_moonbit
@pytest.mark.parametrize("command", sorted(_COMMANDS))
def test_windows_stored_paths_rebuild_context(tmp_path, command):
    """A graph.json written on Windows stores backslash paths. The real CLI and
    watch context builders must anchor them, so an incremental run on a mixed
    MoonBit/Python tree still binds the edited file into unchanged packages
    and matches a clean build."""
    env = _isolated_env(tmp_path)
    proj = tmp_path / "inc" / "proj"
    shutil.copytree(FIXTURE, proj)
    _write(proj, {"app/tool.py": "def helper():\n    return 1\n"})
    assert _run(command, proj, env).returncode == 0
    graph = _graph(proj)
    for item in (*graph["nodes"], *_links(graph)):
        if isinstance(item.get("source_file"), str):
            item["source_file"] = item["source_file"].replace("/", "\\")
    assert any("\\" in str(n.get("source_file")) for n in graph["nodes"])
    (proj / "graphify-out" / "graph.json").write_text(json.dumps(graph), encoding="utf-8")

    _append(proj, "app/main.mbt", "fn later() -> Int { @math.read() }\n")
    second = _run(command, proj, env)
    assert second.returncode == 0, second.stderr
    after = _edges(_graph(proj))
    assert ("app_main_later", "calls", "lib_math_read") in after
    assert RUN_READ in after
    assert "app_tool_helper" in {n["id"] for n in _graph(proj)["nodes"]}
    clean = tmp_path / "clean" / "proj"
    shutil.copytree(proj, clean, ignore=shutil.ignore_patterns("graphify-out"))
    assert _run(command, clean, env).returncode == 0
    assert after == _edges(_graph(clean))


@needs_moonbit
def test_syntax_error_keeps_previous_graph(tmp_path):
    """A file the parser cannot read reliably must not replace its last good
    nodes: the update reports the file, refuses the write and graph.json keeps them."""
    env = _isolated_env(tmp_path)
    proj = tmp_path / "proj"
    shutil.copytree(FIXTURE, proj)
    assert _run("update", proj, env).returncode == 0
    before = _graph(proj)
    (proj / "lib" / "math.mbt").write_text("pub fn read(\n", encoding="utf-8")
    second = _run("update", proj, env)
    assert second.returncode != 0
    assert "lib/math.mbt (error region at line 1, no symbols extracted)" in second.stderr
    assert _graph(proj) == before


@needs_moonbit
@pytest.mark.parametrize("broken", [
    'import {\n  "example/game/lib" @math,\n',
    'import { "example/game/lib" @math, }\nimport { "example/game/lib" @extra, } for',
    'import { "example/game/lib" @math, } for "te',
    'import { "example/game/lib" @math, }\nfo',
])
def test_malformed_manifest_keeps_previous_graph(tmp_path, broken):
    """A truncated import block or `for` qualifier is a failed extraction, not
    an empty or mis-scoped import table that would drop or move edges."""
    env = _isolated_env(tmp_path)
    proj = tmp_path / "proj"
    shutil.copytree(FIXTURE, proj)
    (proj / "app" / "moon.pkg.json").unlink()
    _write(proj, {"app/moon.pkg": 'import { "example/game/lib" @math, }\n'})
    assert _run("update", proj, env).returncode == 0
    before = _graph(proj)
    assert RUN_READ in _edges(before)
    _write(proj, {"app/moon.pkg": broken})
    second = _run("update", proj, env)
    assert second.returncode != 0
    assert "app/moon.pkg (syntax error, no symbols extracted)" in second.stderr
    assert _graph(proj) == before
