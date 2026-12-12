"""#5999: a call inside a macro invocation block (`FOR_EACH_ITEM(it) { ... }`) is
not dropped from the graph.

tree-sitter does not expand macros. When a macro's arguments happen to parse as
a C declarator or parameter list, tree-sitter-c/tree-sitter-cpp read
`NAME(args) { ... }` appearing inside a function body as a NESTED
function_definition rather than a call followed by a block. walk_calls used to
stop at every function_definition (C/C++'s function_boundary_types) with no
descent at all, so any call inside such a misparsed block was lost.
"""
from graphify.extract import extract


def _calls(result):
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    return sorted(
        f"{labels[e['source']]} -> {labels[e['target']]}"
        for e in result["edges"] if e["relation"] == "calls"
    )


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


def test_c_macro_block_call_is_extracted(tmp_path):
    source = tmp_path / "repro.c"
    source.write_text(_REPRO, encoding="utf-8")
    result = extract([source], root=tmp_path, cache_root=tmp_path, parallel=False)
    assert _calls(result) == ["process_all() -> log_done()", "process_all() -> work()"]


def test_cpp_macro_block_call_is_extracted(tmp_path):
    source = tmp_path / "repro.cpp"
    source.write_text(_REPRO, encoding="utf-8")
    result = extract([source], root=tmp_path, cache_root=tmp_path, parallel=False)
    assert _calls(result) == ["process_all() -> log_done()", "process_all() -> work()"]


def _block_source(block: str) -> str:
    return """
struct item { struct item *next; };
static struct item *head;
void before(void) {}
void work(void) {}
void after(void) {}

void process_all(void) {
    int pos; int it; int netif;
    before();
""" + block + "\n}\n"


def test_c_netif_foreach_style_single_arg_block_call_is_extracted(tmp_path):
    # lwIP-style `NETIF_FOREACH(netif) { ... }`: single-argument macro whose
    # argument parses as a declarator, same misparse shape as FOR_EACH_ITEM.
    source = tmp_path / "a.c"
    source.write_text(
        _block_source("NETIF_FOREACH(netif) { work(); }\nafter();"), encoding="utf-8"
    )
    result = extract([source], root=tmp_path, cache_root=tmp_path, parallel=False)
    assert _calls(result) == [
        "process_all() -> after()",
        "process_all() -> before()",
        "process_all() -> work()",
    ]


def test_cpp_atomic_block_style_call_is_extracted(tmp_path):
    # avr-libc-style `ATOMIC_BLOCK(ATOMIC_RESTORESTATE) { ... }`.
    source = tmp_path / "a.cpp"
    source.write_text(
        _block_source("ATOMIC_BLOCK(ATOMIC_RESTORESTATE) { work(); }\nafter();"),
        encoding="utf-8",
    )
    result = extract([source], root=tmp_path, cache_root=tmp_path, parallel=False)
    assert _calls(result) == [
        "process_all() -> after()",
        "process_all() -> before()",
        "process_all() -> work()",
    ]


def test_cpp_each_two_args_block_call_is_extracted(tmp_path):
    # The issue notes `EACH(it, head) { ... }` was already kept in C (two
    # arguments do not parse as a declarator there) but was still broken in
    # C++, where tree-sitter-cpp reads it as a nested function_definition.
    source = tmp_path / "a.cpp"
    source.write_text(
        _block_source("EACH(it, head) { work(); }\nafter();"), encoding="utf-8"
    )
    result = extract([source], root=tmp_path, cache_root=tmp_path, parallel=False)
    assert _calls(result) == [
        "process_all() -> after()",
        "process_all() -> before()",
        "process_all() -> work()",
    ]


def test_c_list_for_each_entry_style_block_is_unaffected(tmp_path):
    # Already-working shape (per the issue): arguments like `&head` cannot be
    # a declarator, so tree-sitter reads this as an ordinary call followed by
    # a ordinary block, not a function_definition. The fix must not change
    # this at all -- same edges before and after.
    source = tmp_path / "a.c"
    source.write_text(
        _block_source("list_for_each_entry(pos, &head, node) { work(); }\nafter();"),
        encoding="utf-8",
    )
    result = extract([source], root=tmp_path, cache_root=tmp_path, parallel=False)
    assert _calls(result) == [
        "process_all() -> after()",
        "process_all() -> before()",
        "process_all() -> work()",
    ]


def test_cpp_list_for_each_entry_style_block_is_unaffected(tmp_path):
    source = tmp_path / "a.cpp"
    source.write_text(
        _block_source("list_for_each_entry(pos, &head, node) { work(); }\nafter();"),
        encoding="utf-8",
    )
    result = extract([source], root=tmp_path, cache_root=tmp_path, parallel=False)
    assert _calls(result) == [
        "process_all() -> after()",
        "process_all() -> before()",
        "process_all() -> work()",
    ]
