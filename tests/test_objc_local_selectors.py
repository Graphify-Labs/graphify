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
    assert {"-run", "-show"} <= {n["label"] for n in result["nodes"]}
    assert not any(e["relation"] == "calls" for e in result["edges"])


def test_local_spelling_does_not_hide_an_exact_header_selector(tmp_path):
    header = tmp_path / "Worker.h"
    header.write_text("@interface Worker\n- (void)run;\n@end\n")
    source = tmp_path / "Worker.m"
    source.write_text("""#import "Worker.h"
@implementation Worker
- (void)r_un {}
- (void)show { [self run]; }
@end
""")
    result = extract([header, source], cache_root=tmp_path, parallel=False)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    calls = {(labels[e["source"]], labels[e["target"]]) for e in result["edges"] if e["relation"] == "calls"}
    assert calls == {("-show", "-run")}


def test_local_receiver_shadows_class_only_in_its_scope(tmp_path):
    path = tmp_path / "Demo.m"
    path.write_text("""@implementation Guide
+ (void)run {}
@end
@implementation Worker
- (void)run {}
@end
@implementation Caller
- (void)show {
    {
        Worker *Guide = nil;
        [Guide run];
    }
    [Guide run];
}
- (void)other { [Guide run]; }
@end
""")
    result = extract([path], cache_root=tmp_path, parallel=False)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    calls = {(labels[e["source"]], labels[e["target"]], e["source_location"])
             for e in result["edges"] if e["relation"] == "calls"}
    assert calls == {("-show", "-run", "L11"), ("-show", "+run", "L13"), ("-other", "+run", "L15")}


def test_shadowing_local_can_be_typed_from_another_file(tmp_path):
    worker = tmp_path / "Worker.m"
    worker.write_text("@implementation Worker\n- (void)run {}\n@end\n")
    path = tmp_path / "Demo.m"
    path.write_text("""@implementation Guide
+ (void)run {}
@end
@implementation Caller
- (void)show {
    Worker *Guide = nil;
    [Guide run];
}
@end
""")
    result = extract([path, worker], cache_root=tmp_path, parallel=False)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    targets = [labels[e["target"]] for e in result["edges"] if e["relation"] == "calls"]
    assert targets == ["-run"]
