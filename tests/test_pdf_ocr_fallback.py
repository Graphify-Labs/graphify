"""Tests for the OCR fallback of extract_pdf_text (scanned / image-only PDFs).

The old failure this pins: a PDF pypdf CAN read but whose pages carry no text
(a scan) returned "" with NO stderr output -- indistinguishable from a truly
empty document and invisible to corpus coverage audits. #4527 covered only
failed READS, not near-empty results.
"""
import shutil
from pathlib import Path

import pytest

from graphify import detect


@pytest.fixture(autouse=True)
def _reset_ocr_warned(monkeypatch):
    monkeypatch.setattr(detect, "_pdf_ocr_warned", set(), raising=False)


@pytest.fixture
def no_ocr_tools(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)


@pytest.fixture
def blank_pdf(tmp_path):
    # Two blank pages: pypdf reads it fine and extracts no text (an image scan).
    pypdf = pytest.importorskip("pypdf")
    writer = pypdf.PdfWriter()
    writer.add_blank_page(width=612, height=792)
    writer.add_blank_page(width=612, height=792)
    pdf = tmp_path / "scanned.pdf"
    with pdf.open("wb") as fh:
        writer.write(fh)
    return pdf


def test_image_only_pdf_warns_even_without_ocr_tools(
    tmp_path, capsys, no_ocr_tools, blank_pdf
):
    """Old failure, made visible: a readable but text-free PDF warns once per
    path instead of returning "" silently."""
    assert detect.extract_pdf_text(blank_pdf) == ""
    err = capsys.readouterr().err
    assert "near-empty PDF text" in err
    assert "scanned.pdf" in err


def test_image_only_pdf_warns_once_per_path(capsys, no_ocr_tools, blank_pdf):
    for _ in range(3):
        detect.extract_pdf_text(blank_pdf)
    err = capsys.readouterr().err
    assert err.count("near-empty PDF text") == 1


def test_ocr_text_wins_when_tools_present(tmp_path, capsys, monkeypatch, blank_pdf):
    """With tools present, OCR text that beats the pypdf result is used."""
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/fake")

    def fake_run(argv, **kwargs):
        if argv[0] == "pdftoppm":
            outdir = Path(argv[-1]).parent
            for i in (1, 2):
                (outdir / f"pg-{i}.png").write_bytes(b"\x89PNG fake")
            return type("R", (), {"stdout": ""})()
        assert argv[0] == "tesseract"
        return type("R", (), {"stdout": "OCR recovered text page"})()

    monkeypatch.setattr(detect.subprocess, "run", fake_run)
    result = detect.extract_pdf_text(blank_pdf)
    assert "OCR recovered text page" in result
    err = capsys.readouterr().err
    assert "OCR fallback:" in err


def test_rich_text_never_enters_fallback(monkeypatch):
    """A PDF with a real text layer (<200-char gate inverted) never touches the
    helper's tool lookup."""
    called = []
    monkeypatch.setattr(shutil, "which", lambda name: called.append(name))
    rich = "t" * 250
    assert detect._pdf_ocr_fallback(Path("x.pdf"), rich) == rich
    assert called == []


def test_fallback_is_plain_degradation_no_tools(tmp_path, monkeypatch):
    """No OCR tools + near-empty pypdf text: result unchanged, warn-once."""
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert detect._pdf_ocr_fallback(tmp_path / "doc.pdf", "") == ""
    assert detect._pdf_ocr_fallback(tmp_path / "doc.pdf", "") == ""
