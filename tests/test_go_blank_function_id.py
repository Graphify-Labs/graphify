from graphify.extract import extract


def test_go_blank_function_keeps_file_node(tmp_path):
    # stringer output: `func _()` normalizes to the file's own id.
    files = {
        "go.mod": "module example.com/m\n\ngo 1.22\n",
        "pkg/color/color.go": "package color\n\ntype Color int\n\nconst Red Color = 0\n",
        "pkg/color/color_string.go": """package color

func _() {
\tvar x [1]struct{}
\t_ = x[Red-0]
}

func _() {}

func (i Color) String() string { return "" }
""",
        "main.go": 'package main\n\nimport "example.com/m/pkg/color"\n\nfunc main() { _ = color.Red }\n',
    }
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    result = extract([tmp_path / name for name in files], root=tmp_path,
                     cache_root=tmp_path, parallel=False)

    by_id: dict[str, list[str]] = {}
    for node in result["nodes"]:
        by_id.setdefault(node["id"], []).append(node["label"])
    assert by_id["pkg_color_color_string"] == ["color_string.go"]
    blank = [nid for nid, labels in by_id.items() if labels == ["_()"]]
    assert len(blank) == 1

    contains = {(e["source"], e["target"]) for e in result["edges"] if e["relation"] == "contains"}
    assert ("pkg_color_color_string", blank[0]) in contains
    assert all(src != tgt for src, tgt in contains)
