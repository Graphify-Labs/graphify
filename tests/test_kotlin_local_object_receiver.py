from itertools import permutations

import pytest

from graphify.extract import extract


def _icon_calls(tmp_path, code):
    path = tmp_path / "Icons.kt"
    path.write_text(code, encoding="utf-8")
    result = extract([path], root=tmp_path, cache_root=tmp_path, parallel=False)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    owners = {e["target"]: labels[e["source"]] for e in result["edges"] if e["relation"] == "method"}
    return {(labels[e["source"]], owners.get(e["target"])) for e in result["edges"]
            if e["relation"] == "calls" and labels[e["target"]] in {".icon()", "icon()"}}


@pytest.mark.parametrize("order", list(permutations(["class Theme", "class Alt", "object Fallback"])))
def test_object_receiver_is_independent_of_declaration_order(tmp_path, order):
    types = "".join(f"{decl} {{\n    fun icon() = 1\n}}\n" for decl in order)
    code = types + """class Panel {
    fun defaultIcon() = Fallback.icon()
    fun parameter(Fallback: Theme) = Fallback.icon()
    fun local() {
        val Fallback: Alt = Alt()
        Fallback.icon()
    }
}
"""
    assert _icon_calls(tmp_path, code) == {
        (".defaultIcon()", "Fallback"), (".parameter()", "Theme"), (".local()", "Alt"),
    }


def test_local_object_does_not_claim_an_untyped_shadow(tmp_path):
    code = """object Fallback {
    fun icon() = 1
}
fun render(items: List<External>) = items.map { Fallback -> Fallback.icon() }
"""
    assert _icon_calls(tmp_path, code) == set()


@pytest.mark.parametrize(("declarations", "owner"), [
    ("interface Theme {\n    fun icon() = 1\n}\nobject Fallback : Theme {}", "Theme"),
    ("object Fallback : Base()\nopen class Base : Theme()\nopen class Theme {\n    fun icon() = 1\n}", "Theme"),
    ("object Fallback {}\nfun Fallback.icon() = 1", None),
])
def test_local_object_keeps_inherited_and_extension_calls(tmp_path, declarations, owner):
    code = declarations + "\nfun render() = Fallback.icon()\n"
    assert _icon_calls(tmp_path, code) == {("render()", owner)}


def test_extension_for_another_type_does_not_match(tmp_path):
    code = """object Fallback {}
class Theme
fun Theme.icon() = 1
fun render() = Fallback.icon()
"""
    assert _icon_calls(tmp_path, code) == set()


def test_missing_member_does_not_fall_back_to_another_owner(tmp_path):
    code = """object Fallback {}
class Theme {
    fun icon() = 1
}
fun render() = Fallback.icon()
"""
    assert _icon_calls(tmp_path, code) == set()
