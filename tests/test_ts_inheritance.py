"""Regression tests for issue #1095: TypeScript inheritance capture.

Two gaps on v0.8.26:
  1. `interface A extends B` produced no `inherits` edge (walker only looked at
     `class_heritage`, but interface heritage is an `extends_type_clause` node).
  2. `class X extends Y` where Y is same-file produced no edge (the use-fact
     resolver only consulted the import table, never same-file symbol nodes).

Files live under a `src/` subdir so the one-parent-level node-ID stem is stable
(a root-level file would derive its stem from the tmp dir name).
"""
from pathlib import Path

from graphify.extract import _file_stem, _make_id, extract


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _has_inherits(result: dict, src_file: str, src_sym: str,
                  tgt_file: str, tgt_sym: str, relation: str = "inherits") -> bool:
    src = _make_id(_file_stem(Path(src_file)), src_sym)
    tgt = _make_id(_file_stem(Path(tgt_file)), tgt_sym)
    return any(
        (e["source"], e["target"], e["relation"]) == (src, tgt, relation)
        for e in result["edges"]
    )


def test_interface_extends_same_file(tmp_path):
    f = _write(tmp_path / "src" / "a.ts",
               "export interface Base { x: number; }\n"
               "export interface Derived extends Base { y: number; }\n")
    result = extract([f], cache_root=tmp_path)
    assert _has_inherits(result, "src/a.ts", "Derived", "src/a.ts", "Base")


def test_interface_extends_multiple_same_file(tmp_path):
    f = _write(tmp_path / "src" / "a.ts",
               "interface A { a: number; }\n"
               "interface B { b: number; }\n"
               "interface M extends A, B { m: number; }\n")
    result = extract([f], cache_root=tmp_path)
    assert _has_inherits(result, "src/a.ts", "M", "src/a.ts", "A")
    assert _has_inherits(result, "src/a.ts", "M", "src/a.ts", "B")


def test_class_extends_same_file(tmp_path):
    f = _write(tmp_path / "src" / "a.ts",
               "class Animal {}\n"
               "class Dog extends Animal {}\n")
    result = extract([f], cache_root=tmp_path)
    assert _has_inherits(result, "src/a.ts", "Dog", "src/a.ts", "Animal")


def test_js_class_extends_same_file(tmp_path):
    """`class Dog extends Animal {}` in a plain .js file must emit an inherits edge.

    The JavaScript grammar stores the base identifier directly under the
    `class_heritage` node (no `extends_clause` wrapper as in the TypeScript
    grammar), so the heritage walk dropped the edge for .js classes while the
    equivalent .ts file (test_class_extends_same_file) already worked.
    """
    f = _write(tmp_path / "src" / "a.js",
               "class Animal {}\n"
               "class Dog extends Animal {}\n")
    result = extract([f], cache_root=tmp_path)
    assert _has_inherits(result, "src/a.js", "Dog", "src/a.js", "Animal")


def test_js_class_extends_imported(tmp_path):
    """The JavaScript grammar path must retain import-guided resolution."""
    base = _write(tmp_path / "src" / "base.js", "export class Animal {}\n")
    derived = _write(tmp_path / "src" / "derived.js",
                     "import { Animal } from './base.js';\n"
                     "export class Dog extends Animal {}\n")
    result = extract([derived, base], cache_root=tmp_path)
    assert _has_inherits(result, "src/derived.js", "Dog", "src/base.js", "Animal")


def test_js_dynamic_class_base_does_not_fabricate_inherits(tmp_path):
    """A runtime base expression has no statically resolvable parent symbol."""
    f = _write(tmp_path / "src" / "a.js",
               "class Animal {}\n"
               "function mixin(base) { return class extends base {}; }\n"
               "class Dog extends mixin(Animal) {}\n")
    result = extract([f], cache_root=tmp_path)
    assert not _has_inherits(result, "src/a.js", "Dog", "src/a.js", "Animal")
    assert not _has_inherits(result, "src/a.js", "Dog", "src/a.js", "mixin")


def test_interface_extends_generic_base_same_file(tmp_path):
    f = _write(tmp_path / "src" / "a.ts",
               "interface Base<T> { x: T; }\n"
               "interface G extends Base<number> { y: number; }\n")
    result = extract([f], cache_root=tmp_path)
    assert _has_inherits(result, "src/a.ts", "G", "src/a.ts", "Base")


def test_interface_extends_imported(tmp_path):
    _write(tmp_path / "src" / "b.ts", "export interface Imported { z: number; }\n")
    f = _write(tmp_path / "src" / "a.ts",
               "import { Imported } from './b';\n"
               "export interface D extends Imported { d: number; }\n")
    result = extract([tmp_path / "src" / "a.ts", tmp_path / "src" / "b.ts"], cache_root=tmp_path)
    assert _has_inherits(result, "src/a.ts", "D", "src/b.ts", "Imported")


def test_imported_class_extends_still_works(tmp_path):
    """Regression guard: the originally-working imported-class case must stay."""
    _write(tmp_path / "src" / "b.ts", "export class Imported {}\n")
    f = _write(tmp_path / "src" / "a.ts",
               "import { Imported } from './b';\n"
               "class Cat extends Imported {}\n")
    result = extract([tmp_path / "src" / "a.ts", tmp_path / "src" / "b.ts"], cache_root=tmp_path)
    assert _has_inherits(result, "src/a.ts", "Cat", "src/b.ts", "Imported")


def test_class_implements_same_file_interface(tmp_path):
    f = _write(tmp_path / "src" / "a.ts",
               "interface Walker { walk(): void; }\n"
               "class Person implements Walker { walk() {} }\n")
    result = extract([f], cache_root=tmp_path)
    assert _has_inherits(result, "src/a.ts", "Person", "src/a.ts", "Walker", relation="implements")


def test_namespace_qualified_class_and_interface_heritage(tmp_path):
    base_ts = _write(
        tmp_path / "src" / "base.ts",
        "export class Animal {}\nexport interface Walker { walk(): void; }\n",
    )
    derived_ts = _write(
        tmp_path / "src" / "derived.ts",
        "import * as base from './base';\n"
        "export class Dog extends base.Animal implements base.Walker { walk() {} }\n"
        "export interface FastWalker extends base.Walker { run(): void; }\n",
    )
    base_js = _write(tmp_path / "src" / "base.js", "export class JsAnimal {}\n")
    derived_js = _write(
        tmp_path / "src" / "derived.js",
        "import * as base from './base.js';\n"
        "export class JsDog extends base.JsAnimal {}\n",
    )

    result = extract([base_ts, derived_ts, base_js, derived_js], root=tmp_path, cache_root=tmp_path, parallel=False)
    assert _has_inherits(result, "src/derived.ts", "Dog", "src/base.ts", "Animal")
    assert _has_inherits(result, "src/derived.ts", "Dog", "src/base.ts", "Walker", relation="implements")
    assert _has_inherits(result, "src/derived.ts", "FastWalker", "src/base.ts", "Walker")
    assert _has_inherits(result, "src/derived.js", "JsDog", "src/base.js", "JsAnimal")


def test_namespace_qualified_heritage_does_not_bind_wrong_namespace(tmp_path):
    base_ts = _write(tmp_path / "src" / "base.ts", "export class Animal {}\n")
    other_ts = _write(tmp_path / "src" / "other.ts", "export class Plant {}\n")
    derived_ts = _write(
        tmp_path / "src" / "derived.ts",
        "import * as base from './base';\n"
        "import * as other from './other';\n"
        "export class Dog extends base.Animal {}\n"
        "export class Stray extends other.Animal {}\n",
    )

    result = extract([base_ts, other_ts, derived_ts], root=tmp_path, cache_root=tmp_path, parallel=False)
    assert _has_inherits(result, "src/derived.ts", "Dog", "src/base.ts", "Animal")
    assert not _has_inherits(result, "src/derived.ts", "Stray", "src/base.ts", "Animal")


def test_qualified_base_does_not_fall_back_to_same_file_class(tmp_path):
    models_ts = _write(tmp_path / "src" / "models.ts", "export class Other {}\n")
    derived_ts = _write(
        tmp_path / "src" / "derived.ts",
        "import * as models from './models';\n"
        "class Base {}\n"
        "export class LocalChild extends Base {}\n"
        "export class QualifiedChild extends models.Base {}\n",
    )

    result = extract([models_ts, derived_ts], root=tmp_path, cache_root=tmp_path, parallel=False)
    assert _has_inherits(result, "src/derived.ts", "LocalChild", "src/derived.ts", "Base")
    assert not _has_inherits(result, "src/derived.ts", "QualifiedChild", "src/derived.ts", "Base")


def test_dollar_prefixed_heritage_name_resolves(tmp_path):
    base_ts = _write(tmp_path / "src" / "base.ts", "export class $Animal {}\n")
    derived_ts = _write(
        tmp_path / "src" / "derived.ts",
        "import * as base from './base';\n"
        "class $Local {}\n"
        "export class LocalDog extends $Local {}\n"
        "export class NsDog extends base.$Animal {}\n",
    )

    result = extract([base_ts, derived_ts], root=tmp_path, cache_root=tmp_path, parallel=False)
    assert _has_inherits(result, "src/derived.ts", "LocalDog", "src/derived.ts", "$Local")
    assert _has_inherits(result, "src/derived.ts", "NsDog", "src/base.ts", "$Animal")
