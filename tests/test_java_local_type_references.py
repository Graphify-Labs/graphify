"""Java local variable types reference their declared types (#6430)."""

from collections import Counter

from graphify.extract import extract


def _references(root, sources):
    paths = []
    for name, text in sources.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        paths.append(path)
    result = extract(paths, root=root, cache_root=root, parallel=False)
    labels = {node["id"]: node["label"] for node in result["nodes"]}
    return Counter(
        (
            labels[edge["source"]],
            labels[edge["target"]],
            edge.get("context"),
            edge.get("source_location"),
        )
        for edge in result["edges"]
        if edge["relation"] == "references"
    )


def test_java_local_variable_types_emit_references(tmp_path):
    refs = _references(
        tmp_path,
        {
            "Item.java": "package demo; public class Item {}",
            "Store.java": """package demo;
import java.util.ArrayList;
import java.util.List;
class Store {
    private final List<Item> items = new ArrayList<>();
    int countLocal() {
        Item first = null;
        return first == null ? 0 : 1;
    }
    int countGeneric() {
        List<Item> copy = new ArrayList<>(items);
        return copy.size();
    }
    Item param(Item in) { return in; }
}
""",
        },
    )

    assert refs[(".countLocal()", "Item", "local_type", "L7")] == 1
    assert refs[(".countGeneric()", "Item", "generic_arg", "L11")] == 1
    # The pre-existing declaration contexts stay distinct and are not duplicated.
    assert refs[("Store", "Item", "generic_arg", "L5")] == 1
    assert refs[(".param()", "Item", "parameter_type", "L14")] == 1
    assert refs[(".param()", "Item", "return_type", "L14")] == 1


def test_java_local_type_references_keep_method_scope(tmp_path):
    refs = _references(
        tmp_path,
        {
            "Example.java": """class Item {}
class Store {
    void outer() {
        Item outerLocal = null;
        Runnable task = () -> {
            Item lambdaLocal = null;
        };
        Object anon = new Runnable() {
            public void run() {
                Item anonLocal = null;
            }
        };
    }
}
""",
        },
    )

    local_refs = Counter(
        (source, target, context)
        for (source, target, context, _line), count in refs.items()
        for _ in range(count)
        if context == "local_type"
    )
    assert local_refs == Counter({
        # A lambda has no method node of its own, so its locals belong to outer().
        (".outer()", "Item", "local_type"): 2,
        (".run()", "Item", "local_type"): 1,
    })


def test_java_var_and_type_parameter_locals_do_not_fabricate_references(tmp_path):
    refs = _references(
        tmp_path,
        {
            "Example.java": """class Item {}
class Box<T> {
    void method() {
        var inferred = 1;
        T generic = null;
        Item item = null;
    }
}
""",
        },
    )

    assert refs[(".method()", "Item", "local_type", "L6")] == 1
    assert not any(target in {"var", "T"} for _source, target, _ctx, _line in refs)


def test_java_constructor_local_array_and_multiple_declarators(tmp_path):
    refs = _references(
        tmp_path,
        {
            "Example.java": """class Item {}
class Store {
    Store() {
        Item[] items = null;
        Item first = null, second = null;
    }
}
""",
        },
    )

    assert refs[(".Store()", "Item", "local_type", "L4")] == 1
    assert refs[(".Store()", "Item", "local_type", "L5")] == 1


def test_java_for_each_resource_and_catch_types_emit_references(tmp_path):
    refs = _references(
        tmp_path,
        {
            "Example.java": """import java.util.List;
class Item implements AutoCloseable {
    public void close() {}
}
class ItemError extends Exception {}
class OtherError extends Exception {}
class Box<T extends Exception> {
    void method(Item existing, List<Item> items) {
        for (Item item : items) {}
        for (Box<Item> box : List.of(this)) {}
        for (var inferred : items) {}
        for (T generic : List.<T>of()) {}
        try (Item resource = new Item();
             Box<Item> boxed = null;
             var inferredResource = new Item();
             existing) {
        } catch (ItemError | OtherError error) {
        }
        try {
        } catch (T genericError) {
        }
    }
}
""",
        },
    )

    assert refs[(".method()", "Item", "local_type", "L9")] == 1
    assert refs[(".method()", "Box", "local_type", "L10")] == 1
    assert refs[(".method()", "Item", "generic_arg", "L10")] == 1
    assert refs[(".method()", "Item", "local_type", "L13")] == 1
    assert refs[(".method()", "Box", "local_type", "L14")] == 1
    assert refs[(".method()", "Item", "generic_arg", "L14")] == 1
    assert refs[(".method()", "ItemError", "local_type", "L17")] == 1
    assert refs[(".method()", "OtherError", "local_type", "L17")] == 1
    # `var`, the in-scope type parameter, and an existing-variable resource
    # do not fabricate local-type references. The parameter keeps its own
    # pre-existing context and is not duplicated as a local type.
    assert refs[(".method()", "Item", "parameter_type", "L8")] == 1
    assert not any(
        target in {"var", "T"} and context in {"local_type", "generic_arg"}
        for _source, target, context, _line in refs
    )
    assert not any(
        target == "Item" and context == "local_type" and line in {"L11", "L15", "L16"}
        for _source, target, context, line in refs
    )


def test_java_for_each_resource_and_catch_keep_method_scope(tmp_path):
    refs = _references(
        tmp_path,
        {
            "Example.java": """import java.util.List;
class Item implements AutoCloseable {
    public void close() {}
}
class ItemError extends Exception {}
class Store {
    void outer(List<Item> items) {
        Runnable task = () -> {
            for (Item item : items) {}
            try (Item resource = new Item()) {
            } catch (ItemError error) {
            }
        };
        Object anon = new Runnable() {
            public void run() {
                for (Item item : items) {}
                try (Item resource = new Item()) {
                } catch (ItemError error) {
                }
            }
        };
    }
}
""",
        },
    )

    local_refs = Counter(
        (source, target, context)
        for (source, target, context, _line), count in refs.items()
        for _ in range(count)
        if context == "local_type"
    )
    assert local_refs == Counter({
        # A lambda has no method node of its own, so its declarations belong
        # to outer(); the anonymous class method keeps its own declarations.
        (".outer()", "Item", "local_type"): 2,
        (".outer()", "ItemError", "local_type"): 1,
        (".run()", "Item", "local_type"): 2,
        (".run()", "ItemError", "local_type"): 1,
    })


def test_java_instanceof_pattern_variable_emits_references(tmp_path):
    refs = _references(
        tmp_path,
        {
            "Example.java": """import java.util.List;
class Item {}
class Box<T> {
    void check(Object o) {
        if (o instanceof Item item) {}
        if (o instanceof List<Item> items) {}
        if (o instanceof Item) {}
        if (o instanceof T value) {}
    }
}
""",
        },
    )

    assert refs[(".check()", "Item", "local_type", "L5")] == 1
    assert refs[(".check()", "Item", "generic_arg", "L6")] == 1
    assert refs[(".check()", "Item", "local_type", "L7")] == 0
    assert not any(target == "T" for _source, target, _ctx, _line in refs)
