"""Fabric object identity pass, alias lookup, CREATE PROC and golden questions."""
from __future__ import annotations

import json
import logging
from pathlib import Path

import networkx as nx
import pytest

from graphify import golden, serve
from graphify.extractors.repo_config import _find_repo_root, _load_config, fabric_identity_for
from graphify.extractors.sql import _extract_sql_deterministic
from graphify.fabric_identity import IdentityConfig, canonicalize_graph, object_key

CFG = IdentityConfig(["stg", "ods", "dm", "dbo"], ["SI_SQLandia", "Final_Final_V4"])


# ── object_key ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("label,expected", [
    ("ods.Ampliaciones_Consolidado", ("obj", "ods", "ampliaciones_consolidado", False, None)),
    ("[ods].[Ampliaciones_Consolidado]", ("obj", "ods", "ampliaciones_consolidado", False, None)),
    ("SI_SQLandia.ods.Ampliaciones_Consolidado", ("obj", "ods", "ampliaciones_consolidado", False, None)),
    ("Final_Final_V4.ods.Ampliaciones_Consolidado", ("obj", "ods", "ampliaciones_consolidado", False, None)),
    ("ods.sp_SI_ODS_VOC_HLO_Full()", ("obj", "ods", "sp_si_ods_voc_hlo_full", True, None)),
    ("dm.(Dim)_VOC_HLO_Usuario", ("obj", "dm", "(dim)_voc_hlo_usuario", False, None)),
    ("dm.(Dim)_VOC_HLO_Usuario[Correo_Coordinador]", ("obj", "dm", "(dim)_voc_hlo_usuario", False, "correo_coordinador")),
    ("dbo.[exe.LogosBlancos]", ("obj", "dbo", "exe.logosblancos", False, None)),
    ("Report: SX - VOC", ("item", "Report", "sx - voc")),
    ("SemanticModel:  SX - VOC ", ("item", "SemanticModel", "sx - voc")),
])
def test_object_key_recognises_fabric_objects(label, expected):
    assert object_key(label, {}, CFG) == expected


@pytest.mark.parametrize("label,node", [
    ("SI_SQLocura.ods.Ampliaciones_Consolidado", {}),  # other warehouse: other object
    ("pandas.DataFrame", {}),                          # schema not configured
    ("Ampliaciones_Consolidado.sql", {"source_file": "fabric/_warehouse/ods/tables/Ampliaciones_Consolidado.sql"}),
    ("ods.helper()", {"_callable": True}),             # code symbol, not an object
    ("ods", {}),
    ("a/b.c", {}),
])
def test_object_key_ignores_everything_else(label, node):
    assert object_key(label, node, CFG) is None


def test_config_is_opt_in(tmp_path):
    assert IdentityConfig.from_repo_config({}) is None
    assert IdentityConfig.from_repo_config({"default_catalog": "X"}) is None
    (tmp_path / ".graphifyconfig.json").write_text(json.dumps({
        "default_catalog": "SI_SQLandia",
        "fabric_identity": {"warehouse_schemas": ["ods"], "catalog_aliases": ["Final_Final_V4"]},
    }), encoding="utf-8")
    _find_repo_root.cache_clear(); _load_config.cache_clear()
    cfg = fabric_identity_for(tmp_path)
    assert cfg is not None
    assert cfg.schemas == {"ods"} and cfg.catalogs == {"si_sqlandia", "final_final_v4"}


# ── canonicalize_graph ────────────────────────────────────────────────────────

DDL = "fabric/_warehouse/ods/tables/Ampliaciones_Consolidado.sql"
SP = "fabric/_warehouse/ods/procedures/sp_SI_ODS_Consolidados_Full.sql"


def _split_table_graph(directed: bool) -> nx.Graph:
    """The real-world shape: DDL twin with columns, sourceless stub with lineage."""
    G = nx.DiGraph() if directed else nx.Graph()
    G.add_node("ddl_file", label="Ampliaciones_Consolidado.sql", source_file=DDL)
    G.add_node("ddl_tbl", label="ods.Ampliaciones_Consolidado", source_file=DDL)
    G.add_node("ddl_col", label="ods.Ampliaciones_Consolidado[IMPORTE]", source_file=DDL)
    G.add_node("stub", label="ods.Ampliaciones_Consolidado", source_file="", type="namespace")
    G.add_node("stub3", label="SI_SQLandia.ods.Ampliaciones_Consolidado", source_file="")
    G.add_node("sp", label="ods.sp_SI_ODS_Consolidados_Full()", source_file=SP)
    G.add_node("dm_sp", label="dm.sp_reader()", source_file="fabric/_warehouse/dm/procedures/sp_reader.sql")

    def edge(u, v, rel):
        attrs = {"relation": rel}
        if not directed:
            attrs.update(_src=u, _tgt=v)
        G.add_edge(u, v, **attrs)

    edge("ddl_file", "ddl_tbl", "contains")
    edge("ddl_tbl", "ddl_col", "contains")
    edge("sp", "stub", "writes_to")
    edge("dm_sp", "stub3", "reads_from")
    return G


@pytest.mark.parametrize("directed", [False, True])
def test_split_table_folds_into_ddl_node(directed):
    G = _split_table_graph(directed)
    stats = canonicalize_graph(G, CFG)

    assert stats["groups_merged"] == 1 and stats["nodes_removed"] == 2
    assert {"stub", "stub3"}.isdisjoint(G.nodes)
    node = G.nodes["ddl_tbl"]
    assert node["source_file"] == DDL
    assert "type" not in node  # the stub's type=namespace must not leak in
    assert node["aliases"] == ["SI_SQLandia.ods.Ampliaciones_Consolidado"]
    if directed:
        assert G.has_edge("sp", "ddl_tbl") and G.edges["sp", "ddl_tbl"]["relation"] == "writes_to"
        assert G.has_edge("dm_sp", "ddl_tbl") and G.edges["dm_sp", "ddl_tbl"]["relation"] == "reads_from"
    else:
        w = G.edges["sp", "ddl_tbl"]
        assert (w["relation"], w["_src"], w["_tgt"]) == ("writes_to", "sp", "ddl_tbl")
        r = G.edges["dm_sp", "ddl_tbl"]
        assert (r["relation"], r["_src"], r["_tgt"]) == ("reads_from", "dm_sp", "ddl_tbl")
    assert G.has_edge("ddl_tbl", "ddl_col")  # untouched


def test_pass_is_idempotent():
    G = _split_table_graph(False)
    canonicalize_graph(G, CFG)
    snapshot = (sorted(G.nodes), sorted(map(sorted, G.edges)))
    again = canonicalize_graph(G, CFG)
    assert again["groups_split"] == 0 and again["nodes_removed"] == 0
    assert (sorted(G.nodes), sorted(map(sorted, G.edges))) == snapshot


def test_other_warehouse_is_never_merged():
    G = nx.Graph()
    G.add_node("a", label="ods.Puente", source_file="fabric/_warehouse/ods/tables/Puente.sql")
    G.add_node("b", label="SI_SQLocura.ods.Puente", source_file="")
    assert canonicalize_graph(G, CFG)["groups_split"] == 0
    assert set(G.nodes) == {"a", "b"}


def test_stub_only_group_keeps_two_part_label():
    G = nx.Graph()
    G.add_node("long", label="SI_SQLandia.stg.atn_contact_Raw", source_file="")
    G.add_node("short", label="stg.atn_contact_Raw", source_file="")
    G.add_node("df", label="SI_ODS_Base_1[Matriculas]", source_file="x.pq")
    G.add_edge("df", "long", relation="reads_from", _src="df", _tgt="long")
    canonicalize_graph(G, CFG)
    assert "long" not in G and G.nodes["short"]["aliases"] == ["SI_SQLandia.stg.atn_contact_Raw"]
    assert G.edges["df", "short"]["_tgt"] == "short"


def test_fabric_item_platform_absorbs_stub():
    G = nx.Graph()
    G.add_node("plat", label="Report: SX - VOC", source_file="fabric/UCMA/1 - VOC/SX - VOC.Report/.platform")
    G.add_node("page", label="Page: SX - VOC / Portada", source_file="")
    G.add_node("stub", label="Report: SX - VOC", source_file="")
    G.add_node("model", label="SemanticModel: SX - VOC", source_file="")
    G.add_edge("plat", "page", relation="contains", _src="plat", _tgt="page")
    G.add_edge("stub", "model", relation="targets_semantic_model", _src="stub", _tgt="model")
    canonicalize_graph(G, CFG)
    assert "stub" not in G
    assert G.edges["plat", "model"]["relation"] == "targets_semantic_model"


def test_two_definitions_are_left_alone_and_reported():
    G = nx.Graph()
    G.add_node("p1", label="Report: Perfilado", source_file="fabric/OBS/Perfilado.Report/.platform")
    G.add_node("p2", label="Report: Perfilado", source_file="fabric/ESD/Perfilado.Report/.platform")
    G.add_node("s", label="Report: Perfilado", source_file="")
    stats = canonicalize_graph(G, CFG)
    assert stats["ambiguous"] == 1 and stats["groups_merged"] == 0
    assert set(G.nodes) == {"p1", "p2", "s"}
    assert stats["ambiguous_examples"][0]["reason"] == "several definitions"


def test_specific_relation_wins_an_edge_collision():
    G = nx.Graph()
    G.add_node("ddl", label="ods.T", source_file="fabric/_warehouse/ods/tables/T.sql")
    G.add_node("stub", label="ods.T", source_file="")
    G.add_node("sp", label="ods.sp()", source_file="p.sql")
    G.add_edge("sp", "ddl", relation="references", _src="sp", _tgt="ddl")
    G.add_edge("sp", "stub", relation="writes_to", _src="sp", _tgt="stub")
    stats = canonicalize_graph(G, CFG)
    assert stats["edge_collisions"] == 1
    assert G.edges["sp", "ddl"]["relation"] == "writes_to"


# ── alias lookup in serve ─────────────────────────────────────────────────────

def test_folded_label_still_resolves_through_aliases():
    G = nx.DiGraph()
    G.add_node("t", label="stg.atn_contact_Raw", norm_label="stg.atn_contact_raw",
               aliases=["SI_SQLandia.stg.atn_contact_Raw"], source_file="")
    G.add_node("other", label="stg.atn_contact_Raw_old", norm_label="stg.atn_contact_raw_old", source_file="")
    assert serve._find_node(G, "SI_SQLandia.stg.atn_contact_Raw")[0] == "t"
    # a real label always beats an alias
    assert serve._find_node(G, "stg.atn_contact_Raw")[0] == "t"


# ── SQL: CREATE PROC ──────────────────────────────────────────────────────────
#
# These fixes live in the T-SQL (regex) path. extract_sql() only takes it when
# tree_sitter_sql is NOT installed; with the [sql] extra (CI runs --all-extras)
# it uses the tree-sitter grammar, which targets PostgreSQL/Firebird and does
# not parse T-SQL procedures. Call the T-SQL path directly so the tests check
# the code they are about whatever extras are installed.

def _tsql(f: Path) -> dict:
    return _extract_sql_deterministic(f, f.read_text(encoding="utf-8"))



def test_create_proc_abbreviation_is_extracted(tmp_path):
    f = tmp_path / "sp_x.sql"
    f.write_text("-- cabecera\n-- [SI-802] cambios\nCREATE   PROC [ods].[sp_x]\nAS\nBEGIN\n"
                 "TRUNCATE TABLE [ods].[Destino];\nINSERT INTO [ods].[Destino] SELECT * FROM [stg].[Origen];\nEND\n",
                 encoding="utf-8")
    r = _tsql(f)
    labels = {n["label"] for n in r["nodes"]}
    assert "ods.sp_x()" in labels
    rels = {(e["relation"]) for e in r["edges"]}
    assert {"writes_to", "reads_from"} <= rels


def test_update_alias_is_not_a_write_target(tmp_path):
    f = tmp_path / "sp_upd.sql"
    f.write_text("CREATE PROCEDURE ods.sp_upd AS BEGIN\n"
                 "UPDATE m SET m.x = 1 FROM ods.Mapa m;\nUPDATE ods.Otra SET y = 2;\nEND\n", encoding="utf-8")
    r = _tsql(f)
    by_id = {n["id"]: n["label"] for n in r["nodes"]}
    writes = {by_id[e["target"]] for e in r["edges"] if e["relation"] == "writes_to"}
    assert writes == {"ods.Otra"}


def test_unrecognised_create_is_logged(tmp_path, caplog):
    f = tmp_path / "odd.sql"
    f.write_text("CREATE VIEW\n-- nombre en otra línea generada a mano\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        r = _tsql(f)
    assert len(r["nodes"]) == 1  # just the file node
    assert "produced no object node" in caplog.text


def test_recognised_create_does_not_warn(tmp_path, caplog):
    f = tmp_path / "ok.sql"
    f.write_text("CREATE TABLE ods.T (a INT, b VARCHAR(10));\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        _tsql(f)
    assert "produced no object node" not in caplog.text


# ── golden questions ──────────────────────────────────────────────────────────

def _write_graph(path: Path) -> None:
    data = {"directed": False, "multigraph": False, "graph": {}, "nodes": [
        {"id": "t", "label": "ods.T", "source_file": "fabric/_warehouse/ods/tables/T.sql",
         "aliases": ["SI_SQLandia.ods.T"]},
        {"id": "sp", "label": "ods.sp_load()", "source_file": "fabric/_warehouse/ods/procedures/sp_load.sql"},
        {"id": "pl", "label": "DataPipeline: PL", "source_file": "fabric/PL.DataPipeline/.platform"},
    ], "links": [
        {"source": "sp", "target": "t", "relation": "writes_to"},
    ]}
    path.write_text(json.dumps(data), encoding="utf-8")


def test_golden_run_reports_core_and_gaps(tmp_path):
    g = tmp_path / "graph.json"; _write_graph(g)
    cases = tmp_path / "golden.json"
    cases.write_text(json.dumps({"cases": [
        {"id": "writer", "label": "ods.T",
         "expect": {"exists": True, "has_source": True,
                    "edge": {"relation": "writes_to", "direction": "in", "other": "ods.sp_load()"}}},
        {"id": "alias", "label": "SI_SQLandia.ods.T", "expect": {"exists": True}},
        {"id": "wrong-dir", "label": "ods.T", "expect": {"edge": {"relation": "writes_to", "direction": "out"}}},
        {"id": "gap", "label": "DataPipeline: PL", "known_gap": True,
         "expect": {"edge": {"relation": "executes", "direction": "out"}}},
    ]}), encoding="utf-8")
    report = golden.run(g, cases)
    by_id = {r["id"]: r for r in report["results"]}
    assert by_id["writer"]["passed"] and by_id["alias"]["passed"]
    assert not by_id["wrong-dir"]["passed"]
    assert report["core"] == 3 and report["core_passed"] == 2 and report["known_gaps"] == 1
    assert report["known_gaps_now_passing"] == []
    assert golden.main([str(g), str(cases), "--fail-under", "60"]) == 0
    assert golden.main([str(g), str(cases), "--fail-under", "90"]) == 1
