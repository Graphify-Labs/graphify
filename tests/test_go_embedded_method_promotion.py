"""Go member calls resolve to a method promoted from an embedded type.

`type Server struct{ Base }` promotes `Base`'s methods, so `s.Log()` calls
`Base.Log`. The extractor already emits the `embeds` edge, but the member-call
resolver looked the callee up only among the receiver type's own methods, so
every call through an embedded type (struct or interface) had no edge.

Go's selector rule decides the target: the `f` at the shallowest embedding
depth, legal only when exactly one `f` sits there. The negative cases pin that
rule: two embeds defining the method at one depth, the same type reached twice
at one depth, and a field of the same name, which hides the method.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from graphify.extract import extract

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("tree_sitter_go") is None,
    reason="tree_sitter_go not installed",
)

BASE = (
    "package svc\n\n"
    "type Base struct{}\n\n"
    "func (b *Base) Log(msg string) {}\n"
)


def _targets(tmp_path: Path, files: dict[str, str]) -> list[str]:
    """`Owner.method` of every call made from a `Run`, the owner read off the
    `method` edge so two same-named methods in one file stay apart."""
    for name, body in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    result = extract([tmp_path / n for n in files],
                     cache_root=tmp_path / "graphify-out", parallel=False)
    label = {n["id"]: str(n.get("label", "")) for n in result["nodes"]}
    owner = {e["target"]: label.get(e["source"], "?")
             for e in result["edges"] if e["relation"] == "method"}
    return sorted(
        f"{owner.get(e['target'], '?')}{label[e['target']].removesuffix('()')}"
        for e in result["edges"]
        if e["relation"] == "calls" and e["target"] in label
        and label.get(e["source"], "").endswith("Run()")
    )


def _run(type_decl: str, call: str) -> str:
    return f"package svc\n\n{type_decl}\n\nfunc (s *S) Run() {{ {call} }}\n"


@pytest.mark.parametrize("embed", ["Base", "*Base"])
def test_a_method_of_an_embedded_struct_is_promoted(tmp_path: Path, embed: str):
    assert _targets(tmp_path, {
        "svc/base.go": BASE,
        "svc/s.go": _run(f"type S struct{{ {embed} }}", 's.Log("x")'),
    }) == ["Base.Log"]


def test_a_method_promoted_from_another_package_resolves_there(tmp_path: Path):
    assert _targets(tmp_path, {
        "go.mod": "module example.com/demo\n\ngo 1.22\n",
        "util/counter.go": "package util\n\ntype Counter struct{ n int }\n\nfunc (c *Counter) Inc() { c.n++ }\n",
        "svc/s.go": ('package svc\n\nimport "example.com/demo/util"\n\n'
                     "type S struct{ util.Counter }\n\nfunc (s *S) Run() { s.Inc() }\n"),
    }) == ["Counter.Inc"]


def test_a_method_two_embeddings_deep_is_promoted(tmp_path: Path):
    assert _targets(tmp_path, {
        "svc/base.go": BASE + "\ntype Mid struct{ Base }\n",
        "svc/s.go": _run("type S struct{ Mid }", 's.Log("x")'),
    }) == ["Base.Log"]


def test_a_method_of_an_embedded_interface_is_promoted(tmp_path: Path):
    assert _targets(tmp_path, {
        "svc/io.go": ("package svc\n\ntype Reader interface{ Read() }\n"
                      "type Writer interface{ Write() }\n"
                      "type ReadWriter interface {\n\tReader\n\tWriter\n}\n"),
        "svc/s.go": "package svc\n\nfunc Run(rw ReadWriter) { rw.Read() }\n",
    }) == ["Reader.Read"]


def test_the_types_own_method_wins_over_a_promoted_one(tmp_path: Path):
    assert _targets(tmp_path, {
        "svc/base.go": BASE,
        "svc/s.go": _run("type S struct{ Base }\n\nfunc (s *S) Log(msg string) {}", 's.Log("x")'),
    }) == ["S.Log"]


def test_the_shallowest_promoted_method_wins(tmp_path: Path):
    assert _targets(tmp_path, {
        "svc/base.go": BASE + "\ntype Mid struct{ Base }\n\nfunc (m Mid) Log(msg string) {}\n",
        "svc/s.go": _run("type S struct{ Mid }", 's.Log("x")'),
    }) == ["Mid.Log"]


@pytest.mark.parametrize("type_decl", [
    # Two embeds define Log at the same depth: `s.Log` does not compile.
    "type Other struct{}\n\nfunc (Other) Log(msg string) {}\n\ntype S struct {\n\tBase\n\tOther\n}",
    # The same type reached by two paths at one depth is just as ambiguous.
    "type L1 struct{ Base }\ntype L2 struct{ Base }\ntype S struct {\n\tL1\n\tL2\n}",
    # A field of the same name hides the promoted method.
    "type S struct {\n\tBase\n\tLog func(string)\n}",
    # A local struct of the same name in a func literal does not replace S's fields.
    "var f = func() {\n\ttype S struct{ n int }\n}\n\ntype S struct {\n\tBase\n\tLog func(string)\n}",
    # An embedded type is itself a field named after the type: `s.Log` is the func.
    "type Log func(string)\n\ntype S struct {\n\tBase\n\tLog\n}",
    "type Log func(string)\n\ntype S struct {\n\tBase\n\t*Log\n}",
    # A generic one too, without its type arguments.
    "type Log[T any] func(T)\n\ntype S struct {\n\tBase\n\tLog[string]\n}",
    # A field one level down hides it too, shallower than the method.
    "type Mid struct {\n\tInner\n\tLog func(string)\n}\ntype Inner struct{ Base }\ntype S struct{ Mid }",
])
def test_an_ambiguous_or_hidden_promotion_stays_unresolved(tmp_path: Path, type_decl: str):
    assert _targets(tmp_path, {
        "svc/base.go": BASE,
        "svc/s.go": _run(type_decl, 's.Log("x")'),
    }) == []


def test_an_outside_type_beside_the_match_does_not_block_it(tmp_path: Path):
    # sync.Mutex's methods are unknown here, but if it had a `Log` too, `s.Log` would
    # be ambiguous and not compile: in valid code the call can only mean Base.Log.
    assert _targets(tmp_path, {
        "svc/base.go": BASE,
        "svc/s.go": ('package svc\n\nimport "sync"\n\n'
                     "type S struct {\n\tsync.Mutex\n\tBase\n}\n\n"
                     'func (s *S) Run() { s.Log("x") }\n'),
    }) == ["Base.Log"]


def test_an_outside_type_above_the_match_blocks_it(tmp_path: Path):
    # bufio.Writer's methods are unknown here; one named Log at depth 1 would beat
    # Base.Log at depth 2, so the call stays unresolved rather than guessed.
    assert _targets(tmp_path, {
        "svc/base.go": BASE + "\ntype Mid struct{ Base }\n",
        "svc/s.go": ('package svc\n\nimport "bufio"\n\n'
                     "type S struct {\n\t*bufio.Writer\n\tMid\n}\n\n"
                     'func (s *S) Run() { s.Log("x") }\n'),
    }) == []


def test_an_embedding_cycle_terminates(tmp_path: Path):
    assert _targets(tmp_path, {
        "svc/s.go": _run("type S struct{ *T }\ntype T struct{ *S }", "s.Missing()"),
    }) == []


@pytest.mark.parametrize("caller", ["svc/run.go", "svc/run_test.go"])
@pytest.mark.parametrize("update", ["cli", "watch"])
def test_an_incremental_rebuild_of_the_caller_keeps_the_promoted_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, update: str, caller: str,
):
    """Only the caller changes. Both structs live in the unchanged file, so their
    `embeds` edges and field names must come back from graph.json: the promoted
    call still resolves and the hiding field still hides, as in a full build.
    A `_test.go` caller keeps its own copy of the struct's node, without them."""
    monkeypatch.delenv("GRAPHIFY_OUT", raising=False)
    project = tmp_path / "proj"
    files = {
        "svc/types.go": (BASE + "\ntype S struct{ Base }\n"
                         "\ntype Hider struct {\n\tBase\n\tLog func(string)\n}\n"),
        caller: ('package svc\n\nfunc (s *S) Run() { s.Log("x") }\n\n'
                 'func (h *Hider) Run() { h.Log("x") }\n'),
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
    assert full == [("svc_s_run", "svc_base_log")]  # Hider's Log field hides Base.Log
    changed = project / caller
    changed.write_text(files[caller] + "// edited\n", encoding="utf-8")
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
