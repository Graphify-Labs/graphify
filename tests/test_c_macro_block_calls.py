"""Calls inside a block macro body must stay attributed to the enclosing function (#5999).

tree-sitter does not expand macros, so `FOR_EACH_ITEM(it) { ... }` inside a
function body can parse as a nested `function_definition`. graphify makes no
node for it, so its calls used to be dropped.
"""
import pytest

from graphify.extract import extract


def _calls(tmp_path, name, code):
    source = tmp_path / name
    source.write_text(code, encoding="utf-8")
    result = extract([source], root=tmp_path, cache_root=tmp_path, parallel=False)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    return {(labels[e["source"]], labels[e["target"]])
            for e in result["edges"] if e["relation"] == "calls"}


_REPRO = """
#define FOR_EACH_ITEM(it) for ((it) = head; (it) != 0; (it) = (it)->next)
struct item { struct item *next; };
static struct item *head;
void work(struct item *it) { (void)it; }
void log_done(void) {}
void process_all(void) {
    struct item *it;
    FOR_EACH_ITEM(it) {
        work(it);
    }
    log_done();
}
"""


@pytest.mark.parametrize("name", ["repro.c", "repro.cpp"])
def test_call_inside_block_macro_is_kept(tmp_path, name):
    calls = _calls(tmp_path, name, _REPRO)
    assert ("process_all()", "work()") in calls
    assert ("process_all()", "log_done()") in calls


@pytest.mark.parametrize("name", ["m.c", "m.cpp"])
def test_atomic_block_style_macro(tmp_path, name):
    calls = _calls(tmp_path, name, """
void work(void) {}
void after(void) {}
void a(void) { ATOMIC_BLOCK(ATOMIC_RESTORESTATE) { work(); } after(); }
""")
    assert {("a()", "work()"), ("a()", "after()")} <= calls


def test_cpp_foreach_with_declaration_argument(tmp_path):
    calls = _calls(tmp_path, "m.cpp", """
void work() {}
void after() {}
void c() { BOOST_FOREACH(int x, v) { work(); } after(); }
""")
    assert {("c()", "work()"), ("c()", "after()")} <= calls


def test_cpp_local_class_method_keeps_its_own_boundary(tmp_path):
    calls = _calls(tmp_path, "m.cpp", """
void work() {}
void after() {}
void d() { struct L { void m() { work(); } }; after(); }
""")
    assert ("d()", "after()") in calls
    assert ("d()", "work()") not in calls
