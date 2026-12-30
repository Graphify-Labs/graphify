"""Same-type anonymous callbacks in one function can start on the same line (#6302)."""
import pytest

from graphify.extract import extract


def _source(ext, targets, separator):
    if ext == "java":
        callbacks = separator.join(
            f"new Listener() {{ public void run() {{ {name}(); }} }}" for name in targets
        )
        return f"""interface Listener {{ void run(); }}
class Example {{
    void first() {{}}
    void second() {{}}
    void third() {{}}
    void register(Listener... items) {{}}
    void setup() {{
        register({callbacks});
    }}
}}
"""
    callbacks = separator.join(
        f"object : Listener {{ override fun run() = {name}(); }}" for name in targets
    )
    return f"""interface Listener {{
    fun run()
}}
class Example {{
    fun first() {{}}
    fun second() {{}}
    fun third() {{}}
    fun register(vararg items: Listener) {{}}
    fun setup() {{
        register({callbacks})
    }}
}}
"""


@pytest.mark.parametrize("ext", ["java", "kt"])
@pytest.mark.parametrize("targets", [("first", "second"), ("second", "first"), ("first", "second", "third")])
def test_each_same_line_callback_owns_only_its_call(tmp_path, ext, targets):
    path = tmp_path / f"Example.{ext}"

    def callbacks(separator):
        path.write_text(_source(ext, targets, separator), encoding="utf-8")
        graph = extract([path], root=tmp_path, cache_root=tmp_path / "cache", parallel=False)
        labels = {node["id"]: node["label"] for node in graph["nodes"]}

        def children(source, relation):
            return [e["target"] for e in graph["edges"] if e["source"] == source and e["relation"] == relation]

        setup, = [nid for nid, label in labels.items() if label == ".setup()"]
        owners = [nid for nid in children(setup, "contains") if labels[nid] == "Listener"]
        assert len(set(owners)) == len(targets)
        methods = set()
        for owner, target in zip(owners, targets):
            method, = children(owner, "method")
            methods.add(method)
            assert labels[method] == ".run()"
            assert [labels[nid] for nid in children(method, "calls")] == [f".{target}()"]
        assert len(methods) == len(targets)
        return owners

    separate = callbacks(",\n        ")
    together = callbacks(", ")
    assert together[0] == separate[0]
    assert callbacks(", ") == together
    assert callbacks(",\n        ") == separate
