"""Dot syntax needs evidence that the getter belongs to the receiver (#6249)."""

import pytest

from graphify.extract import extract_objc


def _accesses(path, body, *, kind="-", getter="- (int)value", peer_type="View *"):
    path.write_text(f"""@implementation View
{getter} {{ return 1; }}
- (Other *)child {{ return nil; }}
{kind} (void)read:(Other *)other peer:({peer_type})peer {{
{body}
}}
@end
""")
    result = extract_objc(path)
    assert "error" not in result
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    return [
        (labels[e["target"]], e["source_location"])
        for e in result["edges"] if e["relation"] == "accesses"
    ]


@pytest.mark.parametrize(
    "body",
    [
        "(void)other.value;",
        "Other *local = other; (void)local.value;",
        "id unknown = other; (void)unknown.value;",
        "(void)self->value;",
        "(void)[other child].value;",
        "{ Other *peer = other; (void)peer.value; }",
        "void (^read)(Other *) = ^(Other *peer) { (void)peer.value; };",
        "for (id peer in items) { (void)peer.value; }",
        "for (Other *peer in items) { (void)peer.value; }",
    ],
)
def test_unrelated_receiver_cannot_borrow_a_getter(tmp_path, body):
    # Only the control on the next line should reach the getter.
    assert _accesses(tmp_path / "View.m", body + "\n(void)self.value;") == [("-value", "L6")]


@pytest.mark.parametrize(
    "peer_type",
    [
        "View * _Nullable",
        "View * _Nonnull",
        "View * _Null_unspecified",
        "nullable View *",
        "nonnull View *",
        "null_unspecified View *",
        "const View *",
        "View * __weak",
        "View /* owner */ * const",
    ],
)
def test_qualified_same_class_parameter_keeps_the_getter(tmp_path, peer_type):
    assert _accesses(tmp_path / "View.m", "(void)peer.value;", peer_type=peer_type) == [("-value", "L5")]


@pytest.mark.parametrize(
    "peer_type",
    ["Other * _Nullable", "View **", "View * _Nullable *", "View * (^)(void)", "View * (*)(void)"],
)
def test_qualified_parameter_requires_one_object_pointer(tmp_path, peer_type):
    body = "(void)peer.value;\n(void)self.value;"
    assert _accesses(tmp_path / "View.m", body, peer_type=peer_type) == [("-value", "L6")]


@pytest.mark.parametrize("receiver", ["self", "(self)", "peer", "local"])
def test_known_instance_keeps_the_getter(tmp_path, receiver):
    body = f"View *local = peer; (void){receiver}.value;"
    assert _accesses(tmp_path / "View.m", body) == [("-value", "L5")]


def test_chained_dot_keeps_only_the_proven_receiver(tmp_path):
    body = "(void)self.child.value;\n(void)self.value;"
    assert _accesses(tmp_path / "View.m", body) == [("-child", "L5"), ("-value", "L6")]


def test_shadow_does_not_consume_the_real_access(tmp_path):
    body = "{ id peer = other; (void)peer.value; }\n(void)peer.value;"
    assert _accesses(tmp_path / "View.m", body) == [("-value", "L6")]


def test_dot_requires_the_matching_method_kind_and_zero_arguments(tmp_path):
    path = tmp_path / "View.m"
    assert _accesses(path, "(void)self.value;", kind="+") == []
    assert _accesses(path, "(void)self.value;", getter="- (int)value:(int)x") == []
    assert _accesses(path, "(void)View.value;", getter="+ (int)value") == [("+value", "L5")]
