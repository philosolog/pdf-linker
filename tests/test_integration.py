from __future__ import annotations

import json
from argparse import Namespace
from pathlib import Path

import fitz
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from pdf_linker.cli import run_pipeline
from pdf_linker.outline_detect import extract_document_outline
from pdf_linker.write_pdf import write_links_and_bookmarks


def _insert_lines(page: fitz.Page, y: float, count: int = 5, size: float = 11) -> None:
    for line in range(count):
        page.insert_text((70, y + 1.2 * size * line), "Made-up body text for this page. " * 2, fontsize=size)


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
            _insert_lines(page, 100)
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
            _insert_lines(page, 100)
            page.insert_text((70, 300), "REFERENCES", fontsize=8)
        document.save(input_pdf)

    entries, _ = extract_document_outline(input_pdf)
    assert [(entry.title, entry.toc_page_index) for entry in entries] == [
        ("BIBLIOGRAPHY", 0),
        ("REFERENCES", 0),
        ("REFERENCES", 1),
        ("REFERENCES", 2),
    ]


def test_outline_margin_check_uses_displayed_page_rotation(tmp_path: Path):
    input_pdf = tmp_path / "rotated.pdf"
    with fitz.open() as document:
        for _ in range(3):
            page = document.new_page(width=612, height=792)
            page.set_rotation(90)
            # Positions are as displayed on the 792 x 612 landscape page.
            for point, text, size in [
                ((350, 30), "REFERENCES", 8),
                ((70, 300), "BIBLIOGRAPHY", 8),
                *[((70, y), "Made-up body text for a rotated page. " * 2, 11) for y in (200, 213, 226)],
            ]:
                page.insert_text(fitz.Point(point) * page.derotation_matrix, text, fontsize=size, rotate=90)
        document.save(input_pdf)

    entries, _ = extract_document_outline(input_pdf)
    titles = [entry.title for entry in entries]
    assert titles.count("REFERENCES") == 1
    assert titles.count("BIBLIOGRAPHY") == 3


def test_outline_margin_check_compares_detected_headings(tmp_path: Path):
    input_pdf = tmp_path / "same-page.pdf"
    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((270, 40), "REFERENCES", fontsize=8)
        _insert_lines(page, 100)
        page.insert_text((70, 300), "References")
        page = document.new_page()
        page.insert_text((270, 40), "ACKNOWLEDGMENTS", fontsize=8)
        page.insert_text((70, 100), "Acknowledgments.", fontname="hebo")
        page.insert_text((175, 100), "We thank the made-up reviewers.")
        document.save(input_pdf)

    entries, _ = extract_document_outline(input_pdf)
    assert [entry.title for entry in entries] == ["REFERENCES", "Acknowledgments"]


def test_outline_skips_repeated_bold_margin_headers_with_period(tmp_path: Path):
    input_pdf = tmp_path / "bold-headers.pdf"
    with fitz.open() as document:
        for _ in range(3):
            page = document.new_page()
            page.insert_text((270, 40), "REFERENCES.", fontname="hebo", fontsize=8)
            _insert_lines(page, 100)
        document.save(input_pdf)

    entries, _ = extract_document_outline(input_pdf)
    assert [(entry.title, entry.toc_page_index) for entry in entries] == [("REFERENCES", 0)]


def test_outline_margin_check_respects_heading_level(tmp_path: Path):
    input_pdf = tmp_path / "levels.pdf"
    with fitz.open() as document:
        for number in range(1, 5):
            page = document.new_page()
            _insert_lines(page, 100)
            if number == 1:
                page.insert_text((70, 300), "2.1 References", fontsize=14)
            else:
                page.insert_text((270, 40), "REFERENCES", fontsize=8)
        document.save(input_pdf)

    entries, _ = extract_document_outline(input_pdf)
    assert [(entry.level, entry.title, entry.toc_page_index) for entry in entries] == [
        (2, "2.1 References", 0),
        (1, "REFERENCES", 1),
    ]


def test_outline_margin_check_uses_full_wrapped_numbered_title(tmp_path: Path):
    input_pdf = tmp_path / "wrapped.pdf"
    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((70, 100), "1 Appendix A", fontsize=16)
        page.insert_text((70, 124), "Experimental setup", fontsize=16)
        _insert_lines(page, 300)
        page = document.new_page()
        page.insert_text((270, 40), "APPENDIX A", fontsize=8)
        _insert_lines(page, 300)
        document.save(input_pdf)

    entries, _ = extract_document_outline(input_pdf)
    assert [entry.title for entry in entries] == ["1 Appendix A Experimental setup", "APPENDIX A"]


def test_outline_margin_check_keeps_different_non_ascii_titles(tmp_path: Path):
    input_pdf = tmp_path / "non-ascii.pdf"
    with fitz.open() as document:
        for y, title in [(100, "Appendix A: \u0416"), (40, "Appendix A: \u042f"), (40, "Appendix A: \u042f")]:
            page = document.new_page()
            page.insert_htmlbox(fitz.Rect(70, y - 15, 500, y + 15), f"<b>{title}</b>", css="* { font-size: 8px; }")
            _insert_lines(page, 300)
        document.save(input_pdf)

    entries, _ = extract_document_outline(input_pdf)
    assert [entry.title for entry in entries] == ["Appendix A: \u0416", "Appendix A: \u042f"]


def test_outline_margin_check_keeps_run_in_section_opener(tmp_path: Path):
    input_pdf = tmp_path / "run-in-opener.pdf"
    with fitz.open() as document:
        for text in ("", "Smith, A made-up citation.", "3"):
            page = document.new_page()
            page.insert_text((70, 40), "References.", fontname="hebo", fontsize=8)
            page.insert_text((500 if text == "3" else 140, 40), text, fontsize=8)
            _insert_lines(page, 300)
        document.save(input_pdf)

    entries, _ = extract_document_outline(input_pdf)
    assert [(entry.title, entry.toc_page_index) for entry in entries] == [("References", 0), ("References", 1)]


def test_outline_margin_check_ignores_text_merged_into_heading(tmp_path: Path):
    input_pdf = tmp_path / "merged-citation.pdf"
    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((270, 40), "REFERENCES", fontsize=8)
        page.insert_text((70, 100), "References", fontsize=14)
        page.insert_text((70, 122), "Smith, A made-up citation.", fontsize=14)
        _insert_lines(page, 300)
        document.save(input_pdf)

    entries, destinations = extract_document_outline(input_pdf)
    assert len(entries) == 1
    assert destinations[0].destination_y > 60


def test_outline_keeps_wrapped_appendix_heading_in_margin(tmp_path: Path):
    input_pdf = tmp_path / "wrapped-appendix.pdf"
    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((270, 40), "APPENDIX A", fontsize=8)
        _insert_lines(page, 300)
        page = document.new_page()
        page.insert_text((70, 28), "Appendix A", fontsize=14)
        page.insert_text((70, 50), "Experimental setup", fontsize=14)
        _insert_lines(page, 300)
        document.save(input_pdf)

    entries, _ = extract_document_outline(input_pdf)
    assert [(entry.title, entry.toc_page_index) for entry in entries] == [
        ("APPENDIX A", 0),
        ("Appendix A Experimental setup", 1),
    ]


def test_outline_keeps_repeated_small_headings_at_top_of_text(tmp_path: Path):
    input_pdf = tmp_path / "top-of-text.pdf"
    with fitz.open() as document:
        for number in range(6):
            page = document.new_page()
            if number in (1, 2, 5):
                page.insert_text((70, 50), "REFERENCES", fontsize=8)
                _insert_lines(page, 75)
            else:
                _insert_lines(page, 50)
        document.save(input_pdf)

    entries, _ = extract_document_outline(input_pdf)
    assert [entry.toc_page_index for entry in entries] == [1, 2, 5]


def test_outline_skips_returning_margin_header(tmp_path: Path):
    input_pdf = tmp_path / "returning.pdf"
    with fitz.open() as document:
        for number in range(6):
            page = document.new_page()
            if number in (0, 1, 4, 5):
                page.insert_text((270, 40), "REFERENCES", fontsize=8)
            _insert_lines(page, 75)
        document.save(input_pdf)

    entries, _ = extract_document_outline(input_pdf)
    assert [entry.toc_page_index for entry in entries] == [0]


@pytest.mark.parametrize("size", [10.75, 11, 12])
def test_outline_skips_margin_headers_near_body_size(tmp_path: Path, size: float):
    input_pdf = tmp_path / "near-body-size.pdf"
    with fitz.open() as document:
        for _ in range(4):
            page = document.new_page()
            page.insert_text((270, 40), "REFERENCES", fontsize=size)
            _insert_lines(page, 75)
        document.save(input_pdf)

    entries, _ = extract_document_outline(input_pdf)
    assert [entry.toc_page_index for entry in entries] == [0]


def test_outline_skips_margin_headers_when_footnotes_dominate(tmp_path: Path):
    input_pdf = tmp_path / "footnotes.pdf"
    with fitz.open() as document:
        for _ in range(5):
            page = document.new_page()
            page.insert_text((270, 40), "REFERENCES", fontsize=9)
            _insert_lines(page, 75, size=10)
            _insert_lines(page, 500, count=20, size=8)
        document.save(input_pdf)

    entries, _ = extract_document_outline(input_pdf)
    assert [entry.toc_page_index for entry in entries] == [0]


@pytest.mark.parametrize(
    ("title", "labels"),
    [("Appendix", "345"), ("Acknowledgments.", ["iii", "iv", "v"]), ("Acknowledgments.", "345")],
)
def test_outline_skips_margin_headers_with_page_labels(tmp_path: Path, title: str, labels: list[str]):
    input_pdf = tmp_path / "page-labels.pdf"
    with fitz.open() as document:
        for label in labels:
            page = document.new_page()
            page.insert_text((70, 40), title, fontname="hebo")
            page.insert_text((500, 40), label)
            _insert_lines(page, 75)
        document.save(input_pdf)

    entries, _ = extract_document_outline(input_pdf)
    assert [(entry.title, entry.toc_page_index) for entry in entries] == [(title.rstrip("."), 0)]


def test_outline_skips_margin_headers_split_without_a_space(tmp_path: Path):
    input_pdf = tmp_path / "split-spans.pdf"
    with fitz.open() as document:
        for _ in range(4):
            page = document.new_page()
            page.insert_text((70, 40), "APPENDIX", fontname="hebo", fontsize=11)
            width = fitz.get_text_length("APPENDIX", fontname="hebo", fontsize=11)
            page.insert_text((70 + width, 40), "IV", fontname="helv", fontsize=11)
            _insert_lines(page, 75)
        document.save(input_pdf)

    entries, _ = extract_document_outline(input_pdf)
    assert [(entry.title, entry.toc_page_index) for entry in entries] == [("APPENDIX IV", 0)]


def test_outline_margin_check_matches_equivalent_accents(tmp_path: Path):
    input_pdf = tmp_path / "accents.pdf"
    # Extract X as a composed capital alpha with tonos, and Z as alpha plus a combining acute.
    unicode_map = (
        b"begincmap 1 begincodespacerange <00> <ff> endcodespacerange "
        b"1 beginbfrange <20> <57> <0020> endbfrange 1 beginbfrange <61> <7a> <0061> endbfrange "
        b"2 beginbfchar <58> <0386> <5a> <03910301> endbfchar endcmap"
    )
    with fitz.open() as document:
        for y, title in [(100, "Appendix A: Xbc"), (40, "Appendix A: Zbc")]:
            page = document.new_page()
            page.insert_text((70, y), title, fontname="hebo")
            _insert_lines(page, 300)
            font = next(item[0] for item in page.get_fonts() if "Bold" in item[3])
            stream = document.get_new_xref()
            document.update_object(stream, "<<>>")
            document.update_stream(stream, unicode_map)
            document.xref_set_key(font, "ToUnicode", f"{stream} 0 R")
        document.save(input_pdf)
    with fitz.open(input_pdf) as document:
        assert "\u0386bc" in document[0].get_text()
        assert "\u0391\u0301bc" in document[1].get_text()

    entries, _ = extract_document_outline(input_pdf)
    assert [(entry.title, entry.toc_page_index) for entry in entries] == [("Appendix A: \u0386bc", 0)]


def test_outline_margin_header_does_not_flatten_next_heading(tmp_path: Path):
    input_pdf = tmp_path / "levels.pdf"
    output_pdf = tmp_path / "levels.linked.pdf"
    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((70, 100), "Appendix A", fontname="hebo")
        page.insert_text((70, 130), "A.1 Setup", fontname="hebo")
        _insert_lines(page, 160)
        page = document.new_page()
        page.insert_text((270, 40), "APPENDIX A", fontsize=11)
        page.insert_text((70, 100), "A.1.1 Details", fontname="hebo")
        _insert_lines(page, 130)
        document.save(input_pdf)

    entries, destinations = extract_document_outline(input_pdf)
    write_links_and_bookmarks(input_pdf, output_pdf, entries, destinations, add_page_links=False)
    with fitz.open(output_pdf) as linked:
        assert linked.get_toc() == [[1, "Appendix A", 1], [2, "A.1 Setup", 1], [3, "A.1.1 Details", 2]]


def test_outline_finds_text_area_from_indented_paragraphs(tmp_path: Path):
    input_pdf = tmp_path / "indented.pdf"
    with fitz.open() as document:
        for _ in range(3):
            page = document.new_page()
            page.insert_text((270, 40), "REFERENCES", fontsize=8)
            for y in (100, 160, 220):
                for line, x in enumerate((90, 70, 70)):
                    page.insert_text((x, y + 13 * line), "Made-up body text for this page. " * 2)
        document.save(input_pdf)

    entries, _ = extract_document_outline(input_pdf)
    assert [entry.toc_page_index for entry in entries] == [0]


def test_outline_text_area_trusts_single_page_in_long_documents(tmp_path: Path):
    input_pdf = tmp_path / "long.pdf"
    with fitz.open() as document:
        for number in range(20):
            page = document.new_page(width=595, height=842)
            if number in (5, 15):
                page.insert_text((70, 58), "REFERENCES", fontsize=8)
            _insert_lines(page, 58 if number == 0 else 90)
        document.save(input_pdf)

    entries, _ = extract_document_outline(input_pdf)
    assert [entry.toc_page_index for entry in entries] == [5, 15]


def test_outline_text_area_trusts_single_page_in_short_documents(tmp_path: Path):
    input_pdf = tmp_path / "short.pdf"
    with fitz.open() as document:
        for number in range(4):
            page = document.new_page()
            if number:
                page.insert_text((70, 50), "REFERENCES", fontsize=8)
            _insert_lines(page, 75 if number else 50)
        document.save(input_pdf)

    entries, _ = extract_document_outline(input_pdf)
    assert [entry.toc_page_index for entry in entries] == [1, 2, 3]


def test_outline_keeps_headings_that_cross_the_margin_edge(tmp_path: Path):
    input_pdf = tmp_path / "edge.pdf"
    with fitz.open() as document:
        for _ in range(3):
            page = document.new_page(width=595, height=842)
            page.insert_text((70, 65.5), "REFERENCES", fontsize=8)
            _insert_lines(page, 100)
        document.save(input_pdf)

    entries, _ = extract_document_outline(input_pdf)
    assert [entry.toc_page_index for entry in entries] == [0, 1, 2]


def test_outline_skips_header_after_numbered_margin_heading(tmp_path: Path):
    input_pdf = tmp_path / "numbered.pdf"
    with fitz.open() as document:
        for number in range(3):
            page = document.new_page()
            if number:
                page.insert_text((270, 40), "REFERENCES", fontsize=8)
            else:
                page.insert_text((70, 40), "1 References", fontsize=14)
            _insert_lines(page, 100)
        document.save(input_pdf)

    entries, _ = extract_document_outline(input_pdf)
    assert [(entry.title, entry.toc_page_index) for entry in entries] == [("1 References", 0)]


def test_outline_keeps_slightly_larger_margin_heading(tmp_path: Path):
    input_pdf = tmp_path / "larger.pdf"
    with fitz.open() as document:
        for size in (10.75, 11):
            page = document.new_page()
            page.insert_text((70, 40), "REFERENCES", fontsize=size)
            _insert_lines(page, 100)
        document.save(input_pdf)

    entries, _ = extract_document_outline(input_pdf)
    assert [entry.toc_page_index for entry in entries] == [0, 1]


def test_outline_keeps_two_line_heading_of_same_size_as_header(tmp_path: Path):
    input_pdf = tmp_path / "two-line.pdf"
    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((70, 28), "APPENDIX A", fontsize=14)
        _insert_lines(page, 100)
        page = document.new_page()
        page.insert_text((70, 28), "Appendix A", fontsize=14)
        page.insert_text((70, 50), "Experimental setup", fontsize=14)
        _insert_lines(page, 100)
        document.save(input_pdf)

    entries, _ = extract_document_outline(input_pdf)
    assert [entry.title for entry in entries] == ["APPENDIX A", "Appendix A Experimental setup"]


@pytest.mark.parametrize(
    ("x", "label", "pages"),
    [
        *[(500, text, [0, 1]) for text in ("Civil", "Li", "4 Smith", "(see 4)")],
        *[(500, text, [0]) for text in ("xiv", "XIV", "(iv)", "4.", "- 4 -", "[4]")],
        # A number right after the title may be the first citation, with its text on the next line.
        *[(140, text, [0, 1]) for text in ("[4]", "4.", "(iv)", "4")],
        # Padding with spaces keeps the title and the number in one extracted line.
        (132, " " * 12 + "4", [0]),
    ],
)
def test_outline_only_accepts_separate_page_labels_after_margin_header(
    tmp_path: Path, x: float, label: str, pages: list[int]
):
    input_pdf = tmp_path / "labels.pdf"
    with fitz.open() as document:
        for text in ("", label):
            page = document.new_page()
            page.insert_text((70, 40), "References.", fontname="hebo")
            page.insert_text((x, 40), text)
            _insert_lines(page, 100)
        document.save(input_pdf)

    entries, _ = extract_document_outline(input_pdf)
    assert [entry.toc_page_index for entry in entries] == pages


def test_outline_skips_margin_header_with_separated_appendix_number(tmp_path: Path):
    input_pdf = tmp_path / "appendix-number.pdf"
    with fitz.open() as document:
        for _ in range(3):
            page = document.new_page()
            page.insert_text((70, 40), "APPENDIX")
            page.insert_text((200, 40), "IV")
            _insert_lines(page, 100)
        document.save(input_pdf)

    entries, _ = extract_document_outline(input_pdf)
    assert [(entry.title, entry.toc_page_index) for entry in entries] == [("APPENDIX IV", 0)]


@pytest.mark.parametrize("separate_words", [False, True])
def test_outline_page_label_gap_must_be_next_to_the_number(tmp_path: Path, separate_words: bool):
    input_pdf = tmp_path / "inner-gap.pdf"
    with fitz.open() as document:
        for number in range(2):
            page = document.new_page()
            if separate_words:
                page.insert_text((70, 40), "Appendix A: Error", fontname="hebo")
                page.insert_text((250, 40), "analysis", fontname="hebo")
                end = 250 + fitz.get_text_length("analysis", "hebo", 11)
            else:
                title = "Appendix A: Error" + " " * 12 + "analysis"
                page.insert_text((70, 40), title, fontname="hebo")
                end = 70 + fitz.get_text_length(title, "hebo", 11)
            if number:
                page.insert_text((end + 3, 40), "[4]")
            _insert_lines(page, 100)
        document.save(input_pdf)

    entries, _ = extract_document_outline(input_pdf)
    assert [entry.toc_page_index for entry in entries] == [0, 1]
