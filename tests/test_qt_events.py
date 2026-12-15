"""Qt C++ declarations and signal flow, separate from ordinary C++ calls."""
from textwrap import dedent

import pytest

from graphify.extract import extract, extract_cpp


def _write(path, source):
    path.write_text(dedent(source).strip() + "\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("alias", ["AppBackend", '"AppBackend"'])
def test_named_element_does_not_consume_following_members(tmp_path, alias):
    result = extract_cpp(_write(tmp_path / "Backend.hpp", f"""
        class Backend : public QObject {{
            Q_OBJECT
            QML_NAMED_ELEMENT( {alias} )
            Q_PROPERTY(int count READ count NOTIFY countChanged)
        signals:
            void countChanged();
        public:
            int count() const;
        }};
    """))
    owner = next(n for n in result["nodes"] if n["label"] == "Backend")
    assert [(a["class_nid"], a["alias"]) for a in result.get("cpp_qml_aliases", [])] == [
        (owner["id"], "AppBackend"),
    ]
    assert [(n["label"], n["source_location"]) for n in result["nodes"]
            if n.get("type") == "signal"] == [(".countChanged()", "L6")]
    assert not any(n["label"] == "AppBackend" for n in result["nodes"])


def test_invokable_prototype_and_inline_members_keep_real_types(tmp_path):
    result = extract_cpp(_write(tmp_path / "View.hpp", """
        class View : public QObject {
            Q_OBJECT
            QML_ELEMENT
        public:
            Q_INVOKABLE explicit View(QObject *parent = nullptr);
            Q_INVOKABLE void launch(int id);
            Q_INVOKABLE QString title() const { return {}; }
            Q_SIGNAL void changed();
            Q_SLOT void stop();
        public Q_SLOTS:
            void refresh() { launch(0); }
        private:
            void internal();
        };
    """))
    nodes = {n["id"]: n for n in result["nodes"]}
    assert {(nodes[e["target"]]["label"], nodes[e["target"]].get("type"), e.get("context"))
            for e in result["edges"] if e["relation"] == "method"} == {
        (".View()", "invokable", "invokable"),
        (".launch()", "invokable", "invokable"),
        (".title()", "invokable", "invokable"),
        (".changed()", "signal", "signal"),
        (".stop()", "slot", "slot"),
        (".refresh()", "slot", "slot"),
        (".internal()", None, None),
    }
    assert [nodes[e["target"]]["label"] for e in result["edges"]
            if e.get("context") == "return_type"] == ["QString"]
    assert [nodes[e["target"]]["label"] for e in result["edges"]
            if e["relation"] == "calls"] == [".launch()"]


def test_comments_and_literals_are_not_qt_declarations(tmp_path):
    result = extract_cpp(_write(tmp_path / "Plain.cpp", """
        struct Plain {
            const char *text = R"x(QML_NAMED_ELEMENT("Decoy") Q_PROPERTY(int ghost READ ghost))x";
            int /* QML_NAMED_ELEMENT(Wrong) */ count;
            void /* Q_INVOKABLE */ ordinary() {}
            void Q_INVOKABLE() {}
        };
    """))
    assert not result.get("cpp_qml_aliases")
    assert not any(n.get("type") in {"invokable", "property"} for n in result["nodes"])
    assert {"text", "count", ".ordinary()", ".Q_INVOKABLE()"} <= {n["label"] for n in result["nodes"]}


def test_bare_qt_macros_do_not_shift_call_offsets(tmp_path):
    header = _write(tmp_path / "Panel.hpp", """
        #define MARKER Q_OBJECT
        const char *label = "Q_OBJECT";
        // Q_GADGET
        class Panel : public QObject {
            Q_OBJECT
        public:
            void open() { render(); }
        };
    """)
    result = extract_cpp(header)
    call, = (c for c in result["raw_calls"] if c["callee"] == "render")
    assert call["cpp_call_byte"] == header.read_bytes().index(b"render()")


def test_qt_macro_masking_leaves_preprocessor_and_literal_text_unchanged():
    from tree_sitter import Language, Parser
    import tree_sitter_cpp
    from graphify.extractors.qt_events import normalize_qt_macros

    source = b"""class Plain {
    #define Q_OBJECT
    #define OTHER Q_GADGET
    const char *text = "Q_OBJECT";
    // Q_GADGET
};"""
    root = Parser(Language(tree_sitter_cpp.language())).parse(source).root_node
    assert normalize_qt_macros(root, source) == (source, {})


def test_singleton_registration_and_commented_property_accessor(tmp_path):
    result = extract_cpp(_write(tmp_path / "Backend.cpp", """
        class Backend : public QObject {
            Q_OBJECT
            Q_PROPERTY(int value READ value /* NOTIFY ignored */)
        public:
            int value() const;
        };
        void init(Backend *backend) {
            qmlRegisterSingletonInstance<Backend>("Demo", 1, 0, "AppBackend", backend);
        }
    """))
    assert result.get("cpp_qml_aliases") == [
        {"class_label": "Backend", "alias": "AppBackend", "uri": "Demo", "version": "1.0"}
    ]
    assert [n["label"] for n in result["nodes"] if n.get("type") == "property"] == ["value"]
    assert not any(e.get("context") == "property_notify" for e in result["edges"])


def _relationships(result):
    names = {n["id"]: n.get("_cpp_qualified", n["label"]) for n in result["nodes"]}
    return [(e["relation"], names[e["source"]], names[e["target"]], e["source_location"])
            for e in result["edges"] if e["relation"] in {"emits", "connects", "disconnects", "calls"}]


def test_member_pointers_and_emission_resolve_across_includes(tmp_path):
    header = _write(tmp_path / "types.hpp", """
        namespace app {
            class Sender : public QObject {
                Q_OBJECT
            public:
                void send();
            Q_SIGNALS:
                void ready(int n);
            };
            class Sink : public QObject {
                Q_OBJECT
            public slots:
                void listen(int n);
            public:
                void ordinary(int n);
                void bind(Sender *s);
            };
        }
    """)
    source = _write(tmp_path / "wire.cpp", """
        #include "types.hpp"
        void wire(app::Sender *s, app::Sink *r) {
            QObject::connect(s, &app::Sender::ready, r, &app::Sink::listen, Qt::QueuedConnection);
            QObject::disconnect(s, &app::Sender::ready, r, &app::Sink::listen);
            QObject::connect(s, &app::Sender::ready, r, &app::Sink::ordinary);
        }
        void app::Sender::send() {
            emit ready(1);
        }
        void app::Sink::bind(app::Sender *s) {
            connect(s, &Sender::ready, this, &Sink::listen);
            Q_EMIT s->ready(2);
        }
    """)
    result = extract([header, source], root=tmp_path, cache_root=tmp_path / "cache")
    assert sorted(_relationships(result)) == [
        ("connects", "app::Sender::ready", "app::Sink::listen", "L11"),
        ("connects", "app::Sender::ready", "app::Sink::listen", "L3"),
        ("connects", "app::Sender::ready", "app::Sink::ordinary", "L5"),
        ("disconnects", "app::Sender::ready", "app::Sink::listen", "L4"),
        ("emits", "app::Sender::send", "app::Sender::ready", "L8"),
        ("emits", "app::Sink::bind", "app::Sender::ready", "L12"),
    ]
    events = [e for e in result["edges"] if e["relation"] in {"connects", "disconnects", "emits"}]
    assert {e["source_file"] for e in events} == {"wire.cpp"}
    assert [e["source_location"] for e in events if e["confidence"] == "INFERRED"] == ["L12"]
    cached = extract([source, header], root=tmp_path, cache_root=tmp_path / "cache")
    assert sorted(_relationships(cached)) == sorted(_relationships(result))


def test_emit_preserves_argument_calls_and_direct_invocation(tmp_path):
    cpp = _write(tmp_path / "Sender.cpp", """
        int value() { return 1; }
        class Sender : public QObject {
            Q_OBJECT
        public:
            Q_INVOKABLE void send() {
                emit changed(value());
                if (enabled) Q_EMIT /* next */ this->changed(2);
                changed(3);
            }
        signals:
            void changed(int n);
        };
    """)
    result = extract([cpp], root=tmp_path, cache_root=tmp_path / "cache")
    assert sorted(_relationships(result)) == [
        ("calls", "Sender::send", "Sender::changed", "L8"),
        ("calls", "Sender::send", "value()", "L6"),
        ("emits", "Sender::send", "Sender::changed", "L6"),
        ("emits", "Sender::send", "Sender::changed", "L7"),
    ]


def test_legacy_signatures_are_not_nested_calls(tmp_path):
    cpp = _write(tmp_path / "Worker.cpp", """
        class Worker : public QObject {
            Q_OBJECT
        public:
            void bind(Worker *peer) {
                connect(peer, SIGNAL(done()), this, SLOT(reset()));
                QObject::disconnect(peer, SIGNAL(progress(int)), this, SLOT(show(int)));
                connect(unknown, SIGNAL(done()), this, SLOT(reset()));
                connect(peer, SIGNAL(progress(bool)), this, SLOT(show(int)));
                QObject::disconnect(peer, SIGNAL(done()), nullptr, nullptr);
                connect(peer, SIGNAL(done()), SLOT(reset()));
                QObject::connect(peer, SIGNAL(done()), this, &Worker::reset);
            }
        signals:
            void done();
            void progress(int n);
        public slots:
            void reset() {}
            void show(int n) {}
        };
    """)
    result = extract([cpp], root=tmp_path, cache_root=tmp_path / "cache")
    assert sorted(_relationships(result)) == [
        ("connects", "Worker::done", "Worker::reset", "L10"),
        ("connects", "Worker::done", "Worker::reset", "L5"),
        ("disconnects", "Worker::progress", "Worker::show", "L6"),
    ]
    assert {e["confidence"] for e in result["edges"] if e["relation"] in {
        "connects", "disconnects",
    }} == {"INFERRED"}


def test_shadowing_connect_method_remains_a_direct_call(tmp_path):
    cpp = _write(tmp_path / "Client.cpp", """
        class Sender : public QObject { Q_OBJECT signals: void ready(); };
        struct Client {
            void handle();
            void connect(Sender *, void(Sender::*)(), Client *, void(Client::*)());
            void run(Sender *s) {
                connect(s, &Sender::ready, this, &Client::handle);
            }
        };
    """)
    result = extract([cpp], root=tmp_path, cache_root=tmp_path / "cache")
    assert _relationships(result) == [("calls", "Client::run", "Client::connect", "L6")]


def test_no_guessed_signals_overloads_or_non_qt_operations(tmp_path):
    cpp = _write(tmp_path / "Worker.cpp", """
        void connect(int fd) {}
        class Worker : public QObject {
            Q_OBJECT
        signals:
            void ready();
            void overloaded();
            void overloaded(int);
        public:
            void handle();
            void run() {
                connect(42);
                Network::connect(this, &Worker::ready, this, &Worker::handle);
                QObject::connect(this, &Worker::handle, this, &Worker::ready);
                QObject::connect(this, &Worker::overloaded, this, &Worker::handle);
                QObject::disconnect(this, &Worker::ready, this, &Worker::overloaded);
                QObject::connect(this, &Missing::ready, this, &Worker::handle);
                // QObject::connect(this, &Worker::ready, this, &Worker::handle);
                const char *s = "Q_EMIT ready();";
                emit overloaded();
                Q_EMIT handle();
            }
        };
    """)
    result = extract([cpp], root=tmp_path, cache_root=tmp_path / "cache")
    assert _relationships(result) == [("calls", "Worker::run", "connect()", "L11")]
