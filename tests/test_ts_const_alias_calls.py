"""Calls through an immutable local const alias inside indexed TS callables (#5613)."""

from pathlib import Path

from graphify.extract import extract


def test_const_alias_call_keeps_owner_and_real_call_site(tmp_path: Path):
    factory = tmp_path / "factory.ts"
    factory.write_text(
        "import { save } from './target';\n"
        "\n"
        "export function factory() {\n"
        "  const prepare = () => {\n"
        "    const persist = save;\n"
        "    return persist();\n"
        "  };\n"
        "  const control = () => save();\n"
        "  return { prepare, control };\n"
        "}\n",
        encoding="utf-8",
    )
    target = tmp_path / "target.ts"
    target.write_text("export function save() {}\n", encoding="utf-8")

    result = extract([factory, target], root=tmp_path, cache_root=tmp_path / "cache")
    labels = {node["id"]: node["label"] for node in result["nodes"]}
    call_sites = {
        (labels[edge["source"]], labels[edge["target"]], edge["source_location"])
        for edge in result["edges"]
        if edge["relation"] == "calls"
    }
    assert ("prepare()", "save()", "L6") in call_sites
    assert ("control()", "save()", "L8") in call_sites


def test_const_alias_to_local_callable_resolves_within_scope(tmp_path: Path):
    path = tmp_path / "local.ts"
    path.write_text(
        "function save() {}\n"
        "export function factory() {\n"
        "  const prepare = () => {\n"
        "    const persist = save;\n"
        "    return persist();\n"
        "  };\n"
        "  return { prepare };\n"
        "}\n",
        encoding="utf-8",
    )

    result = extract([path], root=tmp_path, cache_root=tmp_path / "cache")
    labels = {node["id"]: node["label"] for node in result["nodes"]}
    call_sites = {
        (labels[edge["source"]], labels[edge["target"]], edge["source_location"])
        for edge in result["edges"]
        if edge["relation"] == "calls"
    }
    assert ("prepare()", "save()", "L5") in call_sites


def test_mutable_let_alias_stays_fail_closed(tmp_path: Path):
    path = tmp_path / "mutable.ts"
    path.write_text(
        "function save() {}\n"
        "export function factory() {\n"
        "  const prepare = () => {\n"
        "    let persist = save;\n"
        "    persist = other;\n"
        "    return persist();\n"
        "  };\n"
        "  const proof = () => {\n"
        "    const keep = save;\n"
        "    return keep();\n"
        "  };\n"
        "  return { prepare, proof };\n"
        "}\n"
        "function other() {}\n",
        encoding="utf-8",
    )

    result = extract([path], root=tmp_path, cache_root=tmp_path / "cache")
    labels = {node["id"]: node["label"] for node in result["nodes"]}
    call_sites = {
        (labels[edge["source"]], labels[edge["target"]])
        for edge in result["edges"]
        if edge["relation"] == "calls"
    }
    # A reassigned binding is not immutable: no fabricated edge either way.
    assert ("prepare()", "save()") not in call_sites
    assert ("prepare()", "other()") not in call_sites
    # Fail-closed means no edge from the reassigned call at all -- not merely
    # "not to these two targets".
    assert not any(src == "prepare()" for src, _ in call_sites)
    # Positive control: an immutable alias in the same fixture still resolves,
    # so the assertions above cannot pass merely because the extractor emits
    # nothing for this file.
    assert ("proof()", "save()") in call_sites


def test_alias_to_param_shadowing_same_named_function_stays_fail_closed(tmp_path: Path):
    """`const persist = save` where `save` names a parameter that shadows a
    same-named file-level function must not emit an edge to the global (#5622
    review): the initializer names the parameter, which is not a known
    callable, so the call drops rather than guess."""

    path = tmp_path / "shadow.ts"
    path.write_text(
        "function save() {}\n"
        "export function factory(save: () => void) {\n"
        "  const prepare = () => {\n"
        "    const persist = save;\n"
        "    return persist();\n"
        "  };\n"
        "  const control = () => save();\n"
        "  return { prepare, control };\n"
        "}\n",
        encoding="utf-8",
    )

    result = extract([path], root=tmp_path, cache_root=tmp_path / "cache")
    labels = {node["id"]: node["label"] for node in result["nodes"]}
    call_sites = {
        (labels[edge["source"]], labels[edge["target"]])
        for edge in result["edges"]
        if edge["relation"] == "calls"
    }
    # The shadowed alias must not name the file-level function (or anything).
    assert not any(src == "prepare()" for src, _ in call_sites)


def test_alias_call_inside_closure_with_same_named_nested_function(tmp_path: Path):
    """An alias declared in an outer scope, called inside an inner function
    that also declares a same-named nested function, must resolve the aliased
    name from the alias's binding scope, not from the caller's (#5622 review,
    round 2): the caller's lexical table would name the nested function, which
    the alias's initializer never refers to."""
    path = tmp_path / "closure.ts"
    path.write_text(
        "function save() {}\n"
        "export function factory() {\n"
        "  const persist = save;\n"
        "  const inner = () => {\n"
        "    function save() {}\n"
        "    return persist();\n"
        "  };\n"
        "  return { inner };\n"
        "}\n",
        encoding="utf-8",
    )

    result = extract([path], root=tmp_path, cache_root=tmp_path / "cache")
    labels = {node["id"]: node["label"] for node in result["nodes"]}
    top_save = next(nid for nid, label in labels.items()
                    if label == "save()" and "/" not in nid and "." not in nid)
    call_sites = {
        (labels[edge["source"]], edge["target"])
        for edge in result["edges"]
        if edge["relation"] == "calls"
    }
    edges_from_inner = [tgt for src, tgt in call_sites if src == "inner()"]
    # The call resolves to the module-level save() -- the alias initializer's
    # real target -- or fails closed; never to the nested inner save().
    assert all(tgt == top_save for tgt in edges_from_inner)


def test_alias_to_enclosing_callable_nested_declaration(tmp_path: Path):
    """An alias in an inner closure whose target is a same-named function
    declared NESTED in the enclosing callable, with a same-named file-level
    function also present, must resolve to the enclosing callable's nested
    declaration (#5622 round 3): the alias's scope chain climbs out through
    the outer callable's body, so the file-wide fallback must not win."""
    path = tmp_path / "nested_decl.ts"
    path.write_text(
        "function save() {}\n"
        "export function factory() {\n"
        "  function save() {\n"
        "    return 'nested';\n"
        "  }\n"
        "  const prepare = () => {\n"
        "    const persist = save;\n"
        "    return persist();\n"
        "  };\n"
        "  return { prepare };\n"
        "}\n",
        encoding="utf-8",
    )

    result = extract([path], root=tmp_path, cache_root=tmp_path / "cache")
    labels = {node["id"]: node["label"] for node in result["nodes"]}
    top_save = next(nid for nid, label in labels.items()
                    if label == "save()" and "/" not in nid and "." not in nid)
    nested_save = next(nid for nid, label in labels.items()
                       if label == "save()" and "factory" in nid)
    call_sites = {
        (labels[edge["source"]], edge["target"])
        for edge in result["edges"]
        if edge["relation"] == "calls"
    }
    edges_from_prepare = [tgt for src, tgt in call_sites if src == "prepare()"]
    assert edges_from_prepare, "the aliased call must still resolve"
    assert all(tgt == nested_save for tgt in edges_from_prepare)
    assert all(tgt != top_save for tgt in edges_from_prepare)


def test_alias_own_block_local_const_shadow_stays_fail_closed(tmp_path: Path):
    """A non-callable `const` declared in the alias's OWN scope, shadowing a
    same-named callable from an enclosing scope, must fail closed (#5622
    round 4): the alias re-resolution's shadow walk starts at the alias's
    parent scope, so `const save = someValue` beside the alias itself was
    skipped and the outward climb resolved through the enclosing callable's
    same-named nested function. The initializer never refers to that
    callable, so no edge may point at it."""
    path = tmp_path / "own_block_shadow.ts"
    path.write_text(
        "function save() {}\n"
        "export function factory() {\n"
        "  function save() {\n"
        "    return 'nested';\n"
        "  }\n"
        "  const run = () => {\n"
        "    const save = someValue;\n"
        "    const persist = save;\n"
        "    return persist();\n"
        "  };\n"
        "  return { run };\n"
        "}\n",
        encoding="utf-8",
    )

    result = extract([path], root=tmp_path, cache_root=tmp_path / "cache")
    labels = {node["id"]: node["label"] for node in result["nodes"]}
    call_sites = {
        (labels[edge["source"]], edge["target"])
        for edge in result["edges"]
        if edge["relation"] == "calls"
    }
    edges_from_run = [tgt for src, tgt in call_sites if src == "run()"]
    assert not edges_from_run, (
        f"expected fail-closed, got edges from run(): {edges_from_run}"
    )


def test_alias_call_inside_closure_with_same_named_param(tmp_path: Path):
    """An outer const alias called inside an inner function that has a
    same-named parameter must still resolve to the alias initializer's
    target (#5622 residual): the file-wide fallback must consult the
    alias's scope chain, not the call node's enclosing bindings. A
    parameter at the call site does not rebind `persist`.
    """
    path = tmp_path / "callsite_param.ts"
    path.write_text(
        "function save() {}\n"
        "export function factory() {\n"
        "  const persist = save;\n"
        "  const inner = (save: () => void) => {\n"
        "    return persist();\n"
        "  };\n"
        "  return { inner };\n"
        "}\n",
        encoding="utf-8",
    )

    result = extract([path], root=tmp_path, cache_root=tmp_path / "cache")
    labels = {node["id"]: node["label"] for node in result["nodes"]}
    top_save = next(nid for nid, label in labels.items()
                    if label == "save()" and "/" not in nid and "." not in nid)
    call_sites = {
        (labels[edge["source"]], edge["target"])
        for edge in result["edges"]
        if edge["relation"] == "calls"
    }
    edges_from_inner = [tgt for src, tgt in call_sites if src == "inner()"]
    assert edges_from_inner, "the aliased call must still resolve"
    assert all(tgt == top_save for tgt in edges_from_inner)


def test_alias_call_inside_closure_with_same_named_local_const(tmp_path: Path):
    """Same as the parameter case, but the call site declares a
    non-callable `const save` that must not suppress the outer alias.
    """
    path = tmp_path / "callsite_const.ts"
    path.write_text(
        "function save() {}\n"
        "export function factory() {\n"
        "  const persist = save;\n"
        "  const inner = () => {\n"
        "    const save = someValue;\n"
        "    return persist();\n"
        "  };\n"
        "  return { inner };\n"
        "}\n",
        encoding="utf-8",
    )

    result = extract([path], root=tmp_path, cache_root=tmp_path / "cache")
    labels = {node["id"]: node["label"] for node in result["nodes"]}
    top_save = next(nid for nid, label in labels.items()
                    if label == "save()" and "/" not in nid and "." not in nid)
    call_sites = {
        (labels[edge["source"]], edge["target"])
        for edge in result["edges"]
        if edge["relation"] == "calls"
    }
    edges_from_inner = [tgt for src, tgt in call_sites if src == "inner()"]
    assert edges_from_inner, "the aliased call must still resolve"
    assert all(tgt == top_save for tgt in edges_from_inner)


def test_alias_of_catch_binding_stays_fail_closed(tmp_path: Path):
    """`const persist = save` whose initializer is a `catch (save)`
    parameter, with a same-named nested function in the enclosing
    callable, must fail closed: the climb must treat catch bindings as
    shadows and must not emit an edge to the nested `save`.
    """
    path = tmp_path / "catch_shadow.ts"
    path.write_text(
        "function save() {}\n"
        "export function factory() {\n"
        "  function save() {\n"
        "    return 'nested';\n"
        "  }\n"
        "  const run = () => {\n"
        "    try {\n"
        "      throw 1;\n"
        "    } catch (save) {\n"
        "      const persist = save;\n"
        "      return persist();\n"
        "    }\n"
        "  };\n"
        "  return { run };\n"
        "}\n",
        encoding="utf-8",
    )

    result = extract([path], root=tmp_path, cache_root=tmp_path / "cache")
    labels = {node["id"]: node["label"] for node in result["nodes"]}
    call_sites = {
        (labels[edge["source"]], edge["target"])
        for edge in result["edges"]
        if edge["relation"] == "calls"
    }
    edges_from_run = [tgt for src, tgt in call_sites if src == "run()"]
    assert not edges_from_run, (
        f"expected fail-closed, got edges from run(): {edges_from_run}"
    )
