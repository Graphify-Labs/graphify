"""Partial extraction must be a durable property of the graph, not a stderr
line that scrolls away with the build.

The build has always known which files lost symbols to a syntax-error region
(the "may be partially extracted" warning), but the record died with the
build's stderr: graph.json carried no trace of it, so `def` / `outline`
presented the incomplete map as if it were whole — including "not found"
answers for symbols that were never extracted at all.

The record now rides on the file node (`partial_extraction`), and the terse
lookups warn whenever an answer touches a partially extracted file.
"""
import io

from graphify.extract import extract
from graphify.terse import TerseGraph, cmd_def, cmd_outline


def _partial_parse_fixture(tmp_path):
    """Same ERROR-recovery-only shape as test_partial_extraction_warning.py:
    an unclosed table constructor swallowing the function that follows it."""
    f = tmp_path / "broken.lua"
    f.write_text("local t = {\nfunction f() end\n", encoding="utf-8")
    return f


def test_extract_stamps_the_file_node(tmp_path):
    f = _partial_parse_fixture(tmp_path)
    result = extract([f], root=tmp_path)
    file_nodes = [n for n in result["nodes"] if n.get("label") == "broken.lua"]
    assert file_nodes, "the file node itself must exist"
    info = file_nodes[0].get("partial_extraction")
    assert info is not None, "the partial record must ride on the file node"
    assert isinstance(info.get("error_line"), int)
    assert info.get("symbols_extracted") == len(result["nodes"]) - 1


def test_extract_leaves_clean_files_unstamped(tmp_path):
    f = tmp_path / "fine.py"
    f.write_text("def ok():\n    return 1\n", encoding="utf-8")
    result = extract([f], root=tmp_path)
    assert all("partial_extraction" not in n for n in result["nodes"])


def _graph(tmp_path):
    raw = {
        "nodes": [
            {"id": "broken_lua", "label": "broken.lua", "file_type": "code",
             "source_file": "broken.lua", "source_location": "L1",
             "partial_extraction": {"error_line": 2, "symbols_extracted": 3}},
            {"id": "broken_lua_f", "label": "f", "file_type": "code",
             "source_file": "broken.lua", "source_location": "L5"},
            {"id": "fine_py", "label": "fine.py", "file_type": "code",
             "source_file": "fine.py", "source_location": "L1"},
            {"id": "fine_py_ok", "label": "ok", "file_type": "code",
             "source_file": "fine.py", "source_location": "L1"},
        ],
        "links": [],
    }
    return TerseGraph(raw, tmp_path)


def test_terse_graph_indexes_partial_files(tmp_path):
    graph = _graph(tmp_path)
    assert graph.partial_files["broken.lua"]["error_line"] == 2
    assert "fine.py" not in graph.partial_files


def test_outline_warns_for_a_partial_file(tmp_path):
    graph = _graph(tmp_path)
    out, err = io.StringIO(), io.StringIO()
    assert cmd_outline(graph, "broken.lua", out, err) == 0
    assert "partially extracted" in err.getvalue()
    assert "broken.lua" in err.getvalue()


def test_outline_stays_silent_for_a_clean_file(tmp_path):
    graph = _graph(tmp_path)
    out, err = io.StringIO(), io.StringIO()
    assert cmd_outline(graph, "fine.py", out, err) == 0
    assert "partially extracted" not in err.getvalue()


def test_def_warns_when_the_symbol_lives_in_a_partial_file(tmp_path):
    graph = _graph(tmp_path)
    out, err = io.StringIO(), io.StringIO()
    assert cmd_def(graph, "f", out, err) == 0
    assert "partially extracted" in err.getvalue()


def test_def_not_found_mentions_partial_files(tmp_path):
    """A missing symbol may be missing *because* its file was partial; the
    not-found answer must not present the graph as complete."""
    graph = _graph(tmp_path)
    out, err = io.StringIO(), io.StringIO()
    assert cmd_def(graph, "never_extracted", out, err) != 0
    assert "1 partially extracted file(s)" in err.getvalue()
