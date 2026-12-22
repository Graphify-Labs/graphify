"""`graphify tests NAME` must find tests that exercise a type's members.

The command resolved the type's node and accepted only calls edges aimed
at that node. Real test suites almost never call the type node itself:
a Kotlin test in the subject's own package calls `SelectionReport.render(...)`,
and the calls edge targets the `.render()` member. A class with a thorough
test suite therefore reported "no tests found" — for every Kotlin type
checked, in app code and fork-core alike. The target set now includes the
members hung off the resolved node (`method` / `contains` edges).
"""
import io

from graphify.terse import EXIT_OK, TerseGraph, cmd_tests

MAIN = "fork-core/src/main/kotlin/fork/core/migration/SelectionReport.kt"
TEST = "fork-core/src/test/kotlin/fork/core/migration/SelectionReportTest.kt"
APP = "app/src/main/java/mihon/feature/migration/list/MigrationListViewModel.kt"


def _graph(tmp_path):
    raw = {
        "nodes": [
            {"id": "sr", "label": "SelectionReport", "file_type": "code",
             "source_file": MAIN, "source_location": "L51"},
            {"id": "sr_render", "label": ".render()", "file_type": "code",
             "source_file": MAIN, "source_location": "L63"},
            {"id": "test_winner", "label": ".`the winner is marked`()",
             "file_type": "code", "source_file": TEST, "source_location": "L40"},
            {"id": "vm_build", "label": ".buildSelectionReport()",
             "file_type": "code", "source_file": APP, "source_location": "L539"},
        ],
        "links": [
            {"source": "sr", "target": "sr_render", "relation": "method"},
            {"source": "test_winner", "target": "sr_render", "relation": "calls",
             "source_file": TEST, "source_location": "L44"},
            # A production caller of the same member: not a test, must not
            # be reported as one.
            {"source": "vm_build", "target": "sr_render", "relation": "calls",
             "source_file": APP, "source_location": "L539"},
        ],
    }
    return TerseGraph(raw, tmp_path)


def test_member_calls_from_test_files_are_found(tmp_path):
    out, err = io.StringIO(), io.StringIO()
    assert cmd_tests(_graph(tmp_path), "SelectionReport", out, err) == EXIT_OK
    text = out.getvalue()
    assert TEST in text, text
    assert APP not in text, text


def test_nested_class_member_calls_are_found(tmp_path):
    # A method of a nested class hangs two member edges away from the
    # outer type; a one-level expansion silently dropped its tests.
    raw = {
        "nodes": [
            {"id": "sr", "label": "SelectionReport", "file_type": "code",
             "source_file": MAIN, "source_location": "L51"},
            {"id": "sr_inner", "label": "SelectionReport.Winner", "file_type": "code",
             "source_file": MAIN, "source_location": "L55"},
            {"id": "sr_mark", "label": ".mark()", "file_type": "code",
             "source_file": MAIN, "source_location": "L58"},
            {"id": "test_winner", "label": ".`the winner is marked`()",
             "file_type": "code", "source_file": TEST, "source_location": "L40"},
        ],
        "links": [
            {"source": "sr", "target": "sr_inner", "relation": "contains"},
            {"source": "sr_inner", "target": "sr_mark", "relation": "method"},
            {"source": "test_winner", "target": "sr_mark", "relation": "calls",
             "source_file": TEST, "source_location": "L44"},
        ],
    }
    out, err = io.StringIO(), io.StringIO()
    assert cmd_tests(TerseGraph(raw, tmp_path), "SelectionReport", out, err) == EXIT_OK
    text = out.getvalue()
    assert TEST in text, text


def test_file_node_is_not_expanded_to_its_symbols(tmp_path):
    # A file node `contains` every symbol it declares; expanding it would
    # report tests of unrelated symbols as exercising the file.
    raw = {
        "nodes": [
            {"id": "file_sr", "label": "SelectionReport.kt", "file_type": "code",
             "source_file": MAIN, "source_location": "L1"},
            {"id": "sr_render", "label": ".render()", "file_type": "code",
             "source_file": MAIN, "source_location": "L63"},
            {"id": "test_winner", "label": ".`the winner is marked`()",
             "file_type": "code", "source_file": TEST, "source_location": "L40"},
        ],
        "links": [
            {"source": "file_sr", "target": "sr_render", "relation": "contains"},
            {"source": "test_winner", "target": "sr_render", "relation": "calls",
             "source_file": TEST, "source_location": "L44"},
        ],
    }
    out, err = io.StringIO(), io.StringIO()
    assert cmd_tests(TerseGraph(raw, tmp_path), "SelectionReport.kt", out, err) == EXIT_OK
    assert "no tests found" in out.getvalue()


def test_member_lookup_still_reports_when_no_tests_exist(tmp_path):
    raw = {
        "nodes": [
            {"id": "sr", "label": "SelectionReport", "file_type": "code",
             "source_file": MAIN, "source_location": "L51"},
            {"id": "sr_render", "label": ".render()", "file_type": "code",
             "source_file": MAIN, "source_location": "L63"},
            {"id": "vm_build", "label": ".buildSelectionReport()",
             "file_type": "code", "source_file": APP, "source_location": "L539"},
        ],
        "links": [
            {"source": "sr", "target": "sr_render", "relation": "method"},
            {"source": "vm_build", "target": "sr_render", "relation": "calls",
             "source_file": APP, "source_location": "L539"},
        ],
    }
    out, err = io.StringIO(), io.StringIO()
    assert cmd_tests(TerseGraph(raw, tmp_path), "SelectionReport", out, err) == EXIT_OK
    assert "no tests found" in out.getvalue()
