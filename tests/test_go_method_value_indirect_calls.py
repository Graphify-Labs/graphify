"""A Go method value passed as an argument links the caller to the method.

`routing.Wrap(s.Handle)` and `r.Get("/p", s.Handle)` are how Go registers a handler or a
callback. The method is not called at that site, so the call walk never saw it and a
handler reached only through its registration had no caller at all. It is recorded as
an INFERRED `indirect_call`, like a callback passed by name in Python and JS (#1566),
typed through the receiver's declared type the way the member-call resolver types a
direct call.
"""
from __future__ import annotations

import importlib

import pytest

from graphify.extract import extract

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("tree_sitter_go") is None,
    reason="tree_sitter_go not installed",
)

ROUTING = (
    "package routing\n\ntype Handler func(string) string\n\n"
    "func Wrap(h Handler) Handler { return h }\n"
)
SERVER = (
    "package api\n\ntype Server struct{}\n\n"
    "func (s *Server) Health(name string) string { return name }\n"
)


def _edges(tmp_path, files: dict[str, str]) -> dict[tuple[str, str, str], dict]:
    for name, body in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    result = extract([tmp_path / n for n in files if n.endswith(".go")],
                     cache_root=tmp_path / "graphify-out", parallel=False)
    label = {n["id"]: n["label"] for n in result["nodes"]}
    return {(label.get(e["source"]), e["relation"], label.get(e["target"])): e
            for e in result["edges"] if e["relation"] in ("calls", "indirect_call")}


def _files(register: str) -> dict[str, str]:
    return {
        "go.mod": "module example.com/m\n\ngo 1.22\n",
        "routing/routing.go": ROUTING,
        "api/server.go": SERVER,
        "api/routes.go": "package api\n\nimport \"example.com/m/routing\"\n\n" + register,
    }


def test_a_method_value_on_the_methods_own_receiver_is_an_indirect_call(tmp_path):
    edges = _edges(tmp_path, _files(
        "func (s *Server) Register() routing.Handler {\n"
        "\treturn routing.Wrap(s.Health)\n}\n"))
    edge = edges.get((".Register()", "indirect_call", ".Health()"))
    assert edge is not None, edges
    assert edge["confidence"] == "INFERRED"
    assert (".Register()", "calls", ".Health()") not in edges, edges
    # The registration call itself is unchanged.
    assert (".Register()", "calls", "Wrap()") in edges, edges


def test_a_method_value_on_a_typed_parameter_is_an_indirect_call(tmp_path):
    edges = _edges(tmp_path, _files(
        "func Register(s *Server) routing.Handler {\n"
        "\treturn routing.Wrap(s.Health)\n}\n"))
    assert ("Register()", "indirect_call", ".Health()") in edges, edges


def test_a_field_passed_as_an_argument_links_nothing_and_parks_nothing(tmp_path):
    # `s.name` is a field, not a method; and `Unknown` is declared nowhere, which for a
    # direct call would park it for a merge. A value argument is neither.
    files = _files(
        "type Holder struct {\n\tname string\n}\n\n"
        "func (h *Holder) Use(u *Unknown) {\n\tprintln(h.name)\n\tkeep(u.Health)\n}\n\n"
        "func keep(v any) {}\n")
    for name, body in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    result = extract([tmp_path / n for n in files if n.endswith(".go")],
                     cache_root=tmp_path / "graphify-out", parallel=False)
    label = {n["id"]: n["label"] for n in result["nodes"]}
    assert not [e for e in result["edges"] if e["relation"] == "indirect_call"], result["edges"]
    use = next(n for n in result["nodes"] if label[n["id"]] == ".Use()")
    assert not (use.get("metadata") or {}).get("unresolved_calls"), use


def test_a_package_function_value_is_not_read_as_a_method_value(tmp_path):
    # `routing.Wrap` names a function of an imported package, not a method of a value.
    edges = _edges(tmp_path, _files(
        "func Register(s *Server) any {\n\treturn keep(routing.Wrap)\n}\n\n"
        "func keep(v any) any { return v }\n"))
    assert not [k for k in edges if k[1] == "indirect_call"], edges


# A method value reached through a field of the method's own receiver:
# `m.UseMiddleware(hs.ContextHandler.Middleware)`. The field types the receiver, as it
# does for a direct `hs.ContextHandler.Middleware()`.

HANDLER = (
    "package api\n\ntype ContextHandler struct{}\n\n"
    "func (h *ContextHandler) Middleware(next int) int { return next }\n"
)
HTTP_SERVER = (
    "package api\n\ntype Macaron struct{}\n\n"
    "func (m *Macaron) UseMiddleware(f func(int) int) {}\n\n"
    "type HTTPServer struct {\n\tContextHandler *ContextHandler\n}\n"
)
ADD_MIDDLEWARES = (
    "func (hs *HTTPServer) addMiddlewares(m *Macaron) {\n"
    "\tm.UseMiddleware(hs.ContextHandler.Middleware)\n}\n"
)


def test_a_method_value_through_a_receiver_field_is_an_indirect_call(tmp_path):
    edges = _edges(tmp_path, {
        "go.mod": "module example.com/m\n\ngo 1.22\n",
        "api/handler.go": HANDLER,
        "api/http_server.go": HTTP_SERVER + "\n" + ADD_MIDDLEWARES,
    })
    edge = edges.get((".addMiddlewares()", "indirect_call", ".Middleware()"))
    assert edge is not None, edges
    assert edge["confidence"] == "INFERRED"
    assert (".addMiddlewares()", "calls", ".Middleware()") not in edges, edges
    assert (".addMiddlewares()", "calls", ".UseMiddleware()") in edges, edges


def test_a_method_value_through_a_field_declared_in_a_sibling_file(tmp_path):
    edges = _edges(tmp_path, {
        "go.mod": "module example.com/m\n\ngo 1.22\n",
        "api/handler.go": HANDLER,
        "api/http_server.go": HTTP_SERVER,
        "api/middlewares.go": "package api\n\n" + ADD_MIDDLEWARES,
    })
    assert (".addMiddlewares()", "indirect_call", ".Middleware()") in edges, edges


def test_a_method_value_through_a_field_of_unknown_type_links_and_parks_nothing(tmp_path):
    files = {
        "go.mod": "module example.com/m\n\ngo 1.22\n",
        "api/handler.go": HANDLER,
        "api/http_server.go": HTTP_SERVER.replace("*ContextHandler", "*Missing")
        + "\n" + ADD_MIDDLEWARES,
    }
    edges = _edges(tmp_path, files)
    assert not [k for k in edges if k[1] == "indirect_call"], edges
    result = extract([tmp_path / n for n in files if n.endswith(".go")],
                     cache_root=tmp_path / "graphify-out", parallel=False)
    caller = next(n for n in result["nodes"] if n["label"] == ".addMiddlewares()")
    assert not (caller.get("metadata") or {}).get("unresolved_calls"), caller


@pytest.mark.parametrize("literal", [
    "[]routing.Handler{s.Health}",
    "[2]routing.Handler{1: s.Health}",
    'map[string]routing.Handler{"health": s.Health}',
    "struct{ H routing.Handler }{H: s.Health}",
    "struct{ H routing.Handler }{s.Health}",
    "[]struct{ H routing.Handler }{{H: (/* callback */ s.Health)}}",
    'map[string][]routing.Handler{"nested": {s.Health}}',
])
def test_go_method_values_in_composite_literals(tmp_path, literal):
    edges = _edges(tmp_path, _files(
        f"func Routes(s *Server) any {{\n\treturn {literal}\n}}\n"))
    edge = edges["Routes()", "indirect_call", ".Health()"]
    assert edge["context"] == "collection"
    assert edge["confidence"] == "INFERRED"
    assert edge["source_location"] == "L6"
    assert ("Routes()", "calls", ".Health()") not in edges


def test_go_handler_table_affects_routes_across_a_caller_rebuild(tmp_path):
    from graphify.affected import affected_nodes
    from graphify.build import build_from_json

    server = tmp_path / "server.go"
    server.write_text(SERVER + "\ntype Router struct{ S *Server }\n", encoding="utf-8")
    routes = tmp_path / "routes.go"
    body = """package api
func (r *Router) Routes() map[string]func(string) string {
    return map[string]func(string) string{
        "health": r.S.Health,
    }
}
"""
    routes.write_text(body, encoding="utf-8")
    full = extract([server, routes], root=tmp_path, cache_root=tmp_path, parallel=False)
    ids = {n["label"]: n["id"] for n in full["nodes"]}
    graph = build_from_json(full, directed=True)
    hits = affected_nodes(graph, ids[".Health()"], depth=1)
    assert (ids[".Routes()"], "indirect_call", "routes.go", "L4") in {
        (h.node_id, h.via_relation, h.via_file, h.via_location) for h in hits
    }

    # The receiver's field and method now come from the unchanged server.go.
    routes.write_text("\n" + body, encoding="utf-8")
    changed = extract(
        [routes], root=tmp_path, cache_root=tmp_path, parallel=False,
        resolution_context_nodes=[n for n in full["nodes"] if n["source_file"] == "server.go"],
        resolution_context_edges=[e for e in full["edges"] if e["source_file"] == "server.go"],
    )
    assert [(e["source"], e["target"], e["source_location"]) for e in changed["edges"]
            if e["relation"] == "indirect_call"] == [(ids[".Routes()"], ids[".Health()"], "L5")]


def test_go_package_initializer_owns_its_handler_table(tmp_path):
    files = _files("var s = &Server{}\nvar routes = []routing.Handler{s.Health}\n")
    edges = _edges(tmp_path, files)
    assert ("routes.go", "indirect_call", ".Health()") in edges


def test_go_literal_selectors_require_a_unique_method_in_scope(tmp_path):
    files = _files("""
type Other struct{}
func (Other) Health(name string) string { return name }
type Ambiguous struct { Server; Other }
type Hidden struct { Server; Health routing.Handler }
var s = &Server{}
func Table(a *Ambiguous, h *Hidden, u *Unknown) []any {
    var s struct{ Health routing.Handler }
    return []any{a.Health, h.Health, u.Health, s.Health, routing.Wrap}
}
""")
    assert not [key for key in _edges(tmp_path, files) if key[1] == "indirect_call"]


def test_go_literal_keys_and_expressions_are_not_handler_values(tmp_path):
    edges = _edges(tmp_path, _files("""
func Keys(s *Server) any { return map[any]routing.Handler{s.Health: nil} }
func Call(s *Server) any { return []string{s.Health("ok")} }
func Both(s *Server) {
    _ = []routing.Handler{s.Health}
    s.Health("ok")
}
"""))
    assert not [key for key in edges if key[1] == "indirect_call"]
    assert ("Call()", "calls", ".Health()") in edges
    assert edges["Both()", "calls", ".Health()"]["source_location"] == "L10"


def _handler_sites(tmp_path, body):
    # Both types have the same method label, so check the declaring type too.
    types = tmp_path / "types.go"
    types.write_text("""package api
type Server struct{}
type Other struct{}
func (*Server) Ready() {}
func (*Other) Ready() {}
""", encoding="utf-8")
    routes = tmp_path / "routes.go"
    routes.write_text(body, encoding="utf-8")
    result = extract([types, routes], root=tmp_path, cache_root=tmp_path, parallel=False)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    owners = {e["target"]: labels[e["source"]] for e in result["edges"] if e["relation"] == "method"}
    return {(labels[e["source"]], owners[e["target"]], e["source_location"])
            for e in result["edges"] if e["relation"] == "indirect_call"}


def test_go_type_switch_alias_binds_only_in_its_case(tmp_path):
    sites = _handler_sites(tmp_path, """package api
func Routes(s *Server, v any) []func() {
    switch s := v.(type) {
    case *Other: return []func(){s.Ready}
    }
    return []func(){s.Ready}
}
func Uncertain(s *Server, v interface{ Ready() }) []func() {
    switch s := v.(type) {
    case *Other, *Server: return []func(){s.Ready}
    default: return []func(){s.Ready}
    }
}
""")
    assert sites == {("Routes()", "Other", "L4"), ("Routes()", "Server", "L6")}


def test_go_select_receive_shadows_only_for_a_declaration(tmp_path):
    sites = _handler_sites(tmp_path, """package api
func Receive(s *Server, ch <-chan *Other) []func() {
    select {
    case s, ok := <-ch:
        if ok { return []func(){s.Ready} }
    default:
    }
    return []func(){s.Ready}
}
func Assign(s *Server, ch <-chan *Server) []func() {
    select {
    case s = <-ch: return []func(){s.Ready}
    }
}
""")
    assert sites == {("Receive()", "Server", "L8"), ("Assign()", "Server", "L12")}
