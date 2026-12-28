"""Rust generic parameters are placeholders, not types the graph can reference.

``R`` in ``fn spawn<R: Runtime>(..) -> App<R>`` used to be collected like any
other type name, so every signature, field and payload that mentioned a type
parameter emitted a ``references`` edge to a sourceless ``R`` / ``F`` / ``T``
stub, or to whatever real node happened to carry that label (the node minted by
a blanket ``impl<T> Trait for T``, or a real ``struct R`` in another file).
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path

from graphify.build import build_from_json
from graphify.extract import extract

_LIB = """\
pub trait Runtime {}
pub trait Named {
    fn name(&self) -> String;
}

pub struct App<R: Runtime> {
    runtime: R,
}

impl<R: Runtime> App<R> {
    pub fn runtime(&self) -> &R {
        &self.runtime
    }
}

pub fn spawn<R: Runtime, F: Fn() -> R>(make: F) -> App<R> {
    App { runtime: make() }
}

impl<T: Clone> Named for T {
    fn name(&self) -> String {
        String::new()
    }
}

pub fn first<T>(items: Vec<T>) -> Option<T> {
    items.into_iter().next()
}

pub struct Wrap<W>(W);

pub enum Either<A, B> {
    Left(A),
    Right { value: B },
}

pub struct Buf<const N: usize> {
    data: [u8; N],
}

pub trait Store<K> {
    fn get(&self, key: K) -> Option<App<K>>;
}

pub trait Sub<Q>: Store<Q> {}

impl<V: Clone> Store<V> for Wrap<V> {
    fn get(&self, key: V) -> Option<App<V>> {
        None
    }
}

impl<C> Wrap<C> {
    const EMPTY: Option<Wrap<C>> = None;
}

pub mod tree {
    pub struct Node;
    pub struct Error;
}

pub fn convert<Node: Clone>(input: Node, real: tree::Node) -> tree::Node {
    real
}

pub struct Wrapper<Error> {
    inner: Error,
    cause: tree::Error,
}

pub enum Msg<Node> {
    Local(Node),
    Remote(crate::tree::Node),
}
"""

_OTHER = """\
pub struct R;

pub fn make_r() -> R {
    R
}
"""


def _graph(tmp_path: Path):
    (tmp_path / "lib.rs").write_text(_LIB, encoding="utf-8")
    (tmp_path / "other.rs").write_text(_OTHER, encoding="utf-8")
    result = extract(sorted(tmp_path.glob("*.rs")), cache_root=tmp_path / "graphify-out")
    return build_from_json(result)


def _references(graph) -> set[tuple[str, str, str]]:
    out = set()
    for u, v, data in graph.edges(data=True):
        if data.get("relation") != "references":
            continue
        # The built graph is undirected; _src/_tgt keep the declared direction.
        su = graph.nodes[data.get("_src", u)]
        sv = graph.nodes[data.get("_tgt", v)]
        out.add((su["label"], sv["label"], Path(sv.get("source_file") or "").name))
    return out


def test_type_parameters_emit_no_references(tmp_path: Path) -> None:
    graph = _graph(tmp_path)
    refs = _references(graph)

    params = {"R", "F", "T", "W", "A", "B", "N", "K", "Q", "V", "C"}
    leaked = {
        (src, tgt, file) for src, tgt, file in refs
        if tgt in params and not (src == "make_r()" and file == "other.rs")
    }
    assert leaked == set(), f"type parameters leaked into references: {sorted(leaked)}"

    sourceless = sorted(
        data["label"] for _, data in graph.nodes(data=True)
        if data["label"] in params and not data.get("source_file")
    )
    assert sourceless == [], f"phantom type-parameter stubs: {sourceless}"


def test_real_types_are_still_referenced(tmp_path: Path) -> None:
    refs = _references(_graph(tmp_path))

    assert ("spawn()", "App", "lib.rs") in refs
    assert (".get()", "App", "lib.rs") in refs
    assert (".EMPTY", "Wrap", "lib.rs") in refs
    # A real `struct R` keeps its own reference; the generic `R` in lib.rs
    # must not be the thing that lands on it.
    assert ("make_r()", "R", "other.rs") in refs
    assert not any(src != "make_r()" and tgt == "R" for src, tgt, _ in refs)


def test_qualified_path_matching_a_type_parameter_is_kept(tmp_path: Path) -> None:
    # `tree::Node` cannot name a generic parameter, even when one called `Node`
    # is in scope, so the reference to the real struct must survive. The built
    # graph keeps one edge per node pair, and a leaked bare `Node` would land on
    # the same real node, so count the raw extraction edges by role instead.
    (tmp_path / "lib.rs").write_text(_LIB, encoding="utf-8")
    result = extract([tmp_path / "lib.rs"], cache_root=tmp_path / "graphify-out")
    labels = {node["id"]: node.get("label") for node in result["nodes"]}
    counts = Counter(
        (labels.get(edge["source"]), labels.get(edge["target"]), edge.get("context"))
        for edge in result["edges"]
        if edge.get("relation") == "references"
        and labels.get(edge["source"]) in {"convert()", "Wrapper", "Msg"}
    )

    assert counts == {
        ("convert()", "Node", "parameter_type"): 1,
        ("convert()", "Node", "return_type"): 1,
        ("Wrapper", "Error", "field"): 1,
        ("Msg", "Node", "field"): 1,
    }
