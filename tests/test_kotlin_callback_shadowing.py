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


def test_callback_with_a_top_level_class_input_must_accept_the_argument(tmp_path):
    calls = _calls(tmp_path, """class Widget
typealias Title = String
class Dispatch {
    fun render(text: String): Int = text.length
    fun literal(render: (Widget) -> Int) = render("hello")
    fun variable(text: String, render: (Widget) -> Int) = render(text)
    fun same(item: Widget, render: (Widget) -> Int) = render(item)
    fun compatible(render: (CharSequence) -> Int) = render("hello")
    fun alias(render: (Title) -> Int) = render("hello")
    fun broad(render: (Any) -> Int) = render("hello")
}
""")
    assert calls == {(".literal()", ".render()", "L5"), (".variable()", ".render()", "L6")}


def test_callback_checks_the_type_behind_a_same_file_alias(tmp_path):
    calls = _calls(tmp_path, """class Dispatch {
    fun render(n: Int) = n
    fun literal(render: (Title) -> Int) = render(1)
    fun variable(n: Int, render: (text: Heading) -> Int) = render(n)
    fun compatible(render: (Heading) -> Int) = render("ok")
    fun broad(render: (Amount) -> Int) = render(1)
    fun both(n: Count, render: (Title) -> Int) = render(n)
    fun value(n: Count, render: (String) -> Int) = render(n)
    fun match(n: Count, render: (Int) -> Int) = render(n)
    fun foreign(n: other.Count, render: (String) -> Int) = render(n)
}
typealias Heading = Title
typealias Title = String
typealias Amount = Number
typealias Count = Int
""")
    assert calls == {
        (".literal()", ".render()", "L3"), (".variable()", ".render()", "L4"),
        (".both()", ".render()", "L7"), (".value()", ".render()", "L8"),
    }


def test_callback_does_not_guess_at_qualified_or_cyclic_aliases(tmp_path):
    calls = _calls(tmp_path, """typealias Title = String
typealias First = Second
typealias Second = First
class Dispatch {
    fun render(n: Int) = n
    fun qualified(render: (other.Title) -> Int) = render(1)
    fun cyclic(render: (First) -> Int) = render(1)
}
""")
    assert calls == set()
