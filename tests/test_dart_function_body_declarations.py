"""Statements inside a Dart function body are not declarations (#6320).

The variable pass (step 4) and the function pass (step 5) of the regex Dart
extractor accepted any line indented 0-2 spaces, "to avoid matching local
variables inside functions". Two-space indentation is the standard Dart style,
so the body of a top-level function sits at exactly that indent and every
statement in it was scanned as a declaration:

* `return compute(1);` / `await connect();` read as a function `compute` /
  `connect` whose return type is `return` / `await`: the CALL SITE got a
  `defines` edge, so the real definition in another file gained a twin.
* `return value;` / `await x;` / `throw e;` read as a variable of type
  `return` / `await` / `throw`: one sourceless node named after the keyword,
  shared by every file that hit this, bridged unrelated files.
* a local such as `final doubled = x * 2;` became a file-level variable.

A match now counts only at file top level or directly inside a class, mixin,
enum or extension body. Class members, enum members, extension members and
top-level declarations are unaffected.
"""
from __future__ import annotations

import textwrap
from pathlib import Path

from graphify.extract import extract, extract_dart

_KEYWORDS = {"return", "await", "throw", "yield", "else"}


def _extract_one(tmp_path: Path, source: str, name: str = "lib.dart") -> dict:
    path = tmp_path / name
    path.write_text(textwrap.dedent(source), encoding="utf-8")
    return extract_dart(path)


def _labels_by_relation(result: dict, relation: str) -> set[str]:
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    return {labels[e["target"]] for e in result["edges"] if e["relation"] == relation}


def _defined_labels(result: dict) -> set[str]:
    return _labels_by_relation(result, "defines")


def test_call_sites_in_a_top_level_function_are_not_definitions(tmp_path: Path) -> None:
    result = _extract_one(tmp_path, """\
        int run() {
          return compute(1);
        }

        Future<void> boot() async {
          await connect();
        }
        """)
    defined = _defined_labels(result)
    assert {"run", "boot"} <= defined
    assert "compute" not in defined
    assert "connect" not in defined
    assert not [n for n in result["nodes"] if n["label"] in {"compute", "connect"}]


def test_no_node_or_edge_for_a_statement_keyword(tmp_path: Path) -> None:
    result = _extract_one(tmp_path, """\
        int parse(String raw) {
          final value = int.tryParse(raw);
          if (value == null) {
            throw FormatException(raw);
          }
          return value;
        }

        Future<String> load(Future<String> pending) async {
          await pending;
          return pending;
        }

        Iterable<int> count(int n) sync* {
          yield n;
        }

        void fail(Object error) {
          throw error;
        }
        """)
    labels = {n["label"] for n in result["nodes"]}
    assert labels.isdisjoint(_KEYWORDS)
    assert not [e for e in result["edges"] if e["target"] in _KEYWORDS]


def test_locals_of_a_top_level_function_stay_out_of_the_file(tmp_path: Path) -> None:
    result = _extract_one(tmp_path, """\
        void main() {
          final doubled = 2 * 2;
          var count = 0;
          String label = 'x';
          late Repo repo;
          AuthService? auth;
          jsonMap data = load();
          print(doubled + count);
        }

        void configure({required int retries}) {
          final attempts = retries + 1;
          void retryOnce(int n) {}
          retryOnce(attempts);
        }
        """)
    defined = _defined_labels(result)
    assert {"main", "configure"} <= defined
    # A nested local function is local to its body, like a local variable.
    assert defined.isdisjoint({"doubled", "count", "label", "repo", "auth", "data", "attempts", "retryOnce"})
    # The file still uses the types its locals are declared with: nullable, or
    # named in lowercase (legal Dart, if unusual).
    referenced = {label.rstrip("?") for label in _labels_by_relation(result, "references")}
    assert {"Repo", "AuthService", "jsonMap"} <= referenced


def test_a_string_in_a_function_header_does_not_make_it_a_type(tmp_path: Path) -> None:
    result = _extract_one(tmp_path, """\
        @Deprecated('Use the class Foo instead')
        int old() {
          final local = 1;
          return compute(local);
        }
        """)
    defined = _defined_labels(result)
    assert "old" in defined
    assert defined.isdisjoint({"local", "compute"})


def test_a_brace_inside_a_string_does_not_end_or_open_a_body(tmp_path: Path) -> None:
    result = _extract_one(tmp_path, '''\
        void main() {
          print('{ not a block');
          final local = '}';
          final other = "${'{'}";
          final nested = "${f("{")}";
          final escaped = """a \\""" b {""";
          final raw = r'\\';
        }

        int afterMain() => 1;

        class Later {
          int field = 0;
          void method() {}
        }
        ''')
    defined = _defined_labels(result)
    assert {"main", "afterMain", "Later", "field", "method"} <= defined
    assert defined.isdisjoint({"local", "other", "nested", "escaped", "raw"})


def test_unbalanced_braces_fall_back_to_the_indentation_rule(tmp_path: Path) -> None:
    # A file cut off mid-body: the brace scan is not trusted, so nothing that
    # the indentation rule alone would keep is lost.
    result = _extract_one(tmp_path, """\
        const int limit = 3;

        class Config {
          int retries = limit;
        }

        void main() {
          final x = 1;
        """)
    assert {"limit", "Config", "retries", "main"} <= _defined_labels(result)


def test_a_stray_paren_left_by_the_comment_stripper_falls_back(tmp_path: Path) -> None:
    # Dart block comments nest; the comment stripper ends this one at the first
    # `*/` and leaves ` see (docs */` behind. The unmatched `(` must not turn
    # the class body below into a function body.
    result = _extract_one(tmp_path, """\
        /* outer /* inner */ see (docs */
        class Store {
          int count = 0;
          void reset() {}
        }
        """)
    assert {"Store", "count", "reset"} <= _defined_labels(result)


def test_top_level_and_member_declarations_are_kept(tmp_path: Path) -> None:
    # Passes before and after the fix: nothing outside a function body is lost.
    result = _extract_one(tmp_path, """\
        const int maxRetries = 3;
        final registry = <String, int>{};

        void main() {
          print(registry);
        }

        int afterMain() => maxRetries;

        final handler = () {
          return 1;
        };

        @immutable
        class Widget {
          final String title;
          static const int version = 2;
          Widget(this.title);

          String render() {
            final buffer = StringBuffer();
            return buffer.toString();
          }
        }

        mixin Logging on Widget {
          int level = 0;
          void log(String m) {}
        }

        enum Mode {
          fast,
          slow;

          final int weight = 1;
          bool isFast() => this == Mode.fast;
        }

        extension WidgetX on Widget {
          String shout() => title.toUpperCase();
        }

        extension<T> on List<T> {
          T firstOr(T fallback) => isEmpty ? fallback : first;
        }

        extension type Meters(int value) {
          Meters doubled() => Meters(value * 2);
        }

        class Counter extends Cubit<({bool loading, String? error})> {
          final int seed = 0;
          void reset() {}
        }

        final class $Closeable$Type extends JObjType<Closeable> {
          String get signature => r'Ljava/io/Closeable;';
        }

        String trailing() {
          return 'ok';
        }
        """)
    defined = _defined_labels(result)
    expected = {
        "maxRetries", "registry", "main", "afterMain", "handler", "trailing",
        "Widget", "title", "version", "render",
        "Logging", "level", "log",
        "Mode", "weight", "isFast",
        "WidgetX", "shout", "firstOr", "Meters", "doubled",
        "Counter", "seed", "reset", "signature",
    }
    assert expected <= defined, sorted(expected - defined)


def test_a_call_site_does_not_twin_the_real_definition_across_files(tmp_path: Path) -> None:
    files = {
        "a.dart": """\
            import 'b.dart';

            int run() {
              return compute(1);
            }
            """,
        "b.dart": """\
            int compute(int x) {
              final doubled = x * 2;
              return doubled;
            }
            """,
    }
    paths = []
    for rel, text in files.items():
        p = tmp_path / rel
        p.write_text(textwrap.dedent(text), encoding="utf-8")
        paths.append(p)
    result = extract(paths, cache_root=tmp_path, root=tmp_path)

    computes = [n for n in result["nodes"] if n["label"] == "compute"]
    assert len(computes) == 1, computes
    assert str(computes[0]["source_file"]).endswith("b.dart")
    assert not [n for n in result["nodes"] if n["label"] in _KEYWORDS | {"doubled"}]
