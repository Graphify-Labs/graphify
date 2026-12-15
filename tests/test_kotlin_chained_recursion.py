from graphify.extract import extract


def test_delegation_through_call_result_is_not_recursion(tmp_path):
    provider = tmp_path / "Provider.kt"
    provider.write_text("""package demo
class Provider {
    fun value(): Int = 1
}
""")
    router = tmp_path / "Router.kt"
    router.write_text("""package demo
class Router {
    private fun active(): Provider = Provider()
    fun value(): Int = active().value()
    fun countdown(n: Int): Int = if (n <= 0) 0 else countdown(n - 1)
    fun explicit(n: Int): Int = if (n <= 0) 0 else this.explicit(n - 1)
    fun unknown(): Int = external().unknown()
    fun current(): Router = this
    fun retry(n: Int): Int = if (n <= 0) 0 else current().retry(n - 1)
    fun again(n: Int): Int = if (n <= 0) 0 else this.current().again(n - 1)
}
""")
    result = extract([provider, router], cache_root=tmp_path, parallel=False)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    calls = [e for e in result["edges"] if e["relation"] == "calls"]
    assert any(labels[e["source"]] == ".value()" and labels[e["target"]] == ".active()" for e in calls)
    recursive = {labels[e["source"]] for e in calls if e["source"] == e["target"]}
    assert recursive == {".countdown()", ".explicit()", ".retry()", ".again()"}
