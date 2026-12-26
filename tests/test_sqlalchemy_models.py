"""SQLAlchemy models: tables and other models named only as text."""
from __future__ import annotations

import json

import pytest

from graphify.affected import affected_nodes, load_graph
from graphify.extract import extract
from graphify.watch import _rebuild_code

_USER = '''from sqlalchemy.orm import Mapped, relationship
from .base import Base


class User(Base):
    __tablename__ = "users"
'''
_ORDER = '''from sqlalchemy import Column, ForeignKey, Integer
from .base import Base


class Order(Base):
    __tablename__ = "orders"
    user_id = Column(Integer, ForeignKey("users.id"))
'''
_SQL = "CREATE TABLE users (id int);\nCREATE TABLE orders (id int);\n"


def _write(tmp_path, files):
    paths = []
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        paths.append(path)
    return sorted(paths)


def _links(tmp_path, files):
    result = extract(_write(tmp_path, files), cache_root=tmp_path, parallel=False)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    return sorted(
        (labels[e["source"]], labels[e["target"]], e["context"])
        for e in result["edges"]
        if e.get("context") in ("orm_table", "foreign_key", "relationship")
    )


def _model(name, table, body="", head=""):
    return f'{head}\nclass {name}(Base):\n    __tablename__ = "{table}"\n{body}'


def test_model_is_linked_to_its_sql_table(tmp_path):
    assert _links(tmp_path, {"user.py": _USER, "s.sql": _SQL}) == [("User", "users", "orm_table")]


def test_table_link_without_final_newline_and_with_schema(tmp_path):
    files = {
        "m.py": _model("User", "users", '    __table_args__ = {"schema": "auth"}'),
        "s.sql": "CREATE TABLE auth.Users (id int);\nCREATE TABLE audit.users (id int);\n",
    }
    assert _links(tmp_path, files) == [("User", "auth.Users", "orm_table")]


def test_foreign_key_links_the_two_models(tmp_path):
    assert _links(tmp_path, {"user.py": _USER, "order.py": _ORDER}) == [
        ("Order", "User", "foreign_key")
    ]


def test_foreign_key_aliases_and_schema_prefix(tmp_path):
    files = {
        "user.py": _model("User", "users", '    __table_args__ = ({"schema": "auth"},)\n'),
        "a.py": _model("A", "a", '    u = sa.Column(sa.ForeignKey("auth.users.id"))\n',
                       "import sqlalchemy as sa\n"),
        "b.py": _model("B", "b", '    u: int = mapped_column(FK("auth.users.id"))\n',
                       "from sqlalchemy import ForeignKey as FK\n"),
    }
    assert _links(tmp_path, files) == [("A", "User", "foreign_key"), ("B", "User", "foreign_key")]


def test_relationship_and_quoted_annotations(tmp_path):
    files = {
        "a.py": _model("A", "a", '    x = relationship("Order")\n',
                       "from sqlalchemy.orm import relationship\n"),
        "b.py": _model("B", "b", '    x: Mapped["Order"]\n', "from sqlalchemy.orm import Mapped\n"),
        "c.py": _model("C", "c", '    x: so.Mapped[list["Order"]] = so.relationship()\n',
                       "import sqlalchemy.orm as so\n"),
        "order.py": _model("Order", "orders"),
    }
    assert _links(tmp_path, files) == [(n, "Order", "relationship") for n in "ABC"]


def test_foreign_key_wins_over_the_reverse_relationship(tmp_path):
    user = _USER + '    orders: Mapped[list["Order"]] = relationship()\n'
    assert _links(tmp_path, {"user.py": user, "order.py": _ORDER}) == [
        ("Order", "User", "foreign_key")
    ]


def test_two_tables_of_one_name_are_not_linked(tmp_path):
    files = {"a/user.py": _USER, "a/s.sql": _SQL, "b/s.sql": _SQL}
    assert _links(tmp_path, files) == []


def test_two_models_of_one_table_are_not_linked(tmp_path):
    files = {"a/user.py": _USER, "b/user.py": _USER, "a/s.sql": _SQL, "a/order.py": _ORDER}
    assert _links(tmp_path, files) == [("Order", "orders", "orm_table")]


def test_other_schema_is_not_linked(tmp_path):
    files = {
        "m.py": _model("User", "users", '    __table_args__ = {"schema": "auth"}\n'),
        "o.py": _ORDER,
        "s.sql": "CREATE TABLE users (id int);\n",
    }
    assert _links(tmp_path, files) == []


def test_unreadable_names_are_not_linked(tmp_path):
    files = {
        "m.py": 'P = "x_"\nclass User(Base):\n    __tablename__ = P + "users"\n',
        "s.py": _model("Acct", "accounts", "    __table_args__ = ARGS\n"),
        "o.py": _ORDER,
        "s.sql": "CREATE TABLE users (id int);\nCREATE TABLE accounts (id int);\n",
    }
    assert _links(tmp_path, files) == []


def test_django_and_local_names_are_not_linked(tmp_path):
    files = {
        "user.py": _USER,
        "d.py": _model("D", "d", '    u = models.ForeignKey("users.id")\n',
                       "from django.db import models\n"),
        "l.py": _model("L", "l", '    u = ForeignKey("users.id")\n    r = relationship("User")\n',
                       "from .fields import ForeignKey, relationship\n"),
        "r.py": _model("R", "r", '    r = relationship("User")\n    m: Mapped["User"]\n',
                       "from sqlalchemy.orm import relationship\nrelationship = make()\n"),
    }
    assert _links(tmp_path, files) == []


def test_a_second_class_of_that_name_blocks_relationship(tmp_path):
    files = {
        "a.py": _model("A", "a", '    x = relationship("Order")\n',
                       "from sqlalchemy.orm import relationship\n"),
        "order.py": _model("Order", "orders"),
        "other.py": "from sqlmodel import SQLModel\nclass Order(SQLModel, table=True):\n    id: int\n",
    }
    assert _links(tmp_path, files) == []


def test_non_model_class_is_not_a_source_or_target(tmp_path):
    files = {
        "mix.py": 'from sqlalchemy import ForeignKey\nclass Mix:\n    u = Column(ForeignKey("users.id"))\n',
        "user.py": _USER + '    s: Mapped["Schema"]\n',
        "schema.py": "class Schema:\n    pass\n",
    }
    assert _links(tmp_path, files) == []


def _graph(tmp_path):
    return json.loads((tmp_path / "graphify-out" / "graph.json").read_text(encoding="utf-8"))


def _contexts(tmp_path):
    data = _graph(tmp_path)
    labels = {n["id"]: n["label"] for n in data["nodes"]}
    return {
        (labels[e["source"]], labels[e["target"]], e["context"])
        for e in data.get("links", data.get("edges", []))
        if e.get("context") in ("orm_table", "foreign_key", "relationship")
    }


def test_affected_table_finds_models_and_incremental_keeps_links(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, {"user.py": _USER, "order.py": _ORDER, "base.py": "Base = object\n", "s.sql": _SQL})
    expected = {
        ("User", "users", "orm_table"),
        ("Order", "orders", "orm_table"),
        ("Order", "User", "foreign_key"),
    }
    assert _rebuild_code(tmp_path)
    assert _contexts(tmp_path) == expected

    graph = load_graph(tmp_path / "graphify-out" / "graph.json")
    table = next(n for n, d in graph.nodes(data=True) if d.get("label") == "users")
    hits = {graph.nodes[h.node_id]["label"] for h in affected_nodes(graph, table)}
    assert {"User", "Order"} <= hits

    order = tmp_path / "order.py"
    order.write_text(_ORDER + "    note = Column(Integer)\n", encoding="utf-8")
    assert _rebuild_code(tmp_path, changed_paths=[order])
    assert _contexts(tmp_path) == expected


def test_table_and_model_changes_refresh_unchanged_models(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, {"order.py": _ORDER, "base.py": "Base = object\n"})
    assert _rebuild_code(tmp_path)
    assert _contexts(tmp_path) == set()

    def update(name, text):
        path = tmp_path / name
        if text is None:
            path.unlink()
        else:
            path.write_text(text, encoding="utf-8")
        assert _rebuild_code(tmp_path, changed_paths=[path])
        return _contexts(tmp_path)

    table = ("Order", "orders", "orm_table")
    foreign_key = ("Order", "User", "foreign_key")
    user_table = ("User", "users", "orm_table")
    assert update("s.sql", _SQL) == {table}
    assert update("user.py", _USER) == {table, foreign_key, user_table}
    # A second table or model of the same name leaves nothing proven.
    assert update("t.sql", _SQL) == {foreign_key}
    assert update("t.sql", None) == {table, foreign_key, user_table}
    assert update("user2.py", _USER) == {table}
    assert update("user2.py", None) == {table, foreign_key, user_table}
    assert update("user.py", "x = 1\n") == {table}


@pytest.mark.parametrize("files", [
    {"order.py": _ORDER, "base.py": "Base = object\n"},
    # The model file does not import SQLAlchemy itself.
    {
        "db/base.py": "from sqlalchemy.orm import declarative_base\nBase = declarative_base()\n",
        "db/__init__.py": "from .base import Base\n",
        "order.py": _model("Order", "orders", "", "from db import Base\n"),
    },
])
def test_added_table_reaches_models_of_a_graph_without_model_metadata(tmp_path, monkeypatch, files):
    """A graph written before models were recorded names none of them."""
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, files)
    assert _rebuild_code(tmp_path)
    data = _graph(tmp_path)
    recorded = [n["metadata"].pop("sqlalchemy_model", None) for n in data["nodes"] if n.get("metadata")]
    assert any(recorded)
    (tmp_path / "graphify-out" / "graph.json").write_text(json.dumps(data), encoding="utf-8")

    (tmp_path / "s.sql").write_text(_SQL, encoding="utf-8")
    assert _rebuild_code(tmp_path, changed_paths=[tmp_path / "s.sql"])
    assert _contexts(tmp_path) == {("Order", "orders", "orm_table")}


def test_added_table_reaches_models_when_only_some_are_recorded(tmp_path, monkeypatch):
    """After an upgrade, re-extracting one model file records that one only."""
    monkeypatch.chdir(tmp_path)
    # Two bases: models that share one are already re-extracted together.
    other_base = _ORDER.replace("from .base import Base", "from .root import Root").replace("(Base)", "(Root)")
    _write(tmp_path, {"user.py": _USER, "order.py": other_base})
    assert _rebuild_code(tmp_path)
    data = _graph(tmp_path)
    order = next(n for n in data["nodes"] if n["label"] == "Order")
    assert order["metadata"].pop("sqlalchemy_model")
    (tmp_path / "graphify-out" / "graph.json").write_text(json.dumps(data), encoding="utf-8")

    (tmp_path / "s.sql").write_text(_SQL, encoding="utf-8")
    assert _rebuild_code(tmp_path, changed_paths=[tmp_path / "s.sql"])
    assert _contexts(tmp_path) == {
        ("User", "users", "orm_table"),
        ("Order", "orders", "orm_table"),
        ("Order", "User", "foreign_key"),
    }
