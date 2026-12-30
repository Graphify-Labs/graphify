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


@pytest.mark.parametrize("comment,newline", [
    ("// exposed to QML", "\n"), ("/* exposed to QML */", "\n"), ("// exposed to QML", "\r\n"),
])
def test_comments_between_class_macros_keep_the_class(tmp_path, comment, newline):
    source = dedent(f"""\
        class Backend final : public QObject
        {{
            Q_OBJECT
            QML_ELEMENT {comment}
            QML_UNCREATABLE("Backend is provided by the application (see main).")
            Q_PROPERTY(QString name READ name NOTIFY pathChanged FINAL)

        public:
            QString name() const {{ return name_; }}

        signals:
            void pathChanged();
        }};
    """).replace("\n", newline)
    header = tmp_path / "Backend.h"
    header.write_bytes(source.encode())
    nodes = {n["label"]: n for n in extract_cpp(header)["nodes"]}
    assert nodes["Backend"]["source_location"] == "L1"
    assert nodes[".name()"]["source_location"] == "L9"
    assert nodes[".pathChanged()"]["type"] == "signal"
    assert nodes["name"]["type"] == "property"


def test_macros_after_a_lone_cr_line_comment_stay_inside_the_comment():
    from tree_sitter import Language, Parser
    import tree_sitter_cpp
    from graphify.extractors.qt_events import normalize_qt_macros

    source = (b'class A : public QObject\r{\r    Q_OBJECT\r    QML_ELEMENT // note\r'
              b'    int stray = 1;\r    QML_UNCREATABLE("x")\r};\r')
    root = Parser(Language(tree_sitter_cpp.language())).parse(source).root_node
    tail = source.index(b"// note")
    assert normalize_qt_macros(root, source)[0][tail:] == source[tail:]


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


def test_qt_scriptable_annotations_keep_real_signal_and_slot_sections(tmp_path):
    result = extract_cpp(_write(tmp_path / "Clock.hpp", """
        class Clock : public QObject {
            Q_OBJECT
            Q_CLASSINFO("D-Bus Interface", "org.example.Clock")
            Q_PROPERTY(bool enabled READ enabled NOTIFY enabledChanged)
        public:
            bool enabled() const;
        public Q_SLOTS:
            Q_SCRIPTABLE void start();
        Q_SIGNALS:
            Q_SCRIPTABLE void enabledChanged();
            Q_SCRIPTABLE void fired(int id);
        };
    """))
    assert {(n["label"], n["type"]) for n in result["nodes"] if n.get("type")} == {
        ("enabled", "property"), (".start()", "slot"), (".enabledChanged()", "signal"),
        (".fired()", "signal"),
    }
    assert not any(n["label"].startswith(".Q_CLASSINFO") for n in result["nodes"])


def test_uncreatable_attached_type_keeps_properties_and_signals(tmp_path):
    result = extract_cpp(_write(tmp_path / "Exposure.h", """
        class Exposure : public QObject
        {
            Q_OBJECT
            QML_ELEMENT
            QML_UNCREATABLE("Only available as an attached property")
            QML_ATTACHED(Exposure)
            Q_PROPERTY(bool exposed READ isExposed NOTIFY exposedChanged)
        public:
            bool isExposed() const;
            Q_SIGNAL void exposedChanged();
        };
    """))
    assert [(n["label"], n.get("type")) for n in result["nodes"] if n.get("type")] == [
        ("exposed", "property"), (".exposedChanged()", "signal"),
    ]
    assert [e["alias"] for e in result["cpp_qml_aliases"]] == ["Exposure"]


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
        {"class_label": "Backend", "alias": "AppBackend", "uri": "Demo", "version": "1.0",
         "singleton": True}
    ]
    assert [n["label"] for n in result["nodes"] if n.get("type") == "property"] == ["value"]
    assert not any(e.get("context") == "property_notify" for e in result["edges"])


@pytest.mark.parametrize(("sibling", "label"), [
    ("enum class Status { Ready };", "Status"),
    ("int _status;", "_status"),
])
@pytest.mark.parametrize("getter_first", [True, False])
def test_property_getter_keeps_an_identity_distinct_from_its_siblings(
        tmp_path, sibling, label, getter_first):
    getter = "Q_INVOKABLE int status() const;"
    first, second = (getter, sibling) if getter_first else (sibling, getter)
    result = extract_cpp(_write(tmp_path / "Clock.hpp", f"""
        class Clock : public QObject {{
            Q_OBJECT
            Q_PROPERTY(int status READ status)
        public:
            {first}
            {second}
        }};
    """))
    nodes = {n["id"]: n for n in result["nodes"]}
    sibling_node, = (n for n in nodes.values() if n["label"] == label)
    assert sibling_node.get("type") != "invokable" and "_cpp_member_records" not in sibling_node
    read, = (e for e in result["edges"] if e.get("context") == "property_read")
    accessor = nodes[read["target"]]
    assert (accessor["label"], accessor["type"]) == (".status()", "invokable")
    assert accessor["source_location"] == ("L5" if getter_first else "L6")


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


@pytest.mark.parametrize(("declaration", "signature"), [
    ("QMap<int, int> data", "QMap<int,int>"),
    ("const QMap<int, QList<QPair<int, QString>>> &data, bool ok",
     "QMap<int,QList<QPair<int,QString> > >,bool"),
])
def test_legacy_template_parameters_resolve_across_headers(tmp_path, declaration, signature):
    header = _write(tmp_path / "events.hpp", f"""
        class Events : public QObject {{
            Q_OBJECT
        signals:
            void changed({declaration});
        public slots:
            void show({declaration});
            void clear();
        }};
    """)
    wire = _write(tmp_path / "wire.cpp", f"""
        #include "events.hpp"
        void wire(Events *e) {{
            QObject::connect(e, SIGNAL(changed({signature})), e, SLOT(show({signature})));
            QObject::disconnect(e, SIGNAL(changed({signature})), e, SLOT(clear()));
            QObject::connect(e, SIGNAL(changed(QMap<int,bool>)), e, SLOT(clear()));
        }}
    """)
    for files in ([header, wire], [wire, header]):
        result = extract(files, root=tmp_path, cache_root=tmp_path / "cache")
        assert sorted(_relationships(result)) == [
            ("connects", "Events::changed", "Events::show", "L3"),
            ("disconnects", "Events::changed", "Events::clear", "L4"),
        ]


@pytest.mark.parametrize("parameters", [
    "QMap<int,int", "QMap<int,int>>", "QPair<,int>", "QPair<int,>", "int,,bool", "bool,",
])
def test_incomplete_legacy_parameters_do_not_produce_signature_facts(parameters):
    from graphify.extractors.qt_events import _LEGACY, _legacy

    match = _LEGACY.fullmatch(f"SIGNAL(changed({parameters}))")
    assert match is not None
    assert _legacy(match, "this", {}, 0) is None


@pytest.mark.parametrize("ordinary_first", [True, False])
def test_legacy_overloads_require_a_unique_signature_of_the_right_kind(tmp_path, ordinary_first):
    ordinary = "public: void fired(int); void handle(int);"
    cpp = _write(tmp_path / "Worker.cpp", f"""
        class Worker : public QObject {{
            Q_OBJECT
            {ordinary if ordinary_first else ""}
        signals:
            void fired(bool);
            void fired(QMap<int, int>);
        public slots:
            void handle(bool);
            void handle(QMap<int, int>);
            {"" if ordinary_first else ordinary}
        public:
            void bind(Worker *peer) {{
                connect(peer, SIGNAL(fired(bool)), this, SLOT(handle(bool)));
                disconnect(peer, SIGNAL(fired(QMap<int,int>)), this, SLOT(handle(QMap<int,int>)));
                connect(peer, SIGNAL(fired(int)), this, SLOT(handle(int)));
                connect(peer, SIGNAL(fired(bool)), this, SLOT(handle(QMap<int,int>)));
                connect(peer, &Worker::fired, this, &Worker::handle);
                emit fired(true);
            }}
        }};
    """)
    result = extract([cpp], root=tmp_path, cache_root=tmp_path / "cache")
    for label, kind in [(".fired()", "signal"), (".handle()", "slot")]:
        node, = (n for n in result["nodes"] if n["label"] == label)
        assert node["type"] == kind
        records = node["_cpp_member_records"]
        assert [(r["qt_kind"], r["qt_parameters"]) for r in records if "qt_kind" in r] == [
            (kind, ["bool"]), (kind, ["QMap<int,int>"]),
        ]
        assert "qt_kind" not in records[0 if ordinary_first else -1]
    assert sorted(_relationships(result)) == [
        ("connects", "Worker::fired", "Worker::handle", "L13"),
        ("disconnects", "Worker::fired", "Worker::handle", "L14"),
    ]


def test_same_name_signal_and_slot_are_not_interchangeable(tmp_path):
    cpp = _write(tmp_path / "Mixed.cpp", """
        class Mixed : public QObject {
            Q_OBJECT
            Q_SIGNAL void change(int);
            Q_SLOT void change(bool);
            Q_SLOT void receive(int);
            Q_SIGNAL void ready(bool);
            Q_SIGNAL void duplicate(int n);
            Q_SIGNAL void duplicate(int other);
            void wire() {
                connect(this, SIGNAL(change(int)), this, SLOT(receive(int)));
                connect(this, SIGNAL(ready(bool)), this, SLOT(change(bool)));
                connect(this, SIGNAL(change(bool)), this, SLOT(clear()));
                connect(this, SIGNAL(duplicate(int)), this, SLOT(receive(int)));
            }
            Q_SLOT void clear();
        };
    """)
    result = extract([cpp], root=tmp_path, cache_root=tmp_path / "cache")
    assert sorted(_relationships(result)) == [
        ("connects", "Mixed::change", "Mixed::receive", "L10"),
        ("connects", "Mixed::ready", "Mixed::change", "L11"),
    ]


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
