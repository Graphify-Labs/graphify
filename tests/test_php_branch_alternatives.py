"""PHP receivers that can hold one of several related classes the code itself shows.

An `if`/`else` builds a subclass in one arm and the base in the other, and the object is
handed through untyped parameters to a method that calls `$request->getName()`, a method only
the subclass has. Typing the receiver as the two classes' common base loses the call; each
class actually passed is kept instead, and the call binds on each one that has the method. A
sibling subclass nobody passes there, and an unrelated class with the same method name, are
never reached.
"""
from __future__ import annotations

import importlib

import pytest

from graphify.extract import extract

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("tree_sitter_php") is None,
    reason="tree_sitter_php not installed",
)

REQ = "<?php\nclass Req {\n    public function send() { return 1; }\n}\n"
MULTI = "<?php\nclass MultiReq extends Req {\n    public function getName() { return 'm'; }\n}\n"
SIBLING = "<?php\nclass StreamReq extends Req {\n    public function getName() { return 's'; }\n}\n"
OTHER = "<?php\nclass Unrelated {\n    public function getName() { return 'u'; }\n}\n"
CLIENT = ("<?php\nclass Client {\n    public function add($req) { $this->queue($req); }\n"
          "    public function queue($request) { $request->getName(); }\n}\n")


def _targets(tmp_path, json_body: str, caller: str = "queue", callee: str = ".getName()"):
    files = {"Req.php": REQ, "MultiReq.php": MULTI, "StreamReq.php": SIBLING, "Unrelated.php": OTHER,
             "Client.php": CLIENT,
             "Json.php": "<?php\nclass Json {\n    public function fetch($parallel, Client $c) {\n"
                         + json_body + "\n    }\n}\n"}
    for name, body in files.items():
        (tmp_path / name).write_text(body, encoding="utf-8")
    result = extract([tmp_path / n for n in files], cache_root=tmp_path / "graphify-out", parallel=False)
    node = {n["id"]: n for n in result["nodes"]}
    edges = [e for e in result["edges"] if e["relation"] == "calls"
             and str(node[e["source"]]["label"]) == f".{caller}()" and node[e["target"]]["label"] == callee]
    assert all(e["confidence"] == "INFERRED" for e in edges), edges
    return {str(node[e["target"]].get("source_file", "")).rsplit("/", 1)[-1] for e in edges}


def test_a_subclass_built_in_one_arm_is_reached_through_untyped_parameters(tmp_path):
    body = ("        if ($parallel) { $req = new MultiReq(); } else { $req = new Req(); }\n"
            "        $c->add($req);")
    assert _targets(tmp_path, body) == {"MultiReq.php"}


def test_a_reassigned_local_keeps_only_its_last_value(tmp_path):
    body = "        $req = new MultiReq();\n        $req = new Req();\n        $c->add($req);"
    assert _targets(tmp_path, body) == set()


def test_a_call_inside_an_arm_sees_only_that_arm(tmp_path):
    body = ("        if ($parallel) { $req = new Req(); $c->add($req); }\n"
            "        else { $req = new MultiReq(); }")
    assert _targets(tmp_path, body) == set()


def test_an_arm_whose_value_is_unknown_claims_no_alternatives(tmp_path):
    body = ("        if ($parallel) { $req = new MultiReq(); } else { $req = make_request(); }\n"
            "        $c->add($req);")
    assert _targets(tmp_path, body) == set()


def test_each_caller_of_an_untyped_parameter_counts(tmp_path):
    body = "        $c->add(new MultiReq());\n        $c->add(new Req());"
    assert _targets(tmp_path, body) == {"MultiReq.php"}


def test_an_unknown_arm_keeps_the_class_the_last_value_gives(tmp_path):
    # As before alternatives: the nearest value still types the parameter.
    body = ("        if ($parallel) { $req = make_request(); } else { $req = new MultiReq(); }\n"
            "        $c->add($req);")
    assert _targets(tmp_path, body) == {"MultiReq.php"}


@pytest.mark.parametrize("body", [
    "$req = new MultiReq(); if ($parallel) { $req = new Req(); }",
    "$req = new MultiReq(); if ($parallel) { $req = new Req(); } elseif ($c) { $req = new Req(); }",
    "$req = new MultiReq(); if ($parallel) { $req = new Req(); } else { log_it(); }",
    "$req = new MultiReq(); if ($parallel) { if ($c) { $req = new Req(); } } else { $req = new Req(); }",
    "$req = new MultiReq(); if ($parallel) { $req = new Req(); } else if ($c) { $req = new Req(); }",
    "if ($req = new MultiReq()) { if ($parallel) { $req = new Req(); } }",
    "$req = new MultiReq(); if ($parallel) $req = new Req();",
], ids=["no-else", "elseif", "silent-else", "nested", "else-if", "condition", "no-braces"])
def test_a_value_an_if_may_leave_alone_survives_it(tmp_path, body):
    # Only the assigning arm's class was kept, though that arm may never run.
    assert _targets(tmp_path, f"        {body}\n        $c->add($req);") == {"MultiReq.php"}


@pytest.mark.parametrize("body", [
    "$req = new MultiReq(); if ($parallel) { $req = new Req(); } else { $req = new Req(); }",
    "$req = new MultiReq(); if ($parallel) { $req = new Req(); } elseif ($c) { $req = new Req(); } "
    "else { $req = new Req(); }",
    "$req = new MultiReq(); if ($parallel) { $req = new Req(); } "
    "else { if ($c) { $req = new Req(); } else { $req = new Req(); } }",
    "$req = new MultiReq(); if ($parallel) { $req = new Req(); } $req = new Req();",
    "$req = new MultiReq(); if ($req = new Req()) { log_it(); }",
], ids=["both-arms", "elseif-else", "nested-both", "assigned-after", "condition"])
def test_a_value_every_path_replaces_is_gone(tmp_path, body):
    assert _targets(tmp_path, f"        {body}\n        $c->add($req);") == set()


def test_a_parameter_an_if_may_leave_alone_keeps_its_type(tmp_path):
    body = "return 1; }\n    public function run(MultiReq $req, $parallel, Client $c) {\n" \
           "        if ($parallel) { $req = new Req(); }\n        $c->add($req);"
    assert _targets(tmp_path, body) == {"MultiReq.php"}


def test_a_call_in_one_arm_ignores_the_other_arms_value(tmp_path):
    body = ("        $req = new Req();\n"
            "        if ($parallel) { $req = new MultiReq(); } else { $c->add($req); }")
    assert _targets(tmp_path, body) == set()


@pytest.mark.parametrize("body", [
    "$req = new Req(); if ($parallel) { $req = new MultiReq(); }",
    "if ($parallel) { $req = new MultiReq(); }",
], ids=["earlier-value", "no-earlier-value"])
def test_the_class_an_arm_assigns_survives_the_if(tmp_path, body):
    assert _targets(tmp_path, f"        {body}\n        $c->add($req);") == {"MultiReq.php"}


def test_a_call_after_the_assignment_in_an_arm_ignores_the_earlier_value(tmp_path):
    body = "        $req = new MultiReq();\n        if ($parallel) { $req = new Req(); $c->add($req); }"
    assert _targets(tmp_path, body) == set()


def test_an_annotation_in_an_arm_counts_only_there(tmp_path):
    body = ("        $req = new MultiReq();\n        if ($parallel) {\n            /** @var Req $req */\n"
            "            $req = build();\n        }\n        $c->add($req);")
    assert _targets(tmp_path, body) == {"MultiReq.php"}


def test_an_untyped_parameter_an_if_may_reassign_keeps_what_callers_pass(tmp_path):
    body = "$this->run(new MultiReq(), 1, $c); }\n    public function run($req, $parallel, Client $c) {\n" \
           "        if ($parallel) { $req = new Req(); }\n        $c->add($req);"
    assert _targets(tmp_path, body) == {"MultiReq.php"}


@pytest.mark.parametrize("body", [
    "$req = new Req(); if ($parallel) { $req = new MultiReq(); $c->log(); return; }",
    "$req = new Req(); if ($parallel) { $req = new MultiReq(); throw new Oops($req); }",
    "$req = new Req(); if ($parallel) { $req = new MultiReq(); exit(1); }",
    "$req = new Req(); if ($parallel): $req = new MultiReq(); return; endif;",
    "$req = new MultiReq(); if ($parallel) { return; } else { $req = new Req(); }",
    "$req = new Req(); if ($parallel) { if ($c) { $req = new MultiReq(); return; } }",
], ids=["return", "throw", "exit", "colon-block", "other-arm-left", "nested"])
def test_an_arm_that_leaves_the_function_hands_nothing_on(tmp_path, body):
    assert _targets(tmp_path, f"        {body}\n        $c->add($req);") == set()


def test_a_caught_throw_hands_its_value_on(tmp_path):
    body = ("        $req = new Req();\n"
            "        try { if ($parallel) { $req = new MultiReq(); throw new Oops(); } } catch (Oops $e) { }\n"
            "        $c->add($req);")
    assert _targets(tmp_path, body) == {"MultiReq.php"}
