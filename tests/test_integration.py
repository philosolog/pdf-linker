from __future__ import annotations

import json
from argparse import Namespace
from pathlib import Path

import fitz
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from pdf_linker.cli import run_pipeline
from pdf_linker.outline_detect import extract_document_outline


def _build_fixture(path: Path) -> None:
    width, height = letter
    doc = canvas.Canvas(str(path), pagesize=letter)

    doc.setFont("Helvetica-Bold", 22)
    doc.drawString(72, height - 96, "Synthetic Probability Notes")
    doc.showPage()

    doc.setFont("Helvetica-Bold", 20)
    doc.drawString(72, height - 96, "Contents")
    doc.setFont("Helvetica", 12)
    doc.drawString(72, height - 132, "Chapter 1 Probability .................... 3")
    doc.drawString(96, height - 150, "1.1 Sample Spaces ....................... 4")
    doc.drawString(72, height - 168, "Chapter 2 Random Variables .............. 5")
    doc.showPage()

    doc.setFont("Helvetica-Bold", 18)
    doc.drawString(72, height - 96, "Chapter 1 Probability")
    doc.setFont("Helvetica", 11)
    doc.drawString(72, 48, "1")
    doc.showPage()

    doc.setFont("Helvetica-Bold", 16)
    doc.drawString(72, height - 96, "1.1 Sample Spaces")
    doc.setFont("Helvetica", 11)
    doc.drawString(72, 48, "2")
    doc.showPage()

    doc.setFont("Helvetica-Bold", 18)
    doc.drawString(72, height - 96, "Chapter 2 Random Variables")
    doc.setFont("Helvetica", 11)
    doc.drawString(72, 48, "3")
    doc.showPage()

    doc.save()


def test_pipeline_links_synthetic_pdf(tmp_path: Path):
    input_pdf = tmp_path / "fixture.pdf"
    output_pdf = tmp_path / "fixture.linked.pdf"
    report_json = tmp_path / "fixture.report.json"
    _build_fixture(input_pdf)

    args = Namespace(
        input=str(input_pdf),
        output=str(output_pdf),
        report=str(report_json),
        toc_pages=[2],
        auto_detect_toc=False,
        artifacts_dir=str(tmp_path / "artifacts"),
        verbose=False,
    )
    report = run_pipeline(args)

    assert output_pdf.exists()
    assert report_json.exists()
    payload = json.loads(report_json.read_text())
    assert payload["toc_pages"] == [1]
    assert any(item["status"] == "resolved" for item in payload["destinations"])

    with fitz.open(output_pdf) as document:
        toc = document.get_toc()
        assert len(toc) >= 2
        links = document[1].get_links()
        assert links


def test_pipeline_preserves_existing_outline_when_pdf_has_no_toc_page(tmp_path: Path):
    input_pdf = tmp_path / "outlined-paper.pdf"
    output_pdf = tmp_path / "outlined-paper.linked.pdf"
    report_json = tmp_path / "outlined-paper.report.json"
    document = fitz.open()
    document.new_page().insert_text((72, 72), "Paper title", fontsize=18)
    document.new_page().insert_text((72, 72), "1 Introduction", fontsize=15)
    document.set_toc([[1, "Paper title", 1], [2, "Introduction", 2]])
    document.save(input_pdf)
    document.close()

    report = run_pipeline(
        Namespace(
            input=str(input_pdf),
            output=str(output_pdf),
            report=str(report_json),
            toc_pages=None,
            auto_detect_toc=True,
            artifacts_dir=str(tmp_path / "outlined-artifacts"),
            verbose=False,
        )
    )

    assert report.toc_pages == []
    assert len(report.entries) == 1
    with fitz.open(output_pdf) as linked:
        assert linked.get_toc() == [[1, "Introduction", 2]]


def test_pipeline_builds_outline_from_paper_headings(tmp_path: Path):
    input_pdf = tmp_path / "paper.pdf"
    output_pdf = tmp_path / "paper.linked.pdf"
    report_json = tmp_path / "paper.report.json"
    document = fitz.open()
    page = document.new_page(width=400, height=400)
    page.insert_text((72, 50), "Paper title", fontsize=18)
    page.insert_text((72, 90), "1 Introduction", fontsize=16)
    page.insert_text((72, 130), "Body text " * 8, fontsize=10)
    page = document.new_page(width=400, height=400)
    page.insert_text((72, 72), "1.1 Prior work", fontsize=13)
    page.insert_text((72, 110), "More body text " * 8, fontsize=10)
    page = document.new_page(width=400, height=400)
    page.insert_text((72, 72), "2 Results", fontsize=16)
    page.insert_text((72, 110), "Final body text " * 8, fontsize=10)
    document.save(input_pdf)
    document.close()

    report = run_pipeline(
        Namespace(
            input=str(input_pdf),
            output=str(output_pdf),
            report=str(report_json),
            toc_pages=None,
            auto_detect_toc=True,
            artifacts_dir=str(tmp_path / "paper-artifacts"),
            verbose=False,
        )
    )

    assert [entry.title for entry in report.entries] == ["1 Introduction", "1.1 Prior work", "2 Results"]
    with fitz.open(output_pdf) as linked:
        assert linked.get_toc() == [
            [1, "1 Introduction", 1],
            [2, "1.1 Prior work", 2],
            [1, "2 Results", 3],
        ]
        assert sum(len(page.get_links()) for page in linked) == 0


def test_outline_detects_run_in_bold_headings(tmp_path: Path):
    input_pdf = tmp_path / "journal.pdf"
    document = fitz.open()
    page = document.new_page(width=400, height=400)
    page.insert_htmlbox(
        fitz.Rect(72, 60, 380, 300),
        "<p><b>1. Introduction.</b> A tensor is an array.</p>"
        "<p>1. Not a heading, plain numbered body text.</p>"
        "<p><b>2.1. Rank-One Tensors.</b> Body text follows.</p>"
        "<p><b>Fig. 2.1</b> A caption.</p>"
        "<p><b>Acknowledgments.</b> Thanks.</p>",
        css="* { font-size: 10px; }",
    )
    document.save(input_pdf)
    document.close()

    entries, _ = extract_document_outline(input_pdf)

    assert [(entry.level, entry.title) for entry in entries] == [
        (1, "1. Introduction"),
        (2, "2.1. Rank-One Tensors"),
        (1, "Acknowledgments"),
    ]


def test_outline_includes_styled_methods_and_back_matter(tmp_path: Path):
    input_pdf = tmp_path / "methods.pdf"
    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((70, 80), "1. Series methods.", fontname="hebo")
        page.insert_text((70, 100), "Method 1.", fontname="hebo")
        page.insert_text((135, 100), "Taylor series.", fontname="hebo")
        page.insert_text((225, 100), "The series converges.")
        page.insert_text((70, 130), "Method 1. In the preceding example we used it.")
        page.insert_text((70, 160), "Appendix A. Error analysis.", fontname="hebo")
        page.insert_text((70, 190), "10 x 10", fontname="hebo")
        page.insert_text((70, 220), "REFERENCES", fontsize=8)
        document.save(input_pdf)

    entries, _ = extract_document_outline(input_pdf)
    assert [(entry.level, entry.title) for entry in entries] == [
        (1, "1. Series methods"),
        (2, "Method 1. Taylor series"),
        (1, "Appendix A. Error analysis"),
        (1, "REFERENCES"),
    ]


def test_outline_skips_repeated_margin_headers(tmp_path: Path):
    input_pdf = tmp_path / "running-headers.pdf"
    with fitz.open() as document:
        for number in range(1, 5):
            page = document.new_page()
            if number > 1:
                page.insert_text((270, 40), "REFERENCES", fontsize=8)
            page.insert_text((70, 100), f"Made-up citation text for page {number}. " * 2)
            if number == 2:
                page.insert_text((70, 300), "REFERENCES", fontsize=8)
        document.save(input_pdf)

    entries, destinations = extract_document_outline(input_pdf)
    assert [(entry.title, entry.toc_page_index) for entry in entries] == [("REFERENCES", 1)]
    assert destinations[0].destination_y > 200


def test_outline_keeps_first_margin_heading_and_repeated_body_headings(tmp_path: Path):
    input_pdf = tmp_path / "small-headings.pdf"
    with fitz.open() as document:
        for number in range(1, 4):
            page = document.new_page()
            page.insert_text((270, 40), "BIBLIOGRAPHY", fontsize=8)
            page.insert_text((70, 100), f"Made-up body text for page {number}. " * 2)
            page.insert_text((70, 300), "REFERENCES", fontsize=8)
        document.save(input_pdf)

    entries, _ = extract_document_outline(input_pdf)
    assert [(entry.title, entry.toc_page_index) for entry in entries] == [
        ("BIBLIOGRAPHY", 0),
        ("REFERENCES", 0),
        ("REFERENCES", 1),
        ("REFERENCES", 2),
    ]
