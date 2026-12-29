"""Go factory-call receiver typing (`x := pkg.NewFoo(); x.M()`, `(T, error)`, chained)."""
from __future__ import annotations

from graphify.extract import extract


def _calls(tmp_path, files: dict[str, str]) -> list[tuple[str, str, str]]:
    paths = []
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        paths.append(p)
    res = extract(paths, root=tmp_path, cache_root=tmp_path)
    return sorted(
        (e["source"], e["target"], e["confidence"])
        for e in res["edges"]
        if e.get("relation") == "calls"
    )


def test_go_cross_package_factory_variable_resolves_method_call(tmp_path):
    calls = _calls(tmp_path, {
        "go.mod": "module example.com/app\ngo 1.21\n",
        "pkg/base.go": (
            "package pkg\n"
            "type Base struct{}\n"
            "func NewBase() *Base { return &Base{} }\n"
            "func (b *Base) Ping() {}\n"
        ),
        "main.go": (
            'package main\nimport "example.com/app/pkg"\n'
            "func main() {\n  b := pkg.NewBase()\n  b.Ping()\n}\n"
        ),
    })
    assert ("main_main", "pkg_base_newbase", "EXTRACTED") in calls
    assert ("main_main", "pkg_base_ping", "INFERRED") in calls


def test_go_factory_tuple_with_error_resolves_method_call(tmp_path):
    calls = _calls(tmp_path, {
        "go.mod": "module example.com/app\ngo 1.21\n",
        "pkg/base.go": (
            "package pkg\n"
            "type Base struct{}\n"
            "func NewBase() (*Base, error) { return &Base{}, nil }\n"
            "func (b *Base) Ping() {}\n"
        ),
        "main.go": (
            'package main\nimport "example.com/app/pkg"\n'
            "func main() {\n  b, err := pkg.NewBase()\n  _ = err\n  b.Ping()\n}\n"
        ),
    })
    assert ("main_main", "pkg_base_ping", "INFERRED") in calls


def test_go_chained_factory_call_resolves_method_call(tmp_path):
    calls = _calls(tmp_path, {
        "go.mod": "module example.com/app\ngo 1.21\n",
        "pkg/base.go": (
            "package pkg\n"
            "type Base struct{}\n"
            "func NewBase() *Base { return &Base{} }\n"
            "func (b *Base) Ping() {}\n"
        ),
        "main.go": (
            'package main\nimport "example.com/app/pkg"\n'
            "func main() { pkg.NewBase().Ping() }\n"
        ),
    })
    assert ("main_main", "pkg_base_newbase", "EXTRACTED") in calls
    assert ("main_main", "pkg_base_ping", "INFERRED") in calls


def test_go_same_package_sibling_factory_resolves_method_call(tmp_path):
    calls = _calls(tmp_path, {
        "go.mod": "module example.com/app\ngo 1.21\n",
        "pkg/base.go": (
            "package pkg\n"
            "type Base struct{}\n"
            "func NewBase() *Base { return &Base{} }\n"
            "func (b *Base) Ping() {}\n"
        ),
        "pkg/use.go": "package pkg\nfunc Use() {\n  b := NewBase()\n  b.Ping()\n}\n",
    })
    assert ("pkg_use_use", "pkg_base_ping", "INFERRED") in calls


def test_go_external_factory_does_not_fabricate_method_call(tmp_path):
    calls = _calls(tmp_path, {
        "go.mod": "module example.com/app\ngo 1.21\n",
        "other/other.go": "package other\ntype Base struct{}\nfunc (b *Base) Ping() {}\n",
        "main.go": (
            'package main\nimport "example.com/ext"\n'
            "func main() {\n  b := ext.NewBase()\n  b.Ping()\n}\n"
        ),
    })
    assert calls == []
