"""A project-qualified C++ type keeps its qualifier when it binds (#5219).

`_cpp_collect_type_refs` kept only the tail of a qualified name, so
`Clock::duration` became the bare stub `duration`, and the corpus-wide rewire
mapped that stub onto the only node labelled `duration`: here a field of an
unrelated struct in another file. A same-file lookup by tail had the same
problem (`Clock::duration` bound to a local `a::duration`).

The `std::` half of the issue is covered in `test_cpp_std_stubs.py`. A
qualified name now binds only to a definition whose qualified name ends with
what was written (`Clock::duration`, or `net::Conn` for `outer::net::Conn`);
otherwise it keeps a sourceless stub of its own.
"""
from __future__ import annotations

from pathlib import Path

from graphify.extract import extract


def _run(tmp_path: Path, files: dict[str, str]) -> dict:
    paths = []
    for name, body in files.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
        paths.append(p)
    return extract(paths, root=tmp_path, cache_root=tmp_path / "graphify-out", parallel=False)


def _targets(result: dict, source_label: str) -> set[str]:
    source = next(n["id"] for n in result["nodes"] if n["label"] == source_label and n.get("source_file"))
    return {e["target"] for e in result["edges"]
            if e["relation"] == "references" and e["source"] == source}


def _real(result: dict, label: str, source_file: str) -> str:
    return next(n["id"] for n in result["nodes"]
                if n["label"] == label and n.get("source_file") == source_file)


def test_class_qualified_alias_does_not_bind_to_an_unrelated_field(tmp_path):
    """The issue's `Clock::duration` -> field `duration` of a test stub."""
    r = _run(tmp_path, {
        "base/clock.h": "struct Clock { using duration = long; };\n"
                        "struct W { Clock::duration d; };\n",
        "tests/stub.cc": "namespace stub { struct S { int duration; }; }\n",
    })
    field = _real(r, "duration", "tests/stub.cc")
    targets = _targets(r, "W")
    assert field not in targets, "Clock::duration bound to an unrelated field"
    stubs = [n for n in r["nodes"] if n["id"] in targets and n["label"] == "duration"]
    assert len(stubs) == 1 and not stubs[0].get("source_file"), targets


def test_qualified_name_does_not_bind_to_a_type_under_another_namespace(tmp_path):
    r = _run(tmp_path, {
        "a.cc": "namespace other { struct Conn { int fd; }; }\n",
        "b.cc": "struct Use { net::Conn c; };\n",
    })
    assert _real(r, "Conn", "a.cc") not in _targets(r, "Use")


def test_same_file_type_with_the_same_tail_under_another_qualifier_is_not_bound(tmp_path):
    r = _run(tmp_path, {
        "one.cc": "namespace a { struct duration { int x; }; }\n"
                  "struct Clock { using duration = int; };\n"
                  "struct W { Clock::duration d; a::duration e; };\n",
    })
    targets = _targets(r, "W")
    local = _real(r, "duration", "one.cc")
    # `a::duration` is still the local struct; `Clock::duration` is not it.
    assert local in targets, targets
    assert any(t != local for t in targets), "Clock::duration collapsed onto a::duration"


def test_qualified_name_still_binds_to_its_own_definition_across_files(tmp_path):
    r = _run(tmp_path, {
        "net/conn.cc": "namespace outer { namespace net { struct Conn { int fd; }; } }\n",
        "use.cc": "struct Use { net::Conn c; };\n"
                  "struct Full { outer::net::Conn c; };\n",
    })
    conn = _real(r, "Conn", "net/conn.cc")
    assert conn in _targets(r, "Use")
    assert conn in _targets(r, "Full")


def test_qualified_name_still_binds_in_the_same_file(tmp_path):
    r = _run(tmp_path, {
        "ns.cc": "namespace net { struct Conn { int fd; }; }\nstruct Use { net::Conn c; };\n",
    })
    assert _real(r, "Conn", "ns.cc") in _targets(r, "Use")


def test_template_arguments_of_a_qualified_type_are_still_references(tmp_path):
    r = _run(tmp_path, {
        "a.cc": "struct HttpClient { int x; };\n",
        "b.cc": "struct Pool { lib::Box<HttpClient> clients; };\n",
    })
    assert _real(r, "HttpClient", "a.cc") in _targets(r, "Pool")


def test_qualifiers_that_slug_alike_keep_separate_stubs(tmp_path):
    """`a_b::X` and `a::b::X` (and `A::x` / `a::X`) slug to the same id; each
    reference must still bind to its own definition, not share one stub."""
    r = _run(tmp_path, {
        "flat.cc": "namespace a_b { struct X { int i; }; }\n",
        "nested.cc": "namespace a { namespace b { struct X { int j; }; } }\n",
        "use.cc": "struct U1 { a_b::X x; };\nstruct U2 { a::b::X y; };\n",
    })
    by_qualified = {n.get("_cpp_qualified"): n["id"] for n in r["nodes"] if n.get("label") == "X" and n.get("source_file")}
    assert by_qualified["a_b::X"] in _targets(r, "U1")
    assert by_qualified["a::b::X"] in _targets(r, "U2")
    assert by_qualified["a::b::X"] not in _targets(r, "U1")
    assert by_qualified["a_b::X"] not in _targets(r, "U2")


def test_qualified_stubs_differing_only_in_case_stay_apart(tmp_path):
    r = _run(tmp_path, {
        "use.cc": "struct U1 { Lib::item a; };\nstruct U2 { lib::Item b; };\n",
    })
    assert _targets(r, "U1").isdisjoint(_targets(r, "U2"))


def test_namespace_alias_qualifier_binds_to_the_aliased_definition(tmp_path):
    """`namespace N = outer::net; N::Conn` names `outer::net::Conn`."""
    r = _run(tmp_path, {
        "net.h": "namespace outer { namespace net { struct Conn { int fd; }; } }\n",
        "use.cc": "namespace N = outer::net;\nstruct Use { N::Conn c; };\n",
    })
    assert _real(r, "Conn", "net.h") in _targets(r, "Use")


def test_namespace_alias_to_another_namespace_stays_unbound(tmp_path):
    r = _run(tmp_path, {
        "net.h": "namespace outer { namespace net { struct Conn { int fd; }; } }\n",
        "use.cc": "namespace N = outer::db;\nstruct Use { N::Conn c; };\n",
    })
    assert _real(r, "Conn", "net.h") not in _targets(r, "Use")


def test_namespace_alias_of_std_is_a_std_reference(tmp_path):
    r = _run(tmp_path, {
        "mine.h": "namespace chrono { struct seconds { long n; }; }\n",
        "use.cc": "namespace chr = std::chrono;\nstruct Use { chr::seconds s; };\n",
    })
    assert _real(r, "seconds", "mine.h") not in _targets(r, "Use")


def test_qualified_reference_binds_to_a_namespace_alias_in_another_file(tmp_path):
    """`Clock::duration` reaches `namespace Clock { using duration = long; }`."""
    r = _run(tmp_path, {
        "clock.h": "namespace Clock { using duration = long; }\n",
        "use.cc": "struct W { Clock::duration d; };\n",
    })
    assert _real(r, "duration", "clock.h") in _targets(r, "W")


def test_qualified_reference_skips_an_alias_under_another_namespace(tmp_path):
    r = _run(tmp_path, {
        "clock.h": "namespace Timer { using duration = long; }\n",
        "use.cc": "struct W { Clock::duration d; };\n",
    })
    assert _real(r, "duration", "clock.h") not in _targets(r, "W")
