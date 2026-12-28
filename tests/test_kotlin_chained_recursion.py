import pytest

from graphify.extract import extract


def _method_calls(result):
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    methods = {e["target"]: labels[e["source"]] + labels[e["target"]]
               for e in result["edges"] if e["relation"] == "method"}
    return {(methods[e["source"]], methods[e["target"]]) for e in result["edges"]
            if e["relation"] == "calls" and e["source"] in methods and e["target"] in methods}


@pytest.mark.parametrize("receiver", ["active()", "(active())", "active()!!", "((active())!!)", "this.active()!!"])
def test_foreign_call_result_does_not_prove_recursion(tmp_path, receiver):
    provider = tmp_path / "Provider.kt"
    provider.write_text("""package demo
class Provider {
    fun value(): Int = 1
}
""")
    router = tmp_path / "Router.kt"
    router.write_text(f"""package demo
class Router {{
    private fun active(): Provider = Provider()
    fun value(): Int = {receiver}.value()
    fun unknown(): Int = external().unknown()
}}
""")
    result = extract([provider, router], cache_root=tmp_path, parallel=False)
    assert _method_calls(result) == {("Router.value()", "Router.active()")}


@pytest.mark.parametrize("factory", [
    "current(): Router = this",
    "current() = this",
    "current() = (this)",
    "current() = this@Router",
    "current() = ((/* owner */ this@Router))",
])
@pytest.mark.parametrize("extra", ["", "class Other {\n    fun current() = this\n}\n"])
def test_recursion_through_the_current_instance_is_preserved(tmp_path, factory, extra):
    router = tmp_path / "Router.kt"
    router.write_text(f"""package demo
class Router {{
    fun countdown(n: Int): Int = if (n <= 0) 0 else countdown(n - 1)
    fun explicit(n: Int): Int = if (n <= 0) 0 else this.explicit(n - 1)
    fun {factory}
    fun retry(n: Int): Int = if (n <= 0) 0 else current().retry(n - 1)
    fun again(n: Int): Int = if (n <= 0) 0 else this.current().again(n - 1)
    fun wrapped(n: Int): Int = if (n <= 0) 0 else (current()!!).wrapped(n - 1)
}}
{extra}""")
    result = extract([router], cache_root=tmp_path, parallel=False)
    calls = _method_calls(result)
    recursive = {src for src, dst in calls if src == dst}
    assert recursive == {
        "Router.countdown()", "Router.explicit()", "Router.retry()", "Router.again()", "Router.wrapped()",
    }
    assert ("Router.retry()", "Router.current()") in calls
    assert ("Router.again()", "Router.current()") in calls
    assert ("Router.wrapped()", "Router.current()") in calls


@pytest.mark.parametrize("factory", ["current() = (this@Outer)", "Outer.current() = (this)"])
def test_other_receivers_do_not_prove_recursion(tmp_path, factory):
    provider = tmp_path / "Provider.kt"
    provider.write_text("package demo\nopen class Provider {\n    fun value(): Int = 1\n}\n")
    router = tmp_path / "Router.kt"
    router.write_text(f"""package demo
class Outer : Provider() {{
    inner class Router {{
        fun {factory}
        fun value(): Int = current().value()
    }}
}}
""")
    result = extract([provider, router], cache_root=tmp_path, parallel=False)
    assert _method_calls(result) == {("Router.value()", "Router.current()")}


@pytest.mark.parametrize("receiver", ["value(index())", "this.value(index())", "(value(index()))"])
def test_delegating_to_an_overloaded_factory_is_not_recursion(tmp_path, receiver):
    provider = tmp_path / "Provider.kt"
    provider.write_text("package demo\nclass Provider {\n    fun value(): Int = 1\n}\n")
    router = tmp_path / "Router.kt"
    router.write_text(f"""package demo
class Router {{
    fun value(): Int = {receiver}.value()
    fun value(n: Int): Provider = Provider()
    fun index(): Int = 0
}}
""")
    result = extract([provider, router], cache_root=tmp_path, parallel=False)
    # value(Int) shares the caller's ID (#6117). Keep calls in the argument, but no self-call.
    assert _method_calls(result) == {("Router.value()", "Router.index()")}


def test_overloaded_factory_does_not_prove_recursion(tmp_path):
    provider = tmp_path / "Provider.kt"
    provider.write_text("package demo\nclass Provider {\n    fun value(): Int = 1\n}\n")
    router = tmp_path / "Router.kt"
    router.write_text("""package demo
class Router {
    fun current(): Provider = Provider()
    fun current(index: Int): Router = this
    fun value(): Int = current().value()
}
""")
    result = extract([provider, router], cache_root=tmp_path, parallel=False)
    assert not _method_calls(result)


@pytest.mark.parametrize(("owner", "factory", "receiver"), [
    ("object Router", "object Registry {\n    fun active(): Router = Router\n}", "Registry"),
    ("class Router", """class Registry {
    companion object {
        fun active(): Router = Router()
    }
}""", "Registry"),
    ("class Router", "class Registry {\n    fun active(): Router = Router()\n}", "registry"),
])
def test_qualified_factory_preserves_same_method_calls(tmp_path, owner, factory, receiver):
    router = tmp_path / "Router.kt"
    router.write_text(f"""package demo
{owner} {{
    fun value(n: Int, registry: Registry): Int =
        if (n <= 0) 0 else {receiver}.active().value(n - 1, registry)
}}
{factory}
""")
    result = extract([router], cache_root=tmp_path, parallel=False)
    assert _method_calls(result) == {
        ("Router.value()", "Registry.active()"),
        ("Router.value()", "Router.value()"),
    }


@pytest.mark.parametrize(("declarations", "parameter", "owner"), [
    ("fun active(): Provider = Provider()", "", "Registry"),
    ("fun active(): Provider = Provider()\n    fun active(n: Int): Router = Router()", "", None),
    ("fun active(): Router = Router()", "Registry: Other", "Other"),
])
def test_qualified_factory_needs_an_unambiguous_return_type(tmp_path, declarations, parameter, owner):
    provider = tmp_path / "Provider.kt"
    provider.write_text("package demo\nclass Provider {\n    fun value(): Int = 1\n}\n")
    router = tmp_path / "Router.kt"
    router.write_text(f"""package demo
class Router {{
    fun active(): Router = this
    fun value({parameter}): Int = Registry.active().value()
}}
object Registry {{
    {declarations}
}}
class Other {{
    fun active(): Provider = Provider()
}}
""")
    result = extract([provider, router], cache_root=tmp_path, parallel=False)
    expected = {("Router.value()", f"{owner}.active()")} if owner else set()
    assert _method_calls(result) == expected


@pytest.mark.parametrize(("target", "owner"), [
    ("Router", "Router"),
    ("Next", "Router"),
    ("Router?", "Router"),
    ("Router<Int>", "Router<T>"),
])
def test_local_alias_preserves_recursion_and_return_reference(tmp_path, target, owner):
    router = tmp_path / "Router.kt"
    expression = "Router<Int>()" if owner == "Router<T>" else "this"
    receiver = "current()!!" if target.endswith("?") else "current()"
    next_alias = "typealias Next = Router" if target == "Next" else ""
    router.write_text(f"""package demo
typealias Local = {target}
class {owner} {{
    fun current(): Local = {expression}
    fun retry(n: Int): Int = if (n <= 0) 0 else {receiver}.retry(n - 1)
}}
{next_alias}
""")
    result = extract([router], cache_root=tmp_path, parallel=False)
    assert _method_calls(result) == {
        ("Router.retry()", "Router.current()"),
        ("Router.retry()", "Router.retry()"),
    }
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    assert any(e.get("context") == "return_type" and labels[e["target"]] == "Local" for e in result["edges"])


@pytest.mark.parametrize(("target", "recursive"), [
    ("Router", True),
    ("other.Router", False),
    ("Local", False),
])
def test_qualified_factory_returning_an_alias(tmp_path, target, recursive):
    router = tmp_path / "Router.kt"
    expression = "Router" if recursive else "TODO()"
    router.write_text(f"""package demo
object Router {{
    fun value(): Int = Registry.active().value()
}}
object Registry {{
    fun active(): Local = {expression}
}}
typealias Local = {target}
""")
    result = extract([router], cache_root=tmp_path, parallel=False)
    calls = _method_calls(result)
    assert ("Router.value()", "Registry.active()") in calls
    assert (("Router.value()", "Router.value()") in calls) == recursive
