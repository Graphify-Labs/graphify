"""PHP calls typed to a base class also reach its subclasses' overrides.

Legacy PHP builds one service per payment method through a factory (`new CardPayment()`,
`new CashPayment()`) and hands it on typed as the base class. A call typed to the base
therefore runs whichever subclass the factory chose, so the subclasses' overrides get an
INFERRED edge next to the base method's own. Only an override a factory can hand out is
reached: one some non-test function returns an object of (or of a subclass that inherits
it). A subclass nothing returns (a handler a dispatcher builds from a string, a test
double) is not. A class outside the hierarchy that defines the same method is never
reached, and a non-virtual `parent::`/`self::` call stays on the one method it names.
"""
from __future__ import annotations

import importlib

import pytest

from graphify.extract import extract

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("tree_sitter_php") is None,
    reason="tree_sitter_php not installed",
)

BASE = "<?php\nclass Payment {\n    public function is_refundable() { return true; }\n}\n"
CARD = "<?php\nclass CardPayment extends Payment {\n    public function is_refundable() { return false; }\n}\n"
CASH = "<?php\nclass CashPayment extends Payment {\n    public function is_refundable() { return false; }\n}\n"
OTHER = "<?php\nclass Unrelated {\n    public function is_refundable() { return true; }\n}\n"
FACTORY = ("<?php\nclass PaymentFactory {\n    function card() { return new CardPayment(); }\n"
           "    function cash() { return new CashPayment(); }\n}\n")
HIERARCHY = {"Payment.php": BASE, "CardPayment.php": CARD, "CashPayment.php": CASH, "Unrelated.php": OTHER,
             "PaymentFactory.php": FACTORY}


def _edges(tmp_path, files: dict[str, str], caller: str = "run", callee: str = ".is_refundable()"):
    """{target file: confidence} for every `callee` that `caller` calls."""
    files = {**HIERARCHY, **files}
    for name, body in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(body, encoding="utf-8")
    result = extract([tmp_path / n for n in files], cache_root=tmp_path / "graphify-out", parallel=False)
    node = {n["id"]: n for n in result["nodes"]}
    return {str(node[e["target"]].get("source_file", "")).rsplit("/", 1)[-1]: e["confidence"]
            for e in result["edges"] if e["relation"] == "calls"
            and str(node[e["source"]]["label"]) == f".{caller}()" and node[e["target"]]["label"] == callee}


def test_a_call_typed_to_the_base_reaches_every_override(tmp_path):
    assert _edges(tmp_path, {"Page.php": (
        "<?php\nclass Page {\n    function run(Payment $r) { $r->is_refundable(); }\n}\n")}) == {
        "Payment.php": "INFERRED", "CardPayment.php": "INFERRED", "CashPayment.php": "INFERRED"}


def test_this_in_the_base_reaches_the_overrides(tmp_path):
    base = ("<?php\nclass Payment {\n    public function is_refundable() { return true; }\n"
            "    function run() { $this->is_refundable(); }\n}\n")
    assert _edges(tmp_path, {"Payment.php": base}) == {
        "Payment.php": "EXTRACTED", "CardPayment.php": "INFERRED", "CashPayment.php": "INFERRED"}


def test_a_grandchild_override_is_reached(tmp_path):
    assert _edges(tmp_path, {
        "GiftCardPayment.php": ("<?php\nclass GiftCardPayment extends CardPayment {\n"
                                "    public function is_refundable() { return true; }\n"
                                "    static function make() { return new GiftCardPayment(); }\n}\n"),
        "Page.php": "<?php\nclass Page {\n    function run(Payment $r) { $r->is_refundable(); }\n}\n",
    }) == {"Payment.php": "INFERRED", "CardPayment.php": "INFERRED", "CashPayment.php": "INFERRED",
           "GiftCardPayment.php": "INFERRED"}


def test_a_method_only_the_subclasses_define_is_reached_from_the_base(tmp_path):
    base = "<?php\nclass Payment {\n    function run() { $this->is_refundable(); }\n}\n"
    assert _edges(tmp_path, {"Payment.php": base}) == {
        "CardPayment.php": "INFERRED", "CashPayment.php": "INFERRED"}


def test_a_call_typed_to_a_subclass_does_not_reach_its_siblings(tmp_path):
    assert _edges(tmp_path, {"Page.php": (
        "<?php\nclass Page {\n    function run(CardPayment $r) { $r->is_refundable(); }\n}\n")}) == {
        "CardPayment.php": "INFERRED"}


def test_parent_and_self_calls_stay_on_the_method_they_name(tmp_path):
    card = ("<?php\nclass CardPayment extends Payment {\n    public function is_refundable() { return false; }\n"
           "    function run() { parent::is_refundable(); }\n}\n")
    assert _edges(tmp_path, {"CardPayment.php": card}) == {"Payment.php": "EXTRACTED"}
    base = ("<?php\nclass Payment {\n    public function is_refundable() { return true; }\n"
            "    function run() { self::is_refundable(); }\n}\n")
    assert _edges(tmp_path, {"Payment.php": base}) == {"Payment.php": "EXTRACTED"}


def test_an_inherited_override_is_reached_through_the_subclass_a_factory_returns(tmp_path):
    # Only GiftCardPayment is handed out; it runs CardPayment's override, not its own.
    factory = "<?php\nclass PaymentFactory {\n    function card() { return new GiftCardPayment(); }\n}\n"
    assert _edges(tmp_path, {
        "PaymentFactory.php": factory,
        "GiftCardPayment.php": "<?php\nclass GiftCardPayment extends CardPayment {\n}\n",
        "Page.php": "<?php\nclass Page {\n    function run(Payment $r) { $r->is_refundable(); }\n}\n",
    }) == {"Payment.php": "INFERRED", "CardPayment.php": "INFERRED"}


def test_a_subclass_no_factory_returns_is_not_reached(tmp_path):
    # CashPayment is built only from a string and a test double only in a test: neither is handed out.
    factory = ("<?php\nclass PaymentFactory {\n    function card() { return new CardPayment(); }\n"
               "    function any($cls) { return new $cls(); }\n}\n")
    assert _edges(tmp_path, {
        "PaymentFactory.php": factory,
        "tests/FakePayment.php": ("<?php\nclass FakePayment extends Payment {\n"
                                 "    public function is_refundable() { return true; }\n"
                                 "    static function make() { return new FakePayment(); }\n}\n"),
        "Page.php": "<?php\nclass Page {\n    function run(Payment $r) { $r->is_refundable(); }\n}\n",
    }) == {"Payment.php": "INFERRED", "CardPayment.php": "INFERRED"}


def test_a_private_base_method_reaches_no_override(tmp_path):
    # PHP runs the declaring class's private method from its own code, whatever `$this` is.
    base = ("<?php\nclass Payment {\n    private function is_refundable() { return true; }\n"
            "    function run() { $this->is_refundable(); }\n}\n")
    assert _edges(tmp_path, {"Payment.php": base}) == {"Payment.php": "EXTRACTED"}


def test_this_reaches_the_overrides_when_ids_are_made_relative(tmp_path):
    # With the cache in the source root, as `graphify extract` runs, ids are rewritten
    # after extraction; the calls still named the old ones and reached no override.
    base = ("<?php\nclass Payment {\n    public function is_refundable() { return true; }\n"
            "    function run() { $this->is_refundable(); }\n}\n")
    for name, body in {**HIERARCHY, "Payment.php": base}.items():
        (tmp_path / name).write_text(body, encoding="utf-8")
    for _ in ("cold", "from the cache"):
        result = extract([tmp_path / n for n in HIERARCHY], cache_root=tmp_path, parallel=False)
        node = {n["id"]: n for n in result["nodes"]}
        assert {node[e["target"]]["source_file"] for e in result["edges"]
                if e["relation"] == "calls" and node[e["source"]]["label"] == ".run()"} == {
            "Payment.php", "CardPayment.php", "CashPayment.php"}


@pytest.mark.parametrize("make", [
    "function card(): Payment { return new CardPayment(); }",
    "/** @return Payment */\n    function card() { return new CardPayment(); }",
    "function card(): CardPayment { return build(); }",
], ids=["declared-base", "documented-base", "declared-subclass"])
def test_a_declared_return_type_hides_no_subclass(tmp_path, make):
    assert _edges(tmp_path, {
        "PaymentFactory.php": f"<?php\nclass PaymentFactory {{\n    {make}\n}}\n",
        "Page.php": "<?php\nclass Page {\n    function run(Payment $r) { $r->is_refundable(); }\n}\n",
    }) == {"Payment.php": "INFERRED", "CardPayment.php": "INFERRED"}
