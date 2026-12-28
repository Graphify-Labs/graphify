"""Kotlin overloads of one class keep a node each (#6117).

Overloads share a name, so they minted one node id: the later declarations
vanished into the first, a delegating overload looked recursive, and the calls
made in the later bodies were credited to the first. As for Java (#5251) and
C# (#4584), the first declaration keeps the plain id and each other signature
gets a salted one, and a same-file call picks the overload its argument count
fits.
"""
from __future__ import annotations

from pathlib import Path

from graphify.extract import extract

WRITER = """package demo
class Writer {
    fun update(a: String, b: Int) { update(a, b, true) }
    fun update(a: String, b: Int, c: Boolean) { notifyUser() }
    fun notifyUser() {}
}
"""

RUNNER = """package demo
class Runner {
    fun run(a: Int) { run(a) { } }
    fun run(a: Int, block: () -> Unit) { block() }
    fun log(level: Int, message: String = "", tag: String = "") {}
    fun log(message: String) {}
    fun many(vararg xs: Int) {}
    fun many() {}
    fun caller() { log(1, "x"); many(1, 2, 3) }
}
"""


def _extract(tmp_path: Path, name: str, text: str) -> dict:
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return extract([p], cache_root=tmp_path, root=tmp_path, parallel=False)


def _methods(result: dict, label: str) -> list[dict]:
    nodes = [n for n in result["nodes"] if n.get("label") == label]
    return sorted(nodes, key=lambda n: int(n["source_location"].lstrip("L")))


def _calls(result: dict) -> set[tuple[str, str, str]]:
    return {
        (e["source"], e["target"], e["source_location"])
        for e in result["edges"] if e["relation"] == "calls"
    }


def test_overloads_keep_a_node_each(tmp_path: Path) -> None:
    result = _extract(tmp_path, "Writer.kt", WRITER)
    two, three = _methods(result, ".update()")
    assert two["id"] == "writer_writer_update"  # the first keeps the plain id
    assert two["source_location"] == "L3"
    assert three["id"] != two["id"]
    assert three["source_location"] == "L4"
    assert (two["metadata"]["arity"], three["metadata"]["arity"]) == (2, 3)
    method_targets = {
        e["target"] for e in result["edges"]
        if e["relation"] == "method" and e["source"] == "writer_writer"
    }
    assert {two["id"], three["id"]} <= method_targets


def test_delegation_is_not_recursion(tmp_path: Path) -> None:
    result = _extract(tmp_path, "Writer.kt", WRITER)
    two, three = _methods(result, ".update()")
    (notify,) = _methods(result, ".notifyUser()")
    calls = _calls(result)
    assert (two["id"], three["id"], "L3") in calls
    assert (three["id"], notify["id"], "L4") in calls
    assert not any(src == tgt for src, tgt, _ in calls)


def test_argument_count_picks_the_overload(tmp_path: Path) -> None:
    result = _extract(tmp_path, "Runner.kt", RUNNER)
    run_one, run_lambda = _methods(result, ".run()")
    log_levels, log_message = _methods(result, ".log()")
    many_vararg, many_none = _methods(result, ".many()")
    (caller,) = _methods(result, ".caller()")
    assert log_levels["metadata"]["min_arity"] == 1
    assert many_vararg["metadata"]["variadic"] is True
    calls = {(src, tgt) for src, tgt, _ in _calls(result)}
    # A trailing lambda is an argument.
    assert (run_one["id"], run_lambda["id"]) in calls
    assert (run_one["id"], run_one["id"]) not in calls
    # Default parameters make `log(1, "x")` fit only the three-parameter one.
    assert (caller["id"], log_levels["id"]) in calls
    assert (caller["id"], log_message["id"]) not in calls
    assert (caller["id"], many_vararg["id"]) in calls
    assert (caller["id"], many_none["id"]) not in calls


GREETER = """package demo
class Greeter {
    fun String.greet() { first() }
    fun Int.greet() { second() }
    fun first() {}
    fun second() {}
}
"""


def test_extension_overloads_differ_by_receiver(tmp_path: Path) -> None:
    result = _extract(tmp_path, "Greeter.kt", GREETER)
    on_string, on_int = _methods(result, ".greet()")
    assert on_string["id"] != on_int["id"]
    calls = _calls(result)
    assert (on_string["id"], "greeter_greeter_first", "L3") in calls
    assert (on_int["id"], "greeter_greeter_second", "L4") in calls


PICKER = """package demo
class Picker {
    fun many() {}
    fun many(vararg xs: Int) {}
    fun pad(a: Int, b: Int) {}
    fun pad(a: Int, b: Int = 0, c: Int = 0) {}
    fun caller(items: IntArray) { many(*items); pad(1) }
}
"""


def test_spread_and_default_calls_pick_a_fitting_overload(tmp_path: Path) -> None:
    result = _extract(tmp_path, "Picker.kt", PICKER)
    many_none, many_vararg = _methods(result, ".many()")
    pad_two, pad_defaults = _methods(result, ".pad()")
    (caller,) = _methods(result, ".caller()")
    calls = {(src, tgt) for src, tgt, _ in _calls(result)}
    # `*items` can only fill a vararg parameter.
    assert (caller["id"], many_vararg["id"]) in calls
    assert (caller["id"], many_none["id"]) not in calls
    # `pad(1)` fits only the overload whose later parameters have defaults.
    assert (caller["id"], pad_defaults["id"]) in calls
    assert (caller["id"], pad_two["id"]) not in calls


def test_companion_member_with_the_same_signature_keeps_its_own_node(tmp_path: Path) -> None:
    src = """package demo
class Cache {
    fun clear() { flush() }
    fun flush() {}
    companion object {
        fun clear() { reset() }
        fun reset() {}
    }
}
"""
    result = _extract(tmp_path, "Cache.kt", src)
    member, companion = _methods(result, ".clear()")
    (reset,) = _methods(result, ".reset()")
    (flush,) = _methods(result, ".flush()")
    assert member["id"] != companion["id"]
    calls = {(s, t) for s, t, _ in _calls(result)}
    assert (companion["id"], reset["id"]) in calls
    assert (member["id"], flush["id"]) in calls


def test_curried_call_counts_only_its_own_arguments(tmp_path: Path) -> None:
    src = """package demo
class Curry {
    fun f(a: Int): (Int) -> Int = { it + a }
    fun f(a: Int, b: Int): (Int) -> Int = { it + a + b }
    fun caller() { f(1)(2) }
}
"""
    result = _extract(tmp_path, "Curry.kt", src)
    one, two = _methods(result, ".f()")
    (caller,) = _methods(result, ".caller()")
    calls = {(s, t) for s, t, _ in _calls(result)}
    # `(2)` goes to the lambda `f(1)` returns, so `f` gets one argument.
    assert (caller["id"], one["id"]) in calls
    assert (caller["id"], two["id"]) not in calls


def test_calls_bind_to_the_function_in_their_own_scope(tmp_path: Path) -> None:
    src = """package demo
class Store {
    fun load(key: String) { save(key) }
    fun save(key: String) {}
    companion object {
        fun save(name: String) {}
        fun boot() { save("x") }
    }
}
"""
    result = _extract(tmp_path, "Store.kt", src)
    member, companion = _methods(result, ".save()")
    (load,) = _methods(result, ".load()")
    (boot,) = _methods(result, ".boot()")
    calls = {(s, t) for s, t, _ in _calls(result)}
    assert (load["id"], member["id"]) in calls
    assert (boot["id"], companion["id"]) in calls
    assert (boot["id"], member["id"]) not in calls


def test_spread_call_in_the_class_prefers_the_class_vararg(tmp_path: Path) -> None:
    src = """package demo
class Batch {
    companion object {
        fun many(vararg xs: Int) {}
    }
    fun many(vararg xs: Int, flag: Boolean = false) {}
    fun many(a: Int, b: Int) {}
    fun caller(items: IntArray) { many(*items) }
}
"""
    result = _extract(tmp_path, "Batch.kt", src)
    companion, member_vararg, _member_two = _methods(result, ".many()")
    (caller,) = _methods(result, ".caller()")
    calls = {(s, t) for s, t, _ in _calls(result)}
    assert (caller["id"], member_vararg["id"]) in calls
    assert (caller["id"], companion["id"]) not in calls


def test_literal_argument_types_pick_a_same_arity_overload(tmp_path: Path) -> None:
    src = """package demo
class Show {
    fun show(n: Int) {}
    fun show(s: String) {}
    fun show(b: Boolean, tag: String?) {}
    fun show(n: Long, tag: String?) {}
    fun caller(x: Int) { show("hi"); show(1); show(2L, null) }
    fun other(x: Int) { show(x) }
}
"""
    result = _extract(tmp_path, "Show.kt", src)
    by_int, by_string, by_bool, by_long = _methods(result, ".show()")
    (caller,) = _methods(result, ".caller()")
    (other,) = _methods(result, ".other()")
    targets = {t for s, t, _ in _calls(result) if s == caller["id"]}
    # `show("hi")` means show(String), `show(2L, null)` show(Long, String?).
    assert by_string["id"] in targets
    assert by_long["id"] in targets
    assert by_bool["id"] not in targets
    # `show(1)` fits only show(Int).
    assert by_int["id"] in targets
    # `show(x)` has no literal to go by, so the first that fits stands in.
    assert {t for s, t, _ in _calls(result) if s == other["id"]} == {by_int["id"]}


def test_integer_literal_skips_an_overload_too_narrow_for_it(tmp_path: Path) -> None:
    src = """package demo
class Pick {
    fun pick(b: Byte) {}
    fun pick(n: Long) {}
    fun big() { pick(1000) }
    fun huge() { pick(3_000_000_000) }
}
"""
    result = _extract(tmp_path, "Pick.kt", src)
    by_byte, by_long = _methods(result, ".pick()")
    (big,) = _methods(result, ".big()")
    (huge,) = _methods(result, ".huge()")
    calls = {(s, t) for s, t, _ in _calls(result)}
    # 1000 does not fit a Byte; 3_000_000_000 is a Long literal.
    assert (big["id"], by_long["id"]) in calls
    assert (big["id"], by_byte["id"]) not in calls
    assert (huge["id"], by_long["id"]) in calls
    assert (huge["id"], by_byte["id"]) not in calls


def test_negative_integer_literal_skips_an_overload_too_narrow_for_it(tmp_path: Path) -> None:
    src = """package demo
class Pick {
    fun pick(b: Byte) {}
    fun pick(n: Long) {}
    fun small() { pick(-100) }
    fun big() { pick(-1000) }
    fun hex() { pick(-0x7FFF) }
}
"""
    result = _extract(tmp_path, "Pick.kt", src)
    by_byte, by_long = _methods(result, ".pick()")
    (small,) = _methods(result, ".small()")
    (big,) = _methods(result, ".big()")
    (hex_,) = _methods(result, ".hex()")
    calls = {(s, t) for s, t, _ in _calls(result)}
    # -100 fits a Byte; -1000 and -0x7FFF do not.
    assert (small["id"], by_byte["id"]) in calls
    assert (big["id"], by_long["id"]) in calls
    assert (big["id"], by_byte["id"]) not in calls
    assert (hex_["id"], by_long["id"]) in calls
    assert (hex_["id"], by_byte["id"]) not in calls


def test_spread_call_with_a_named_argument_needs_that_parameter(tmp_path: Path) -> None:
    src = """package demo
class Batch {
    fun many(vararg xs: Int) {}
    fun many(vararg xs: Int, flag: Boolean) {}
    fun caller(items: IntArray) { many(*items, flag = true) }
}
"""
    result = _extract(tmp_path, "Batch.kt", src)
    plain, flagged = _methods(result, ".many()")
    (caller,) = _methods(result, ".caller()")
    calls = {(s, t) for s, t, _ in _calls(result)}
    assert (caller["id"], flagged["id"]) in calls
    assert (caller["id"], plain["id"]) not in calls


def test_a_defaulted_parameter_cannot_be_skipped_positionally(tmp_path: Path) -> None:
    src = """package demo
class Fmt {
    fun fmt(width: Int = 0, text: String) {}
    fun fmt(text: String) {}
    fun caller(s: String) { fmt(s) }
    fun named(s: String) { fmt(text = s) }
}
"""
    result = _extract(tmp_path, "Fmt.kt", src)
    padded, plain = _methods(result, ".fmt()")
    (caller,) = _methods(result, ".caller()")
    (named,) = _methods(result, ".named()")
    calls = {(s, t) for s, t, _ in _calls(result)}
    # `fmt(s)` would leave fmt(Int, String)'s `text` without an argument.
    assert (caller["id"], plain["id"]) in calls
    assert (caller["id"], padded["id"]) not in calls
    # Both fit `fmt(text = s)`; the first declared stands in.
    assert (named["id"], padded["id"]) in calls


def test_named_argument_literal_types_pick_the_overload(tmp_path: Path) -> None:
    src = """package demo
class Opt {
    fun put(level: Int) {}
    fun put(name: String) {}
    fun put(flag: Boolean) {}
    fun caller() { put(name = "x"); put(flag = true) }
}
"""
    result = _extract(tmp_path, "Opt.kt", src)
    by_int, by_string, by_bool = _methods(result, ".put()")
    (caller,) = _methods(result, ".caller()")
    targets = {t for s, t, _ in _calls(result) if s == caller["id"]}
    assert targets == {by_string["id"], by_bool["id"]}


def test_spread_call_named_argument_type_picks_the_overload(tmp_path: Path) -> None:
    src = """package demo
class Batch {
    fun many(vararg xs: Int, flag: Int) {}
    fun many(vararg xs: Int, flag: Boolean) {}
    fun caller(items: IntArray) { many(*items, flag = true) }
}
"""
    result = _extract(tmp_path, "Batch.kt", src)
    by_int, by_bool = _methods(result, ".many()")
    (caller,) = _methods(result, ".caller()")
    targets = {t for s, t, _ in _calls(result) if s == caller["id"]}
    assert targets == {by_bool["id"]}


def test_positional_argument_after_named_one_takes_the_next_parameter(tmp_path: Path) -> None:
    src = """package demo
class Pair {
    fun put(key: Int, value: String) {}
    fun put(key: Int, value: Boolean) {}
    fun caller() { put(key = 1, true) }
}
"""
    result = _extract(tmp_path, "Pair.kt", src)
    by_string, by_bool = _methods(result, ".put()")
    (caller,) = _methods(result, ".caller()")
    targets = {t for s, t, _ in _calls(result) if s == caller["id"]}
    assert targets == {by_bool["id"]}


def test_trailing_lambda_skips_an_overload_whose_last_parameter_is_not_a_function(tmp_path: Path) -> None:
    src = """package demo
class Proc {
    fun process(n: Int) {}
    fun process(block: () -> Unit) {}
    fun caller() { process { } }
}
"""
    result = _extract(tmp_path, "Proc.kt", src)
    by_int, by_block = _methods(result, ".process()")
    (caller,) = _methods(result, ".caller()")
    calls = {(s, t) for s, t, _ in _calls(result)}
    # A lambda cannot be an Int.
    assert (caller["id"], by_block["id"]) in calls
    assert (caller["id"], by_int["id"]) not in calls
