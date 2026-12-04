"""Module import bindings must not point calls to older local definitions."""
import json

import pytest

from graphify.extract import extract
from graphify.watch import _rebuild_code


def call_targets(graph):
    nodes = {node["id"]: node for node in graph["nodes"]}
    return {(nodes[edge["source"]]["label"], nodes[edge["target"]]["label"],
             nodes[edge["target"]].get("source_file"), edge["relation"])
            for edge in graph.get("edges", graph.get("links", []))
            if edge["relation"] in ("calls", "indirect_call")}


@pytest.mark.parametrize("same_file", [True, False])
def test_external_alias_never_resolves_to_shadowed_definition(tmp_path, same_file):
    caller = tmp_path / "caller.py"
    collision = caller if same_file else tmp_path / "collision.py"
    source = "from absent_external import actual as shadow\n\ndef caller():\n    shadow()\n"
    definition = "def shadow():\n    return 42\n\n"
    caller.write_text((definition if same_file else "") + source)
    if not same_file:
        collision.write_text(definition)
    paths = sorted(tmp_path.glob("*.py"))

    def check(graph):
        assert not any(source == "caller()" and target == "shadow()"
                       for source, target, _, _ in call_targets(graph))

    for _ in range(2):
        check(extract(paths, root=tmp_path, cache_root=tmp_path, parallel=False))
    for stage in ("initial", "removed", "restored"):
        if stage == "removed":
            if same_file:
                caller.write_text(source)
            else:
                collision.unlink()
        elif stage == "restored":
            collision.write_text(definition + (source if same_file else ""))
        assert _rebuild_code(tmp_path, changed_paths=None if stage == "initial" else [collision],
                             incremental=stage != "initial", no_cluster=True, acquire_lock=False)
        check(json.loads((tmp_path / "graphify-out/graph.json").read_text()))


def test_later_import_resolves_real_project_function(tmp_path):
    caller = tmp_path / "caller.py"
    helper = tmp_path / "helper.py"
    caller.write_text("def shadow(): pass\nfrom helper import actual as shadow\ndef caller(): shadow()\n")
    helper.write_text("def actual(): pass\n")
    graph = extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False)
    targets = call_targets(graph)
    assert any(src == "caller()" and dst == "actual()" and relation == "calls"
               for src, dst, _, relation in targets)
    assert not any(src == "caller()" and dst == "shadow()" for src, dst, _, _ in targets)


def test_later_definition_and_nested_definition_remain_callable(tmp_path):
    caller = tmp_path / "caller.py"
    caller.write_text("from absent_external import actual as shadow\n"
                      "def shadow(): pass\ndef caller(): shadow()\n")
    graph = extract([caller], root=tmp_path, cache_root=tmp_path, parallel=False)
    assert any(src == "caller()" and dst == "shadow()" for src, dst, _, _ in call_targets(graph))
    caller.write_text("def shadow(): pass\nfrom absent_external import actual as shadow\n"
                      "def caller():\n    def shadow(): pass\n    shadow()\n")
    graph = extract([caller], root=tmp_path, cache_root=tmp_path, parallel=False)
    assert any(src == "caller()" and dst == "shadow()" for src, dst, _, _ in call_targets(graph))

@pytest.mark.parametrize("source", [
    "def shadow(): pass\nfrom absent_external import actual as shadow\ndef caller(): submit(shadow)\n",
    "def shadow(): pass\nimport absent_external as shadow\ndef caller(): shadow()\n",
    "def shadow(): pass\nimport absent_external as shadow\ndef caller(): submit(shadow)\n",
    "def shadow(): pass\ntry:\n from absent_external import actual as shadow\nexcept ImportError: pass\ndef caller(): shadow()\n",
    "def caller():\n from absent_external import shadow\n shadow()\n",
])
def test_external_binding_never_targets_colliding_project_symbol(tmp_path, source):
    caller = tmp_path / "caller.py"
    other = tmp_path / "other.py"
    caller.write_text(source)
    other.write_text("def shadow(): pass\n")
    graph = extract([caller, other], root=tmp_path, cache_root=tmp_path, parallel=False)
    assert not any(src == "caller()" and dst == "shadow()"
                   for src, dst, _, _ in call_targets(graph))


def test_later_local_definition_does_not_also_call_imported_symbol(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("from helper import actual as shadow\ndef shadow(): pass\ndef caller(): shadow()\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == "caller()" and dst == "shadow()" for src, dst, _, _ in targets)
    assert not any(src == "caller()" and dst == "actual()" for src, dst, _, _ in targets)


def test_dynamic_rebinding_does_not_call_prior_import(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("from helper import actual as shadow\nshadow = obtain_dynamic_callable()\ndef caller(): shadow()\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == "caller()" and dst == "actual()" for src, dst, _, _ in targets)


def test_nested_import_does_not_rebind_enclosing_function_call(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("def shadow(): pass\ndef outer():\n def inner():\n  from helper import actual as shadow\n  shadow()\n shadow()\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == "outer()" and dst == "shadow()" for src, dst, _, _ in targets)
    assert not any(src == "outer()" and dst == "actual()" for src, dst, _, _ in targets)


def test_later_import_preserves_real_project_callback(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("def shadow(): pass\nfrom helper import actual as shadow\ndef caller(): submit(shadow)\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == "caller()" and dst == "actual()" and relation == "indirect_call"
               for src, dst, _, relation in targets)
    assert not any(src == "caller()" and dst == "shadow()" for src, dst, _, _ in targets)


def test_nested_and_closure_imports_keep_their_real_owner(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    helper.write_text("def actual(): pass\n")
    caller.write_text("def outer():\n from helper import actual as shadow\n def inner():\n  shadow()\n inner()\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == "inner()" and dst == "actual()" for src, dst, _, _ in targets)
    assert not any(src == "outer()" and dst == "actual()" for src, dst, _, _ in targets)
    caller.write_text("def outer():\n def inner():\n  from helper import actual as shadow\n  shadow()\n inner()\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == "inner()" and dst == "actual()" for src, dst, _, _ in targets)
    assert not any(src == "outer()" and dst == "actual()" for src, dst, _, _ in targets)


def test_nested_definition_shadows_outer_import(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    helper.write_text("def actual(): pass\n")
    caller.write_text("def outer():\n from helper import actual as shadow\n def inner():\n  def shadow(): pass\n  shadow()\n inner()\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == "inner()" and dst == "shadow()" for src, dst, _, _ in targets)
    assert not any(src == "inner()" and dst == "actual()" for src, dst, _, _ in targets)


def test_unreachable_module_import_keeps_local_function(tmp_path):
    caller = tmp_path / "caller.py"
    caller.write_text("def shadow(): pass\nif False:\n from absent_external import actual as shadow\ndef caller(): shadow()\n")
    targets = call_targets(extract([caller], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == "caller()" and dst == "shadow()" and relation == "calls"
               for src, dst, _, relation in targets)


def test_conditional_project_import_does_not_guess_either_binding(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("def shadow(): pass\nif flag:\n from helper import actual as shadow\ndef caller(): shadow()\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == "caller()" and dst in ("shadow()", "actual()") for src, dst, _, _ in targets)


def test_nested_dynamic_binding_does_not_resolve_outer_import(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    helper.write_text("def actual(): pass\n")
    caller.write_text("def outer():\n from helper import actual as shadow\n def inner():\n  shadow = obtain_dynamic_callable()\n  shadow()\n inner()\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == "inner()" and dst == "actual()" for src, dst, _, _ in targets)


def test_literal_true_import_resolves_project_target(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("def shadow(): pass\nif True:\n from helper import actual as shadow\ndef caller(): shadow()\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == "caller()" and dst == "actual()" and relation == "calls" for src, dst, _, relation in targets)
    assert not any(src == "caller()" and dst == "shadow()" for src, dst, _, _ in targets)


def test_nested_global_bypasses_outer_import(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    helper.write_text("def actual(): pass\n")
    caller.write_text("def shadow(): pass\ndef outer():\n from helper import actual as shadow\n def inner():\n  global shadow\n  shadow()\n inner()\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == "inner()" and dst == "shadow()" for src, dst, _, _ in targets)
    assert not any(src == "inner()" and dst == "actual()" for src, dst, _, _ in targets)


def test_nested_global_uses_module_import_not_outer_import(tmp_path):
    caller, first, second = tmp_path / "caller.py", tmp_path / "first.py", tmp_path / "second.py"
    first.write_text("def module_target(): pass\n")
    second.write_text("def outer_target(): pass\n")
    caller.write_text("from first import module_target as shadow\ndef outer():\n from second import outer_target as shadow\n def inner():\n  global shadow\n  shadow()\n inner()\n")
    targets = call_targets(extract([caller, first, second], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == "inner()" and dst == "module_target()" for src, dst, _, _ in targets)
    assert not any(src == "inner()" and dst == "outer_target()" for src, dst, _, _ in targets)


def test_local_dynamic_assignment_after_import_blocks_imported_target(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("def caller():\n from helper import actual as shadow\n shadow = obtain_dynamic_callable()\n shadow()\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == "caller()" and dst == "actual()" for src, dst, _, _ in targets)


def test_local_definition_after_import_replaces_imported_target(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("def caller():\n from helper import actual as shadow\n def shadow(): pass\n shadow()\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == "caller()" and dst == "shadow()" for src, dst, _, _ in targets)
    assert not any(src == "caller()" and dst == "actual()" for src, dst, _, _ in targets)


@pytest.mark.parametrize("rebinding", ["for shadow in [None]: pass", "(shadow := obtain_dynamic_callable())"])
def test_module_loop_or_walrus_rebinding_does_not_keep_import(tmp_path, rebinding):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("from helper import actual as shadow\n" + rebinding + "\ndef caller(): shadow()\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == "caller()" and dst == "actual()" for src, dst, _, _ in targets)


def test_unreachable_import_does_not_replace_prior_real_import(tmp_path):
    caller, first, second = tmp_path / "caller.py", tmp_path / "first.py", tmp_path / "second.py"
    first.write_text("def actual(): pass\n")
    second.write_text("def wrong(): pass\n")
    caller.write_text("from first import actual as shadow\nif False:\n from second import wrong as shadow\ndef caller(): shadow()\n")
    targets = call_targets(extract([caller, first, second], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == "caller()" and dst == "actual()" for src, dst, _, _ in targets)
    assert not any(src == "caller()" and dst == "wrong()" for src, dst, _, _ in targets)


def test_walrus_inside_assignment_invalidates_prior_import(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("from helper import actual as shadow\nflag = (shadow := obtain_dynamic_callable())\ndef caller(): shadow()\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == "caller()" and dst == "actual()" for src, dst, _, _ in targets)


def test_annotation_only_does_not_rebind_local_function(tmp_path):
    caller = tmp_path / "caller.py"
    caller.write_text("def shadow(): pass\nshadow: object\ndef caller(): shadow()\n")
    targets = call_targets(extract([caller], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == "caller()" and dst == "shadow()" for src, dst, _, _ in targets)


def test_nested_for_binding_never_uses_outer_import(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    helper.write_text("def actual(): pass\n")
    caller.write_text("def outer():\n from helper import actual as shadow\n def inner():\n  for shadow in []: pass\n  shadow()\n inner()\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == "inner()" and dst == "actual()" for src, dst, _, _ in targets)


@pytest.mark.parametrize("explicit_changes", [False, True])
def test_extractor_epoch_change_rebuilds_unchanged_incremental_graph(tmp_path, monkeypatch, explicit_changes):
    import graphify.cache as cache
    caller = tmp_path / "caller.py"
    caller.write_text("def shadow(): pass\nfrom absent_external import actual as shadow\ndef caller(): shadow()\n")
    other = tmp_path / "other.py"
    other.write_text("def unrelated(): pass\n")
    monkeypatch.setattr(cache, "_AST_CACHE_SCHEMA", 60)
    assert _rebuild_code(tmp_path, no_cluster=True, acquire_lock=False)
    graph_path = tmp_path / "graphify-out/graph.json"
    graph = json.loads(graph_path.read_text())
    nodes = {node["label"]: node["id"] for node in graph["nodes"]}
    graph["links"].append({"source": nodes["caller()"], "target": nodes["shadow()"],
                           "relation": "calls", "context": "call", "confidence": "EXTRACTED", "confidence_score": 1.0,
                           "source_file": "caller.py", "source_location": "L3", "weight": 1.0})
    graph_path.write_text(json.dumps(graph))
    monkeypatch.setattr(cache, "_AST_CACHE_SCHEMA", 61)
    if explicit_changes:
        other.write_text("def unrelated(): return 1\n")
    assert _rebuild_code(tmp_path, incremental=not explicit_changes,
                         changed_paths=[other] if explicit_changes else None,
                         no_cluster=True, acquire_lock=False)
    targets = call_targets(json.loads(graph_path.read_text()))
    assert not any(src == "caller()" and dst == "shadow()" for src, dst, _, _ in targets)


def test_later_unresolved_local_import_does_not_resolve_prior_import(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    helper.write_text("def actual(): pass\n")
    caller.write_text("def caller():\n from helper import actual as shadow\n from absent_external import missing as shadow\n shadow()\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == "caller()" and dst == "actual()" for src, dst, _, _ in targets)


def test_same_line_local_rebinding_invalidates_import(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    helper.write_text("def actual(): pass\n")
    caller.write_text("def caller():\n from helper import actual as shadow; shadow = obtain_dynamic_callable()\n shadow()\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == "caller()" and dst == "actual()" for src, dst, _, _ in targets)


def test_closure_reads_outer_import_even_if_declared_later_in_source(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    helper.write_text("def actual(): pass\n")
    caller.write_text("def shadow(): pass\ndef outer():\n def inner():\n  shadow()\n from helper import actual as shadow\n inner()\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == "inner()" and dst == "actual()" for src, dst, _, _ in targets)
    assert not any(src == "inner()" and dst == "shadow()" for src, dst, _, _ in targets)


def test_local_annotation_does_not_replace_prior_import(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    helper.write_text("def actual(): pass\n")
    caller.write_text("def caller():\n from helper import actual as shadow\n shadow: object\n shadow()\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == "caller()" and dst == "actual()" for src, dst, _, _ in targets)


def test_unreachable_local_import_does_not_prove_call(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    helper.write_text("def actual(): pass\n")
    caller.write_text("def caller():\n if False:\n  from helper import actual as shadow\n shadow()\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == "caller()" and dst == "actual()" for src, dst, _, _ in targets)


def test_plain_local_import_shadows_module_function_import(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    helper.write_text("def actual(): pass\n")
    caller.write_text("from helper import actual as shadow\ndef caller():\n import absent_external as shadow\n shadow()\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == "caller()" and dst == "actual()" for src, dst, _, _ in targets)


def test_closure_called_before_outer_import_does_not_guess_import(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    helper.write_text("def actual(): pass\n")
    caller.write_text("def outer():\n def inner(): shadow()\n inner()\n from helper import actual as shadow\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == "inner()" and dst == "actual()" for src, dst, _, _ in targets)


@pytest.mark.parametrize("condition,expected", [("True", True), ("False", False), ("flag", False)])
def test_local_conditional_import_only_resolves_certain_binding(tmp_path, condition, expected):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    helper.write_text("def actual(): pass\n")
    caller.write_text(f"def caller():\n if {condition}:\n  from helper import actual as shadow\n shadow()\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == "caller()" and dst == "actual()" for src, dst, _, _ in targets) is expected


def test_local_import_callback_does_not_point_to_module_twin(tmp_path):
    caller = tmp_path / "caller.py"
    caller.write_text("def shadow(): pass\ndef caller():\n from math import sqrt as shadow\n submit(shadow)\n")
    targets = call_targets(extract([caller], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == "caller()" and dst == "shadow()" for src, dst, _, _ in targets)


def test_same_line_module_external_import_replaces_project_import(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("from helper import actual as shadow; from math import sqrt as shadow\ndef caller(): shadow()\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == "caller()" and dst == "actual()" for src, dst, _, _ in targets)


def test_global_local_import_replaces_module_import(tmp_path):
    caller, first, second = tmp_path / "caller.py", tmp_path / "first.py", tmp_path / "second.py"
    caller.write_text("from first import actual as shadow\ndef caller():\n global shadow\n from second import other as shadow\n shadow()\n")
    first.write_text("def actual(): pass\n")
    second.write_text("def other(): pass\n")
    targets = call_targets(extract([caller, first, second], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == "caller()" and dst == "other()" for src, dst, _, _ in targets)
    assert not any(src == "caller()" and dst == "actual()" for src, dst, _, _ in targets)


def test_with_target_replaces_local_import(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("def caller():\n from helper import actual as shadow\n with acquire_callback() as shadow:\n  shadow()\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == "caller()" and dst == "actual()" for src, dst, _, _ in targets)


def test_returned_closure_captures_later_outer_import(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("def shadow(): pass\ndef outer():\n def inner(): return shadow()\n from helper import actual as shadow\n return inner\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == "inner()" and dst == "actual()" for src, dst, _, _ in targets)
    assert not any(src == "inner()" and dst == "shadow()" for src, dst, _, _ in targets)


def test_module_call_before_later_import_does_not_resolve_future_target(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("from absent_external import value as shadow\nshadow()\nfrom helper import actual as shadow\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(dst == "actual()" and source_file.endswith("helper.py") for _, dst, source_file, _ in targets)


def test_module_activation_before_import_retains_prior_local_binding(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("def shadow(): pass\ndef first(): shadow()\nfirst()\n"
                      "from helper import actual as shadow\ndef later(): shadow()\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == "first()" and dst == "shadow()" and rel == "calls" for src, dst, _, rel in targets)
    assert not any(src == "first()" and dst == "actual()" for src, dst, _, _ in targets)
    assert any(src == "later()" and dst == "actual()" and rel == "calls" for src, dst, _, rel in targets)


@pytest.mark.parametrize("separator", ["", "marker = 0\n"])
def test_module_activations_on_both_sides_of_import_retain_both_targets(tmp_path, separator):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("def shadow(): pass\ndef first(): shadow()\nfirst()\n"
                      "from helper import actual as shadow\n" + separator + "first()\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert {(src, dst, rel) for src, dst, _, rel in targets if src == "first()"} >= {
        ("first()", "shadow()", "calls"), ("first()", "actual()", "calls")}


def test_unknown_earlier_effect_does_not_prove_later_import_activation(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("def shadow():\n global first\n first = lambda: None\n"
                      "def first(): shadow()\nfirst()\n"
                      "from helper import actual as shadow\nfirst()\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == "first()" and dst == "shadow()" for src, dst, _, _ in targets)
    assert not any(src == "first()" and dst == "actual()" for src, dst, _, _ in targets)


def test_later_import_does_not_retarget_an_earlier_activation(tmp_path):
    caller, helper, other = tmp_path / "caller.py", tmp_path / "helper.py", tmp_path / "other.py"
    caller.write_text("def shadow(): pass\ndef first(): shadow()\nfirst()\n"
                      "from helper import actual as shadow\nfirst()\n"
                      "from other import alternate as shadow\n")
    helper.write_text("def actual(): pass\n")
    other.write_text("def alternate(): pass\n")
    targets = call_targets(extract([caller, helper, other], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert {(src, dst, rel) for src, dst, _, rel in targets if src == "first()"} == {
        ("first()", "shadow()", "calls"), ("first()", "actual()", "calls")}


def test_module_activation_targets_survive_incremental_rebuild(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("def shadow(): pass\ndef first(): shadow()\nfirst()\n"
                      "from helper import actual as shadow\nfirst()\n")
    helper.write_text("def actual(): pass\n")
    for changed in (None, [helper]):
        if changed:
            helper.write_text("def actual():\n return 1\n")
        assert _rebuild_code(tmp_path, changed_paths=changed, incremental=changed is not None,
                             no_cluster=True, acquire_lock=False)
        graph = json.loads((tmp_path / "graphify-out/graph.json").read_text())
        targets = call_targets(graph)
        assert {(src, dst, rel) for src, dst, _, rel in targets if src == "first()"} >= {
            ("first()", "shadow()", "calls"), ("first()", "actual()", "calls")}


def test_lambda_parameter_never_calls_same_named_module_import(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("from helper import actual as cb\ndef caller(): return lambda cb: cb()\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == "caller()" and dst == "actual()" for src, dst, _, _ in targets)


def test_returned_callback_observes_rebinding_after_definition(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("def outer():\n from helper import actual as cb\n def inner(): submit(cb)\n cb = obtain_dynamic_callable()\n return inner\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == "inner()" and dst == "actual()" for src, dst, _, _ in targets)


def test_assignment_rhs_uses_prior_import(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("def caller():\n from helper import actual as cb\n cb = cb()\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == "caller()" and dst == "actual()" and rel == "calls" for src, dst, _, rel in targets)


def test_deletion_invalidates_local_import(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("def caller():\n from helper import actual as cb\n del cb\n cb()\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == "caller()" and dst == "actual()" for src, dst, _, _ in targets)


def test_later_local_from_import_resolves_callback_after_plain_import(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("def caller():\n import math as cb\n from helper import actual as cb\n submit(cb)\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == "caller()" and dst == "actual()" and rel == "indirect_call" for src, dst, _, rel in targets)


def test_conditional_local_definition_does_not_override_import_with_guess(tmp_path):
    caller = tmp_path / "caller.py"
    caller.write_text("def caller(flag):\n from math import sqrt as shadow\n if flag:\n  def shadow(): pass\n shadow()\n")
    targets = call_targets(extract([caller], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == "caller()" and dst == "shadow()" for src, dst, _, _ in targets)


def test_unicode_normalized_lambda_parameter_shadows_import(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("from helper import actual as handler\ndef caller(): return lambda ℎandler: handler()\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == "caller()" and dst == "actual()" for src, dst, _, _ in targets)


def test_lambda_walrus_does_not_shadow_enclosing_import(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("def caller():\n from helper import actual as cb\n thunk = lambda: (cb := None)\n cb()\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == "caller()" and dst == "actual()" for src, dst, _, _ in targets)


def test_unreachable_local_import_preserves_previous_import(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("def caller():\n from helper import actual as cb\n if False:\n  from math import sqrt as cb\n cb()\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == "caller()" and dst == "actual()" for src, dst, _, _ in targets)


def test_nonlocal_mutation_invalidates_outer_import(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("def outer():\n from helper import actual as cb\n def reset():\n  nonlocal cb\n  cb = None\n reset()\n cb()\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == "outer()" and dst == "actual()" for src, dst, _, _ in targets)


def test_class_import_does_not_bind_unqualified_method_call(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("class C:\n from helper import actual as cb\n def caller(self): cb()\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src.lstrip(".") == "caller()" and dst == "actual()" for src, dst, _, _ in targets)


def test_callback_passed_after_outer_import_retains_captured_target(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("def outer():\n def inner(): return cb()\n from helper import actual as cb\n submit(inner)\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == "inner()" and dst == "actual()" for src, dst, _, _ in targets)


def test_unreachable_local_definition_preserves_prior_import(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("def caller():\n from helper import actual as shadow\n if False:\n  def shadow(): pass\n shadow()\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == "caller()" and dst == "actual()" for src, dst, _, _ in targets)


def test_method_of_nested_class_does_not_call_shadowed_module_import(tmp_path):
    caller, helper = tmp_path / "caller.py", tmp_path / "helper.py"
    caller.write_text("from helper import actual as cb\ndef outer():\n class K:\n  def m(self):\n   cb = obtain_dynamic_callable()\n   cb()\n")
    helper.write_text("def actual(): pass\n")
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src.lstrip(".") == "m()" and dst == "actual()" for src, dst, _, _ in targets)


@pytest.mark.parametrize(('source', 'owner', 'expected'), [
    ('def outer():\n from helper import actual as cb\n def inner():\n  nonlocal cb\n  cb = None\n submit(inner)\n cb()\n', 'outer()', False),
    ('def outer():\n from helper import actual as cb\n def reset():\n  nonlocal cb\n  cb = None\n run = lambda: reset()\n run()\n cb()\n', 'outer()', False),
    ('def outer():\n def inner(): return f()\n from helper import actual as f\n run = lambda: inner()\n run()\n', 'inner()', True),
    ('def outer():\n from helper import actual as cb\n [None for cb in []]\n cb()\n', 'outer()', True),
    ('from helper import actual as cb\ndel cb\ndef caller(): cb()\n', 'caller()', False),
    ('def outer():\n if False: pass\n elif False:\n  from helper import actual as cb\n cb()\n', 'outer()', False),
    ('def outer():\n callback = lambda: cb()\n from helper import actual as cb\n return callback\n', 'outer()', True),
    ('def outer():\n from helper import actual as cb\n def wrapper():\n  def reset():\n   nonlocal cb\n   cb = None\n  reset()\n cb()\n wrapper()\n', 'outer()', True),
])
def test_deferred_and_scope_binding_regressions(tmp_path, source, owner, expected):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text(source)
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == owner and dst == 'actual()' and relation == 'calls'
               for src, dst, _, relation in targets) is expected


@pytest.mark.parametrize(('condition', 'branch', 'expected'), [
    ('False', 'True', True),
    ('True', 'True', False),
    ('flag', 'True', False),
    ('False', 'False', False),
])
def test_elif_import_requires_reachable_branch(tmp_path, condition, branch, expected):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text(f'def caller():\n if {condition}: pass\n elif {branch}:\n  from helper import actual as cb\n cb()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == 'caller()' and dst == 'actual()' and relation == 'calls'
               for src, dst, _, relation in targets) is expected


@pytest.mark.parametrize('source', [
    'def outer():\n from helper import actual as cb\n run = lambda: cb()\n cb = None\n run()\n',
    'def outer():\n from helper import actual as cb\n run = lambda: cb()\n run()\n cb = None\n run()\n',
    'def outer():\n def inner(): return f()\n from helper import actual as f\n run = lambda: inner()\n',
])
def test_lambda_activation_does_not_guess_when_binding_is_unavailable(tmp_path, source):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text(source)
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(dst == 'actual()' and relation == 'calls' for _, dst, _, relation in targets)


@pytest.mark.parametrize('tail', [
    'if False: reset()\n cb()',
    'run = lambda: reset()\n if False: run()\n cb()',
    'run = lambda: reset()\n if False: return run\n cb()',
    'run = lambda: reset() if False else None\n run()\n cb()',
    'run = lambda: False and reset()\n run()\n cb()',
    'run = lambda: reset()\n def run(): pass\n run()\n cb()',
])
def test_unexecuted_nonlocal_mutation_preserves_import(tmp_path, tail):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('def outer():\n from helper import actual as cb\n'
                      ' def reset():\n  nonlocal cb\n  cb = None\n ' + tail + '\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == 'outer()' and dst == 'actual()' and rel == 'calls'
               for src, dst, _, rel in targets)


@pytest.mark.parametrize('reset', ['cb = None', 'from math import sqrt as cb'])
def test_nonlocal_rebinding_never_keeps_old_import(tmp_path, reset):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('def outer():\n from helper import actual as cb\n'
                      ' def reset():\n  nonlocal cb\n  ' + reset + '\n reset()\n cb()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'outer()' and dst == 'actual()' for src, dst, _, _ in targets)


def test_keyword_callback_may_mutate_captured_import(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('def outer():\n from helper import actual as cb\n'
                      ' def reset():\n  nonlocal cb\n  cb = None\n register(on_done=reset)\n cb()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'outer()' and dst == 'actual()' for src, dst, _, _ in targets)


def test_local_import_overrides_module_alias_for_direct_and_callback(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('import math as cb\ndef direct():\n from helper import actual as cb\n cb()\n'
                      'def indirect():\n from helper import actual as cb\n submit(cb)\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert {(src, dst, rel) for src, dst, _, rel in targets if dst == 'actual()'} == {
        ('direct()', 'actual()', 'calls'), ('indirect()', 'actual()', 'indirect_call')}


def test_escaped_lambda_does_not_guess_captured_binding(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('def outer():\n from helper import actual as cb\n submit(lambda: cb())\n cb = None\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'outer()' and dst == 'actual()' for src, dst, _, _ in targets)


def test_unicode_lambda_parameter_cannot_resolve_local_collision(tmp_path):
    caller = tmp_path / 'caller.py'
    caller.write_text('def handler(): pass\ndef caller(): return lambda ℎandler: handler()\n')
    targets = call_targets(extract([caller], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'caller()' and dst == 'handler()' for src, dst, _, _ in targets)


def test_reassigned_nested_function_does_not_mutate_capture(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('def outer():\n from helper import actual as cb\n'
                      ' def reset():\n  nonlocal cb\n  cb = None\n'
                      ' reset = lambda: None\n reset()\n cb()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == 'outer()' and dst == 'actual()' and rel == 'calls' for src, dst, _, rel in targets)


def test_import_dominates_call_within_conditional_branch(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('def caller(flag):\n if flag:\n  from helper import actual as cb\n  cb()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == 'caller()' and dst == 'actual()' and rel == 'calls' for src, dst, _, rel in targets)


@pytest.mark.parametrize('argument', ['run', '[run]', 'callback=run'])
def test_escaped_lambda_can_mutate_capture(tmp_path, argument):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('def register(fn): fn()\ndef outer():\n from helper import actual as cb\n'
                      ' def reset():\n  nonlocal cb\n  cb = None\n'
                      ' run = lambda: reset()\n register(' + argument + ')\n cb()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'outer()' and dst == 'actual()' for src, dst, _, _ in targets)


def test_dynamic_assignment_after_local_definition_does_not_call_definition(tmp_path):
    caller = tmp_path / 'caller.py'
    caller.write_text('def caller():\n from math import sqrt as cb\n'
                      ' def cb(): return 1\n cb = lambda: 0\n return cb()\n')
    targets = call_targets(extract([caller], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'caller()' and dst == 'cb()' for src, dst, _, _ in targets)


def test_destructuring_after_local_definition_does_not_call_definition(tmp_path):
    caller = tmp_path / 'caller.py'
    caller.write_text('def caller():\n from math import sqrt as cb\n'
                      ' def cb(): return 1\n cb, unused = (lambda: 0), None\n return cb()\n')
    targets = call_targets(extract([caller], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'caller()' and dst == 'cb()' for src, dst, _, _ in targets)


def test_conditional_walrus_invalidates_module_import(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('from helper import actual as shadow\nif flag:\n x = (shadow := obtain())\n'
                      'def caller(): shadow()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'caller()' and dst == 'actual()' for src, dst, _, _ in targets)


def test_closure_called_with_different_bindings_is_ambiguous(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('def outer():\n from helper import actual as cb\n'
                      ' def inner(): cb()\n inner()\n cb = obtain()\n inner()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'inner()' and dst == 'actual()' for src, dst, _, _ in targets)


def test_module_call_before_rebinding_preserves_proven_local_call(tmp_path):
    caller = tmp_path / 'caller.py'
    caller.write_text('def cb(): pass\ndef caller(): cb()\ncaller()\ncb = None\n')
    targets = call_targets(extract([caller], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == 'caller()' and dst == 'cb()' and rel == 'calls' for src, dst, _, rel in targets)


def test_module_call_after_rebinding_does_not_recover_old_definition(tmp_path):
    caller = tmp_path / 'caller.py'
    caller.write_text('def cb(): pass\ndef caller(): cb()\ncb = None\ncaller()\n')
    targets = call_targets(extract([caller], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'caller()' and dst == 'cb()' for src, dst, _, _ in targets)


@pytest.mark.parametrize('source', [
    'def caller():\n from math import sqrt as cb\n def cb(): pass\n del cb\n cb()\n',
    'def cb(): pass\ndef caller(): cb()\nunused = (cb := lambda: 0)\ncaller()\ncb = None\n',
    'def cb(): pass\ndef caller(): cb()\ncaller(1)\ncb = None\n',
    'def cb(): pass\ndef caller(): cb()\ncaller()\ncb = None\ndef caller(): cb()\n',
])
def test_module_order_proof_and_local_deletion_reject_false_edges(tmp_path, source):
    caller = tmp_path / 'caller.py'
    caller.write_text(source)
    targets = call_targets(extract([caller], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'caller()' and dst == 'cb()' for src, dst, _, _ in targets)


def test_module_order_proof_accepts_function_docstring(tmp_path):
    caller = tmp_path / 'caller.py'
    caller.write_text('def cb(): pass\ndef caller():\n """Startup."""\n cb()\ncaller()\ncb = None\n')
    targets = call_targets(extract([caller], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == 'caller()' and dst == 'cb()' and rel == 'calls' for src, dst, _, rel in targets)


def test_module_order_evidence_is_bound_to_exact_caller(tmp_path):
    caller = tmp_path / 'caller.py'
    caller.write_text('def cb(): pass\ndef _caller(): cb()\n_caller()\ncb = None\ndef caller(): cb()\n')
    targets = call_targets(extract([caller], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == '_caller()' and dst == 'cb()' and rel == 'calls' for src, dst, _, rel in targets)
    assert not any(src == 'caller()' and dst == 'cb()' for src, dst, _, _ in targets)


def test_same_import_in_both_branches_is_available_after_join(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('def caller(flag):\n if flag:\n  from helper import actual as cb\n'
                      ' else:\n  from helper import actual as cb\n cb()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == 'caller()' and dst == 'actual()' and rel == 'calls' for src, dst, _, rel in targets)


def test_returned_lambda_alias_uses_binding_at_escape(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('def outer():\n run = lambda: cb()\n saved = run\n'
                      ' from helper import actual as cb\n return saved\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == 'outer()' and dst == 'actual()' and rel == 'calls' for src, dst, _, rel in targets)


def test_returned_lambda_keeps_function_local_import_with_same_named_twin(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('def shadow(): pass\ndef first():\n from helper import actual as shadow\n'
                      ' return lambda: shadow()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == 'first()' and dst == 'actual()' and rel == 'calls' for src, dst, _, rel in targets)
    assert not any(src == 'first()' and dst == 'shadow()' for src, dst, _, _ in targets)


def test_different_branch_imports_do_not_create_certain_join(tmp_path):
    caller, helper, other = tmp_path / 'caller.py', tmp_path / 'helper.py', tmp_path / 'other.py'
    caller.write_text('def caller(flag):\n if flag:\n  from helper import actual as cb\n'
                      ' else:\n  from other import alternate as cb\n cb()\n')
    helper.write_text('def actual(): pass\n')
    other.write_text('def alternate(): pass\n')
    targets = call_targets(extract([caller, helper, other], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'caller()' and dst in ('actual()', 'alternate()') for src, dst, _, _ in targets)


def test_yielded_lambda_may_mutate_capture_before_generator_resumes(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('def outer():\n from helper import actual as cb\n'
                      ' def reset():\n  nonlocal cb\n  cb = None\n'
                      ' run = lambda: reset()\n yield run\n cb()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'outer()' and dst == 'actual()' for src, dst, _, _ in targets)


def test_yielding_call_result_does_not_escape_callable(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('def outer():\n from helper import actual as cb\n'
                      ' def inner(): return cb()\n yield inner()\n cb = None\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == 'inner()' and dst == 'actual()' and rel == 'calls' for src, dst, _, rel in targets)


def test_module_proof_does_not_apply_to_same_named_method(tmp_path):
    caller = tmp_path / 'caller.py'
    caller.write_text('def cb(): pass\ndef caller(): cb()\ncaller()\ncb = None\n'
                      'class C:\n def caller(self): cb()\n')
    targets = call_targets(extract([caller], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == 'caller()' and dst == 'cb()' for src, dst, _, _ in targets)
    assert not any(src == '.caller()' and dst == 'cb()' for src, dst, _, _ in targets)


def test_returned_lambda_alias_survives_deletion_of_original(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('def outer():\n run = lambda: cb()\n saved = run\n del run\n'
                      ' from helper import actual as cb\n return saved\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == 'outer()' and dst == 'actual()' and rel == 'calls' for src, dst, _, rel in targets)


def test_later_dynamic_binding_preserves_prior_import_activation(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('def shadow(): pass\ndef first(): shadow()\nfirst()\n'
                      'from helper import actual as shadow\nfirst()\nshadow = None\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == 'first()' and dst == 'shadow()' for src, dst, _, _ in targets)
    assert any(src == 'first()' and dst == 'actual()' for src, dst, _, _ in targets)


def test_later_import_activation_follows_package_reexport(tmp_path):
    caller = tmp_path / 'caller.py'
    package = tmp_path / 'pkg'
    package.mkdir()
    init, implementation = package / '__init__.py', package / 'impl.py'
    caller.write_text('def shadow(): pass\ndef first(): shadow()\nfirst()\n'
                      'from pkg import actual as shadow\nfirst()\n')
    init.write_text('from .impl import actual\n')
    implementation.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, init, implementation], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == 'first()' and dst == 'shadow()' for src, dst, _, _ in targets)
    assert any(src == 'first()' and dst == 'actual()' and file.endswith('impl.py')
               for src, dst, file, _ in targets)


def test_import_rebinding_caller_does_not_invent_later_activation(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('def shadow(): pass\ndef first(): shadow()\nfirst()\n'
                      'from helper import actual as shadow, replacement as first\nfirst()\n')
    helper.write_text('def actual(): pass\ndef replacement(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == 'first()' and dst == 'shadow()' for src, dst, _, _ in targets)
    assert not any(src == 'first()' and dst == 'actual()' for src, dst, _, _ in targets)


def test_function_local_relative_import_resolves_actual_target(tmp_path):
    package = tmp_path / 'pkg'
    package.mkdir()
    init, caller, helper = package / '__init__.py', package / 'caller.py', package / 'helper.py'
    init.write_text('')
    caller.write_text('def shadow(): pass\ndef caller():\n from .helper import actual as shadow\n shadow()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([init, caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == 'caller()' and dst == 'actual()' for src, dst, _, _ in targets)
    assert not any(src == 'caller()' and dst == 'shadow()' for src, dst, _, _ in targets)


def test_lambda_default_calls_validator_in_enclosing_scope(tmp_path):
    caller = tmp_path / 'caller.py'
    caller.write_text('def validator(): pass\ndef factory():\n return lambda value=validator(): value\n')
    targets = call_targets(extract([caller], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == 'factory()' and dst == 'validator()' and rel == 'calls' for src, dst, _, rel in targets)


def test_returned_lambda_local_import_follows_package_reexport(tmp_path):
    caller = tmp_path / 'caller.py'
    package = tmp_path / 'pkg'
    package.mkdir()
    init, implementation = package / '__init__.py', package / 'impl.py'
    caller.write_text('def shadow(): pass\ndef first():\n from pkg import actual as shadow\n return lambda: shadow()\n')
    init.write_text('from .impl import actual\n')
    implementation.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, init, implementation], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == 'first()' and dst == 'actual()' and file.endswith('impl.py')
               for src, dst, file, _ in targets)
    assert not any(src == 'first()' and dst == 'shadow()' for src, dst, _, _ in targets)


def test_repeated_safe_local_activations_preserve_later_import(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('def shadow(): pass\ndef first(): shadow()\nfirst()\nfirst()\n'
                      'from helper import actual as shadow\nfirst()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == 'first()' and dst == 'shadow()' for src, dst, _, _ in targets)
    assert any(src == 'first()' and dst == 'actual()' for src, dst, _, _ in targets)


def test_argument_effect_does_not_prove_later_import_activation(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('def shadow(value): pass\ndef rebind():\n global first\n first = lambda: None\n'
                      'def first(): shadow(rebind())\nfirst()\nfrom helper import actual as shadow\nfirst()\n')
    helper.write_text('def actual(value): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'first()' and dst == 'actual()' for src, dst, _, _ in targets)


def test_literal_arguments_preserve_later_import_activation(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('def shadow(value): pass\ndef first(): shadow(1)\nfirst()\n'
                      'from helper import actual as shadow\nfirst()\n')
    helper.write_text('def actual(value): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == 'first()' and dst == 'shadow()' for src, dst, _, _ in targets)
    assert any(src == 'first()' and dst == 'actual()' for src, dst, _, _ in targets)


def test_returned_lambda_import_alias_named_like_builtin(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('from helper import open as callback\ndef factory(): return lambda: callback()\n')
    helper.write_text('def open(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == 'factory()' and dst == 'open()' for src, dst, _, _ in targets)


def test_match_capture_does_not_keep_stale_module_import(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('from helper import actual as shadow\nmatch None:\n case shadow: pass\ndef caller(): shadow()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'caller()' and dst == 'actual()' for src, dst, _, _ in targets)


def test_unsupported_python_syntax_does_not_guess_prior_definition(tmp_path, monkeypatch):
    import ast
    real_parse = ast.parse

    def python_311_parse(source, *args, **kwargs):
        kwargs['feature_version'] = (3, 11)
        return real_parse(source, *args, **kwargs)

    monkeypatch.setattr(ast, 'parse', python_311_parse)
    caller = tmp_path / 'caller.py'
    caller.write_text('type Alias[T] = list[T]\ndef shadow(): pass\n'
                      'from absent_external import actual as shadow\ndef caller(): shadow()\n')
    targets = call_targets(extract([caller], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'caller()' and dst == 'shadow()' for src, dst, _, _ in targets)


def test_unsupported_python_syntax_preserves_unrelated_local_calls(tmp_path, monkeypatch):
    import ast
    real_parse = ast.parse

    def python_311_parse(source, *args, **kwargs):
        kwargs['feature_version'] = (3, 11)
        return real_parse(source, *args, **kwargs)

    monkeypatch.setattr(ast, 'parse', python_311_parse)
    caller = tmp_path / 'caller.py'
    caller.write_text('type Alias[T] = list[T]\nfrom absent_external import actual as shadow\n'
                      'def helper(): pass\ndef caller(): helper()\n')
    targets = call_targets(extract([caller], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == 'caller()' and dst == 'helper()' and rel == 'calls' for src, dst, _, rel in targets)


def test_exception_target_does_not_keep_stale_module_import(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('from helper import actual as shadow\ntry: pass\nexcept Exception as shadow: pass\n'
                      'def caller(): shadow()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'caller()' and dst == 'actual()' for src, dst, _, _ in targets)


def test_exception_group_target_does_not_keep_stale_module_import(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('from helper import actual as shadow\ntry:\n raise ExceptionGroup("x", [ValueError()])\n'
                      'except* ValueError as shadow:\n pass\ndef caller(): shadow()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'caller()' and dst == 'actual()' for src, dst, _, _ in targets)


def test_unsupported_python_syntax_blocks_local_external_import_collision(tmp_path, monkeypatch):
    import ast
    real_parse = ast.parse

    def python_311_parse(source, *args, **kwargs):
        kwargs['feature_version'] = (3, 11)
        return real_parse(source, *args, **kwargs)

    monkeypatch.setattr(ast, 'parse', python_311_parse)
    caller = tmp_path / 'caller.py'
    caller.write_text('type Alias = int\ndef shadow(): pass\ndef caller():\n'
                      ' from absent_external import shadow\n shadow()\n')
    targets = call_targets(extract([caller], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'caller()' and dst == 'shadow()' for src, dst, _, _ in targets)


def test_definition_default_rebinding_invalidates_module_import(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('from helper import actual as cb\ndef configure(value=(cb := None)): pass\ndef caller(): cb()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'caller()' and dst == 'actual()' for src, dst, _, _ in targets)


def test_unicode_normalized_module_import_shadows_local_definition(tmp_path):
    caller = tmp_path / 'caller.py'
    caller.write_text('def handler(): pass\nfrom math import sqrt as ℎandler\ndef caller(): return handler(4)\n')
    targets = call_targets(extract([caller], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'caller()' and dst == 'handler()' for src, dst, _, _ in targets)


def test_unicode_normalized_call_uses_explicit_import(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('from helper import actual as handler\ndef caller(): return ℎandler()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == 'caller()' and dst == 'actual()' and rel == 'calls' for src, dst, _, rel in targets)


def test_parameter_annotation_rebinding_invalidates_module_import(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('from helper import actual as cb\ndef configure(value: (cb := None)): pass\ndef caller(): cb()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'caller()' and dst == 'actual()' for src, dst, _, _ in targets)


def test_unicode_normalized_unaliased_import_never_binds_local_twin(tmp_path):
    caller = tmp_path / 'caller.py'
    caller.write_text('def handler(): pass\nfrom math import ℎandler\ndef caller(): ℎandler()\n')
    targets = call_targets(extract([caller], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'caller()' and dst == 'handler()' for src, dst, _, _ in targets)


def test_unsupported_syntax_unicode_import_does_not_bind_local_twin(tmp_path, monkeypatch):
    import ast
    real_parse = ast.parse

    def python_311_parse(source, *args, **kwargs):
        kwargs['feature_version'] = (3, 11)
        return real_parse(source, *args, **kwargs)

    monkeypatch.setattr(ast, 'parse', python_311_parse)
    caller = tmp_path / 'caller.py'
    caller.write_text('type Alias = int\ndef handler(): pass\nfrom math import sqrt as ℎandler\n'
                      'def caller(): handler(4)\n')
    targets = call_targets(extract([caller], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'caller()' and dst == 'handler()' for src, dst, _, _ in targets)


def test_deferred_default_lambda_does_not_invalidate_module_import(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('from helper import actual as cb\ndef configure(value=lambda: (cb := None)): pass\n'
                      'def caller(): cb()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == 'caller()' and dst == 'actual()' and rel == 'calls' for src, dst, _, rel in targets)


def test_lambda_default_rebinding_invalidates_module_import(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('from helper import actual as cb\nf = lambda value=(cb := None): value\ndef caller(): cb()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'caller()' and dst == 'actual()' for src, dst, _, _ in targets)


def test_unicode_normalized_plain_external_import_has_no_local_call_target(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('import absent_external as ℎandler\ndef caller(): return handler()\n')
    helper.write_text('def handler(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'caller()' and dst == 'handler()' for src, dst, _, _ in targets)


def test_unicode_normalized_call_to_plain_external_import_has_no_local_target(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('import absent_external as handler\ndef caller(): return ℎandler()\n')
    helper.write_text('def handler(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'caller()' and dst == 'handler()' for src, dst, _, _ in targets)


def test_unicode_normalized_local_external_import_has_no_local_call_target(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('def caller():\n from math import sqrt as ℎandler\n return handler(4)\n')
    helper.write_text('def handler(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'caller()' and dst == 'handler()' for src, dst, _, _ in targets)


def test_unicode_normalized_local_import_resolves_actual_target(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('def caller():\n from helper import actual as ℎandler\n return handler()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == 'caller()' and dst == 'actual()' and rel == 'calls' for src, dst, _, rel in targets)


def test_unicode_normalized_local_import_never_binds_same_file_twin(tmp_path):
    caller = tmp_path / 'caller.py'
    caller.write_text('def handler(): pass\ndef caller():\n from math import sqrt as ℎandler\n return handler(4)\n')
    targets = call_targets(extract([caller], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'caller()' and dst == 'handler()' for src, dst, _, _ in targets)


def test_deferred_generator_walrus_does_not_invalidate_module_import(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('from helper import actual as cb\ng = ((cb := None) for x in ())\ndef caller(): cb()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == 'caller()' and dst == 'actual()' and rel == 'calls' for src, dst, _, rel in targets)


def test_deferred_generator_lambda_default_preserves_module_import(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('from helper import actual as cb\ng = (lambda value=(cb := None): value for x in ())\n'
                      'def caller(): cb()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == 'caller()' and dst == 'actual()' and rel == 'calls' for src, dst, _, rel in targets)


def test_generator_default_walrus_is_deferred(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('from helper import actual as cb\ndef configure(value=((cb := None) for _ in ())): pass\n'
                      'def caller(): cb()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert any(src == 'caller()' and dst == 'actual()' and rel == 'calls' for src, dst, _, rel in targets)


def test_unicode_local_definition_shadows_module_import(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('from helper import actual as handler\ndef caller():\n def ℎandler(): pass\n handler()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'caller()' and dst == 'actual()' for src, dst, _, _ in targets)


def test_unicode_local_assignment_shadows_import(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('from helper import actual as handler\ndef caller():\n ℎandler = None\n handler()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'caller()' and dst == 'actual()' for src, dst, _, _ in targets)


def test_unicode_nonlocal_rebinding_invalidates_import(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('def outer():\n from helper import actual as handler\n def inner():\n'
                      '  nonlocal ℎandler\n  ℎandler = None\n  handler()\n inner()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'inner()' and dst == 'actual()' for src, dst, _, _ in targets)


def test_unicode_function_parameter_shadows_module_import(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('from helper import actual as handler\ndef caller(ℎandler):\n handler()\n')
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'caller()' and dst == 'actual()' for src, dst, _, _ in targets)


def test_unicode_call_parameter_does_not_bind_same_file_twin(tmp_path):
    caller = tmp_path / 'caller.py'
    caller.write_text('def handler(): pass\ndef caller(handler):\n ℎandler()\n')
    targets = call_targets(extract([caller], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'caller()' and dst == 'handler()' for src, dst, _, _ in targets)


@pytest.mark.parametrize('container', ['[inner]', '(inner,)', "{'callback': inner}"])
@pytest.mark.parametrize('rebind', [False, True])
def test_container_escape_tracks_closure_and_later_rebinding(tmp_path, container, rebind):
    from graphify.extractors.resolution import _collect_python_facts_for_path

    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    source = ('def outer():\n from helper import actual as cb\n def inner(): cb()\n'
              f' handlers = {container}\n' + (' cb = None\n' if rebind else '')
              + ' return handlers\n')
    caller.write_text(source)
    helper.write_text('def actual(): pass\n')
    facts, _ = _collect_python_facts_for_path(caller, tmp_path, set())
    escape_offset = source.encode().index(b'inner', source.encode().index(b'handlers ='))
    assert any(path == caller.resolve() and escape_offset in offsets
               and facts.python_scope_parents.get((path, child)) == parent
               for (path, parent, child), offsets in facts.python_scope_escapes.items())

    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    actual = {(src, dst, relation) for src, dst, _, relation in targets
              if src == 'inner()' and dst == 'actual()'}
    assert actual == (set() if rebind else {('inner()', 'actual()', 'calls')})


def test_for_iterable_call_precedes_loop_target_rebinding(tmp_path):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    caller.write_text('def caller():\n from helper import actual as cb\n'
                      ' for cb in cb():\n  pass\n cb()\n')
    helper.write_text('def actual(): return []\n')
    graph = extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False)
    nodes = {node['id']: node for node in graph['nodes']}
    edges = [edge for edge in graph.get('edges', graph.get('links', []))
             if edge['relation'] == 'calls' and nodes[edge['source']]['label'] == 'caller()'
             and nodes[edge['target']]['label'] == 'actual()']
    assert len(edges) == 1
    assert edges[0]['source_location'] == 'L3'


@pytest.mark.parametrize('call_site', ['body', 'after'])
def test_for_target_hides_import_in_body_and_after_loop(tmp_path, call_site):
    caller, helper = tmp_path / 'caller.py', tmp_path / 'helper.py'
    loop = (' for cb in [None]:\n  cb()\n' if call_site == 'body'
            else ' for cb in [None]:\n  pass\n cb()\n')
    caller.write_text('def caller():\n from helper import actual as cb\n' + loop)
    helper.write_text('def actual(): pass\n')
    targets = call_targets(extract([caller, helper], root=tmp_path, cache_root=tmp_path, parallel=False))
    assert not any(src == 'caller()' and dst == 'actual()' for src, dst, _, _ in targets)
