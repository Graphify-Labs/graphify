import pytest

from graphify.extract import extract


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
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    calls = [e for e in result["edges"] if e["relation"] == "calls"]
    assert any(labels[e["source"]] == ".value()" and labels[e["target"]] == ".active()" for e in calls)
    assert not any(e["source"] == e["target"] for e in calls)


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
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    recursive = {labels[e["source"]] for e in result["edges"]
                 if e["relation"] == "calls" and e["source"] == e["target"]}
    assert recursive == {".countdown()", ".explicit()", ".retry()", ".again()", ".wrapped()"}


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
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    calls = [e for e in result["edges"] if e["relation"] == "calls"]
    assert any(labels[e["source"]] == ".value()" and labels[e["target"]] == ".current()" for e in calls)
    assert not any(e["source"] == e["target"] for e in calls)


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
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    calls = [e for e in result["edges"] if e["relation"] == "calls"]
    assert any(labels[e["source"]] == ".value()" and labels[e["target"]] == ".current()" for e in calls)
    assert not any(e["source"] == e["target"] for e in calls)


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
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    value = next(nid for nid, label in labels.items() if label == ".value()")
    targets = {e["target"] for e in result["edges"] if e["relation"] == "calls" and e["source"] == value}
    assert any(labels[target] == ".active()" for target in targets)
    assert value in targets


@pytest.mark.parametrize(("declarations", "parameter"), [
    ("fun active(): Provider = Provider()", ""),
    ("fun active(): Provider = Provider()\n    fun active(n: Int): Router = Router()", ""),
    ("fun active(): Router = Router()", "Registry: Other"),
])
def test_qualified_factory_needs_an_unambiguous_return_type(tmp_path, declarations, parameter):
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
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    calls = [e for e in result["edges"] if e["relation"] == "calls"]
    assert any(labels[e["source"]] == ".value()" and labels[e["target"]] == ".active()" for e in calls)
    assert not any(e["source"] == e["target"] for e in calls)
