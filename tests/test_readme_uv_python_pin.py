"""#5899: `uv tool install graphifyy` on a machine with no Python picks the
newest CPython (3.15) before reading our metadata and ignores the `<3.15`
cap, then has to build tree-sitter 0.25 from source (no cp315 wheel) and
fails without a C compiler. Every documented uv install must name a Python
that has wheels."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DOCS = [ROOT / "README.md", *sorted((ROOT / "docs" / "translations").glob("README.*.md"))]
UV_INSTALL = re.compile(r"uv tool install [^`\n]*graphifyy[^`\n]*")


def _uv_installs(path):
    return [(n, m.group(0)) for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
            for m in UV_INSTALL.finditer(line)]


def test_readme_documents_uv_install():
    # guard: the scan below must actually see commands
    assert _uv_installs(ROOT / "README.md")


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.name)
def test_every_uv_install_pins_a_supported_python(doc):
    bad = [f"{doc.name}:{n}: {cmd}" for n, cmd in _uv_installs(doc) if "--python 3.14" not in cmd]
    assert not bad, "uv install without --python 3.14 (#5899):\n" + "\n".join(bad)
