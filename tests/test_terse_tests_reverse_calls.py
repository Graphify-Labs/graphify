"""Test discovery must preserve the dropped direction of mutual call edges."""

from __future__ import annotations

import io
import json

import pytest

from graphify.terse import EXIT_OK, dispatch_terse


@pytest.fixture(params=["calls", "indirect_call"])
def saved_graph(tmp_path, request):
    """Write the raw graph format consumed by the terse CLI, without extraction."""
    raw = {
        "nodes": [
            {
                "id": "helper",
                "label": "helper()",
                "source_file": "src/helper.py",
                "source_location": "L3",
                "file_type": "code",
            },
            {
                "id": "test",
                "label": "test_helper()",
                "source_file": "tests/test_helper.py",
                "source_location": "L5",
                "file_type": "code",
            },
        ],
        "links": [
            {
                "source": "test",
                "target": "helper",
                "_src": "helper",
                "_tgt": "test",
                "relation": request.param,
                "source_file": "src/helper.py",
                "source_location": "L8",
            }
        ],
    }

    def run():
        path = tmp_path / "graph.json"
        path.write_text(json.dumps(raw), encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        result = dispatch_terse("tests", ["helper", "--graph", str(path)], out, err)
        assert result == EXIT_OK
        assert err.getvalue() == ""
        return out.getvalue().splitlines()

    return raw, run


def test_tests_reads_reverse_call_sites(saved_graph):
    raw, run = saved_graph
    raw["links"][0]["reverse_call"] = {
        "source_file": "tests/test_helper.py",
        "source_location": "L12",
        "also_seen": [
            {"source_file": "tests/test_helper.py", "source_location": "L18"},
            {"source_file": "tests/test_helper.py", "source_location": "L12"},
        ],
    }
    assert run() == [
        "tests/test_helper.py:12  test_helper()",
        "tests/test_helper.py:18  test_helper()",
    ]


@pytest.mark.parametrize("stamp", [True, {"source_location": "L12"}])
def test_tests_falls_back_to_caller_definition_for_legacy_stamp(saved_graph, stamp):
    raw, run = saved_graph
    raw["links"][0]["reverse_call"] = stamp
    assert run() == ["tests/test_helper.py:5  test_helper()"]


def test_tests_keeps_forward_call_sites(saved_graph):
    raw, run = saved_graph
    raw["links"][0].update(
        {
            "_src": "test",
            "_tgt": "helper",
            "source_file": "tests/test_helper.py",
            "source_location": "L12",
            "also_seen": [{"source_file": "tests/test_helper.py", "source_location": "L18"}],
        }
    )
    assert run() == [
        "tests/test_helper.py:12  test_helper()",
        "tests/test_helper.py:18  test_helper()",
    ]


def test_tests_does_not_invent_a_reverse_call(saved_graph):
    _, run = saved_graph
    assert run() == ["no tests found exercising helper()"]


def test_tests_excludes_non_test_reverse_callers(saved_graph):
    raw, run = saved_graph
    raw["nodes"][1].update({"source_file": "src/callback.py", "label": "callback()"})
    raw["links"][0]["reverse_call"] = {
        "source_file": "src/callback.py",
        "source_location": "L12",
    }
    assert run() == ["no tests found exercising helper()"]
