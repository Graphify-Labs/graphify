"""C++ nested types and C++/CLI keep their symbols (#2876)."""
from pathlib import Path

import pytest

from graphify.extract import (
    _normalize_cpp_cli,
    _normalize_cpp_directive_comments,
    extract,
    extract_c,
    extract_cpp,
)

pytest.importorskip("tree_sitter_cpp")


def _labels(path: Path) -> list[str]:
    return [n["label"] for n in extract_cpp(path)["nodes"]]


def test_cpp_enum_specifier_members_are_extracted(tmp_path):
    """An `enum` / `enum class` is a class-like container whose members must be
    nodes. `enum_specifier` was missing from the C++ class_types, so the enum
    type and all of its enumerators produced no nodes at all — the whole type
    vanished. Each enumerator must become a node with a `case_of` edge (parity
    with Java #1719 / Swift / Scala enums).
    """
    p = tmp_path / "colors.hpp"
    p.write_text(
        "enum class Color { Red, Green = 2, Blue };\n"
        "enum Old { X, Y };\n"
        "typedef enum { A, B } Flag;\n"
    )
    result = extract_cpp(p)
    assert result.get("parse_errors") is None
    labels = {n["label"] for n in result["nodes"]}
    assert {"Color", "Red", "Green", "Blue", "Old", "X", "Y"} <= labels
    ids = {n["id"]: n["label"] for n in result["nodes"]}
    case_of = {
        (ids.get(e["source"]), ids.get(e["target"]))
        for e in result["edges"]
        if e["relation"] == "case_of"
    }
    assert ("Color", "Red") in case_of
    assert ("Color", "Green") in case_of
    assert ("Color", "Blue") in case_of
    assert ("Old", "X") in case_of
    assert ("Old", "Y") in case_of
    # An anonymous enum (`typedef enum { A, B } Flag`) has no type name, so it is
    # skipped rather than emitting a nameless node; its members do not appear.
    # The typedef name `Flag` is a declared type of its own (an alias node, with
    # no members of its own) since namespace-scope typedefs are extracted.
    assert "A" not in labels
    assert "" not in labels
    assert ("colors.hpp", "Flag") in {
        (ids.get(e["source"]), ids.get(e["target"]))
        for e in result["edges"] if e["relation"] == "contains"
    }
    assert not any(src == "Flag" for src, _ in case_of)


def test_cpp_enum_nested_in_class_and_namespace_is_extracted(tmp_path):
    """Putting `enum_specifier` in class_types also recovers a nested enum inside
    a class or namespace body: the enum is `contains`-ed by its enclosing type
    and its enumerators get `case_of` edges (the branch that used to skip them)."""
    p = tmp_path / "nested_enum.hpp"
    p.write_text(
        "class Widget {\n"
        "public:\n"
        "    enum class State { Idle, Active };\n"
        "};\n"
        "namespace net {\n"
        "    enum Proto { Tcp, Udp };\n"
        "}\n"
    )
    result = extract_cpp(p)
    assert result.get("parse_errors") is None
    ids = {n["id"]: n["label"] for n in result["nodes"]}
    labels = set(ids.values())
    assert {"Widget", "State", "Idle", "Active", "Proto", "Tcp", "Udp"} <= labels
    contains = {
        (ids.get(e["source"]), ids.get(e["target"]))
        for e in result["edges"]
        if e["relation"] == "contains"
    }
    case_of = {
        (ids.get(e["source"]), ids.get(e["target"]))
        for e in result["edges"]
        if e["relation"] == "case_of"
    }
    # the class-nested enum is contained by its class, members hang off the enum
    assert ("Widget", "State") in contains
    assert ("State", "Idle") in case_of
    assert ("State", "Active") in case_of
    # the namespace-nested enum's members resolve too
    assert ("Proto", "Tcp") in case_of
    assert ("Proto", "Udp") in case_of


def test_cpp_union_specifier_is_extracted(tmp_path):
    """A named `union` is a class-like container whose type node and data members
    must survive. `union_specifier` was missing from the C++ class_types, so a
    `union { ... }` and everything it declared produced no nodes at all — the whole
    type vanished. It shares struct_specifier's name/body fields (type_identifier +
    field_declaration_list), so it must get a type node and its members, like a
    struct. An anonymous union has no type name and is skipped, like an anonymous
    enum.
    """
    p = tmp_path / "value.hpp"
    p.write_text(
        "union Value { int i; float f; };\n"
        "struct Point { int x; };\n"
        "typedef union { int a; char b; } Anon;\n"
    )
    result = extract_cpp(p)
    assert result.get("parse_errors") is None
    ids = {n["id"]: n["label"] for n in result["nodes"]}
    labels = set(ids.values())
    # Pre-fix the whole `union Value { ... }` declaration vanished.
    assert {"Value", "i", "f"} <= labels
    contains = {
        (ids.get(e["source"]), ids.get(e["target"]))
        for e in result["edges"]
        if e["relation"] == "contains"
    }
    defines = {
        (ids.get(e["source"]), ids.get(e["target"]))
        for e in result["edges"]
        if e["relation"] == "defines"
    }
    assert ("value.hpp", "Value") in contains
    assert ("Value", "i") in defines
    assert ("Value", "f") in defines
    # An anonymous union (`typedef union { ... } Anon`) has no type name, so it is
    # skipped rather than emitting a nameless node, like an anonymous enum. The
    # typedef name `Anon` is an alias node of its own, owning none of the members.
    assert "" not in labels
    assert ("value.hpp", "Anon") in contains
    assert not any(src == "Anon" for src, _ in defines)
    assert not {"a", "b"} & labels


def test_cpp_union_member_function_is_a_method(tmp_path):
    """A union's method declaration must not become a data field."""
    source = tmp_path / "value.hpp"
    source.write_text("union Value { int i; int get() const; };\n", encoding="utf-8")
    result = extract_cpp(source)
    assert result.get("parse_errors") is None
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    relationships = {(labels.get(e["source"]), labels.get(e["target"]), e["relation"])
                     for e in result["edges"]}
    assert ("Value", ".get()", "method") in relationships
    assert ("Value", "i", "defines") in relationships
    assert ("Value", "get", "defines") not in relationships
    assert "get" not in labels.values()


def test_nested_cpp_class_is_extracted(tmp_path):
    # A nested type is a field_declaration whose `type` field IS the
    # class_specifier; the member-variable branch used to consume it and return
    # before the walk could descend, dropping Inner with no parse error.
    p = tmp_path / "nested.h"
    p.write_text(
        "namespace N {\n"
        "    class Outer\n"
        "    {\n"
        "    public:\n"
        "        class Inner\n"
        "        {\n"
        "        public:\n"
        "            static void Method() { }\n"
        "        };\n"
        "    };\n"
        "}\n"
    )
    result = extract_cpp(p)
    assert result.get("parse_errors") is None
    assert [n["label"] for n in result["nodes"]] == [
        "nested.h", "Outer", "Inner", ".Method()",
    ]
    # Inner is contained by Outer, not by the file (#2040).
    outer = next(n["id"] for n in result["nodes"] if n["label"] == "Outer")
    inner = next(n["id"] for n in result["nodes"] if n["label"] == "Inner")
    assert any(
        e["source"] == outer and e["target"] == inner and e["relation"] == "contains"
        for e in result["edges"]
    )


def test_nested_type_declared_with_an_instance(tmp_path):
    """`class Inner { } inst;` declares both a type and a member."""
    p = tmp_path / "both.h"
    p.write_text(
        "class Outer\n"
        "{\n"
        "public:\n"
        "    class Inner { int x; } inst;\n"
        "};\n"
    )
    labels = _labels(p)
    assert "Inner" in labels
    assert "inst" in labels


def test_cpp_cli_class_body_survives(tmp_path):
    p = tmp_path / "cli.h"
    p.write_text(
        "namespace N {\n"
        "    public ref class Wrapper\n"
        "    {\n"
        "    public:\n"
        "        static void Init() { }\n"
        '        static System::String^ Name() { return gcnew System::String(""); }\n'
        "    };\n"
        "}\n"
    )
    result = extract_cpp(p)
    assert result.get("parse_errors") is None
    labels = [n["label"] for n in result["nodes"]]
    assert "Wrapper" in labels
    assert ".Init()" in labels
    assert ".Name()" in labels
    # recovery no longer invents a `Wrapper()` free function or a `public` node
    assert "Wrapper()" not in labels
    assert "public" not in labels


def test_cli_normalization_preserves_byte_offsets(tmp_path):
    src = (
        '[assembly:AssemblyVersion("1.0")];\n'
        "public ref struct S { void F(System::Object^ o, int% n) { gcnew S(); } };\n"
    ).encode()
    out = _normalize_cpp_cli(src)
    assert out is not None
    assert len(out) == len(src)
    # every line still starts at the same offset
    assert [i for i, b in enumerate(src) if b == 0x0A] == [
        i for i, b in enumerate(out) if b == 0x0A
    ]
    assert b"ref struct" not in out
    assert b"gcnew" not in out
    assert b"assembly" not in out


def test_plain_cpp_is_not_rewritten(tmp_path):
    src = b"int f(int a, int b) { return (a ^ b) % 7; }\n"
    assert _normalize_cpp_cli(src) is None


def test_operators_survive_in_a_cli_file(tmp_path):
    """The `^`/`%` rewrite only touches the suffix spelling, not the operators."""
    src = b"ref class C { int f(int a, int b) { return (a ^ b) % 7; } };\n"
    out = _normalize_cpp_cli(src)
    assert out is not None
    assert b"(a ^ b) % 7" in out


def test_multiline_cli_attribute_keeps_line_numbers(tmp_path):
    """A removed token that spans lines must keep its line breaks.

    `[assembly:AssemblyVersion(\n    "1.0"\n)]` is ordinary formatting. Blanking
    its newlines preserved byte length but merged source lines, so every symbol
    below it reported a line number that was too low.
    """
    p = tmp_path / "cli.h"
    p.write_text(
        "[assembly:AssemblyVersion(\n"
        '    "1.0.0.0"\n'
        ")];\n"
        "namespace N {\n"
        "    public ref class Wrapper\n"
        "    {\n"
        "    public:\n"
        "        static void Init() { }\n"
        "    };\n"
        "}\n"
    )
    nodes = {n["label"]: n["source_location"] for n in extract_cpp(p)["nodes"]}
    assert nodes["Wrapper"] == "L5"
    assert nodes[".Init()"] == "L8"


def test_cli_normalization_preserves_line_breaks(tmp_path):
    src = (
        "[assembly:AssemblyVersion(\n"
        '    "1.0.0.0"\n'
        ")];\n"
        "namespace N {\n"
        "    public\n"          # access specifier split from the keyword
        "    ref class W { };\n"
        "}\n"
    ).encode()
    out = _normalize_cpp_cli(src)
    assert out is not None
    assert len(out) == len(src)
    assert [i for i, b in enumerate(src) if b == 0x0A] == [
        i for i, b in enumerate(out) if b == 0x0A
    ]
    assert b"ref class" not in out
    assert b"assembly" not in out


def test_attached_arithmetic_is_not_mistaken_for_a_handle(tmp_path):
    """`a% b` and `hash^ mask` are modulo and XOR, not CLI type suffixes.

    Attachment to the preceding token does not separate the two readings —
    `String^ s` and `a^ b` are lexically identical — so rewriting on
    attachment alone turned arithmetic into `a  b` and broke the statement.
    """
    p = tmp_path / "ops.h"
    p.write_text(
        "namespace N {\n"
        "    public ref class Hasher\n"
        "    {\n"
        "    public:\n"
        '        static System::String^ Name() { return gcnew System::String(""); }\n'
        "        static int Mix(int a, int b) { return a% b; }\n"
        "        static int Fold(int hash, int mask) { return hash^ mask; }\n"
        "        static void Track(System::Object^ o, int% n) { }\n"
        "    };\n"
        "}\n"
    )
    result = extract_cpp(p)
    assert result.get("parse_errors") is None
    labels = [n["label"] for n in result["nodes"]]
    for expected in ("Hasher", ".Name()", ".Mix()", ".Fold()", ".Track()"):
        assert expected in labels

    # The operator characters themselves survive in the parsed source.
    out = _normalize_cpp_cli(p.read_bytes())
    assert b"return a% b;" in out
    assert b"return hash^ mask;" in out


def test_screaming_case_constants_stay_arithmetic(tmp_path):
    """`MASK^ value` is XOR against a constant, not a `MASK^` handle.

    SCREAMING_CASE is the macro/constant convention and never a .NET type
    name, so a capitalized left side must also carry a lowercase letter. A
    lone capital stays a type position for generic parameters (`T^ x`).
    """
    p = tmp_path / "consts.h"
    p.write_text(
        '''namespace N {
    public ref class Hasher
    {
    public:
        static int Fold(int value) { return MASK^ value; }
        static int Trim(int value) { return LIMIT% value; }
        static System::Object^ Box(T^ item) { return gcnew System::Object(); }
    };
}
'''
    )
    out = _normalize_cpp_cli(p.read_bytes())
    assert b"return MASK^ value;" in out
    assert b"return LIMIT% value;" in out
    assert b"System::Object  Box(T  item)" in out

    result = extract_cpp(p)
    assert result.get("parse_errors") is None
    assert ".Fold()" in _labels(p)


@pytest.mark.parametrize("expr", [
    b"int m = a% b;",
    b"int x = hash^ mask;",
    b"int c = count% 2;",
    b"int d = (a ^ b) % 7;",
    b"int e = a^*p;",
    b"int f = a^&b;",
    b"x %= y;",
])
def test_arithmetic_forms_survive(expr):
    src = b"ref class C { void f() { " + expr + b" } };"
    out = _normalize_cpp_cli(src)
    assert out is not None
    assert expr in out, f"{expr!r} was rewritten"


@pytest.mark.parametrize("decl,rewritten", [
    (b"System::String^ s;", b"System::String  s;"),
    (b"List<int>^ items;", b"List<int>  items;"),
    (b"DataTable^ t;", b"DataTable  t;"),
    (b"int% n;", b"int  n;"),
    (b"void F(String^, int);", b"void F(String , int);"),
    (b"array<String^>^ a;", b"array<String >  a;"),
])
def test_cli_type_suffixes_are_still_rewritten(decl, rewritten):
    src = b"ref class C { " + decl + b" };"
    out = _normalize_cpp_cli(src)
    assert out is not None
    assert len(out) == len(src)
    assert rewritten in out

def test_cpp_export_macros_survive(tmp_path):
    """Verify that classes with export macros extract correctly, including inherits edges."""
    p = tmp_path / "export.h"
    p.write_text(
        "class MODULE_API Widget : public BaseWidget {\n"
        "public:\n"
        "    void DoThing() {}\n"
        "};\n"
        "class SOME_OTHER_MACRO Widget2 {};\n"
        "class MODULE_API Widget3 final : public BaseWidget {};\n"
        "class API FINAL Foo {};\n"
        "struct EXPORT S {};\n"
    )
    from graphify.extract import extract_cpp
    result = extract_cpp(p)
    labels = [n["label"] for n in result["nodes"]]
    assert "Widget" in labels
    assert ".DoThing()" in labels
    assert "Widget2" in labels
    assert "Widget3" in labels
    assert "Foo" in labels
    assert "S" in labels

    # assertion that the inherits edge actually reappears
    edges = result.get("edges", [])
    nodes = {n["id"]: n["label"] for n in result["nodes"]}
    inherits_edges = [e for e in edges if e["relation"] == "inherits"]

    # We should have Widget -> BaseWidget, Widget3 -> BaseWidget
    widget_inherits = [e for e in inherits_edges if nodes.get(e["source"]) == "Widget" and nodes.get(e["target"]) == "BaseWidget"]
    assert widget_inherits, "Widget -> BaseWidget inherits edge should reappear after macro blanking"

    widget3_inherits = [e for e in inherits_edges if nodes.get(e["source"]) == "Widget3" and nodes.get(e["target"]) == "BaseWidget"]
    assert widget3_inherits, "Widget3 -> BaseWidget inherits edge should reappear after macro blanking"


def test_cpp_export_macro_does_not_break_variables(tmp_path):
    """Ensure elaborated type variable declarations don't trigger macro stripping."""
    p = tmp_path / "vars.h"
    p.write_text(
        "void F() {\n"
        "    for (class MODULE_API var: container) {}\n"
        "    class MODULE_API var2{1};\n"
        "    class MODULE_API v {1};\n"
        "}\n"
    )
    from graphify.extract import extract_cpp
    result = extract_cpp(p)
    # The extraction should just parse normally. We don't extract local vars, but
    # we ensure there are no parse_errors.
    assert result.get("parse_errors") is None


def test_cpp_export_macro_normalization_preserves_byte_offsets(tmp_path):
    src = (
        '#define API\n'
        "class API \n"
        "Widget : public Base {\n"
        "  int x;\n"
        "};\n"
    ).encode()
    from graphify.extract import _normalize_cpp_export_macros
    out = _normalize_cpp_export_macros(src)
    assert out is not None
    assert len(out) == len(src)
    assert b"class     \nWidget : public Base" in out

    # Check that newlines are preserved exactly
    assert out.count(b"\n") == src.count(b"\n")


def test_cpp_directive_block_comment_does_not_hide_following_function(tmp_path, capsys):
    source = tmp_path / "c.hpp"
    source.write_text(
        "#define RUN_ONCE(x) \\\n"
        "  do { \\\n"
        "    run(x); /* the comment */ \\\n"
        "  } while(0)\n"
        "inline void real_function() {}\n",
        encoding="utf-8",
    )
    control = tmp_path / "control.hpp"
    control.write_text(
        "#define RUN_ONCE(x) \\\n"
        "  do { \\\n"
        "    run(x); \\\n"
        "  } while(0)\n"
        "inline void real_function() {}\n",
        encoding="utf-8",
    )

    result = extract_cpp(source)
    assert result.get("parse_errors") is None
    assert _labels(source)[1:] == _labels(control)[1:]

    extract([source], root=tmp_path, cache_root=tmp_path, parallel=False)
    warning = capsys.readouterr().err
    assert "syntax errors" not in warning
    assert "partially extracted" not in warning


@pytest.mark.parametrize(
    "source, changed, parses",
    [
        (
            b"#define R(x) \\\n  do { \\\n    run(x); /* c */ \\\n  } while(0)\n"
            b"inline void f() {}\n",
            True,
            True,
        ),
        (b"#define V 1 /* c */ + 2\ninline void f() {}\n", True, True),
        (b"#define V 1'000 /* c */ + 2'000\ninline void f() {}\n", True, True),
        (
            b"#define R(x) a(x); /* c */ b(x); /* d */ \\\n  e(x)\n"
            b"inline void f() {}\n",
            True,
            True,
        ),
        (
            b"#define FOO(x) \\\n  /* long \\\n  comment */ \\\n  body(x)\n"
            b"void f() {}\n",
            True,
            True,
        ),
        (b'#define S "/* not */"\ninline void f() {}\n', False, False),
        (
            b'const char *s = "#define V 1 /* not */";\n'
            b"/*\n#define V 1 /* still not a directive\n*/\n"
            b"inline void f() {}\n",
            False,
            True,
        ),
        (
            b'const char *raw = R"tag(\n#define V 1 /* not */\n)tag";\n'
            b"inline void f() {}\n",
            False,
            True,
        ),
        (b"#define V 1 /* c */ + 2\r\ninline void f() {}\r\n", True, True),
        (b"\t  #  define V 1 /* c */ + 2\ninline void f() {}\n", True, True),
        (b"#define LAST 1 /* c */\ninline void f() {}\n", True, True),
        (b"#define FIRST 1 /* c */ \\\n  + 2\ninline void f() {}\n", True, True),
        (b"#define LINE 1 // c\ninline void f() {}\n", False, True),
        (
            b"#define X 1 // /* not block */\ninline void f() {}\n",
            False,
            True,
        ),
        (
            b"int x = 1 \\\n# define X 2 /* c */\ninline void f() {}\n",
            False,
            False,
        ),
        (
            b"#if FLAG /* c */ && \\\n  OTHER\nint value;\n#endif\n",
            False,
            True,
        ),
        (b"#include <a/*b*/c.h>\ninline void f() {}\n", False, True),
        (b"#define ONLY /* c */\ninline void f() {}\n", True, True),
        (b"#define ONLY(x, /* n */ y) /* c */\ninline void f() {}\n", True, True),
        (b"#define ONLY \t\r\ninline void f() {}\r\n", True, True),
        (b"#define ONLY\ninline void f() {}\n", False, True),
        (b"#define FIRST /* c */ 1\ninline void f() {}\n", True, True),
    ],
    ids=[
        "continued-macro",
        "object-like",
        "digit-separators",
        "two-comments",
        "comment-crossing-splice",
        "comment-marker-in-string",
        "fake-directives-in-normal-code",
        "fake-directive-in-raw-string",
        "crlf",
        "indented-directive",
        "comment-at-directive-end",
        "comment-before-continuation",
        "line-comment",
        "block-marker-in-line-comment",
        "directive-after-splice",
        "conditional-continuation",
        "include-path",
        "comment-is-all",
        "comment-is-all-function-like",
        "only-blanks",
        "nothing-after-the-name",
        "comment-before-value",
    ],
)
def test_cpp_directive_block_comment_normalization(tmp_path, source, changed, parses):
    normalized = _normalize_cpp_directive_comments(source)
    assert (normalized != source) is changed
    if not changed:
        assert normalized is source
    assert [
        i for i in range(len(normalized))
        if normalized[i:i + 2] == b"\\\n" or normalized[i:i + 3] == b"\\\r\n"
    ] == [
        i for i in range(len(source))
        if source[i:i + 2] == b"\\\n" or source[i:i + 3] == b"\\\r\n"
    ]

    path = tmp_path / "directive.hpp"
    path.write_bytes(source)
    assert (extract_cpp(path).get("parse_errors") is None) is parses


@pytest.mark.parametrize("suffix", [".c", ".h", ".cpp", ".hpp"])
@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("name", ["ONLY", "ONLY(x, y)"])
@pytest.mark.parametrize(
    "tail",
    ["", " ", "\t \t", " /* c */", "/* c */", " /* c */ ", " /* c */ /* d */\t", " // c",
     " \\\n", " \\\n  ", " /* c \\\n  d */", " /* c */ \\\n  /* d */ "],
    ids=["none", "blank", "tabs", "comment", "comment-next-to-name", "comment-blank",
         "two-comments", "line-comment", "splice", "splice-blanks", "spliced-comment",
         "comments-and-splice"],
)
def test_line_after_a_define_without_a_value_is_kept(tmp_path, suffix, tail, name, newline):
    """The grammars read it as the value when blanks, or a blanked comment,
    follow the name."""
    define = f"#define {name}{tail}"
    source = tmp_path / f"only{suffix}"
    source.write_bytes(
        f"{define}\nvoid first(void) {{}}\n{define}\n\n#include \"x.h\"\n"
        .replace("\n", newline).encode("utf-8"),
    )
    extracted = (extract_c if suffix in (".c", ".h") else extract_cpp)(source)
    assert extracted.get("parse_errors") is None
    lines = {n["label"]: n["source_location"] for n in extracted["nodes"]}
    assert lines["first()"] == f"L{2 + define.count(chr(10))}"
    assert "imports" in {e["relation"] for e in extracted["edges"]}


@pytest.mark.parametrize("suffix", [".c", ".h"])
def test_c_directive_block_comment_is_not_a_syntax_error(tmp_path, capsys, suffix):
    source = tmp_path / f"c{suffix}"
    source.write_text(
        "#define RUN_ONCE(x) \\\n"
        "  do { \\\n"
        "    run(x); /* the comment */ \\\n"
        "  } while(0)\n"
        "void real_function(void) {}\n",
        encoding="utf-8",
    )
    result = extract_c(source)
    assert result.get("parse_errors") is None
    node = next(n for n in result["nodes"] if n["label"] == "real_function()")
    assert node["source_location"] == "L5"
    extract([source], root=tmp_path, cache_root=tmp_path, parallel=False)
    assert "syntax errors" not in capsys.readouterr().err


def test_cpp_directive_comment_normalization_preserves_byte_offsets():
    source = (
        b"#define RUN_ONCE(x) \\\r\n"
        b"\tdo { \\\r\n"
        b"\t\trun(x); /* the \\\r\n"
        b"\t\tcomment */ \\\r\n"
        b"\t} while(0)\r\n"
        b"inline void real_function() {}\r\n"
    )
    normalized = _normalize_cpp_directive_comments(source)
    assert normalized != source
    assert len(normalized) == len(source)
    assert [i for i, byte in enumerate(normalized) if byte in b"\r\n"] == [
        i for i, byte in enumerate(source) if byte in b"\r\n"
    ]
    assert [
        i for i in range(len(normalized)) if normalized[i:i + 3] == b"\\\r\n"
    ] == [i for i in range(len(source)) if source[i:i + 3] == b"\\\r\n"]
    assert normalized.count(b"\n", 0, normalized.index(b"real_function")) == 5


def test_cpp_export_macro_all_caps_class_final(tmp_path):
    """Ensure an ALL-CAPS class name marked as final is not mistaken for a macro."""
    p = tmp_path / "final.h"
    p.write_text(
        "class MY_WIDGET final : public Base {};\n"
        "class MACRO Foo final : public Base {};\n"
    )
    from graphify.extract import extract_cpp
    result = extract_cpp(p)
    labels = [n["label"] for n in result["nodes"]]
    assert "MY_WIDGET" in labels, "MY_WIDGET was stripped as a macro!"
    assert "Foo" in labels


@pytest.mark.parametrize("decl", [
    "MYLIB_EXPORT uint64_t compute(int x);\n",
    "extern MYLIB_API int counter;\n",
    "namespace n {\nMYLIB_EXPORT\nuint64_t\ncompute(int x);\n}\n",
])
def test_cpp_export_macro_on_declaration_is_not_a_syntax_error(decl):
    """#5550: an export macro before a prototype must not report an ERROR."""
    import tree_sitter as ts
    import tree_sitter_cpp as tscpp

    from graphify.extract import _normalize_cpp_export_macros

    src = _normalize_cpp_export_macros(decl.encode())
    tree = ts.Parser(ts.Language(tscpp.language())).parse(src)
    assert not tree.root_node.has_error


def test_cpp_export_macro_on_definition_adds_no_phantom_node(tmp_path):
    """#5550: the macro must not become a node next to the real function."""
    body = "uint64_t helper(int x)\n{\n    return x;\n}\n\nvoid plain() {}\n"
    (tmp_path / "b.cpp").write_text("MYLIB_EXPORT " + body)
    (tmp_path / "c.cpp").write_text(body)
    with_macro = sorted(n["label"] for n in extract_cpp(tmp_path / "b.cpp")["nodes"])
    control = sorted(n["label"] for n in extract_cpp(tmp_path / "c.cpp")["nodes"])
    assert "MYLIB_EXPORT" not in with_macro
    assert len(with_macro) == len(control)


def test_cpp_export_decl_macro_keeps_offsets_and_defines():
    """Blanking keeps every byte offset; #define lines and lookalikes are untouched."""
    from graphify.extract import _normalize_cpp_export_macros

    src = (b"#define MYLIB_API __declspec(dllexport)\n"
           b"MYLIB_API int f();\n"
           b"DWORD WINAPI run(void*);\n"
           b"EXPORT int g();\n")
    out = _normalize_cpp_export_macros(src)
    assert len(out) == len(src)
    lines = out.split(b"\n")
    assert lines[0] == b"#define MYLIB_API __declspec(dllexport)"
    assert lines[1] == b"          int f();"
    assert lines[2] == b"DWORD WINAPI run(void*);"
    assert lines[3] == b"EXPORT int g();"


@pytest.mark.parametrize(
    "comment",
    [
        "// Implementation of the Widget class\n",
        "// Implementation of the Widget struct\n",
        "// Implementation of the Widget class\r\n",
        "// see class\n// Implementation of the Widget class\n",
    ],
    ids=["line-class", "line-struct", "line-class-crlf", "two-comment-lines"],
)
def test_cpp_export_macro_in_comment_keeps_return_type_reference(tmp_path, comment):
    source = tmp_path / "commented.cpp"
    control = tmp_path / "control.cpp"
    definition = "DWORD Widget::run() { return 0; }\n"
    source.write_text(comment + definition, encoding="utf-8")
    control.write_text(definition, encoding="utf-8")

    commented_result = extract_cpp(source)
    control_result = extract_cpp(control)

    def graph_facts(result):
        labels = {node["id"]: node["label"] for node in result["nodes"]}
        edges = {
            (labels.get(edge["source"]), edge["relation"], labels.get(edge["target"]))
            for edge in result["edges"]
        }
        return set(labels.values()), edges

    commented_labels, commented_edges = graph_facts(commented_result)
    control_labels, control_edges = graph_facts(control_result)
    assert ("Widget::run()", "references", "DWORD") in commented_edges
    assert ("Widget::run()", "references", "DWORD") in control_edges
    assert commented_labels - {source.name} == control_labels - {control.name}


def test_cpp_export_macro_after_directive_comment_keeps_return_type_reference(tmp_path):
    source = tmp_path / "directive.cpp"
    source.write_text(
        '#include "w.h" // the Widget class\n'
        "DWORD Widget::run() { return 0; }\n",
        encoding="utf-8",
    )

    result = extract_cpp(source)
    labels = {node["id"]: node["label"] for node in result["nodes"]}
    edges = {
        (labels.get(edge["source"]), edge["relation"], labels.get(edge["target"]))
        for edge in result["edges"]
    }
    assert ("Widget::run()", "references", "DWORD") in edges


@pytest.mark.parametrize(
    "source",
    [
        b'const char *s = "see MYLIB_API docs";',
        b"char c = 'A'; // MYLIB_EXPORT uint64_t f(int);",
        b"/* MYLIB_API int f(); */",
        b'R"x(\nMYLIB_API int f();\n)x"',
        b'u8R"x(\nMYLIB_API int f();\n)x"',
        b'const char *k = "class FOO Bar : Base";',
        b"// class MODULE_API Widget : public Base {",
        b"/* class MODULE_API Widget { */",
        b'R"x(int a;\nclass MODULE_API Widget : Base {\n)x"',
        b"'MYLIB_API int f();'",
        b"'class MODULE_API Widget :'",
    ],
)
def test_cpp_export_macros_inside_comments_and_literals_are_unchanged(source):
    from graphify.extract import _normalize_cpp_export_macros

    assert _normalize_cpp_export_macros(source) == source


@pytest.mark.parametrize(
    "source",
    [
        b"#define X 1 // class MODULE_API W : B\n",
        b"#include <x> /* note\nMYLIB_API int f(); */\nint g();\n",
        b'"a\\\nMYLIB_API int f();"',
    ],
    ids=["directive-line-comment", "multiline-directive-comment", "spliced-string"],
)
def test_cpp_export_macros_in_directive_tokens_are_unchanged(source):
    from graphify.extract import _normalize_cpp_export_macros

    assert _normalize_cpp_export_macros(source) == source


@pytest.mark.parametrize(
    "source, expected",
    [
        (
            b"/* c */ MYLIB_API int f();",
            b"/* c */           int f();",
        ),
        (
            b'"s"; class MODULE_API W {};',
            b'"s"; class            W {};',
        ),
        (
            b'R"x(\nMYLIB_API int hidden();\n)x"\nMYLIB_API int f();',
            b'R"x(\nMYLIB_API int hidden();\n)x"\n          int f();',
        ),
        (
            b"#endif /* a\n don't */\nMYLIB_API int f();",
            b"#endif /* a\n don't */\n          int f();",
        ),
        (
            b"#if 0\nthis isn't built\n#endif\nMYLIB_API int f();\nchar c = 'x';\n",
            b"#if 0\nthis isn't built\n#endif\n          int f();\nchar c = 'x';\n",
        ),
    ],
)
def test_cpp_export_macro_code_after_excluded_token_is_still_blanked(source, expected):
    from graphify.extract import _normalize_cpp_export_macros

    output = _normalize_cpp_export_macros(source)
    assert output == expected
    assert len(output) == len(source)


def test_cpp_export_macro_guard_and_blanking_preserve_crlf_positions():
    from graphify.extract import _normalize_cpp_export_macros

    source = (
        b"// MYLIB_API int hidden();\r\n"
        b"MYLIB_API int f();\r\n"
        b'"class MODULE_API Hidden {";\r\n'
        b"class MODULE_API Visible {};\r\n"
    )
    expected = (
        b"// MYLIB_API int hidden();\r\n"
        b"          int f();\r\n"
        b'"class MODULE_API Hidden {";\r\n'
        b"class            Visible {};\r\n"
    )
    output = _normalize_cpp_export_macros(source)
    assert output == expected
    assert len(output) == len(source)
    assert [i for i, byte in enumerate(output) if byte in b"\r\n"] == [
        i for i, byte in enumerate(source) if byte in b"\r\n"
    ]
