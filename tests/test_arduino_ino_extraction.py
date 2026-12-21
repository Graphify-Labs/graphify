"""An Arduino .ino sketch is classified and extracted as plain C++ (#6134)."""
from __future__ import annotations

from pathlib import Path

from graphify.detect import classify_file
from graphify.extract import extract


def _extract(tmp_path: Path, files: dict[str, str]):
    paths = []
    for name, source in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
        paths.append(path)
    return extract(paths, root=tmp_path, cache_root=tmp_path, parallel=False)


def test_ino_file_classifies_as_code(tmp_path):
    sketch = tmp_path / "sketch.ino"
    sketch.write_text("void setup() {}\nvoid loop() {}\n", encoding="utf-8")
    assert classify_file(sketch) == "code"


def test_ino_sketch_extracts_setup_and_loop(tmp_path):
    result = _extract(tmp_path, {
        "sketch.ino": (
            "int ledPin = 13;\n\n"
            "void setup() {\n"
            "  pinMode(ledPin, OUTPUT);\n"
            "}\n\n"
            "void loop() {\n"
            "  digitalWrite(ledPin, HIGH);\n"
            "  delay(1000);\n"
            "}\n"
        ),
    })
    labels = {n["label"] for n in result["nodes"]}
    assert "setup()" in labels
    assert "loop()" in labels


def test_ino_sketch_resolves_calls_to_a_sibling_header(tmp_path):
    result = _extract(tmp_path, {
        "blink.h": "void blink(int pin);\n",
        "blink.cpp": "#include \"blink.h\"\nvoid blink(int pin) {}\n",
        "sketch.ino": (
            "#include \"blink.h\"\n"
            "void setup() {\n"
            "  blink(13);\n"
            "}\n"
            "void loop() {}\n"
        ),
    })
    by_id = {n["id"]: n for n in result["nodes"]}
    blink_def = next(n for n in result["nodes"]
                      if n.get("label") == "blink()" and "blink.cpp" in str(n.get("source_file", "")))
    calls_targets = {e["target"] for e in result["edges"] if e.get("relation") == "calls"}
    assert blink_def["id"] in calls_targets
