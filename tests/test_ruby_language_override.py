"""Ruby resolution follows the same language mapping as parsing."""

from pathlib import Path

import pytest

from graphify.extract import extract
from graphify.rcfile import get_language_overrides, set_language_overrides


@pytest.mark.parametrize(("definition", "caller"), [
    ("service.rbsrc", "use.rb"),
    ("service.rb", "use.rbsrc"),
    ("service.rbsrc", "use.rbsrc"),
])
def test_remapped_ruby_calls(tmp_path: Path, definition: str, caller: str):
    (tmp_path / ".graphifyrc").write_text("language.rbsrc=ruby\n", encoding="utf-8")
    service = tmp_path / definition
    service.write_text(
        "class Service\n"
        "  def initialize(v)\n    @v = v\n  end\n"
        "  def post(v)\n    v\n  end\n"
        "end\n"
        "class Empty\nend\n",
        encoding="utf-8",
    )
    use = tmp_path / caller
    use.write_text(
        "def run\n  s = Service.new(1)\n  s.post(2)\n  Empty.new\nend\n",
        encoding="utf-8",
    )
    previous = get_language_overrides()
    try:
        result = extract([service, use], root=tmp_path, cache_root=tmp_path / "out", parallel=False)
    finally:
        set_language_overrides(previous)
    labels = {n["id"]: n["label"] for n in result["nodes"]}
    targets = {labels[e["target"]] for e in result["edges"]
               if e["relation"] == "calls" and labels[e["source"]] == "run()"}
    assert targets == {".initialize()", ".post()", "Empty"}
