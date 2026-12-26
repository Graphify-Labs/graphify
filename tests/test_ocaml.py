"""Tests for the OCaml extractor (graphify/extractors/ocaml.py)."""
from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("tree_sitter_ocaml")

from graphify.extract import extract, extract_ocaml


def _write(tmp_path: Path, name: str, body: str) -> Path:
    p = tmp_path / name
    p.write_text(body, encoding="utf-8")
    return p


def _labels(r) -> set[str]:
    return {n["label"] for n in r["nodes"]}


def _rel_pairs(r, relation: str) -> set[tuple[str, str]]:
    lab = {n["id"]: n["label"] for n in r["nodes"]}
    return {
        (lab.get(e["source"], e["source"]), lab.get(e["target"], e["target"]))
        for e in r["edges"]
        if e["relation"] == relation
    }


IMPL = """\
open Stdlib

module Shapes = struct
  type shape = Circle | Square | Triangle

  let pi = 3.14159

  let area_of radius =
    let squared = radius *. radius in
    pi *. squared

  let describe r =
    let a = area_of r in
    print_float a
end

let main () =
  let a = Shapes.area_of 2.0 in
  print_float a
"""


def test_impl_defines_module_values_and_types(tmp_path):
    r = extract_ocaml(_write(tmp_path, "shapes.ml", IMPL))
    assert "error" not in r
    labels = _labels(r)
    # module, values/functions, type, variant constructors
    assert {"Shapes", "pi", "area_of", "describe", "main", "shape"} <= labels
    assert {"Circle", "Square", "Triangle"} <= labels


def test_impl_containment_and_defines(tmp_path):
    r = extract_ocaml(_write(tmp_path, "shapes.ml", IMPL))
    # file defines the top-level module and top-level `main`
    defines = _rel_pairs(r, "defines")
    assert ("shapes.ml", "Shapes") in defines
    assert ("shapes.ml", "main") in defines
    # module contains its members
    contains = _rel_pairs(r, "contains")
    assert ("Shapes", "area_of") in contains
    assert ("Shapes", "shape") in contains
    # variant constructors are contained by their type
    assert ("shape", "Circle") in contains


def test_impl_calls_resolve_same_file(tmp_path):
    r = extract_ocaml(_write(tmp_path, "shapes.ml", IMPL))
    calls = _rel_pairs(r, "calls")
    # describe -> area_of is a same-file, unambiguous resolution
    assert ("describe", "area_of") in calls
    # a qualified call `Shapes.area_of` resolves to the value `area_of`, NOT the
    # module qualifier `Shapes`.
    assert ("main", "area_of") in calls
    assert ("main", "Shapes") not in calls


def test_qualified_external_call_does_not_bind_to_local_same_name(tmp_path):
    """A qualified call `M.f` to an EXTERNAL module (not defined in this file)
    must not bind to a same-named local `f` — that would be a false edge and,
    when the caller is that local `f`, a `f -> f` self-loop. It is kept as a
    distinct external target labelled by the full path (e.g. Hardcaml's
    `Reg_spec.create` next to a local `let create`)."""
    src = (
        "let create x =\n"
        "  let spec = Reg_spec.create x in\n"  # external, same bare name as local
        "  spec\n"
        "let run () = Scope.create ()\n"       # external, same bare name
    )
    r = extract_ocaml(_write(tmp_path, "counter.ml", src))
    calls = _rel_pairs(r, "calls")
    assert ("create", "create") not in calls              # no self-loop
    assert ("create", "Reg_spec.create") in calls         # kept distinct
    assert ("run", "Scope.create") in calls
    assert ("run", "create") not in calls                 # not the local create
    # no dangling edges introduced by the qualified external stubs
    ids = {n["id"] for n in r["nodes"]}
    assert all(e["source"] in ids and e["target"] in ids for e in r["edges"])


def test_qualified_call_into_local_module_resolves(tmp_path):
    """A qualified call whose qualifier IS a module defined in this file still
    resolves to the local definition."""
    src = (
        "module M = struct\n"
        "  let helper x = x\n"
        "end\n"
        "let run () = M.helper 1\n"
    )
    r = extract_ocaml(_write(tmp_path, "m.ml", src))
    calls = _rel_pairs(r, "calls")
    assert ("run", "helper") in calls
    assert not any(t == "M.helper" for _, t in calls)  # not left as an external stub


def test_impl_open_emits_import(tmp_path):
    r = extract_ocaml(_write(tmp_path, "shapes.ml", IMPL))
    imports = _rel_pairs(r, "imports_from")
    assert ("shapes.ml", "Stdlib") in imports


def test_open_stub_is_sourceless(tmp_path):
    # An `open`ed external module must be a SOURCELESS stub so the corpus rewire
    # can collapse/prune it without baking this file's path into the id (#1402).
    r = extract_ocaml(_write(tmp_path, "shapes.ml", IMPL))
    stubs = [n for n in r["nodes"] if n["label"] == "Stdlib"]
    assert stubs and all(n["source_file"] == "" for n in stubs)
    # origin_file is an internal rewire hint, never a real source path.
    assert all(n.get("source_location") == "" for n in stubs)


INTERFACE = """\
open Base

module type Store = sig
  type t
  val make : int -> t
  val size : t -> int
end

type color = Red | Green | Blue

val hello : string -> unit
"""


def test_interface_defines_signatures(tmp_path):
    r = extract_ocaml(_write(tmp_path, "store.mli", INTERFACE))
    assert "error" not in r
    labels = _labels(r)
    assert {"Store", "make", "size", "color", "hello"} <= labels
    assert {"Red", "Green", "Blue"} <= labels
    # interfaces have no expression bodies -> no calls
    assert not [e for e in r["edges"] if e["relation"] == "calls"]


def test_no_dangling_edges(tmp_path):
    r = extract_ocaml(_write(tmp_path, "shapes.ml", IMPL))
    ids = {n["id"] for n in r["nodes"]}
    for e in r["edges"]:
        assert e["source"] in ids, e
        assert e["target"] in ids, e


def test_missing_file_returns_error(tmp_path):
    r = extract_ocaml(tmp_path / "nope.ml")
    assert r["nodes"] == [] and r["edges"] == []
    assert "error" in r


CLASSES = """\
let log s = print_string s

class counter = object
  val mutable count = 0
  method get = count
  method incr = count <- count + 1
end

class widget = object
  method render = log "rendered"
end
"""


def test_impl_extracts_classes_methods_and_instance_vars(tmp_path):
    r = extract_ocaml(_write(tmp_path, "ui.ml", CLASSES))
    assert "error" not in r
    labels = _labels(r)
    # the classes, their methods, and their instance variables are all present
    assert {"counter", "get", "incr", "count", "widget", "render"} <= labels
    # methods hang off their class via the "method" relation
    method = _rel_pairs(r, "method")
    assert {("counter", "get"), ("counter", "incr"),
            ("widget", "render")} <= method
    # an instance `val` is a field, so it uses "contains"
    contains = _rel_pairs(r, "contains")
    assert ("counter", "count") in contains


def test_class_method_body_calls_are_attributed_to_the_method(tmp_path):
    r = extract_ocaml(_write(tmp_path, "ui.ml", CLASSES))
    # `method render = log ...` calls the top-level `log`, credited to render
    assert ("render", "log") in _rel_pairs(r, "calls")


CLASS_INTERFACE = """\
class counter : object
  val count : int
  method get : int
  method incr : unit
end
"""


def test_interface_extracts_class_signatures(tmp_path):
    r = extract_ocaml(_write(tmp_path, "counter.mli", CLASS_INTERFACE))
    assert "error" not in r
    assert {"counter", "get", "incr", "count"} <= _labels(r)
    method = _rel_pairs(r, "method")
    assert {("counter", "get"), ("counter", "incr")} <= method
    contains = _rel_pairs(r, "contains")
    assert ("counter", "count") in contains
    # a signature has no expression body -> no calls
    assert not [e for e in r["edges"] if e["relation"] == "calls"]


AND_CHAINED_MODULES = """\
module Alpha = struct
  let f x = x
end
and Beta = struct
  let g x = x
end
"""


def test_and_chained_modules_are_not_dropped(tmp_path):
    """`module A = ... and B = ...` nests every binding under ONE
    module_definition node; taking only the first silently dropped every
    module after it, along with everything defined inside it."""
    r = extract_ocaml(_write(tmp_path, "pair.ml", AND_CHAINED_MODULES))
    assert "error" not in r
    assert {"Alpha", "f", "Beta", "g"} <= _labels(r)
    defines = _rel_pairs(r, "defines")
    assert {("pair.ml", "Alpha"), ("pair.ml", "Beta")} <= defines
    contains = _rel_pairs(r, "contains")
    assert {("Alpha", "f"), ("Beta", "g")} <= contains


AND_CHAINED_CLASSES = """\
class alpha = object
  method m = 1
end
and beta = object
  method n = 2
end
"""


def test_and_chained_classes_are_not_dropped(tmp_path):
    """`class a = ... and b = ...` (mutually recursive classes) nests every
    binding under ONE class_definition node the same way modules do; taking
    only the first silently dropped every class after it."""
    r = extract_ocaml(_write(tmp_path, "pair.ml", AND_CHAINED_CLASSES))
    assert "error" not in r
    assert {"alpha", "m", "beta", "n"} <= _labels(r)
    method = _rel_pairs(r, "method")
    assert {("alpha", "m"), ("beta", "n")} <= method


def test_single_module_and_class_are_unaffected(tmp_path):
    """Control: a lone module/class (no `and` chain) must still resolve to
    its own name and line, not the file's or each other's."""
    r = extract_ocaml(_write(tmp_path, "solo.ml", "module Solo = struct\n  let v = 1\nend\n"))
    assert "error" not in r
    assert {"Solo", "v"} <= _labels(r)
    node = next(n for n in r["nodes"] if n["label"] == "Solo")
    assert node["source_location"] == "L1"


def _calls(r) -> set[tuple[str, str]]:
    """Resolved (EXTRACTED) calls as ids relative to the file's own prefix."""
    prefix = r["nodes"][0]["id"].removesuffix("ml")
    return {
        (e["source"].removeprefix(prefix), e["target"].removeprefix(prefix))
        for e in r["edges"]
        if e["relation"] == "calls" and e["confidence"] == "EXTRACTED"
    }


SIBLINGS = """\
module Circle = struct
  type t = Unit | Sized of float
  let create r = Sized r
  let double r = create (r *. 2.)
end

module Square = struct
  type t = Unit | Side of float
  let create s = Side s
  let double s = create (s *. 2.)
end

let run () = Square.create 1.
"""


def test_same_named_members_of_sibling_modules_stay_apart(tmp_path):
    """Every id was `<file>_<name>`, so `Circle.create` and `Square.create` were
    one node and `Square.create ()` linked to the one in `Circle`."""
    r = extract_ocaml(_write(tmp_path, "s.ml", SIBLINGS))
    for name, lines in (("t", {"L2", "L8"}), ("create", {"L3", "L9"}),
                        ("double", {"L4", "L10"}), ("Unit", {"L2", "L8"})):
        found = [n for n in r["nodes"] if n["label"] == name]
        assert {n["source_location"] for n in found} == lines, name
        assert len({n["id"] for n in found}) == 2, name
    assert _calls(r) == {("circle_double", "circle_create"),
                         ("square_double", "square_create"), ("run", "square_create")}


def test_interface_members_of_sibling_modules_stay_apart(tmp_path):
    src = "module A : sig val f : int end\nmodule B : sig val f : int end\n"
    r = extract_ocaml(_write(tmp_path, "s.mli", src))
    assert {("A", "f"), ("B", "f")} <= _rel_pairs(r, "contains")
    assert len([n for n in r["nodes"] if n["label"] == "f"]) == 2


def test_top_level_ids_are_unchanged(tmp_path):
    """Only a definition inside a module gets a longer id."""
    from graphify.extractors.base import _file_stem, _make_id

    p = _write(tmp_path, "s.ml", "type shape = Dot\nlet area x = x\nmodule M = struct end\n")
    ids = {n["id"] for n in extract_ocaml(p)["nodes"]}
    stem = _file_stem(p)
    assert {_make_id(stem, "shape"), _make_id(stem, "area"), _make_id(stem, "M"),
            _make_id(stem, "shape", "Dot")} <= ids


@pytest.mark.parametrize("src, labels", [
    # Types, values and modules are separate namespaces in OCaml.
    ("type t = int\nlet t = 1\n", ["t", "t"]),
    ("module Shape = struct end\nlet shape = 1\ntype shape = int\n", ["Shape", "shape", "shape"]),
    ("module type S = sig end\nmodule S = struct end\n", ["S", "S"]),
    # A prime, a leading underscore or case is dropped from an id, not from a name.
    ("let f x = x\nlet f' x = f x\nlet _f x = x\n", ["_f", "f", "f'"]),
    ("class c = object val n = 1 method n = n end\n", ["c", "n", "n"]),
    # The same definition again, or its signature, is still one node.
    ("let x = 1\nlet x = 2\n", ["x"]),
    ("module M : sig val f : int end = struct let f = 1 end\n", ["M", "f"]),
])
def test_names_that_normalize_alike_stay_apart(tmp_path, src, labels):
    r = extract_ocaml(_write(tmp_path, "s.ml", src))
    assert sorted(n["label"] for n in r["nodes"][1:]) == labels


def test_ids_do_not_depend_on_where_the_project_is(tmp_path):
    """An id salted to avoid a clash must not hash the absolute path."""
    ids = []
    for home in ("one", "two"):
        root = tmp_path / home
        root.mkdir()
        f = _write(root, "s.ml", "module M = struct type t = int let t = 1 let t' = 2 end\n")
        r = extract([f], cache_root=root, parallel=False)
        ids.append(sorted(n["id"] for n in r["nodes"]))
    assert ids[0] == ids[1] and len(set(ids[0])) == 5


_AB = """\
module A = struct let f x = x let g x = x module Deep = struct let h x = x end end
module B = struct let f x = x let g x = x end
"""


@pytest.mark.parametrize("src, expected", [
    # Qualified, nested, aliased, included and functor-made modules.
    ("let run () = A.f 1; B.f 2", {("run", "a_f"), ("run", "b_f")}),
    ("let run () = A.Deep.h 1", {("run", "a_deep_h")}),
    ("module X = B\nlet run () = X.f 1", {("run", "b_f")}),
    ("module X = A.Deep\nlet run () = X.h 1", {("run", "a_deep_h")}),
    ("module X = (B : S)\nlet run () = X.f 1", {("run", "b_f")}),
    ("module C = struct include B let z x = f x end\nlet run () = C.g 1",
     {("c_z", "b_f"), ("run", "b_g")}),
    ("module Make (K : Key) = struct let mk x = x end\nmodule I = Make (Int)\nlet run () = I.mk 1",
     {("run", "make_mk")}),
    ("module Make = functor (K : Key) -> struct let mk x = x end\nmodule I = Make (Int)\n"
     "let run () = I.mk 1", {("run", "make_mk")}),
    ("let run () = let module Q = B in Q.f 1", {("run", "b_f")}),
    # `open`, in all its forms, and only as far as it reaches.
    ("open B\nlet run () = f 1", {("run", "b_f")}),
    ("open A\nopen B\nlet run () = f 1", {("run", "b_f")}),
    ("open A\nlet f x = x\nlet run () = f 1; g 1", {("run", "f"), ("run", "a_g")}),
    ("let f x = x\nopen A\nlet run () = f 1", {("run", "a_f")}),
    ("let run () = ignore B.[f 1]; g 1", {("run", "b_f")}),
    ("let run () = let open B in f 1\nlet after () = f 1", {("run", "b_f")}),
    ("let run () = B.(f 1)\nlet after () = f 1", {("run", "b_f")}),
    ("module C = struct open B end\nlet run () = C.f 1", set()),  # `open` exports nothing
    # Enclosing modules, innermost first.
    ("let f x = x\nmodule C = struct let run () = f 1 end", {("c_run", "f")}),
    ("let f x = x\nmodule C = struct let f x = x let run () = f 1 end", {("c_run", "c_f")}),
    # A binding is visible after its definition, or inside it with `rec`.
    ("let f x = x\nmodule C = struct let f x = f x end", {("c_f", "f")}),
    ("module C = struct let f x = f x end", set()),
    ("module C = struct let rec f x = f x end", {("c_f", "c_f")}),
    ("module C = struct let rec p x = q x and q x = p x end", {("c_p", "c_q"), ("c_q", "c_p")}),
    ("module C = struct let run () = late 1 let late x = x end", set()),
    ("module rec C : S = struct let run () = D.d 1 end and D : S = struct let d x = x end",
     {("c_run", "d_d")}),
    # A parameter or local hides a definition only within its own scope.
    ("let f x = x\nlet run f = f 1\nlet after () = f 1", {("after", "f")}),
    ("let f x = x\nlet run () = let f = f 1 in f", {("run", "f")}),
    ("let f x = x\nlet run ?(f = f 1) () = f 2", {("run", "f")}),
    ("let f x = x\nlet run x = (match x with Some f -> 1 | None -> f 2)", {("run", "f")}),
    ("let f x = x\nlet run () = (let f = 1 in f); f 2", {("run", "f")}),
    ("let f x = x\nlet run { f = g } = f 1", {("run", "f")}),  # binds g, not f
    ("let f x = x\nclass c f = object method m = f 1 end\nlet after () = f 1", {("after", "f")}),
    ("open A\nlet run f = f 1", set()),
    ("let run f = A.(f 1)", {("run", "a_f")}),  # the inner `open` hides the parameter
    ("let run f = let open A in f 1", {("run", "a_f")}),
    ("let run f = A.f 1", {("run", "a_f")}),
    ("let run f = let module L = struct let f x = x let go () = f 1 end in 1",
     {("l_go", "l_f")}),
    ("let run () = let module A = B in A.f 1\nlet after () = A.f 1",
     {("run", "b_f"), ("after", "a_f")}),
    ("let run (module A : S) = A.f 1\nlet after () = A.f 1", {("after", "a_f")}),
    ("let run x = let (module A) = x in A.f 1", set()),
    # Nothing in this file is the target.
    ("let run () = Ext.f 1", set()),
    ("module X = Ext\nlet run () = X.f 1", set()),
    ("module X = Ext.Make (B)\nlet run () = X.f 1", set()),
    ("module Make (B : S) = struct let run () = B.f 1 end", set()),  # parameter, not module B
    ("let run f = f 1", set()),
    ("let run () = A.missing 1", set()),
    ("type f = int\nlet run f = f 1", set()),
    ("module rec C : S = D and D : S = C\nlet run () = C.f 1", set()),
    ("module rec C : S = struct include D end and D : S = struct include C end\n"
     "let run () = C.f 1", set()),
])
def test_calls_follow_ocaml_scoping(tmp_path, src, expected):
    r = extract_ocaml(_write(tmp_path, "s.ml", _AB + src + "\n"))
    assert "error" not in r
    assert _calls(r) == expected
    ids = {n["id"] for n in r["nodes"]}
    assert all(e["source"] in ids and e["target"] in ids for e in r["edges"])


def test_unresolved_calls_do_not_point_back_at_this_file(tmp_path):
    """A bare-name stub is later rewired onto a unique definition of that name, so
    a call that is known not to reach this file's `f` must not leave one."""
    r = extract_ocaml(_write(
        tmp_path, "s.ml",
        "module A = struct let f x = x end\n"
        "let by_param f = f 1\nlet external_ () = Ext.f 1\nlet cross () = Geo.area 1\n"))
    stubs = {n["label"] for n in r["nodes"] if not n["source_file"]}
    assert stubs == {"Ext.f", "area"}


@pytest.mark.parametrize("src", [
    "let run f = f 1",
    "let run ~f = f 1",
    "let run ~(f : int -> int) = f 1",
    "let run ?f () = f 1",
    "let run ~g:f = f 1",
    "let run ?(f = g) () = f 1",
    "let run (a, f) = f 1",
    "let run (x as f) = f 1",
    "let run { f; _ } = f 1",
    "let run { M.f; _ } = f 1",
    "let run { g = f } = f 1",
    "let run = fun f -> ignore 1; f 1",
    "let run = function Some f when f 1 -> f 2 | _ -> 3",
    "let run x = match x with (`A f | `B f) -> ignore 1; f 1",
    "let run () = try 1 with E f -> f 1",
    "let run () = let f x = x in ignore 1; f 1",
    "let run () = let rec f x = f x in f 1",
    "let run () = let (g, f) = 1 in f 1",
    "let run () = let g = 1 and f = 2 in f 1",
    "let run () = let* f = 1 in f 1",
    "let run f = List.iter (fun x -> f x) []",
    "let run f = let module L = struct let go () = f 1 end in 1",
    "class c f = object method m = f 1 end",
    "class c = fun f -> object method m = f 1 end",
    "class c x = let f = x in object method m = f 1 end",
    "class c = object val f = 1 method m = f 1 end",
    "class c = object method m f = f 1 end",
])
@pytest.mark.parametrize("before", ["", "let f x = x\n"])
def test_calls_to_parameters_and_locals_are_not_linked(tmp_path, before, src):
    """Neither to this file's `f` nor, through a stub, to another file's."""
    r = extract_ocaml(_write(tmp_path, "s.ml", before + src + "\n"))
    assert "error" not in r
    label = {n["id"]: n["label"] for n in r["nodes"]}
    assert "f" not in {label[e["target"]] for e in r["edges"] if e["relation"] == "calls"}


def test_calling_a_parameter_does_not_reach_another_file(tmp_path):
    a = _write(tmp_path, "a.ml", "let apply f x = f x\nlet direct () = area 1\n")
    b = _write(tmp_path, "b.ml", "let f x = x\nlet area x = x\n")
    r = extract([a, b], cache_root=tmp_path, parallel=False)
    assert _rel_pairs(r, "calls") == {("direct", "area")}
