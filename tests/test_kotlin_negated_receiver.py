from graphify.extract import extract


def test_negated_object_call_keeps_imported_receiver(tmp_path):
    rule = tmp_path / "Rule.kt"
    rule.write_text("""package support
object Rule {
    fun ready(): Boolean = true
}
""")
    use = tmp_path / "Use.kt"
    use.write_text("""package ui
import support.Rule
class Entry {
    fun positive() = Rule.ready()
    fun negative() = !Rule.ready()
    fun grouped() = !(Rule.ready())
}
""")
    other = tmp_path / "Other.kt"
    other.write_text("""package other
object Rule {
    fun ready(): Boolean = false
}
""")
    result = extract([other, rule, use], cache_root=tmp_path, parallel=False)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    callers = {(labels[e["source"]], e["source_location"]) for e in result["edges"]
               if e["relation"] == "calls" and labels[e["target"]] == ".ready()"}
    assert callers == {(".positive()", "L4"), (".negative()", "L5"), (".grouped()", "L6")}
    targets = {e["target"] for e in result["edges"] if e["relation"] == "calls"}
    assert {n["source_file"] for n in result["nodes"] if n["id"] in targets} == {"Rule.kt"}


def test_negated_typed_receiver_and_grouped_operand(tmp_path):
    rule = tmp_path / "Rule.kt"
    rule.write_text("""package support
class Rule {
    fun ready(): Boolean = true
}
""")
    use = tmp_path / "Use.kt"
    use.write_text("""package support
fun check(rule: Rule) = !rule.ready()
fun grouped(rule: Boolean) = (!rule).ready()
fun safe(rule: Rule?) = rule?.ready()
""")
    result = extract([rule, use], cache_root=tmp_path, parallel=False)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    calls = {e["source_location"] for e in result["edges"]
             if e["relation"] == "calls" and labels[e["target"]] == ".ready()"}
    assert calls == {"L2", "L4"}
