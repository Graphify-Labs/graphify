"""Go member-level interface dispatch.

`d.provider.GetWithDataSource()` on a field typed with a local interface
resolves to the interface's own `.GetWithDataSource()` requirement, which is
what the call site names. Go types satisfy an interface implicitly, so there
is no `implements` edge for the shared dispatch mechanism to read, and the
concrete method used to sit unreachable from every call through the interface.

`resolve_go_interface_dispatch` infers the implementers from method sets (every
method name the interface requires with a compatible signature shape) and links
each requirement to the matching method. Confidence falls as the implementer count grows (0.85 / 0.75 / 0.65).
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from graphify.extract import extract

_GO_MOD = "module example.com/app\n\ngo 1.22\n"

_PROVIDER = (
    "package plugincontext\n\n"
    "type Provider struct{}\n\n"
    "func (p *Provider) GetWithDataSource(uid string) error { return p.lookup(uid) }\n\n"
    "func (p *Provider) lookup(uid string) error { return nil }\n"
)

_NODES = (
    "package expr\n\n"
    "type pluginContextProvider interface {\n"
    "\tGetWithDataSource(uid string) error\n"
    "}\n\n"
    "type DSNode struct {\n"
    "\tprovider pluginContextProvider\n"
    "}\n\n"
    "func (d *DSNode) Execute() error {\n"
    "\treturn d.provider.GetWithDataSource(\"x\")\n"
    "}\n"
)


def _extract(tmp_path: Path, files: dict[str, str]):
    (tmp_path / "go.mod").write_text(_GO_MOD)
    for name, body in files.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
    r = extract(
        sorted(tmp_path / n for n in files),
        cache_root=tmp_path / "cache",
        root=tmp_path,
        parallel=False,
    )
    dispatch = {(e["source"], e["target"]) for e in r["edges"]
                if e["relation"] == "dispatches_to"}
    return dispatch, r


def _find(r, label, id_contains):
    return next(n["id"] for n in r["nodes"]
                if n["label"] == label and id_contains in n["id"])


def _reachable(r, start: str) -> set[str]:
    adjacency: dict[str, list[str]] = {}
    for e in r["edges"]:
        adjacency.setdefault(e["source"], []).append(e["target"])
    seen = {start}
    queue = [start]
    while queue:
        for nxt in adjacency.get(queue.pop(0), []):
            if nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    return seen


def test_local_interface_dispatches_to_an_implementer_in_another_package(tmp_path):
    dispatch, r = _extract(tmp_path, {
        "plugincontext/provider.go": _PROVIDER,
        "expr/nodes.go": _NODES,
    })
    requirement = _find(r, ".GetWithDataSource()", "plugincontextprovider")
    concrete = _find(r, ".GetWithDataSource()", "plugincontext_provider")
    assert dispatch == {(requirement, concrete)}
    edge = next(e for e in r["edges"] if e["relation"] == "dispatches_to")
    assert edge["confidence"] == "INFERRED"
    assert edge["confidence_score"] == 0.85
    assert edge["context"] == "call"
    assert edge["source_file"].endswith("provider.go")
    # Additive: the call to the interface method stays, and the chain now
    # continues into the concrete method's own callees.
    calls = {(e["source"], e["target"]) for e in r["edges"] if e["relation"] == "calls"}
    assert (_find(r, ".Execute()", "dsnode"), requirement) in calls
    assert _find(r, ".lookup()", "provider") in _reachable(r, _find(r, ".Execute()", "dsnode"))
    # The inferred pairs feed the dispatch pass; they are not graph edges.
    assert not any(e["relation"] == "implements" for e in r["edges"])


def test_value_and_pointer_receivers_both_count(tmp_path):
    dispatch, r = _extract(tmp_path, {"shape/shape.go": (
        "package shape\n\n"
        "type Shape interface {\n\tArea() float64\n\tName() string\n}\n\n"
        "type Square struct{ side float64 }\n\n"
        "func (s Square) Area() float64 { return s.side * s.side }\n\n"
        "func (s *Square) Name() string { return \"square\" }\n"
    )})
    assert dispatch == {
        (_find(r, ".Area()", "shape_shape"), _find(r, ".Area()", "square")),
        (_find(r, ".Name()", "shape_shape"), _find(r, ".Name()", "square")),
    }


def test_a_type_missing_one_method_does_not_implement(tmp_path):
    dispatch, _ = _extract(tmp_path, {"shape/shape.go": (
        "package shape\n\n"
        "type Shape interface {\n\tArea() float64\n\tName() string\n}\n\n"
        "type Square struct{}\n\n"
        "func (s Square) Area() float64 { return 1 }\n"
    )})
    assert not dispatch


def test_two_implementers_both_get_an_edge_at_lower_confidence(tmp_path):
    dispatch, r = _extract(tmp_path, {"shape/shape.go": (
        "package shape\n\n"
        "type Shape interface {\n\tArea() float64\n}\n\n"
        "type Square struct{}\n\n"
        "func (s Square) Area() float64 { return 1 }\n\n"
        "type Circle struct{}\n\n"
        "func (c *Circle) Area() float64 { return 2 }\n"
    )})
    requirement = _find(r, ".Area()", "shape_shape")
    assert dispatch == {
        (requirement, _find(r, ".Area()", "square")),
        (requirement, _find(r, ".Area()", "circle")),
    }
    assert {e["confidence_score"] for e in r["edges"]
            if e["relation"] == "dispatches_to"} == {0.75}


def test_empty_interface_is_ignored(tmp_path):
    dispatch, _ = _extract(tmp_path, {"box/box.go": (
        "package box\n\n"
        "type Anything interface{}\n\n"
        "type Box struct{ v Anything }\n\n"
        "func (b Box) Get() Anything { return b.v }\n"
    )})
    assert not dispatch


def test_embedded_interface_methods_are_required(tmp_path):
    # ReadCloser requires Read (via Reader) and Close; File has both, Pipe only Close.
    dispatch, r = _extract(tmp_path, {"io2/io.go": (
        "package io2\n\n"
        "type Reader interface {\n\tRead() int\n}\n\n"
        "type ReadCloser interface {\n\tReader\n\tClose() error\n}\n\n"
        "type File struct{}\n\n"
        "func (f *File) Read() int { return 0 }\n\n"
        "func (f *File) Close() error { return nil }\n\n"
        "type Pipe struct{}\n\n"
        "func (p *Pipe) Close() error { return nil }\n"
    )})
    assert (_find(r, ".Close()", "readcloser"), _find(r, ".Close()", "file")) in dispatch
    assert (_find(r, ".Read()", "reader"), _find(r, ".Read()", "file")) in dispatch
    assert not any("pipe" in target for _, target in dispatch)


def test_interface_embedding_an_external_interface_is_skipped(tmp_path):
    # io.Reader's methods are not in the corpus, so the method set is unknown.
    dispatch, _ = _extract(tmp_path, {"rc/rc.go": (
        "package rc\n\n"
        "import \"io\"\n\n"
        "type ReadCloser interface {\n\tio.Reader\n\tClose() error\n}\n\n"
        "type Pipe struct{}\n\n"
        "func (p *Pipe) Close() error { return nil }\n"
    )})
    assert not dispatch


def test_unexported_method_is_only_implemented_in_the_same_package(tmp_path):
    dispatch, r = _extract(tmp_path, {
        "a/a.go": (
            "package a\n\n"
            "type runner interface {\n\trun()\n}\n\n"
            "type local struct{}\n\n"
            "func (l local) run() {}\n"
        ),
        "b/b.go": "package b\n\ntype remote struct{}\n\nfunc (r remote) run() {}\n",
    })
    assert dispatch == {(_find(r, ".run()", "a_runner"), _find(r, ".run()", "a_local"))}


def test_interface_with_too_many_implementers_is_skipped(tmp_path):
    from graphify.go_dispatch import _MAX_IMPLICIT_IMPLEMENTERS

    types = "".join(
        f"type T{i} struct{{}}\n\nfunc (t T{i}) Close() error {{ return nil }}\n\n"
        for i in range(_MAX_IMPLICIT_IMPLEMENTERS + 1)
    )
    dispatch, _ = _extract(tmp_path, {"c/c.go": (
        "package c\n\ntype closer interface {\n\tClose() error\n}\n\n" + types
    )})
    assert not dispatch


def test_a_non_go_interface_is_untouched(tmp_path):
    from graphify.go_dispatch import resolve_go_interface_dispatch

    nodes = [
        {"id": "iface", "label": "IR", "source_file": "a.cs",
         "metadata": {"language": "go", "kind": "interface"}},
        {"id": "impl", "label": "A", "source_file": "a.go"},
        {"id": "iface_m", "label": ".M()", "source_file": "a.cs"},
        {"id": "impl_m", "label": ".M()", "source_file": "a.go"},
    ]
    edges = [
        {"source": "iface", "target": "iface_m", "relation": "method"},
        {"source": "impl", "target": "impl_m", "relation": "method"},
    ]
    resolve_go_interface_dispatch([], nodes, edges)
    assert not any(e["relation"] == "dispatches_to" for e in edges)


def test_incompatible_signatures_do_not_contribute_to_dispatch_or_confidence(tmp_path):
    dispatch, r = _extract(tmp_path, {"api.go": """package api
type Reader interface { Read(int) int }
type Good struct{}
func (*Good) Read(x int) (n int) { return x }
type NoArgs struct{}
func (NoArgs) Read() int { return 0 }
type TwoResults struct{}
func (TwoResults) Read(x int) (int, error) { return x, nil }
type Variadic struct{}
func (Variadic) Read(xs ...int) int { return len(xs) }
"""})
    assert dispatch == {(_find(r, ".Read()", "reader"), _find(r, ".Read()", "good"))}
    edge, = [e for e in r["edges"] if e["relation"] == "dispatches_to"]
    assert edge["confidence"] == "INFERRED"
    assert edge["confidence_score"] == 0.85


def test_known_parameter_and_result_mismatches_are_filtered_before_the_cap(tmp_path):
    # Counts alone leave too many candidates to emit even the valid edge.
    extras = "".join(f"type T{i} struct{{}}\nfunc (T{i}) Read(bool) int {{ return 0 }}\n" for i in range(9))
    dispatch, r = _extract(tmp_path, {"api.go": """package api
type Reader interface { Read(int) int }
type Good struct{}
func (Good) Read(x int) (n int) { return x }
type WrongParam struct{}
func (WrongParam) Read(x string) int { return len(x) }
type WrongResult struct{}
func (WrongResult) Read(int) string { return "" }
""" + extras})
    assert dispatch == {(_find(r, ".Read()", "reader"), _find(r, ".Read()", "good"))}
    edge, = [e for e in r["edges"] if e["relation"] == "dispatches_to"]
    assert edge["confidence_score"] == 0.85


def test_compare_known_slots_even_when_other_types_need_resolution(tmp_path):
    dispatch, r = _extract(tmp_path, {
        "api/api.go": """package api
type ID = int
type Writer interface { Write(id ID, a, b []byte, rest ...rune) (int, error) }
""",
        "impl/impl.go": """package impl
import key "example.com/app/api"
type Good struct{}
func (Good) Write(int, []uint8, []uint8, ...int32) (n int, err error) { return }
type BadParam struct{}
func (BadParam) Write(key.ID, []byte, []string, ...rune) (int, error) { return 0, nil }
type BadResult struct{}
func (BadResult) Write(key.ID, []byte, []byte, ...rune) (n int, ok bool) { return }
""",
    })
    assert dispatch == {(_find(r, ".Write()", "writer"), _find(r, ".Write()", "good"))}


def _assert_reader_dispatch(tmp_path, required, provided, *, matches):
    _, cold = _extract(tmp_path, {"api.go": f"""package api
type Reader interface {{ Read(xs {required}) int }}
type Impl struct{{}}
func (Impl) Read(xs {provided}) int {{ return 0 }}
"""})
    # A second cold extraction would hide regressions in cached signatures.
    with patch("graphify.extract._safe_extract_with_xaml_root", side_effect=AssertionError("expected a cache hit")):
        warm = extract([tmp_path / "api.go"], cache_root=tmp_path / "cache", root=tmp_path, parallel=False)

    for graph in (cold, warm):
        source = _find(graph, ".Read()", "reader")
        target = _find(graph, ".Read()", "impl")
        edges = [(e["source"], e["target"], e["confidence_score"]) for e in graph["edges"]
                 if e["relation"] == "dispatches_to"]
        assert edges == ([(source, target, 0.85)] if matches else [])


@pytest.mark.parametrize(("required", "provided"), [
    ("map[string]byte", "map[string]uint8"),
    ("map[string]rune", "map[string]int32"),
    ("chan byte", "chan uint8"),
    ("chan rune", "chan int32"),
    ("...byte", "...uint8"),
    ("...rune", "...int32"),
])
def test_builtin_aliases_preserve_map_channel_and_variadic_dispatch(tmp_path, required, provided):
    _assert_reader_dispatch(tmp_path, required, provided, matches=True)


@pytest.mark.parametrize(("provided", "matches"), [
    ("...int", True),
    ("int", False),
    ("[]int", False),
    ("...string", False),
    ("...[]int", False),
])
def test_variadic_dispatch_requires_matching_flag_and_element_type(tmp_path, provided, matches):
    _assert_reader_dispatch(tmp_path, "...int", provided, matches=matches)


def test_shadowed_predeclared_types_do_not_rule_out_valid_methods(tmp_path):
    dispatch, r = _extract(tmp_path, {
        "api/alias.go": "package api\ntype int = string\n",
        "api/api.go": "package api\ntype Reader interface { Read(int, bool) }\n",
        "impl/impl.go": """package impl
type Good struct{}
func (Good) Read(string, bool) {}
type Box[T any] struct{}
func (Box[float64]) Read(string, float64) {}
""",
    })
    assert dispatch == {(_find(r, ".Read()", "reader"), _find(r, ".Read()", name)) for name in ("good", "box")}


def test_embedded_alias_does_not_mask_a_known_requirement(tmp_path):
    dispatch, r = _extract(tmp_path, {"api.go": """package api
type ID = int
type Base interface { Read(*ID) }
type Reader interface { Base; Read(*int); Close() }
type Good struct{}
func (Good) Read(*int) {}
func (Good) Close() {}
type Wrong struct{}
func (Wrong) Read(*string) {}
func (Wrong) Close() {}
"""})
    close = _find(r, ".Close()", "reader")
    assert {target for source, target in dispatch if source == close} == {_find(r, ".Close()", "good")}


def test_grouped_names_and_variadic_requirements_in_an_embedded_interface(tmp_path):
    dispatch, r = _extract(tmp_path, {"api.go": """package api
type Base interface { Write(a, b int, tail ...int) (x, y int) }
type Writer interface { Base; Flush() }
type Good struct{}
func (Good) Write(int, int, ...int) (int, int) { return 0, 0 }
func (Good) Flush() {}
type Bad struct{}
func (Bad) Write(a, b, c int) (x, y int) { return }
func (Bad) Flush() {}
"""})
    assert dispatch == {
        (_find(r, ".Write()", "base"), _find(r, ".Write()", "good")),
        (_find(r, ".Flush()", "writer"), _find(r, ".Flush()", "good")),
    }


def test_filter_incompatible_methods_before_the_implementer_cap(tmp_path):
    from graphify.go_dispatch import _MAX_IMPLICIT_IMPLEMENTERS

    extras = "".join(
        f"type Bad{i} struct{{}}\nfunc (Bad{i}) Read() int {{ return 0 }}\n"
        for i in range(_MAX_IMPLICIT_IMPLEMENTERS)
    )
    dispatch, r = _extract(tmp_path, {"api.go": (
        "package api\ntype Reader interface { Read(int) int }\n"
        "type Good struct{}\nfunc (Good) Read(x int) int { return x }\n" + extras
    )})
    assert dispatch == {(_find(r, ".Read()", "reader"), _find(r, ".Read()", "good"))}


def test_missing_saved_signature_preserves_name_based_matching(tmp_path):
    from graphify.go_dispatch import resolve_go_interface_dispatch

    _, graph = _extract(tmp_path, {"old.go": (
        "package api\ntype Reader interface { Read(int) int }\n"
        "type Old struct{}\nfunc (Old) Read() int { return 0 }\n"
    )})
    old = _find(graph, ".Read()", "old_read")
    for node in graph["nodes"]:
        if node["id"] == old:
            node.pop("_go_method_shape")
    edges = graph["edges"]
    resolve_go_interface_dispatch([], graph["nodes"], edges)
    assert any(e["relation"] == "dispatches_to" and e["target"] == old for e in edges)
