"""Python calls outside function bodies become calls edges (#6246).

A Python call can run when a function, class or module is defined: parameter
defaults, decorators, class bases, class-body statements and module-level
statements. ``walk_calls`` only started at function body blocks, so those sites
were never visited and their callees looked uncalled. Each call is owned by the
scope that runs it, with one calls edge per call site.
"""
from __future__ import annotations

from pathlib import Path

from graphify.extract import extract


def _write(tmp_path: Path, sources: dict[str, str]) -> list[Path]:
    files = []
    for name, text in sources.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        files.append(path)
    return sorted(files)


def _extract(tmp_path: Path, sources: dict[str, str]) -> dict:
    files = _write(tmp_path, sources)
    return extract(files, root=tmp_path, cache_root=tmp_path / "cache", parallel=False)


def _labels(result: dict) -> dict[str, str]:
    return {n["id"]: n["label"] for n in result["nodes"]}


def _call_edges(result: dict) -> list[tuple[str, str, str, str]]:
    """(source label, target label, source_location, confidence) for calls edges."""
    labels = _labels(result)
    return [
        (
            labels.get(e["source"], e["source"]),
            labels.get(e["target"], e["target"]),
            str(e.get("source_location", "")),
            str(e.get("confidence", "")),
        )
        for e in result["edges"]
        if e["relation"] == "calls"
    ]


def _lines_of(source: str, needle: str) -> int:
    return next(i for i, line in enumerate(source.splitlines(), 1) if needle in line)


def test_python_defaults_and_decorators_are_calls_owned_by_the_function(tmp_path: Path):
    source = '''def leaf(v):
    return v

def deco(x):
    return x

def positional(value=leaf("positional")):
    return value

def keyword_only(*, value=leaf("keyword-only")):
    return value

async def async_default(value=leaf("async")):
    return value

@deco(leaf("decorator"))
def decorated():
    pass

class Service:
    @deco(leaf("method-decorator"))
    def method(self, value=leaf("method-default")):
        return value
'''
    result = _extract(tmp_path, {"m.py": source})
    calls = _call_edges(result)
    assert all(conf == "EXTRACTED" for _, _, _, conf in calls), calls

    def at(marker: str) -> str:
        return f"L{_lines_of(source, marker)}"

    triples = {(src, tgt, line) for src, tgt, line, _ in calls}
    assert ("positional()", "leaf()", at('leaf("positional")')) in triples
    assert ("keyword_only()", "leaf()", at('leaf("keyword-only")')) in triples
    assert ("async_default()", "leaf()", at('leaf("async")')) in triples
    # The decorator call itself and the nested leaf() call share the decorator line.
    assert ("decorated()", "deco()", at('@deco(leaf("decorator"))')) in triples
    assert ("decorated()", "leaf()", at('@deco(leaf("decorator"))')) in triples
    assert (".method()", "deco()", at('@deco(leaf("method-decorator"))')) in triples
    assert (".method()", "leaf()", at('@deco(leaf("method-decorator"))')) in triples
    assert (".method()", "leaf()", at("def method(self, value=leaf")) in triples

    # One calls edge per call site: the method has two leaf() calls on two lines,
    # so both survive with their own locations and nothing is duplicated.
    assert len(calls) == len(set(calls)), calls
    assert {(src, tgt) for src, tgt, _, _ in calls} == {
        ("positional()", "leaf()"),
        ("keyword_only()", "leaf()"),
        ("async_default()", "leaf()"),
        ("decorated()", "deco()"),
        ("decorated()", "leaf()"),
        (".method()", "deco()"),
        (".method()", "leaf()"),
    }


def test_python_class_and_module_scope_calls_are_owned_by_their_scope(tmp_path: Path):
    source = '''def leaf(v):
    return v

def deco(x):
    return x

MODULE_VALUE = leaf("module")

class Base(leaf("base")):
    attr = leaf("class-body")

    class Nested(leaf("nested-base")):
        nested_attr = leaf("nested-class-body")

@deco(leaf("class-deco"))
class Decorated:
    pass

if True:
    branch = leaf("if-module")

if __name__ == "__main__":
    leaf("main")

def outer():
    def inner(value=leaf("nested-default")):
        return value

    @deco(leaf("nested-deco"))
    def inner2():
        return inner()

    return inner2
'''
    result = _extract(tmp_path, {"m.py": source})
    calls = _call_edges(result)
    triples = {(src, tgt, line) for src, tgt, line, _ in calls}
    assert all(conf == "EXTRACTED" for _, _, _, conf in calls), calls

    def at(marker: str) -> str:
        return f"L{_lines_of(source, marker)}"

    # Module statements (including if / __main__) belong to the file node.
    file_label = "m.py"
    assert (file_label, "leaf()", at('leaf("module")')) in triples
    assert (file_label, "leaf()", at('leaf("if-module")')) in triples
    assert (file_label, "leaf()", at('leaf("main")')) in triples

    # Class base calls, class-body statements and decorators belong to the class.
    assert ("Base", "leaf()", at('leaf("base")')) in triples
    assert ("Base", "leaf()", at('leaf("class-body")')) in triples
    assert ("Nested", "leaf()", at('leaf("nested-base")')) in triples
    assert ("Nested", "leaf()", at('leaf("nested-class-body")')) in triples
    assert ("Decorated", "deco()", at('@deco(leaf("class-deco"))')) in triples
    assert ("Decorated", "leaf()", at('@deco(leaf("class-deco"))')) in triples

    # A class base that is a call gets no inherits edge.
    inherits = [e for e in result["edges"] if e["relation"] == "inherits"]
    assert inherits == [], inherits

    # A nested function's default belongs to the nested function; its decorator
    # stays with the enclosing function's body walk and is not double-counted.
    assert ("inner()", "leaf()", at('leaf("nested-default")')) in triples
    assert ("outer()", "deco()", at('@deco(leaf("nested-deco"))')) in triples
    assert ("outer()", "leaf()", at('@deco(leaf("nested-deco"))')) in triples
    assert not any(src == "inner2()" and tgt in ("deco()", "leaf()") for src, tgt, _ in triples), triples

    # Existing body calls (including a nested function calling its sibling) stay.
    assert ("inner2()", "inner()", at("return inner()")) in triples

    # Every call site is emitted once.
    assert len(calls) == len(set(calls)), calls


def test_python_non_call_default_and_annotations_are_not_resurrected(tmp_path: Path):
    source = '''from pathlib import Path

def leaf(v):
    return v

def plain(value=leaf):
    return value

def two(a: Path, b: Path):
    return a, b
'''
    result = _extract(tmp_path, {"m.py": source})
    calls = _call_edges(result)
    assert calls == [], calls
    refs = [
        e for e in result["edges"]
        if e["relation"] == "references" and _labels(result).get(e["target"]) == "Path"
    ]
    assert len(refs) == 1, refs  # def two(a: Path, b: Path) stays ONE references edge


def test_python_outer_calls_resolve_to_imported_targets(tmp_path: Path):
    lib = '''def helper(v):
    return v

def other(v):
    return v
'''
    use = '''from lib import helper, other

def deco(fn):
    return fn

class Box:
    attr = helper("class-body")
    @deco(other("method-decorator"))
    def method(self, x=helper("method-default")):
        return x

@deco(other("class-decorator"))
class Decorated:
    pass
'''
    result = _extract(tmp_path, {"lib.py": lib, "use.py": use})
    calls = _call_edges(result)
    triples = {(src, tgt, line) for src, tgt, line, _ in calls}

    def at(marker: str) -> str:
        return f"L{_lines_of(use, marker)}"

    assert ("Box", "helper()", at('helper("class-body")')) in triples
    assert (".method()", "deco()", at('@deco(other("method-decorator"))')) in triples
    assert (".method()", "other()", at('@deco(other("method-decorator"))')) in triples
    assert (".method()", "helper()", at('helper("method-default")')) in triples
    assert ("Decorated", "deco()", at('@deco(other("class-decorator"))')) in triples
    assert ("Decorated", "other()", at('@deco(other("class-decorator"))')) in triples
