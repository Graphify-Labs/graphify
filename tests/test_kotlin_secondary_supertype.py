from graphify.extract import extract


def test_secondary_constructor_keeps_class_and_interface_edges_distinct(tmp_path):
    types = tmp_path / "Types.kt"
    types.write_text("""package demo
open class Base
interface Contract
interface Marker
""")
    clients = tmp_path / "Clients.kt"
    clients.write_text("""package demo
class Primary : Base(), Contract
class Secondary : Base, Contract, Marker {
    constructor() : super()
}
class OnlyContract : Contract
class External : Missing {
    constructor() : super()
}
""")
    result = extract([types, clients], cache_root=tmp_path, parallel=False)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    edges = {(labels[e["source"]], labels[e["target"]]): (e["relation"], e["source_location"])
             for e in result["edges"] if e["relation"] in {"implements", "inherits"}}
    assert edges["Primary", "Base"] == ("inherits", "L2")
    assert edges["Secondary", "Base"] == ("inherits", "L3")
    assert edges["Secondary", "Contract"] == ("implements", "L3")
    assert edges["Secondary", "Marker"] == ("implements", "L3")
    assert edges["OnlyContract", "Contract"] == ("implements", "L6")
    assert edges["External", "Missing"] == ("implements", "L7")


def test_imported_and_aliased_superclasses_beat_unrelated_names(tmp_path):
    bases = tmp_path / "Bases.kt"
    bases.write_text("""package api
open class Base
open class Other
""")
    unrelated = tmp_path / "Unrelated.kt"
    unrelated.write_text("""package unrelated
interface Base
open class Contract
""")
    clients = tmp_path / "Clients.kt"
    clients.write_text("""package app
import api.Base
import api.Other as Parent
interface Contract
class First : Base, Contract {
    constructor() : super()
}
class Second : Parent {
    constructor() : super()
}
""")
    result = extract([unrelated, bases, clients], cache_root=tmp_path, parallel=False)
    nodes = {n["id"]: n for n in result["nodes"]}
    edges = {(nodes[e["source"]]["label"], e["relation"], nodes[e["target"]]["label"],
              nodes[e["target"]]["source_file"]) for e in result["edges"]
             if e["relation"] in {"implements", "inherits"}}
    assert edges == {
        ("First", "inherits", "Base", "Bases.kt"),
        ("First", "implements", "Contract", "Clients.kt"),
        ("Second", "inherits", "Other", "Bases.kt"),
    }
