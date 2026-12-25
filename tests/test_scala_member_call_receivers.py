"""Scala `x.m()` binds to the method of x's type, not to any `m` in the file.

Every expected target was checked by compiling the Scala and running it.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from graphify.extract import extract, extract_scala

TYPES = """
class Repo { def save(i: Int): Int = i }
class Other { def save(i: Int): Int = i }
object Util { def save(i: Int): Int = i }
"""


def _calls(path: Path, code: str) -> set[tuple[str, str]]:
    src = path / "app.scala"
    src.write_text(code, encoding="utf-8")
    result = extract_scala(src)
    assert "error" not in result
    label = {n["id"]: n["label"].strip("().") for n in result["nodes"]}
    owner = {e["target"]: label[e["source"]] for e in result["edges"] if e["relation"] == "method"}

    def name(nid: str) -> str:
        return f"{owner[nid]}.{label[nid]}" if nid in owner else label[nid]

    return {(name(e["source"]), name(e["target"])) for e in result["edges"] if e["relation"] == "calls"}


@pytest.mark.parametrize("member, target", [
    ("def save(i: Int): Int = repo.save(i)", "Repo.save"),
    ("def run(r: Other): Int = r.save(1)", "Other.save"),
    ("def run(r: => Other): Int = r.save(1)", "Other.save"),
    ("def run(): Int = { val r = new Other; r.save(1) }", "Other.save"),
    ("val r: Other = null; def run(): Int = this.r.save(1)", "Other.save"),
    ("def r: Other = new Other; def run(): Int = r.save(1)", "Other.save"),
    ("def run(): Int = (new Other).save(1)", "Other.save"),
    ("def run(): Int = Util.save(1)", "Util.save"),
    ("def run(): Int = implied.save(1)", "Other.save"),
    ("def run(repo: Other): Int = repo.save(1)", "Other.save"),
    ("def run(x: Any): Int = x match { case repo: Other => repo.save(1) }", "Other.save"),
    ("def run(xs: List[Other]) = xs.map((repo: Other) => repo.save(1))", "Other.save"),
])
def test_call_binds_to_the_receivers_type(tmp_path, member, target):
    code = f"{TYPES}class C(repo: Repo)(implicit val implied: Other) {{ {member} }}\n"
    caller = "C.save" if "def save" in member else "C.run"
    assert {t for c, t in _calls(tmp_path, code) if c == caller} == {target}


@pytest.mark.parametrize("body", [
    "{ val repo = find(); repo.save(1) }",
    "xs.map(repo => repo.save(1))",
    "xs.map { repo => val n = 1; repo.save(n) }",
    "xs match { case List(repo) => repo.save(1) }",
    "for (repo <- xs) yield repo.save(1)",
    "{ val (repo, n) = pair; repo.save(n) }",
    "find().save(1)",
])
def test_untyped_receiver_gets_no_edge(tmp_path, body):
    """`repo` is a typed parameter of the class, but a nearer untyped one hides it."""
    code = f"{TYPES}class C(repo: Repo) {{ def save(i: Int): Int = i; def run(xs: List[Other]) = {body} }}\n"
    assert not {t for c, t in _calls(tmp_path, code) if c == "C.run" and t.endswith(".save")}


@pytest.mark.parametrize("receiver_type, wrapper", [
    ("java.util.concurrent.Semaphore", "Semaphore"),
    ("A", "Box[A]"),
])
def test_type_from_elsewhere_is_not_the_class_of_that_name(tmp_path, receiver_type, wrapper):
    code = f"class A {{ def go(i: Int): Int = i }}\nclass {wrapper}(x: {receiver_type}) {{ def go(i: Int): Int = x.go(i) }}\n"
    assert _calls(tmp_path, code) == set()


def test_a_class_nested_elsewhere_is_not_the_imported_one(tmp_path):
    calls = _calls(tmp_path, """
import ext.Service
object Fake { class Service { def post(i: Int): Int = i } }
class C(service: Service) {
  def typed(): Int = service.post(1)
  def made(): Int = new Service().post(1)
}
""")
    assert calls == set()


def test_own_instance_calls_follow_the_class_and_its_bases(tmp_path):
    calls = _calls(tmp_path, """
trait Base { def go(i: Int): Int = i }
class Child extends Base { self =>
  def viaThis(): Int = this.go(1)
  def viaSuper(): Int = super.go(1)
  def viaAlias(): Int = self.go(1)
  def viaOuter(): Int = Child.this.go(1)
}
class Unrelated { def go(i: Int): Int = i }
""")
    assert calls == {(f"Child.via{how}", "Base.go") for how in ("This", "Super", "Alias", "Outer")}


def test_inherited_twice_runs_the_override(tmp_path):
    """`P` is listed last, but `Q`, which `R` brings in, overrides it."""
    calls = _calls(tmp_path, """
trait P { def go(i: Int): Int = i }
trait Q extends P { override def go(i: Int): Int = i }
class R extends Q
class Mix extends R with P {
  def viaThis(): Int = this.go(1)
  def viaSuper(): Int = super.go(1)
}
class C { def typed(m: Mix): Int = m.go(1) }
""")
    assert calls == {("Mix.viaThis", "Q.go"), ("Mix.viaSuper", "Q.go"), ("C.typed", "Q.go")}


@pytest.mark.parametrize("header, target", [
    ("class C extends Left with Right", "Right.go"),
    ("class C extends Right with Left", "Left.go"),
    ("class C extends Both with Left", "Right.go"),
    ("class C extends Impl with Declares", "Impl.go"),
])
def test_unrelated_overrides_follow_the_trait_order(tmp_path, header, target):
    """The rightmost trait wins, unless it was already mixed in or only declares the method."""
    calls = _calls(tmp_path, f"""
trait Root {{ def go(i: Int): Int = i }}
trait Left extends Root {{ override def go(i: Int): Int = i }}
trait Right extends Root {{ override def go(i: Int): Int = i }}
class Both extends Left with Right
trait Declares {{ def go(i: Int): Int }}
class Impl {{ def go(i: Int): Int = i }}
{header} {{
  def viaThis(): Int = this.go(1)
  def viaSuper(): Int = super.go(1)
}}
""")
    assert {t for c, t in calls if c == "C.viaThis"} == {target}
    if "Declares" not in header:
        assert {t for c, t in calls if c == "C.viaSuper"} == {target}


def test_long_inheritance_chain(tmp_path):
    chain = "\n".join(f"class C{i} extends C{i - 1}" for i in range(1, 1500))
    calls = _calls(tmp_path, f"""
class C0 {{ def go(i: Int): Int = i }}
{chain}
class C extends C1499 {{ def run(): Int = this.go(1) }}
""")
    assert calls == {("C.run", "C0.go")}


def test_inherited_field_hides_an_outer_name(tmp_path):
    calls = _calls(tmp_path, f"""{TYPES}
trait HasRepo {{ val repo: Other = new Other }}
class Outer(repo: Repo) {{
  class In extends HasRepo {{
    def viaName(): Int = repo.save(1)
    def viaThis(): Int = this.repo.save(1)
  }}
}}
""")
    assert calls == {("In.viaName", "Other.save"), ("In.viaThis", "Other.save")}


def test_super_of_a_named_parent(tmp_path):
    calls = _calls(tmp_path, """
class A { def go(i: Int): Int = i }
trait T extends A { override def go(i: Int): Int = i }
class C extends A with T { def run(): Int = super[A].go(1) }
""")
    assert calls == {("C.run", "A.go")}


@pytest.mark.parametrize("code", [
    # `self` is also an Other, whose override is the one that runs.
    "trait Other extends Base { override def go(i: Int): Int = i }\n"
    "trait C extends Base { self: Other => def run(): Int = self.go(1) }",
    "class C { def run(): Int = new Base { override def go(i: Int): Int = 0; val n = this.go(1) }.n }",
])
def test_override_this_file_cannot_place_gets_no_edge(tmp_path, code):
    calls = _calls(tmp_path, f"trait Base {{ def go(i: Int): Int = i }}\n{code}\n")
    assert not {t for _, t in calls if t.endswith(".go")}


def test_real_recursion_keeps_its_self_loop(tmp_path):
    calls = _calls(tmp_path, "class C { def go(i: Int): Int = if (i == 0) 0 else this.go(i - 1) }\n")
    assert calls == {("C.go", "C.go")}


def test_nested_class_construction_is_kept(tmp_path):
    calls = _calls(tmp_path, """
object Shapes { case class Circle(r: Int) }
class C { def run() = Shapes.Circle(1) }
""")
    assert calls == {("C.run", "Circle")}


def test_receiver_declared_in_another_file_gets_no_wrong_edge(tmp_path):
    files = {
        "Service.scala": "class Service { def post(i: Int): Int = i }\n",
        "Controller.scala": "class Controller(s: Service) { def post(i: Int): Int = s.post(i) }\n",
        "Unrelated.scala": "class Unrelated { def post(i: Int): Int = i }\n",
    }
    for name, code in files.items():
        (tmp_path / name).write_text(code, encoding="utf-8")
    result = extract([tmp_path / name for name in files], cache_root=tmp_path)
    assert [e for e in result["edges"] if e["relation"] == "calls"] == []
