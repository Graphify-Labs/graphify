"""A Ruby `x.m()` call binds by the class of `x`, never by the method name alone.

The file-wide name lookup linked `def save(record) = record.save` to itself and
`items.size` to any `size` in the file, both tagged EXTRACTED.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from graphify.extract import extract


def _calls(tmp_path: Path, **files: str) -> set[tuple[str, str]]:
    paths = []
    for stem, text in files.items():
        path = tmp_path / f"{stem}.rb"
        path.write_text(text, encoding="utf-8")
        paths.append(path)
    result = extract(paths, root=tmp_path, cache_root=tmp_path / "cache")
    return {(e["source"], e["target"]) for e in result["edges"] if e["relation"] == "calls"}


SERVICE = "class Service\n  def post(i)\n    i\n  end\nend\n"


@pytest.mark.parametrize("body", [
    "@service.post(i)",
    "@service&.post(i)",
    "i.post(1)",
    "i.owner.post(1)",
    "[i].each { |x| x.post(1) }",
    "super.post(1)",
])
def test_delegating_method_does_not_call_itself(tmp_path, body):
    calls = _calls(tmp_path, a=SERVICE + f"class Controller\n  def post(i)\n    {body}\n  end\nend\n")
    assert calls == set()


def test_untyped_receiver_does_not_bind_to_a_same_named_method(tmp_path):
    calls = _calls(tmp_path, a=(
        "class Basket\n  def size\n    1\n  end\nend\n"
        "def total(items)\n  items.size\nend\n"
    ))
    assert calls == set()


def test_typed_local_binds_to_its_class_in_the_same_file(tmp_path):
    calls = _calls(tmp_path, a=SERVICE + (
        "class Controller\n  def post(i)\n    s = Service.new\n    s.post(i)\n  end\nend\n"
    ))
    assert calls == {
        ("a_controller_post", "a_service"),
        ("a_controller_post", "a_service_post"),
    }


def test_self_and_bare_calls_still_bind_and_recursion_is_kept(tmp_path):
    calls = _calls(tmp_path, a=(
        "class Tree\n  def walk(n)\n    self.visit(n)\n    mark(n)\n    walk(n - 1)\n  end\n"
        "  def visit(n)\n    n\n  end\n  def mark(n)\n    n\n  end\nend\n"
    ))
    assert calls == {
        ("a_tree_walk", "a_tree_visit"),
        ("a_tree_walk", "a_tree_mark"),
        ("a_tree_walk", "a_tree_walk"),
    }


def test_self_class_call_binds_to_a_singleton_method(tmp_path):
    calls = _calls(tmp_path, a=(
        "class Base\n  def self.shared\n    1\n  end\nend\n"
        "class Url < Base\n  def self.escape(s)\n    s\n  end\n"
        "  class << self\n    def limit\n      9\n    end\n  end\n"
        "  def to_s\n    self.class.escape(self.class.limit)\n    self.class.shared\n  end\nend\n"
    ))
    assert calls == {
        ("a_url_to_s", "a_url_escape"),
        ("a_url_to_s", "a_url_limit"),
        ("a_url_to_s", "a_base_shared"),
    }


def test_self_class_call_does_not_bind_to_an_instance_method(tmp_path):
    calls = _calls(tmp_path, a=(
        "class Url\n  def name\n    self.class.name\n  end\n"
        "  def label\n    self.class.name\n  end\nend\n"
    ))
    assert calls == set()


def test_instance_method_does_not_hide_an_inherited_singleton_method(tmp_path):
    calls = _calls(tmp_path, a=(
        "class Base\n  def self.limit\n    9\n  end\nend\n"
        "class Url < Base\n  def limit\n    self.class.limit\n  end\nend\n"
    ))
    assert calls == {("a_url_limit", "a_base_limit")}


def test_own_singleton_method_wins_when_an_instance_method_shares_its_name(tmp_path):
    calls = _calls(tmp_path, a=(
        "class Base\n  def self.limit\n    9\n  end\nend\n"
        "class Url < Base\n  def self.limit\n    8\n  end\n"
        "  def limit\n    1\n  end\n  def to_s\n    self.class.limit\n  end\nend\n"
    ))
    assert calls == {("a_url_to_s", "a_url_limit")}


def test_self_class_in_a_module_is_the_including_class(tmp_path):
    calls = _calls(tmp_path, a=(
        "module Worker\n  def self.settings\n    1\n  end\n"
        "  def run\n    self.class.settings\n  end\nend\n"
    ))
    assert calls == set()


def test_self_class_in_a_singleton_method_is_not_the_class_itself(tmp_path):
    calls = _calls(tmp_path, a=(
        "class Url\n  def self.limit\n    9\n  end\n"
        "  def self.build\n    self.class.limit\n  end\nend\n"
    ))
    assert calls == set()


@pytest.mark.parametrize("body", [
    "Service.new.post(i)",
    "Service.new(i).post(i)",
    "Service.new(i)&.post(i)",
    "Service.new { |s| s }.post(i)",
    "[i].each { |x| Service.new(x).post(x) }",
])
def test_call_on_a_new_instance_binds_to_its_class(tmp_path, body):
    caller = f"class Controller\n  def post(i)\n    {body}\n  end\nend\n"
    decoy = "class Decoy\n  def post(i)\n    i\n  end\nend\n"
    expected = {"service", "service_post"}

    same_file = _calls(tmp_path, a=SERVICE + caller + decoy)
    assert same_file == {("a_controller_post", f"a_{t}") for t in expected}

    cross_file = _calls(tmp_path, s=SERVICE, c=caller + decoy)
    assert cross_file == {("c_controller_post", f"s_{t}") for t in expected}


@pytest.mark.parametrize("body", [
    "Billing::Service.new(i).post(i)",
    "::Billing::Service.new(i).post(i)",
    "s = Billing::Service.new(i)\n    s.post(i)",
])
def test_namespaced_new_instance_binds_by_its_whole_path(tmp_path, body):
    calls = _calls(
        tmp_path,
        b=f"module Billing\n{SERVICE}end\n",
        s=f"module Shipping\n{SERVICE}end\n",
        c=f"class Controller\n  def go(i)\n    {body}\n  end\nend\n",
    )
    assert calls == {
        ("c_controller_go", "b_billing_service"),
        ("c_controller_go", "b_billing_service_post"),
    }


@pytest.mark.parametrize("body", [
    "Vendor::Service.new(i).post(i)",
    "s = Vendor::Service.new(i)\n    s.post(i)",
])
def test_namespaced_new_instance_does_not_bind_by_its_last_segment(tmp_path, body):
    calls = _calls(tmp_path, s=SERVICE, c=(
        f"class Controller\n  def go(i)\n    {body}\n  end\nend\n"
    ))
    assert calls == set()


def test_new_instance_of_an_ambiguous_class_stays_unresolved(tmp_path):
    calls = _calls(
        tmp_path,
        b=f"module Billing\n{SERVICE}end\n",
        s=f"module Shipping\n{SERVICE}end\n",
        c="class Controller\n  def go(i)\n    Service.new(i).post(i)\n  end\nend\n",
    )
    assert calls == set()


@pytest.mark.parametrize("body", [
    "Service.new(i).owner.post(i)",
    "Service.new(i).missing",
])
def test_only_a_method_of_the_new_instance_binds(tmp_path, body):
    calls = _calls(tmp_path, a=SERVICE + (
        "class Decoy\n  def missing\n    1\n  end\nend\n"
        f"class Controller\n  def go(i)\n    {body}\n  end\nend\n"
    ))
    assert calls == {("a_controller_go", "a_service")}


def test_new_instance_binds_to_an_inherited_method(tmp_path):
    calls = _calls(tmp_path, a=SERVICE + (
        "class Refund < Service\nend\n"
        "class Controller\n  def go(i)\n    Refund.new(i).post(i)\n  end\nend\n"
    ))
    assert calls == {("a_controller_go", "a_refund"), ("a_controller_go", "a_service_post")}


@pytest.mark.parametrize("body", [
    "Service.new(i).post(i)",
    "s = Service.new(i)\n    s.post(i)",
])
def test_instance_call_does_not_bind_to_a_singleton_method(tmp_path, body):
    calls = _calls(tmp_path, a=(
        "class Service\n  def self.post(i)\n    i\n  end\nend\n"
        f"class Controller\n  def go(i)\n    {body}\n  end\nend\n"
    ))
    assert calls == {("a_controller_go", "a_service")}


def test_new_instance_binds_when_class_and_instance_methods_share_a_name(tmp_path):
    # `def self.post(i) = new(i).post` beside `def post`: one node stands for both.
    calls = _calls(tmp_path, a=(
        "class Service\n  def self.post(i)\n    new(i).post\n  end\n"
        "  def post\n    1\n  end\nend\n"
        "class Controller\n  def go(i)\n    Service.new(i).post\n  end\nend\n"
    ))
    assert calls == {("a_controller_go", "a_service"), ("a_controller_go", "a_service_post")}
