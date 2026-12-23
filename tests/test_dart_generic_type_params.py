"""Tests for skipping Dart generic type parameters in type-reference extraction.

Declared type parameters on classes, mixins, extensions, typedefs, methods, and
top-level functions (`class Box<T> extends Base<T>`, `R first<R>(List<R> xs)`)
must not mint sourceless stub nodes or phantom `references` edges, while
concrete type lookups (`locator<ApiService>()`, `context.read<AuthBloc>()`) and
type-parameter bounds (`extends Model`) keep their edges.
"""

from __future__ import annotations

from pathlib import Path

from graphify.extract import extract_dart


def _extract(tmp_path: Path, src: str) -> dict:
    p = tmp_path / "generics.dart"
    p.write_text(src, encoding="utf-8")
    return extract_dart(p)


def _ref_targets(result: dict) -> set[str]:
    nodes = {n["id"]: n for n in result["nodes"]}
    return {
        str(nodes[e["target"]]["label"])
        for e in result["edges"]
        if e.get("relation") == "references" and e["target"] in nodes
    }


def test_dart_generic_function_and_method_declarations_emit_no_phantom_type_params(
    tmp_path: Path,
) -> None:
    result = _extract(
        tmp_path,
        "class Box<T> {\n"
        "  T item;\n"
        "  Box(this.item);\n"
        "  T map<U>(U u) {\n"
        "    final svc = locator<ApiService>();\n"
        "    return item;\n"
        "  }\n"
        "}\n"
        "R first<R>(List<R> xs) => xs.first;\n"
        "Future<T> bounded<T extends BaseEntity>(T val) async => val;\n",
    )
    refs = _ref_targets(result)
    assert {"T", "U", "R"}.isdisjoint(refs)
    assert "ApiService" in refs


def test_dart_class_extends_and_body_lookups_skip_class_type_params(
    tmp_path: Path,
) -> None:
    result = _extract(
        tmp_path,
        "class Container<X> {}\n"
        "class Wrapper<T, U> extends Container<T> {\n"
        "  void load(BuildContext context) {\n"
        "    final a = context.read<U>();\n"
        "    final b = context.read<RealBloc>();\n"
        "  }\n"
        "}\n",
    )
    refs = _ref_targets(result)
    assert {"T", "U"}.isdisjoint(refs)
    assert "RealBloc" in refs


def test_dart_typedef_and_expression_lookups_preserved(tmp_path: Path) -> None:
    result = _extract(
        tmp_path,
        "typedef Identity<T> = T;\n"
        "typedef ServiceAlias<T> = ApiService;\n"
        "void boot(BuildContext context) {\n"
        "  final repo = GetIt.I<UserRepo>();\n"
        "  context.read<AuthBloc>();\n"
        "}\n",
    )
    refs = _ref_targets(result)
    assert "T" not in refs
    assert "ApiService" in refs
    assert "UserRepo" in refs
    assert "AuthBloc" in refs
