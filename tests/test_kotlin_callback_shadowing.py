from graphify.extract import extract


def _calls(tmp_path, code):
    path = tmp_path / "Dispatch.kt"
    path.write_text(code, encoding="utf-8")
    graph = extract([path], root=tmp_path, cache_root=tmp_path, parallel=False)
    names = {n["id"]: n["label"] for n in graph["nodes"]}
    return {(names[e["source"]], names[e["target"]], e["source_location"])
            for e in graph["edges"] if e["relation"] == "calls"}


def test_callback_does_not_steal_the_member_call_site(tmp_path):
    calls = _calls(tmp_path, """class Dispatch {
    fun render(n: Int) = n > 0
    fun test(n: Int, render: (Int) -> Boolean): Boolean {
        if (!render(n)) return false
        return this.render(n)
    }
    fun direct(n: Int) = render(n)
    fun callback(n: Int, render: (Int) -> Boolean) = render(n)
}
""")
    assert calls == {(".test()", ".render()", "L5"), (".direct()", ".render()", "L7")}


def test_callback_capture_in_a_lambda_and_nested_argument_calls(tmp_path):
    calls = _calls(tmp_path, """class Dispatch {
    fun render(n: Int) = n + 1
    fun value() = 1
    fun apply(render: (Int) -> Int) = run { render(value()) }
}
""")
    assert calls == {(".apply()", ".value()", "L4")}


def test_callback_parameter_must_be_applicable(tmp_path):
    calls = _calls(tmp_path, """class Dispatch {
    fun render(n: Int) = n + 1
    fun arity(render: () -> Int) = render(1)
    fun literal(render: (String) -> Int) = render(1)
    fun named(render: (Int) -> Int) = render(n = 1)
    fun variable(n: Int, render: (String) -> Int) = render(n)
    fun value(render: Int) = render(1)
}
""")
    assert {caller for caller, target, _ in calls if target == ".render()"} == {
        ".arity()", ".literal()", ".named()", ".variable()", ".value()",
    }


def test_zero_argument_callback_and_local_function_parameter(tmp_path):
    calls = _calls(tmp_path, """class Dispatch {
    fun render() = 1
    fun outer(render: () -> Int) = render()
    fun run() {
        fun local(render: () -> Int) = render()
        this.render()
    }
}
""")
    assert calls == {(".run()", ".render()", "L6")}
