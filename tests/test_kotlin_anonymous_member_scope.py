import pytest

from graphify.extract import extract


@pytest.mark.parametrize("arg", ["", "host"])
@pytest.mark.parametrize("same_file", [False, True])
def test_call_on_new_instance_cannot_bind_to_anonymous_sibling(tmp_path, arg, same_file):
    parameter = "host: Int" if arg else ""
    types = f"""class Dialog {{
    fun show({parameter}) = true
}}
interface Action {{
    fun show()
}}
"""
    code = """class Screen {
    fun callback(): Action {
        return object : Action {
            override fun show() { ready() }
            private fun ready() {}
        }
    }
    fun open(host: Int) = Dialog().show(ARG)
}
""".replace("ARG", arg)
    screen = tmp_path / "Screen.kt"
    paths = [screen]
    if same_file:
        code = types + code
    else:
        dialog = tmp_path / "Dialog.kt"
        dialog.write_text(types, encoding="utf-8")
        paths.append(dialog)
    screen.write_text(code, encoding="utf-8")
    graph = extract(paths, root=tmp_path, cache_root=tmp_path, parallel=False)
    labels = {n["id"]: n["label"] for n in graph["nodes"]}
    calls = {(labels[e["source"]], labels[e["target"]]) for e in graph["edges"] if e["relation"] == "calls"}
    assert (".show()", ".ready()") in calls
    assert (".open()", "Dialog") in calls
    anonymous = {e["target"] for e in graph["edges"]
                 if e["relation"] == "contains" and labels[e["source"]] == ".callback()"}
    members = {e["target"] for e in graph["edges"] if e["relation"] == "method" and e["source"] in anonymous}
    assert {labels[nid] for nid in members} == {".show()", ".ready()"}
    assert not any(e["target"] in members and labels[e["source"]] == ".open()"
                   for e in graph["edges"] if e["relation"] == "calls")
