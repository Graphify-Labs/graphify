"""Tests for PEP 695 generic type parameters in Python type-reference extraction.

Function, method, and enclosing class type parameters (`def first[T](...)`,
`class Box[K, V]:`) are scoped type variables — not concrete domain types.
Annotations referencing them should not mint sourceless stub nodes or phantom
`references` edges, while concrete referenced types (including real bounds or
sibling classes) remain extracted.
"""

from __future__ import annotations

from pathlib import Path

from graphify.extract import extract


def _extract(tmp_path: Path, src: str) -> dict:
    p = tmp_path / "generics.py"
    p.write_text(src, encoding="utf-8")
    return extract([p], cache_root=tmp_path / ".cache", root=tmp_path, parallel=False)


def _refs_from(result: dict, source_label: str) -> set[tuple[str, str]]:
    nodes = {n["id"]: n for n in result["nodes"]}
    return {
        (nodes[e["target"]]["label"], str(e.get("context", "")))
        for e in result["edges"]
        if e.get("relation") == "references"
        and nodes.get(e["source"], {}).get("label") == source_label
    }


def test_pep695_function_type_params_skip_phantom_stubs(tmp_path: Path) -> None:
    result = _extract(
        tmp_path,
        "class Item:\n    pass\n\n\n"
        "def first[T](items: list[T], extra: Item) -> T:\n"
        "    return items[0]\n",
    )
    refs = _refs_from(result, "first()")
    assert ("T", "generic_arg") not in refs
    assert ("T", "return_type") not in refs
    assert ("Item", "parameter_type") in refs
    assert [n["label"] for n in result["nodes"] if n["label"] == "T"] == []


def test_pep695_class_and_method_type_params_in_scope(tmp_path: Path) -> None:
    result = _extract(
        tmp_path,
        "class Base:\n    pass\n\n\n"
        "class Item:\n    pass\n\n\n"
        "class Box[K, V: Base]:\n"
        "    def map_val[U](self, k: K, v: V, fn: U, item: Item) -> tuple[V, U]:\n"
        "        return (v, fn)\n",
    )
    refs = _refs_from(result, ".map_val()")
    targets = {label for label, _ in refs}
    assert {"K", "V", "U"}.isdisjoint(targets)
    assert "Item" in targets


def test_pep695_bounded_type_param_keeps_concrete_bound_and_paramspec(tmp_path: Path) -> None:
    result = _extract(
        tmp_path,
        "from typing import Callable\n\n\n"
        "class Base:\n    pass\n\n\n"
        "class Model:\n    pass\n\n\n"
        "def wrap[T: Base, **P](x: T, b: Base, fn: Callable[P, Model]) -> T:\n"
        "    return x\n",
    )
    targets = {label for label, _ in _refs_from(result, "wrap()")}
    assert "T" not in targets
    assert "P" not in targets
    assert "Base" in targets
    assert "Model" in targets


def test_pep695_paramspec_and_typevartuple_skipped(tmp_path: Path) -> None:
    result = _extract(
        tmp_path,
        "class Model:\n    pass\n\n\n"
        "def invoke[*Ts, **P](args: tuple[*Ts], model: Model) -> list[Model]:\n"
        "    return [model]\n",
    )
    refs = _refs_from(result, "invoke()")
    targets = {label for label, _ in refs}
    assert "Ts" not in targets
    assert "Model" in targets


def test_pep695_outer_type_param_does_not_leak_to_top_level_sibling(tmp_path: Path) -> None:
    """A type parameter named `T` on one class/function must not suppress a real class `T` elsewhere."""
    result = _extract(
        tmp_path,
        "class T:\n    pass\n\n\n"
        "def generic_fn[T](x: T) -> T:\n"
        "    return x\n\n\n"
        "def concrete_fn(x: T) -> T:\n"
        "    return x\n",
    )
    assert _refs_from(result, "generic_fn()") == set()
    assert ("T", "parameter_type") in _refs_from(result, "concrete_fn()")
    assert ("T", "return_type") in _refs_from(result, "concrete_fn()")
