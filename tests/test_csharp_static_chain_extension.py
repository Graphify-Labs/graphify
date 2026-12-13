"""C# extension-method calls on a static member of a type: `Category.Modifier.Probe()`.

Before #5376 such a receiver was recorded without a type and the extension pass
(#4828) bound it by its guarded name rules. #5376 records `T.P` as a receiver
chain, and the extension pass skips every two-step chain (`x.F.Ext()` needs
F's declared type), so these calls lost their edge. A chain whose root names a
type (#5376 also records it as the receiver path) is now treated as untyped,
like the qualified `Ns.T.P.Ext()`; a chain whose root is a value still binds
nothing.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from graphify.extract import extract


def _calls(tmp_path, files: dict[str, str]):
    for name, body in files.items():
        (tmp_path / name).write_text(body)
    old = os.getcwd()
    try:
        os.chdir(tmp_path)
        r = extract([Path(n) for n in files], cache_root=tmp_path / ".cache")
    finally:
        os.chdir(old)
    calls = {(e["source"], e["target"]) for e in r["edges"] if e["relation"] == "calls"}
    return calls, r


def _method(r, name: str, id_contains: str) -> str:
    hits = [n["id"] for n in r["nodes"]
            if str(n.get("label", "")).split("(")[0].endswith("." + name)
            and id_contains in n["id"]]
    assert len(hits) == 1, hits
    return hits[0]


_EXTS = (
    "using System;\n"
    "namespace Acme\n{\n"
    "    public enum Category { Type, Modifier }\n"
    "    public static class Res { public static string Msg => \"x\"; }\n"
    "    public static class Exts\n    {\n"
    "        public static bool Probe(this Category c, string n) { return true; }\n"
    "        public static DateTime WeekStart(this DateTime d) { return d; }\n"
    "        public static string Fmt(this string s, string a) { return s; }\n"
    "    }\n}\n"
)


def _use(body: str, extra: str = "") -> str:
    return (
        "using System;\n"
        "namespace Acme\n{\n"
        "    public class Use\n    {\n"
        f"        {extra}\n"
        f"        public object Run(string n) {{ {body} }}\n"
        "    }\n}\n"
    )


@pytest.mark.parametrize("body, ext", [
    ("return Category.Modifier.Probe(n);", "Probe"),       # enum member
    ("return Res.Msg.Fmt(n);", "Fmt"),                     # static property, corpus type
    ("return DateTime.Today.WeekStart();", "WeekStart"),   # static property, BCL type
])
def test_extension_on_static_member_binds(tmp_path, body, ext):
    calls, r = _calls(tmp_path, {"Exts.cs": _EXTS, "Use.cs": _use(body)})
    assert (_method(r, "Run", "use"), _method(r, ext, "exts")) in calls


def test_qualified_and_var_forms_still_bind(tmp_path):
    body = ("var c = Category.Type; c.Probe(n); "
            "return Acme.Category.Type.Probe(n);")
    calls, r = _calls(tmp_path, {"Exts.cs": _EXTS, "Use.cs": _use(body)})
    assert (_method(r, "Run", "use"), _method(r, "Probe", "exts")) in calls


def test_value_rooted_chain_still_binds_nothing(tmp_path):
    # `h.Msg` is a value chain: its type needs Msg's declared type, which this
    # pass does not look up -- unchanged, no edge.
    extra = "public class Holder { public string Msg; }\n        private Holder h = new Holder();"
    calls, r = _calls(tmp_path, {"Exts.cs": _EXTS, "Use.cs": _use("return h.Msg.Fmt(n);", extra)})
    run = _method(r, "Run", "use")
    assert not any(src == run and tgt == _method(r, "Fmt", "exts") for src, tgt in calls)


def test_instance_member_name_is_not_bound_as_extension(tmp_path):
    # A regular method of the same name exists in the corpus: the untyped rung
    # refuses it, so the static-member call does not bind the extension.
    other = (
        "namespace Acme\n{\n"
        "    public class Other { public bool Probe(string n) { return false; } }\n}\n"
    )
    calls, r = _calls(tmp_path, {
        "Exts.cs": _EXTS, "Other.cs": other,
        "Use.cs": _use("return Category.Modifier.Probe(n);"),
    })
    run = _method(r, "Run", "use")
    assert (run, _method(r, "Probe", "exts")) not in calls


def test_ambiguous_extension_binds_nothing(tmp_path):
    second = (
        "namespace Acme\n{\n"
        "    public static class MoreExts\n    {\n"
        "        public static bool Probe(this Category c, string n) { return false; }\n"
        "    }\n}\n"
    )
    calls, r = _calls(tmp_path, {
        "Exts.cs": _EXTS, "More.cs": second,
        "Use.cs": _use("return Category.Modifier.Probe(n);"),
    })
    run = _method(r, "Run", "use")
    targets = {n["id"] for n in r["nodes"] if str(n.get("label", "")).split("(")[0].endswith(".Probe")}
    assert not any(src == run and tgt in targets for src, tgt in calls)
