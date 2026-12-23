"""Regression tests for generic type parameter shadowing in TypeScript extract."""

from __future__ import annotations

from pathlib import Path

from graphify.extract import extract


def _ref_pairs(result: dict) -> set[tuple[str, str, str]]:
    return {
        (e["source"], e["target"], e.get("context", ""))
        for e in result.get("edges", [])
        if e.get("relation") == "references"
    }


def test_typescript_skips_generic_type_parameters_shadowing_imported_types(
    tmp_path: Path,
) -> None:
    models_ts = tmp_path / "models.ts"
    models_ts.write_text(
        "\n".join(
            [
                "export class Item {}",
                "export class Result {}",
                "export class Base {}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    gen_ts = tmp_path / "gen.ts"
    gen_ts.write_text(
        "\n".join(
            [
                "import { Item, Result, Base } from './models';",
                "",
                "export interface Repo<Item extends Base> {",
                "  fetch(x: Item): Result;",
                "}",
                "",
                "export class Container<Item> {",
                "  item!: Item;",
                "  list!: Array<Item>;",
                "  results!: Array<Result>;",
                "  map<Result>(fn: (x: Item) => Result): Result {",
                "    throw new Error('unimplemented');",
                "  }",
                "}",
                "",
                "export class Concrete {",
                "  item!: Item;",
                "  get(x: Item): Result {",
                "    throw new Error('unimplemented');",
                "  }",
                "}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    result = extract([models_ts, gen_ts])
    refs = _ref_pairs(result)

    # Generic type parameters on Container / Repo / map must not link to models.ts
    assert ("gen_container", "models_item", "field") not in refs
    assert ("gen_container", "models_item", "generic_arg") not in refs
    assert ("gen_container_map", "models_item", "parameter_type") not in refs
    assert ("gen_container_map", "models_result", "parameter_type") not in refs
    assert ("gen_container_map", "models_result", "return_type") not in refs
    assert ("gen_repo_fetch", "models_item", "parameter_type") not in refs

    # Non-shadowed external references must still be extracted
    assert ("gen_repo_fetch", "models_result", "return_type") in refs
    assert ("gen_container", "models_result", "generic_arg") in refs
    assert ("gen_concrete", "models_item", "field") in refs
    assert ("gen_concrete_get", "models_item", "parameter_type") in refs
    assert ("gen_concrete_get", "models_result", "return_type") in refs
