"""A Go package's type is one node even when its methods are spread across files.

``extract_go`` keys a type on its package directory, so every file declaring a method on
it mints the type again under the same id, and disambiguation then split those apart by
path — leaving one type fragmented into several partial nodes, each owning some of its
methods, which every single-definition guard downstream reads as an ambiguity. The fold
runs before disambiguation; the negative cases pin what must stay split, since the id
folds in the directory's name rather than its path, and a ``_test.go`` file folds only when
its package clause matches the other files' (#5209).
"""
from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from graphify.extract import extract

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("tree_sitter_go") is None,
    reason="tree_sitter_go not installed",
)


def _extract(tmp_path, files: dict[str, str]):
    for name, body in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return extract([tmp_path / n for n in files],
                   cache_root=tmp_path / "graphify-out", parallel=False)


def _nodes(result, label: str) -> list[dict]:
    return [n for n in result["nodes"] if n["label"] == label]


def _edges_from(result, node_id: str, relation: str) -> set[str]:
    label = {n["id"]: n["label"] for n in result["nodes"]}
    return {label.get(e["target"], e["target"]) for e in result["edges"]
            if e["relation"] == relation and e["source"] == node_id}


def test_a_type_whose_methods_live_in_other_files_owns_all_of_them(tmp_path):
    result = _extract(tmp_path, {
        "svc/a.go": ("package svc\n\ntype Server struct{}\n\n"
                     "func Run(srv *Server) { srv.Close() }\n"),
        "svc/b.go": "package svc\n\nfunc (s *Server) Close() {}\n",
        "svc/c.go": "package svc\n\nfunc (s *Server) Save() {}\n",
    })
    servers = _nodes(result, "Server")
    assert len(servers) == 1, [n["id"] for n in servers]
    assert Path(str(servers[0]["source_file"])).name == "a.go"
    assert _edges_from(result, servers[0]["id"], "method") == {".Close()", ".Save()"}


def test_a_reference_to_the_type_reaches_the_node_that_owns_the_methods(tmp_path):
    result = _extract(tmp_path, {
        "svc/a.go": "package svc\n\ntype Server struct{}\n",
        "svc/b.go": "package svc\n\nfunc (s *Server) Close() {}\n",
        "svc/c.go": "package svc\n\nfunc Run(srv *Server) {}\n",
    })
    servers = _nodes(result, "Server")
    assert len(servers) == 1, [n["id"] for n in servers]
    refs = [e for e in result["edges"]
            if e["relation"] == "references" and e["target"] == servers[0]["id"]]
    assert refs, "the parameter type must reference the one Server node"
    assert _edges_from(result, servers[0]["id"], "method") == {".Close()"}


def test_the_declaring_file_survives_a_lower_sorting_method_file(tmp_path):
    result = _extract(tmp_path, {
        "svc/a.go": "package svc\n\nfunc (s *Server) Close() {}\n",
        "svc/z.go": "package svc\n\ntype Server struct{}\n",
    })
    servers = _nodes(result, "Server")
    assert len(servers) == 1, [n["id"] for n in servers]
    assert Path(str(servers[0]["source_file"])).name == "z.go"


def test_two_packages_sharing_a_directory_name_stay_split(tmp_path):
    result = _extract(tmp_path, {
        "a/svc/x.go": "package svc\n\ntype Server struct{}\n\nfunc (s *Server) Save() {}\n",
        "b/svc/y.go": "package svc\n\nfunc (s *Server) Close() {}\n",
    })
    assert len(_nodes(result, "Server")) == 2


def test_each_of_two_same_named_packages_still_folds_its_own_files(tmp_path):
    # Staying split from each other must not stop either package folding its own
    # sibling files: the methods follow their own declaration through the salting
    # disambiguation then applies to the still-colliding id (#5304).
    result = _extract(tmp_path, {
        "a/svc/x.go": "package svc\n\ntype Server struct{}\n",
        "a/svc/y.go": "package svc\n\nfunc (s *Server) Close() {}\n",
        "b/svc/x.go": "package svc\n\ntype Server struct{}\n\nfunc (s *Server) Save() {}\n",
    })
    # Exactly two Server nodes (one per package); without the per-directory fold,
    # package `a`'s Server stays split across x.go/y.go, giving three — the dict
    # below would silently collapse that, so assert the count first.
    all_servers = _nodes(result, "Server")
    assert len(all_servers) == 2, [n["source_file"] for n in all_servers]
    servers = {Path(str(n["source_file"])).parent.parent.name: n for n in all_servers}
    assert sorted(servers) == ["a", "b"], servers
    assert _edges_from(result, servers["a"]["id"], "method") == {".Close()"}
    assert _edges_from(result, servers["b"]["id"], "method") == {".Save()"}


def test_an_external_test_package_in_the_same_directory_stays_split(tmp_path):
    result = _extract(tmp_path, {
        "svc/a.go": "package svc\n\ntype Fixture struct{}\n\nfunc (f *Fixture) Save() {}\n",
        "svc/a_test.go": ("package svc_test\n\ntype Fixture struct{}\n\n"
                          "func (f *Fixture) Reset() {}\n"),
    })
    assert len(_nodes(result, "Fixture")) == 2


def test_a_function_and_a_method_of_the_same_name_are_untouched(tmp_path):
    # The fold only ever considers bare type labels, so a package whose helper and method
    # share a name keeps both nodes.
    result = _extract(tmp_path, {
        "svc/a.go": "package svc\n\ntype Server struct{}\n\nfunc Close() {}\n",
        "svc/b.go": "package svc\n\nfunc (s *Server) Close() {}\n",
    })
    assert len(_nodes(result, "Close()")) == 1
    assert len(_nodes(result, ".Close()")) == 1


def test_an_internal_test_file_method_folds_into_the_package_type(tmp_path):
    # #5209: an internal test file (same package clause) adding a test-only method to a
    # package type must not split the type, or every call from its methods is lost.
    result = _extract(tmp_path, {
        "go.mod": "module example.com/app\n\ngo 1.22\n",
        "exec/sim.go": "package exec\n\ntype Sim struct{}\n\nfunc (s Sim) Place(x int) int { return x }\n",
        "seq/seq.go": ("package seq\n\nimport \"example.com/app/exec\"\n\n"
                       "type Seq struct {\n\tsim exec.Sim\n}\n\n"
                       "func (s *Seq) helper() int { return 1 }\n\n"
                       "func (s *Seq) Run() int { return s.sim.Place(s.helper()) }\n"),
        "seq/extra_test.go": ("// Test-only helpers.\npackage seq\n\n"
                              "func (s *Seq) extra() int { return 2 }\n"),
    })
    seqs = _nodes(result, "Seq")
    assert len(seqs) == 1, [n["id"] for n in seqs]
    assert Path(str(seqs[0]["source_file"])).name == "seq.go"
    assert _edges_from(result, seqs[0]["id"], "method") == {".helper()", ".Run()", ".extra()"}
    run = next(n for n in result["nodes"] if n["label"] == ".Run()")
    assert {".helper()", ".Place()"} <= _edges_from(result, run["id"], "calls")


def test_an_external_test_package_with_a_method_only_type_stays_split(tmp_path):
    result = _extract(tmp_path, {
        "svc/a.go": "package svc\n\ntype Fixture struct{}\n",
        "svc/b_test.go": "package svc_test\n\nfunc (f *Fixture) Reset() {}\n",
    })
    assert len(_nodes(result, "Fixture")) == 2


def test_an_exported_interface_and_its_unexported_struct_stay_split(tmp_path):
    # #6150: ids fold case, so `Service` and `service` share one id. The exported
    # interface and the unexported struct implementing it are different Go types and
    # must not fold together just because they are in the same directory.
    result = _extract(tmp_path, {
        "go.mod": "module example.com/m\n\ngo 1.22\n",
        "app/services/interfaces.go": ("package services\n\n"
                                       "type Service interface { Common() Common }\n"
                                       "type Common interface { GetStore(id int64) error }\n"),
        "app/services/services.go": ("package services\n\ntype service struct{ c Common }\n"
                                     "func (s *service) Common() Common { return s.c }\n"
                                     "func New() Service { return &service{} }\n"),
        "app/delivery/app.go": ("package delivery\n\nimport \"example.com/m/app/services\"\n\n"
                                "func NewApp(svc services.Service) { _ = svc.Common() }\n"),
        "app/other/services/x.go": ("package services\n\ntype service struct{}\n"
                                    "func (s *service) Ping() {}\n"),
    })
    services = _nodes(result, "Service")
    lowers = _nodes(result, "service")
    assert len(services) == 1, [n["id"] for n in services]
    assert len(lowers) == 2, [n["source_file"] for n in lowers]
    file_names = sorted(Path(str(n["source_file"])).name for n in lowers)
    assert file_names == ["services.go", "x.go"], file_names
    new_app = next(n for n in result["nodes"] if n["label"] == "NewApp()")
    assert ".Common()" in _edges_from(result, new_app["id"], "calls")
