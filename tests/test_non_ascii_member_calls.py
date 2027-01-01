"""Cross-file resolution keeps names in any script apart.

The keys that match a call or a reference to a definition kept only ASCII
letters: `Заказ` and `Клиент` both had an empty key and `ЗаказAPI` and
`КлиентAPI` shared `api`. A call was dropped as ambiguous or, worse, bound to an
unrelated method as an EXTRACTED fact.
"""

import re
import unicodedata

import pytest

from graphify.extract import extract
from graphify.ids import label_key, label_name


def _edges(tmp_path, files, relation):
    paths = []
    for name, text in files.items():
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        paths.append(path)
    result = extract(paths, cache_root=tmp_path, parallel=False)
    nodes = {n["id"]: n for n in result["nodes"]}
    return {
        (nodes[e["source"]]["label"], nodes[e["target"]]["label"])
        for e in result["edges"]
        if e["relation"] == relation and nodes[e["target"]].get("source_file")
    }


def _project(lang, first, second, body):
    """Two classes with one method each, and a file whose `run` has `body`."""
    (a, a_method), (b, b_method) = first, second
    if lang == "py":
        method = "class {}:\n    @staticmethod\n    def {}():\n        return 1\n\n\n"
        return {
            "models.py": method.format(a, a_method) + method.format(b, b_method),
            "app.py": f"from models import {a}, {b}\n\n\ndef run():\n    {body}\n",
        }
    if lang == "ts":
        method = "export class {} {{ static {}() {{ return 1 }} }}\n"
        return {
            "models.ts": method.format(a, a_method) + method.format(b, b_method),
            "app.ts": f"import {{ {a}, {b} }} from './models'\nexport function run() {{ {body} }}\n",
        }
    method = "class {} {{ static func {}() {{ }} }}\n"
    return {
        "Models.swift": method.format(a, a_method) + method.format(b, b_method),
        "App.swift": f"func run() {{ {body} }}\n",
    }


@pytest.mark.parametrize("lang", ["py", "ts", "swift"])
@pytest.mark.parametrize(("first", "second"), [
    (("Заказ", "сумма"), ("Клиент", "найти")),
    (("ЗаказAPI", "get_имя"), ("КлиентAPI", "get_дата")),
])
def test_call_binds_to_its_own_class(tmp_path, lang, first, second):
    files = _project(lang, first, second, f"{second[0]}.{second[1]}()")
    assert _edges(tmp_path, files, "calls") == {("run()", f".{second[1]}()")}


@pytest.mark.parametrize("lang", ["py", "swift"])
@pytest.mark.parametrize(("receiver", "callee"), [
    ("Order", "найти"),   # a method that Order does not have
    ("Клиент", "найти"),  # a class that is not in the project
])
def test_call_without_a_definition_binds_to_nothing(tmp_path, lang, receiver, callee):
    files = _project(lang, ("Order", "сумма"), ("Заказ", "дата"), f"{receiver}.{callee}()")
    assert _edges(tmp_path, files, "calls") == set()


def test_swift_subclass_reaches_a_base_in_another_file(tmp_path):
    files = _project("swift", ("Заказ", "сумма"), ("Клиент", "найти"), "")
    files["Child.swift"] = "class Срочный: Заказ { }\n"
    assert _edges(tmp_path, files, "inherits") == {("Срочный", "Заказ")}


@pytest.mark.parametrize("label", [".get_total()", "_Response", "List<T>", "Billing::Rounding", "a-b.c", "__init__", ""])
def test_ascii_keys_are_unchanged(label):
    assert label_name(label) == re.sub(r"[^a-zA-Z0-9_]+", "", label)
    assert label_key(label) == re.sub(r"[^a-zA-Z0-9]+", "", label).lower()


def test_keys_ignore_case_but_keep_different_letters_apart():
    assert label_key("ΛΌΓΟΣ") == label_key("Λόγος") and label_key("ЗАКАЗ") == label_key("Заказ")
    assert label_key("Straße") != label_key("Strasse")
    assert label_key("ΤΙΜΕΣ_ΛΙΣΤΑ") == label_key("τιμες_λιστα")


def test_keys_ignore_how_an_accent_is_stored():
    # A file name can hold `й` as `и` plus a mark while the import holds one character.
    assert label_key(unicodedata.normalize("NFD", ".Модуль_й()")) == label_key("модульй")
    assert label_key("बिल") != label_key("बेल")
