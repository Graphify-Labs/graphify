"""`graphify cycles` CLI subcommand tests."""
from __future__ import annotations

import json

import networkx as nx
import pytest
from networkx.readwrite import json_graph

import graphify.__main__ as mainmod


def _write_cycle_graph(tmp_path):
    g = nx.DiGraph()
    g.add_node("a", label="a.py", file_type="code", source_file="a.py")
    g.add_node("b", label="b.py", file_type="code", source_file="b.py")
    g.add_node("c", label="c.py", file_type="code", source_file="c.py")
    g.add_node("d", label="d.py", file_type="code", source_file="d.py")
    # 2-file cycle: a.py <-> b.py
    g.add_edge("a", "b", relation="imports_from", source_file="a.py", confidence="EXTRACTED")
    g.add_edge("b", "a", relation="imports_from", source_file="b.py", confidence="EXTRACTED")
    # 3-file cycle: b.py -> c.py -> d.py -> b.py
    g.add_edge("b", "c", relation="imports_from", source_file="b.py", confidence="EXTRACTED")
    g.add_edge("c", "d", relation="imports_from", source_file="c.py", confidence="EXTRACTED")
    g.add_edge("d", "b", relation="imports_from", source_file="d.py", confidence="EXTRACTED")
    gp = tmp_path / "graph.json"
    gp.write_text(json.dumps(json_graph.node_link_data(g, edges="links")), encoding="utf-8")
    return gp


def _write_acyclic_graph(tmp_path):
    g = nx.DiGraph()
    g.add_node("a", label="a.py", file_type="code", source_file="a.py")
    g.add_node("b", label="b.py", file_type="code", source_file="b.py")
    g.add_edge("a", "b", relation="imports_from", source_file="a.py", confidence="EXTRACTED")
    gp = tmp_path / "acyclic.json"
    gp.write_text(json.dumps(json_graph.node_link_data(g, edges="links")), encoding="utf-8")
    return gp


def _run(monkeypatch, argv):
    monkeypatch.setattr(mainmod, "_check_skill_version", lambda _: None)
    monkeypatch.setattr(mainmod.sys, "argv", argv)
    mainmod.main()


def test_cycles_cli_text_output(monkeypatch, tmp_path, capsys):
    gp = _write_cycle_graph(tmp_path)
    _run(monkeypatch, ["graphify", "cycles", "--graph", str(gp)])
    out = capsys.readouterr().out
    assert "Import cycles (2 found):" in out
    assert "a.py -> b.py -> a.py (length 2)" in out
    assert "b.py -> c.py -> d.py -> b.py (length 3)" in out


def test_cycles_cli_aliases_and_empty_graph(monkeypatch, tmp_path, capsys):
    gp = _write_acyclic_graph(tmp_path)
    _run(monkeypatch, ["graphify", "import-cycles", "--graph", str(gp)])
    assert "No circular import dependencies detected." in capsys.readouterr().out


def test_cycles_cli_max_length_and_top(monkeypatch, tmp_path, capsys):
    gp = _write_cycle_graph(tmp_path)
    _run(monkeypatch, ["graphify", "cycles", "--graph", str(gp), "--max-length", "2"])
    out = capsys.readouterr().out
    assert "Import cycles (1 found):" in out
    assert "length 2" in out
    assert "length 3" not in out

    _run(monkeypatch, ["graphify", "cycles", "--graph", str(gp), "--top=1"])
    out_top = capsys.readouterr().out
    assert "Import cycles (more than 1 found, 1 shown):" in out_top
    assert "length 3" not in out_top

    _run(monkeypatch, ["graphify", "cycles", "--graph", str(gp), "--top=1", "--json"])
    assert [c["length"] for c in json.loads(capsys.readouterr().out)] == [2]


def test_cycles_cli_json(monkeypatch, tmp_path, capsys):
    gp = _write_cycle_graph(tmp_path)
    _run(monkeypatch, ["graphify", "cycles", "--graph", str(gp), "--json"])
    data = json.loads(capsys.readouterr().out)
    assert isinstance(data, list) and len(data) == 2
    assert data[0] == {"cycle": ["a.py", "b.py"], "length": 2, "why": "circular dependency"}


def test_cycles_cli_distinguishes_stylesheet_import_from_self_import(monkeypatch, tmp_path, capsys):
    sources = {
        "Card.tsx": 'import "./Card.css";\nexport const Card = () => <div />;\n',
        "Card.css": ".card { display: block; }\n",
        "Page.tsx": 'import "./Card.css";\n',
        "self.ts": 'import "./self.ts";\nexport const value = 1;\n',
        "theme/layout/theme.liquid": "{{ content_for_layout }}\n",
        "theme/assets/Card.css": ".card {}\n",
        "theme/assets/Card.ts": 'import "./Card.css";\n',
        "theme/other/Card.css": ".other {}\n",
    }
    for name, source in sources.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")

    graph_dir = tmp_path / "graphify-out"
    monkeypatch.setenv("GRAPHIFY_OUT", str(graph_dir))
    with pytest.raises(SystemExit) as exc:
        _run(monkeypatch, ["graphify", "extract", str(tmp_path), "--code-only", "--no-cluster"])
    assert exc.value.code == 0
    capsys.readouterr()

    graph_path = graph_dir / "graph.json"
    _run(monkeypatch, ["graphify", "cycles", "--graph", str(graph_path), "--json"])

    assert json.loads(capsys.readouterr().out) == [
        {"cycle": ["self.ts"], "length": 1, "why": "circular dependency"}
    ]

    graph = json.loads(graph_path.read_text(encoding="utf-8"))
    nodes = {node["id"]: node for node in graph["nodes"]}
    stylesheet_imports = [
        edge
        for edge in graph["edges"]
        if edge["relation"] == "imports_from" and edge["source_file"] != "self.ts"
    ]
    import_provenance = sorted(
        (
            edge["source_file"],
            nodes[edge["source"]]["source_file"],
            edge["source_location"],
            nodes[edge["target"]]["source_file"],
        )
        for edge in stylesheet_imports
    )
    assert import_provenance == [
        ("Card.tsx", "Card.tsx", "L1", ""),
        ("Page.tsx", "Page.tsx", "L1", ""),
        ("theme/assets/Card.ts", "theme/assets/Card.ts", "L1", "theme/assets/Card.css"),
    ]
    (stylesheet_target,) = {
        edge["target"]
        for edge in stylesheet_imports
        if edge["source_file"] in {"Card.tsx", "Page.tsx"}
    }
    assert nodes[stylesheet_target]["external"] is True
    assert str(tmp_path.resolve()) not in stylesheet_target
    assert all("target_file" not in edge for edge in stylesheet_imports)
    theme_target = next(
        edge["target"]
        for edge in stylesheet_imports
        if edge["source_file"] == "theme/assets/Card.ts"
    )

    # Re-extract only the importer. The unchanged CSS file's qualified label
    # and disambiguated ID now come from the persisted graph.
    (tmp_path / "theme/assets/Card.ts").write_text('\nimport "./Card.css";\n', encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        _run(monkeypatch, ["graphify", "extract", str(tmp_path), "--code-only", "--no-cluster"])
    assert exc.value.code == 0

    graph = json.loads(graph_path.read_text(encoding="utf-8"))
    (theme_import,) = [
        edge
        for edge in graph["edges"]
        if edge["relation"] == "imports_from" and edge["source_file"] == "theme/assets/Card.ts"
    ]
    assert theme_import["source_location"] == "L2"
    assert theme_import["target"] == theme_target


def test_cycles_cli_missing_graph_errors(monkeypatch, tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        _run(monkeypatch, ["graphify", "cycles", "--graph", str(tmp_path / "missing.json")])
    assert exc.value.code == 1
    assert "graph file not found" in capsys.readouterr().err


def test_cycles_cli_top_zero_returns_no_cycles(monkeypatch, tmp_path, capsys):
    gp = _write_cycle_graph(tmp_path)
    _run(monkeypatch, ["graphify", "cycles", "--graph", str(gp), "--top", "0"])
    assert capsys.readouterr().out == (
        "Import cycles (more than 0 found, 0 shown):\nSearched for cycles of up to 5 files.\n"
    )

    _run(monkeypatch, ["graphify", "cycles", "--graph", str(gp), "--top", "0", "--json"])
    assert json.loads(capsys.readouterr().out) == []


def test_cycles_cli_rejects_invalid_bounds(monkeypatch, tmp_path, capsys):
    gp = _write_cycle_graph(tmp_path)
    with pytest.raises(SystemExit) as exc_top:
        _run(monkeypatch, ["graphify", "cycles", "--graph", str(gp), "--top", "-1"])
    assert exc_top.value.code == 1
    assert "--top must be >= 0" in capsys.readouterr().err

    with pytest.raises(SystemExit) as exc_len:
        _run(monkeypatch, ["graphify", "cycles", "--graph", str(gp), "--max-length", "0"])
    assert exc_len.value.code == 1
    assert "--max-length must be >= 1" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("extra_args", "expected_err"),
    [
        (["--graph"], "--graph requires a path"),
        (["--graph", ""], "--graph requires a path"),
        (["--graph="], "--graph requires a path"),
        (["--max-length"], "--max-length requires a value"),
        (["--top"], "--top requires a value"),
    ],
)
def test_cycles_cli_rejects_missing_flag_values(monkeypatch, tmp_path, capsys, extra_args, expected_err):
    gp = _write_cycle_graph(tmp_path)
    base = ["graphify", "cycles"] if extra_args[0].startswith("--graph") else ["graphify", "cycles", "--graph", str(gp)]
    with pytest.raises(SystemExit) as exc:
        _run(monkeypatch, [*base, *extra_args])
    assert exc.value.code == 1
    assert expected_err in capsys.readouterr().err
