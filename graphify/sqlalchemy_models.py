"""SQLAlchemy models: the tables and models that are named only as text.

Using a model class in code already gives ``uses`` edges. These names do not:
``__tablename__ = "users"``, ``ForeignKey("users.id")``, ``relationship("Order")``
and ``Mapped["Order"]``. Without them ``affected`` on a table finds no code.

``collect_model_facts``
    reads one parsed file and records, per class, its literal table name and the
    names it points at.

``resolve_sqlalchemy_models``
    joins the facts across files and adds ``references`` edges from a model to
    its SQL table (``orm_table``) and to other models (``foreign_key``,
    ``relationship``).

A link is added only when exactly one table or model in the project fits.

Not read: ``Table(...)`` objects and ``__table__``, computed or inherited table
names, SQLModel ``table=True`` without ``__tablename__``, SQLModel
``Relationship``, ``ForeignKeyConstraint``, ``ForeignKey(User.id)``, keys inside
``declared_attr`` methods or mixins, dotted relationship names, wildcard imports
and Flask-SQLAlchemy's ``db.ForeignKey`` / ``db.relationship``.
"""
from __future__ import annotations

import re
from typing import Any

# raw_call key holding one class's facts, and the class-node metadata key that
# keeps what other files need of them for later incremental runs.
KEY_SQLALCHEMY_FACTS = "sqlalchemy_facts"
KEY_SQLALCHEMY_MODEL = "sqlalchemy_model"

_LIBRARIES = ("sqlalchemy", "sqlmodel")
_COLUMN_CALLS = frozenset({"Column", "mapped_column", "relationship"})

# Cheap test that lets every other Python file skip the tree walk.
_MAY_HAVE_MODELS = re.compile(
    rb"__tablename__|__table__|\bsqlalchemy\b|\bsqlmodel\b|\btable\s*=\s*True\b"
    rb"|\b(?:Column|mapped_column|relationship)\("
)


# ── One file ──────────────────────────────────────────────────────────────────


def _text(node: Any) -> str:
    return node.text.decode("utf-8", "replace")


def _string(node: Any) -> str | None:
    """The value of a plain string literal: no f-string, bytes or escapes."""
    if node is None or node.type != "string":
        return None
    parts = node.named_children
    if not parts or parts[0].type != "string_start" or set(_text(parts[0]).lower()) & {"f", "b"}:
        return None
    if any(p.type not in ("string_start", "string_content", "string_end") for p in parts):
        return None
    content = [p for p in parts if p.type == "string_content"]
    if any(c.named_child_count for c in content):
        return None
    return "".join(_text(c) for c in content)


def _module_bindings(root: Any) -> dict[str, set[str | None]]:
    """What each module-level name is bound to: a dotted import path, or None."""
    names: dict[str, set[str | None]] = {}
    stack = list(root.children)
    while stack:
        node = stack.pop()
        kind = node.type
        if kind in ("function_definition", "class_definition"):
            names.setdefault(_text(node.child_by_field_name("name")), set()).add(None)
            continue
        if kind in ("import_statement", "import_from_statement"):
            base = ""
            if kind == "import_from_statement":
                base = _text(node.child_by_field_name("module_name")) + "."
            for item in node.children_by_field_name("name"):
                alias = None
                if item.type == "aliased_import":
                    alias = _text(item.child_by_field_name("alias"))
                    item = item.child_by_field_name("name")
                path = _text(item)
                if kind == "import_statement" and alias is None:
                    path = path.split(".")[0]  # `import a.b` binds only `a`
                # A relative path keeps its leading dot, so it matches no library.
                names.setdefault(alias or path, set()).add(base + path)
            continue
        if kind in ("assignment", "for_statement"):
            left = node.child_by_field_name("left")
            if left is not None and left.type == "identifier":
                names.setdefault(_text(left), set()).add(None)
        stack.extend(node.children)
    return names


def _is_library(node: Any, name: str, bindings: dict[str, set[str | None]]) -> bool:
    """True when *node* is provably SQLAlchemy's (or SQLModel's) *name*."""
    if node is None or node.type not in ("identifier", "attribute"):
        return False
    first, *rest = "".join(_text(node).split()).split(".")
    bound = bindings.get(first, set())
    if len(bound) != 1:
        return False
    path = next(iter(bound))
    if path is None:
        return False
    parts = [*path.split("."), *rest]
    return parts[0] in _LIBRARIES and parts[-1] == name


def _schema(value: Any) -> str | None:
    """The schema set by ``__table_args__``: "" for none, None when unreadable."""
    if value is None:
        return ""
    if value.type == "tuple":
        items = [c for c in value.named_children if c.type != "comment"]
        if not items or items[-1].type != "dictionary":
            return ""
        value = items[-1]
    if value.type != "dictionary":
        return None
    for pair in value.named_children:
        if pair.type == "comment":
            continue
        if pair.type != "pair":
            return None
        key = _string(pair.child_by_field_name("key"))
        if key is None:
            return None
        if key == "schema":
            item = pair.child_by_field_name("value")
            return "" if item.type == "none" else _string(item)
    return ""


def _annotation_parts(node: Any) -> tuple[Any, list[Any]] | None:
    """``(Base, [arguments])`` of an annotation written ``Base[...]``."""
    while node is not None and node.type == "type" and node.named_child_count == 1:
        node = node.named_children[0]
    if node is None:
        return None
    if node.type == "generic_type":
        base, parameters = node.named_children[0], node.named_children[-1]
        return base, list(parameters.named_children)
    if node.type == "subscript":
        return node.child_by_field_name("value"), node.children_by_field_name("subscript")
    return None


def _mapped_name(annotation: Any, bindings: dict[str, set[str | None]]) -> str | None:
    """``Order`` for ``Mapped["Order"]`` and ``Mapped[list["Order"]]``.

    Unquoted annotations are left alone: they are already linked as type uses.
    """
    outer = _annotation_parts(annotation)
    if outer is None or len(outer[1]) != 1 or not _is_library(outer[0], "Mapped", bindings):
        return None
    inner = outer[1][0]
    while inner.type == "type" and inner.named_child_count == 1:
        inner = inner.named_children[0]
    container = _annotation_parts(inner)
    if container is not None:
        if len(container[1]) != 1 or _text(container[0]) not in ("list", "List"):
            return None
        inner = container[1][0]
        while inner.type == "type" and inner.named_child_count == 1:
            inner = inner.named_children[0]
    name = _string(inner)
    return name if name is not None and name.isidentifier() else None


def _first_argument(call: Any, keyword: str) -> Any:
    arguments = call.child_by_field_name("arguments")
    for child in arguments.named_children if arguments is not None else ():
        if child.type == "keyword_argument":
            if _text(child.child_by_field_name("name")) == keyword:
                return child.child_by_field_name("value")
        elif child.type != "comment":
            return child
    return None


def _class_facts(node: Any, bindings: dict[str, set[str | None]]) -> dict | None:
    """One class's table and references, or None when it is not mapped at all."""
    assigned: dict[str, list[Any]] = {}
    fks: list[tuple[str, str, int]] = []
    relationships: list[tuple[str, int]] = []
    looks_mapped = False
    body = node.child_by_field_name("body")
    for statement in body.named_children:
        if statement.type != "expression_statement":
            continue
        for child in statement.named_children:
            if child.type != "assignment":
                continue
            left = child.child_by_field_name("left")
            if left is not None and left.type == "identifier":
                assigned.setdefault(_text(left), []).append(child.child_by_field_name("right"))
            name = _mapped_name(child.child_by_field_name("type"), bindings)
            if name is not None:
                relationships.append((name, child.start_point[0] + 1))
        stack = [statement]
        while stack:
            current = stack.pop()
            stack.extend(current.children)
            if current.type != "call":
                continue
            function = current.child_by_field_name("function")
            looks_mapped |= _text(function).split(".")[-1] in _COLUMN_CALLS
            line = current.start_point[0] + 1
            if _is_library(function, "ForeignKey", bindings):
                target = _string(_first_argument(current, "column"))
                parts = target.split(".") if target else []
                if len(parts) in (2, 3):
                    fks.append(("" if len(parts) == 2 else parts[0], parts[-2], line))
            elif _is_library(function, "relationship", bindings):
                name = _string(_first_argument(current, "argument"))
                if name is not None and name.isidentifier():
                    relationships.append((name, line))

    table = None
    values = assigned.get("__tablename__", [])
    if len(values) == 1:
        table = _string(values[0])
    superclasses = node.child_by_field_name("superclasses")
    looks_mapped |= superclasses is not None and any(
        c.type == "keyword_argument" and _text(c).replace(" ", "") == "table=True"
        for c in superclasses.named_children
    )
    if not (table or values or looks_mapped or "__table__" in assigned):
        return None
    args = assigned.get("__table_args__", [])
    return {
        "table": table or None,
        "schema": _schema(args[0]) if len(args) == 1 else (None if args else ""),
        "fks": sorted(fks, key=lambda f: f[2]),
        "relationships": sorted(relationships, key=lambda r: r[1]),
    }


def may_have_sqlalchemy_models(source: bytes) -> bool:
    return _MAY_HAVE_MODELS.search(source) is not None


def collect_model_facts(root: Any) -> list[tuple[str, int, dict]]:
    """``(class name, line, facts)`` for every mapped-looking class of a file."""
    bindings = _module_bindings(root)
    found = []
    stack = [root]
    while stack:
        node = stack.pop()
        stack.extend(reversed(node.children))
        if node.type != "class_definition":
            continue
        facts = _class_facts(node, bindings)
        if facts is not None:
            name = _text(node.child_by_field_name("name"))
            found.append((name, node.start_point[0] + 1, facts))
    return found


# ── Across files ──────────────────────────────────────────────────────────────


def _sql_tables(all_nodes: list[dict], all_edges: list[dict]) -> list[tuple[str, str]]:
    """``(normalized name, node id)`` for the tables and views defined in SQL."""
    from .extractors.sql import _norm_ident

    # Indexes and triggers are named like tables but are not tables.
    others = {e.get("source") for e in all_edges if e.get("relation") in ("indexes", "triggers")}
    tables = []
    for node in all_nodes:
        source_file = str(node.get("source_file") or "").replace("\\", "/")
        label = str(node.get("label") or "")
        if (not source_file.lower().endswith(".sql") or label.endswith("()")
                or label == source_file.rsplit("/", 1)[-1] or node.get("id") in others):
            continue
        tables.append((_norm_ident(label), node["id"]))
    return tables


def resolve_sqlalchemy_models(
    per_file: list[dict],
    all_nodes: list[dict],
    all_edges: list[dict],
) -> None:
    """Add ``references`` edges from the freshly read model classes.

    Unchanged files take part through the metadata on their class nodes, so a
    re-extracted model keeps its links to them. When a table or model changes,
    ``watch._sqlalchemy_model_partners`` re-extracts the unchanged models too.
    """
    fresh: dict[str, dict] = {}
    for result in per_file:
        for rc in (result or {}).get("raw_calls") or []:
            if rc.get(KEY_SQLALCHEMY_FACTS):
                fresh[rc["caller_nid"]] = rc
    if not fresh:
        return

    nodes = {n["id"]: n for n in all_nodes if isinstance(n, dict) and n.get("id")}
    models: dict[str, dict] = {}
    for nid, node in nodes.items():
        saved = (node.get("metadata") or {}).get(KEY_SQLALCHEMY_MODEL)
        if saved and nid not in fresh:
            models[nid] = saved
    for nid, rc in fresh.items():
        if nid not in nodes:
            continue
        facts = rc[KEY_SQLALCHEMY_FACTS]
        models[nid] = {
            "table": facts["table"],
            "schema": facts["schema"],
            "fks": [[schema, table] for schema, table, _ in facts["fks"]],
        }
        nodes[nid].setdefault("metadata", {})[KEY_SQLALCHEMY_MODEL] = models[nid]

    by_table: dict[str, list[str]] = {}
    by_name: dict[str, list[str]] = {}
    for nid, model in models.items():
        by_name.setdefault(str(nodes[nid].get("label")), []).append(nid)
        if model["table"]:
            by_table.setdefault(model["table"].lower(), []).append(nid)
    tables = _sql_tables(all_nodes, all_edges)

    def model_of_table(schema: str, table: str) -> str | None:
        # An unreadable schema could be any, so such a model still competes.
        found = [
            nid for nid in by_table.get(table.lower(), ())
            if models[nid]["table"] == table and models[nid]["schema"] in (schema, None)
        ]
        if len(found) != 1 or models[found[0]]["schema"] is None:
            return None
        return found[0]

    def sql_table(nid: str) -> str | None:
        table, schema = models[nid]["table"], models[nid]["schema"]
        if not table or schema is None:
            return None
        rivals = [
            other for other in by_table[table.lower()]
            if other != nid and models[other]["schema"] in (schema, None)
        ]
        wanted = f"{schema}.{table}".lower() if schema else table.lower()
        found = [
            target for name, target in tables
            if (name if schema else name.rsplit(".", 1)[-1]) == wanted
        ]
        return found[0] if len(found) == 1 and not rivals else None

    def model_named(name: str) -> str | None:
        found = by_name.get(name, ())
        return found[0] if len(found) == 1 and models[found[0]]["table"] else None

    def points_at(source: str, target: str) -> bool:
        return any(model_of_table(*fk) == target for fk in models[source].get("fks", ()))

    linked: set[tuple[str, str]] = set()

    def link(source: str, target: str | None, context: str, line: int) -> None:
        if target is None or target == source or (source, target) in linked:
            return
        linked.add((source, target))
        all_edges.append({
            "source": source, "target": target, "relation": "references",
            # The name is in the source, but which node it means is matched here.
            "context": context, "confidence": "INFERRED", "confidence_score": 0.85,
            "weight": 1.0,
            "source_file": fresh[source]["source_file"], "source_location": f"L{line}",
        })

    for nid in sorted(fresh):
        if nid not in models or not models[nid]["table"]:
            continue
        facts = fresh[nid][KEY_SQLALCHEMY_FACTS]
        link(nid, sql_table(nid), "orm_table", int(fresh[nid]["source_location"][1:]))
        for schema, table, line in facts["fks"]:
            link(nid, model_of_table(schema, table), "foreign_key", line)
        for name, line in facts["relationships"]:
            target = model_named(name)
            # The graph keeps one edge per pair of nodes. The other model's
            # foreign key is the stronger fact, so the back-reference gives way.
            if target is not None and not points_at(target, nid):
                link(nid, target, "relationship", line)
