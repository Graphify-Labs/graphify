from graphify.extract import extract


def test_local_messages_use_receiver_and_exact_selector(tmp_path):
    path = tmp_path / "Demo.m"
    path.write_text("""@implementation Guide
+ (id)alloc { return nil; }
- (id)init { return self; }
+ (void)reset {}
- (void)run {}
@end
@implementation Controller
- (void)controllerInit {}
- (void)tabInit {}
- (void)viewDealloc {}
- (void)run {}
- (void)send:(id)x to:(id)y {}
- (void)show {
    id guide = [[Guide alloc] init];
    [self run];
    [Guide reset];
    [self controllerInit];
    [self send:nil to:nil];
}
@end
""")
    result = extract([path], cache_root=tmp_path, parallel=False)
    nodes = {n["id"]: n for n in result["nodes"]}
    owners = {e["target"]: nodes[e["source"]]["label"] for e in result["edges"] if e["relation"] == "method"}
    calls = {(owners[e["target"]], nodes[e["target"]]["label"], e["source_location"])
             for e in result["edges"] if e["relation"] == "calls" and nodes[e["source"]]["label"] == "-show"}
    assert calls == {
        ("Guide", "+alloc", "L14"),
        ("Guide", "-init", "L14"),
        ("Guide", "+reset", "L16"),
        ("Controller", "-run", "L15"),
        ("Controller", "-controllerInit", "L17"),
        ("Controller", "-sendto", "L18"),
    }


def test_local_selector_mismatch_cannot_fall_back_to_the_flat_name(tmp_path):
    path = tmp_path / "Other.m"
    path.write_text("""@implementation Other
- (void)run {}
- (void)show {
    [self run:nil];
    [Other run];
    [self Run];
}
@end
""")
    result = extract([path], cache_root=tmp_path, parallel=False)
    assert not any(e["relation"] == "calls" for e in result["edges"])
