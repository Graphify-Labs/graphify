import pytest

from graphify.extract import extract


@pytest.mark.parametrize("language", ["java", "kt"])
@pytest.mark.parametrize("include_definition", [False, True])
def test_anonymous_class_cannot_supply_a_named_interface(tmp_path, language, include_definition):
    site = tmp_path / "Registration.java"
    site.write_text("""package demo;
import api.View;
class Registration extends View {
    void register(View view) {
        view.listen(new Listener() {
            public void onClick() {}
        });
    }
}
""")
    client = tmp_path / f"Client.{language}"
    if language == "java":
        client.write_text("""package demo;
import api.View;
class Client implements View.Listener {
    public void onClick() {}
}
""")
    else:
        client.write_text("""package demo
import api.View
class Client : View.Listener {
    override fun onClick() {}
}
""")
    files = [site, client]
    if include_definition:
        view = tmp_path / "View.java"
        view.write_text("""package api;
public class View {
    public interface Listener { void onClick(); }
    public void listen(Listener listener) {}
}
""")
        files.append(view)

    result = extract(files, cache_root=tmp_path, parallel=False)
    nodes = {n["id"]: n for n in result["nodes"]}
    anon, = (n for n in nodes.values() if n["label"] == "Listener" and n["source_file"] == site.name)
    assert any(e["relation"] == "method" and e["source"] == anon["id"] for e in result["edges"])
    target, = (nodes[e["target"]] for e in result["edges"]
               if e["relation"] == "implements" and nodes[e["source"]]["label"] == "Client")
    assert target["label"] == "Listener"
    assert target.get("source_file") == ("View.java" if include_definition else "")
    assert not any(e["relation"] == "dispatches_to" and nodes[e["source"]]["source_file"] == site.name
                   for e in result["edges"])
