"""A qualified creation expression names its own type, regardless of declaration order (#6248)."""

import json
from itertools import permutations

import pytest

from graphify.extract import extract


def _calls(root, sources):
    paths = []
    for name, text in sources.items():
        path = root / name
        path.write_text(text, encoding="utf-8")
        paths.append(path)
    result = extract(paths, root=root, cache_root=root, parallel=False)
    nodes = {n["id"]: n for n in result["nodes"]}
    return [
        (nodes[e["target"]], e)
        for e in result["edges"]
        if e["relation"] == "calls" and nodes[e["source"]]["label"] == ".create()"
    ]


@pytest.mark.parametrize("order", list(permutations(("Host", "Example", "Other"))))
@pytest.mark.parametrize("dot", [".", "\n.", ".\n", ". ", "./* nested */"])
def test_qualified_creation_keeps_the_declaring_type(tmp_path, order, dot):
    declarations = {
        "Host": "class Host { static class Base { Base() {} } }",
        "Other": "class Other { static class Base { Base() {} } }",
        "Example": f"class Example {{ Host.Base create() {{ return new Host{dot}Base(); }} }}",
    }
    source = "\n".join(declarations[name] for name in order)
    (target, edge), = _calls(tmp_path, {"Example.java": source})
    assert target["metadata"]["kind"] == "constructor"
    host_line = source[:source.index("class Host")].count("\n") + 1
    assert target["source_location"] == f"L{host_line}"
    assert edge["source_location"] == f"L{order.index('Example') + 1}"
    assert edge["confidence"] == "EXTRACTED"


def test_missing_owner_cannot_borrow_a_constructor(tmp_path):
    source = """
class Other { static class Base { Base() {} } }
class Example { Object create() { return new Missing.Base(); } }
"""
    assert _calls(tmp_path, {"Example.java": source}) == []


def test_no_explicit_constructor_targets_the_class_even_with_a_same_named_method(tmp_path):
    source = """
class Host { static class Base { void Base() {} } }
class Example { Object create() { return new Host.Base(); } }
"""
    (target, _), = _calls(tmp_path, {"Example.java": source})
    assert target["metadata"]["type_path"] == "Host.Base"


@pytest.mark.parametrize("import_line, owner", [("import pkg.Host;", "Host"), ("", "pkg.Host")])
def test_qualified_creation_respects_package_and_type_arguments(tmp_path, import_line, owner):
    sources = {
        "Host.java": "package pkg; public class Host { public static class Base<T> { public Base() {} } }",
        "Example.java": f"""{import_line}
class Other {{ static class Base {{ Base() {{}} }} }}
class Example {{ Object create() {{ return new {owner}.Base<String>(); }} }}
""",
    }
    (target, _), = _calls(tmp_path, sources)
    assert target["source_file"] == "Host.java"
    assert target["metadata"]["kind"] == "constructor"


def test_implicit_constructor_survives_a_return_type_reference(tmp_path):
    source = """
class Host { static class Base {} }
class Example {
    Host.Base create() {
        new Host.Base();
        return new Host.Base();
    }
}
"""
    (target, edge), = _calls(tmp_path, {"Example.java": source})
    assert target["metadata"]["type_path"] == "Host.Base"
    assert edge["source_location"] == "L5"


def test_ambiguous_owner_stays_unresolved(tmp_path):
    sources = {
        "First.java": "package pkg; class Host { static class Base { Base() {} } }",
        "Second.java": "package pkg; class Host { static class Base { Base() {} } }",
        "Example.java": "class Example { Object create() { return new pkg.Host.Base(); } }",
    }
    assert _calls(tmp_path, sources) == []


def test_unchanged_caller_follows_constructor_added_or_removed(tmp_path):
    from graphify.watch import _rebuild_code

    def target(root):
        graph = json.loads((root / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
        call, = [e for e in graph.get("links", graph.get("edges", [])) if e["relation"] == "calls"]
        return call["target"]

    inc, full = tmp_path / "inc", tmp_path / "full"
    for root in (inc, full):
        root.mkdir()
        (root / "Example.java").write_text("class Example { Object create() { return new Host.Base(); } }")
    for i, ctor in enumerate(("Base() {}", "", "Base() {}")):
        for root in (inc, full):
            (root / "Host.java").write_text(f"class Host {{ static class Base {{ {ctor} }} }}")
        changed = [inc / "Host.java"] if i else None
        assert _rebuild_code(inc, changed_paths=changed, no_cluster=True, acquire_lock=False, force=not i)
        assert _rebuild_code(full, no_cluster=True, acquire_lock=False, force=True)
        assert target(inc) == target(full)
