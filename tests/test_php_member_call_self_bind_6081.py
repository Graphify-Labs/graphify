"""A PHP member call on another object never binds to the caller's own method (#6081).

`$this->service->post()` inside `Controller::post()` was looked up in the file's
bare-name map before the PHP receiver resolver ran, so it matched the enclosing
class's own `post`: a false EXTRACTED self-loop, and `Service::post()` lost its
caller. Member calls whose receiver is not `$this` now defer to the receiver-typed
resolver; `$this->helper()` still binds in-file.
"""
from __future__ import annotations

import importlib

import pytest

from graphify.extract import extract

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("tree_sitter_php") is None,
    reason="tree_sitter_php not installed",
)

SERVICE = (
    "<?php\nnamespace App;\n\nfinal class Service\n{\n"
    "    public function post(int $id): int { return $id; }\n}\n"
)


def _calls(tmp_path, files: dict[str, str]):
    for name, body in files.items():
        (tmp_path / name).write_text(body, encoding="utf-8")
    result = extract([tmp_path / n for n in files],
                     cache_root=tmp_path / "graphify-out", parallel=False)
    node = {n["id"]: (n["label"], n.get("source_file", "").rsplit("/", 1)[-1])
            for n in result["nodes"]}
    return [(node.get(e["source"]), node.get(e["target"]), e["confidence"])
            for e in result["edges"] if e["relation"] == "calls"]


def test_promoted_property_call_reaches_the_service_not_the_caller(tmp_path):
    calls = _calls(tmp_path, {
        "Service.php": SERVICE,
        "Controller.php": (
            "<?php\nnamespace App;\n\nfinal class Controller\n{\n"
            "    public function __construct(private readonly Service $service) {}\n\n"
            "    public function post(int $id): int\n    {\n"
            "        return $this->service->post($id);\n    }\n}\n"
        ),
    })
    ctrl, svc = (".post()", "Controller.php"), (".post()", "Service.php")
    assert not any(src == ctrl and tgt == ctrl for src, tgt, _ in calls), calls
    assert any(src == ctrl and tgt == svc for src, tgt, _ in calls), calls


def test_untyped_receiver_gets_no_self_loop(tmp_path):
    calls = _calls(tmp_path, {
        "Controller.php": (
            "<?php\nclass Controller\n{\n"
            "    public function post($client)\n    {\n"
            "        return $client->post();\n    }\n}\n"
        ),
    })
    assert not any(src == tgt for src, tgt, _ in calls), calls


def test_this_method_call_still_binds_in_file(tmp_path):
    calls = _calls(tmp_path, {
        "Controller.php": (
            "<?php\nclass Controller\n{\n"
            "    public function post(): void { $this->helper(); }\n"
            "    private function helper(): void {}\n}\n"
        ),
    })
    assert any(src and src[0] == ".post()" and tgt and tgt[0] == ".helper()"
               for src, tgt, _ in calls), calls
