from pathlib import Path

from graphify.extractors.resolution import _disambiguate_colliding_node_ids


def test_batch_definition_keeps_the_stub_salting_path_when_its_id_is_persisted():
    nodes = [
        {"id": "minhash", "label": "minhash.py", "file_type": "code",
         "source_file": "minhash.py", "source_location": ""},
        {"id": "minhash", "label": "MinHash", "file_type": "code",
         "source_file": "", "source_location": ""},
        {"id": "minhash_minhash", "label": "MinHash", "file_type": "code",
         "source_file": "minhash.py", "source_location": "L1"},
    ]
    edges = [
        {"source": "u_f", "relation": "references", "target": "minhash",
         "source_file": "u.py"},
        {"source": "minhash", "relation": "contains", "target": "minhash_minhash",
         "source_file": "minhash.py"},
    ]
    # The previous graph persisted both ids: the file node and the class.
    context_nodes = [
        {"id": "minhash", "label": "minhash.py", "source_file": "minhash.py"},
        {"id": "minhash_minhash", "label": "MinHash", "source_file": "minhash.py"},
    ]
    _disambiguate_colliding_node_ids(nodes, edges, [], Path("/repo"),
                                     context_nodes=context_nodes)
    file_node = next(n for n in nodes if n["label"] == "minhash.py")
    stub = next(n for n in nodes if n["label"] == "MinHash" and not n["source_file"])
    assert file_node["id"] == "minhash", file_node["id"]
    assert stub["id"].startswith("minhash_stub"), stub["id"]
    ref = next(e for e in edges if e["source"] == "u_f")
    assert ref["target"] == stub["id"]
    contains = next(e for e in edges if e["relation"] == "contains")
    assert contains["source"] == "minhash"


def test_lone_stub_shadowing_a_persisted_file_node_is_salted():
    """An incremental batch sees only the stub; the file node lives in the context.

    Leaving the stub on that id attaches its references to the FILE node, which a
    full build never does (#6500 family).
    """
    nodes = [
        {"id": "minhash", "label": "MinHash", "file_type": "code",
         "source_file": "", "source_location": ""},
    ]
    edges = [
        {"source": "u_f", "relation": "references", "target": "minhash", "source_file": "u.py"},
        {"source": "u", "relation": "imports_from", "target": "minhash", "source_file": "u.py"},
    ]
    context_nodes = [
        {"id": "minhash", "label": "minhash.py", "file_type": "code", "source_file": "minhash.py"},
    ]
    _disambiguate_colliding_node_ids(nodes, edges, [], Path("/repo"),
                                     context_nodes=context_nodes)
    stub = nodes[0]
    assert stub["id"].startswith("minhash_stub"), stub["id"]
    ref = next(e for e in edges if e["relation"] == "references")
    assert ref["target"] == stub["id"]
    # The module import still names the module, which is the file node.
    imp = next(e for e in edges if e["relation"] == "imports_from")
    assert imp["target"] == "minhash"
