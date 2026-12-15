import json

import pytest

from graphify.extract import extract


@pytest.fixture
def site(tmp_path):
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
    return site


@pytest.mark.parametrize("language", ["java", "kt"])
@pytest.mark.parametrize("include_definition", [False, True])
def test_anonymous_class_cannot_supply_a_named_interface(tmp_path, site, language, include_definition):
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
    dispatch = {(nodes[e["source"]]["source_file"], nodes[e["target"]]["source_file"])
                for e in result["edges"] if e["relation"] == "dispatches_to"}
    if include_definition and language == "java":
        assert ("View.java", client.name) in dispatch
    assert not any(source == site.name for source, _ in dispatch)


def test_incremental_rebuild_does_not_rebind_to_unchanged_anonymous_class(tmp_path, site):
    from graphify.watch import _rebuild_code

    assert _rebuild_code(tmp_path, no_cluster=True, acquire_lock=False, force=True)
    client = tmp_path / "Worker.java"
    client.write_text("""package demo;
import api.View;
class Worker implements View.Listener {
    public void onClick() {}
}
""")
    assert _rebuild_code(tmp_path, changed_paths=[client], no_cluster=True, acquire_lock=False)
    graph = json.loads((tmp_path / "graphify-out" / "graph.json").read_text())
    nodes = {n["id"]: n for n in graph["nodes"]}
    anonymous, = (n for n in nodes.values() if n.get("_java_anonymous"))
    assert any(n["label"] == "Worker" for n in nodes.values())
    assert not any(e["relation"] == "implements" and e["target"] == anonymous["id"]
                   for e in graph.get("links", graph.get("edges", [])))
