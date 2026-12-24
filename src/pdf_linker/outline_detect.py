from __future__ import annotations

import re
import unicodedata
from collections import Counter
from itertools import takewhile
from pathlib import Path

import fitz

from pdf_linker.models import DestinationResult, TocEntry


NUMBERED_HEADING_RE = re.compile(
    r"^(?P<numbering>(?:\d+(?:\.\d+)*|[A-Z]\.\d+(?:\.\d+)*))(?:\.)?\s+(?P<title>\D.*)$"
)
SPECIAL_HEADING_RE = re.compile(
    r"^(?:appendix(?:\s+[A-Z0-9]+)?|acknowledg(?:e)?ments?|references|bibliography)$",
    re.IGNORECASE,
)
METHOD_HEADING_RE = re.compile(r"^Method \d+\.\s+\S", re.IGNORECASE)
APPENDIX_TITLE_RE = re.compile(r"^Appendix [A-Z0-9]+[.:]\s+\S", re.IGNORECASE)
AXIS_SCALE_RE = re.compile(r"^\d+\s*[x×]\s*\d+$", re.IGNORECASE)
FILE_TITLE_RE = re.compile(r"\.(?:dvi|pdf|ps)$", re.IGNORECASE)


def _body_font_size(document: fitz.Document) -> float:
    counts: Counter[float] = Counter()
    for page in document:
        for block in page.get_text("dict").get("blocks", []):
            if block.get("type") != 0:
                continue
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    text = span.get("text", "").strip()
                    if text:
                        counts[round(float(span.get("size", 0.0)), 1)] += len(text)
    return counts.most_common(1)[0][0] if counts else 0.0


def _page_rows(page: fitz.Page) -> list[dict[str, object]]:
    fragments: list[dict[str, object]] = []
    for block in page.get_text("dict").get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            spans = [span for span in line.get("spans", []) if span.get("text", "").strip()]
            if not spans:
                continue
            bold_prefix: list[str] = []
            for span in spans:
                if not int(span.get("flags", 0)) & fitz.TEXT_FONT_BOLD:
                    break
                bold_prefix.append(span.get("text", ""))
            first_font = spans[0]["font"]
            same_font = list(takewhile(lambda span: span["font"] == first_font, spans))
            fragments.append(
                {
                    "baseline": float(spans[0]["origin"][1]),
                    "font": first_font,
                    "font_prefix": "".join(span["text"] for span in same_font).strip(),
                    "single_font": len(same_font) == len(spans),
                    "text": " ".join(span.get("text", "").strip() for span in spans),
                    "bbox": [float(value) for value in line.get("bbox", spans[0].get("bbox"))],
                    "size": max(float(span.get("size", 0.0)) for span in spans),
                    "bold_prefix": " ".join("".join(bold_prefix).split()),
                }
            )

    fragments.sort(key=lambda item: (round(float(item["baseline"]), 1), float(item["bbox"][0])))
    rows: list[dict[str, object]] = []
    for fragment in fragments:
        bbox = fragment["bbox"]
        same_baseline = rows and abs(float(rows[-1]["baseline"]) - float(fragment["baseline"])) <= 2.0
        same_size = rows and abs(float(rows[-1]["size"]) - float(fragment["size"])) <= 0.6
        if same_baseline and same_size:
            row = rows[-1]
            if row["single_font"] and row["font"] == fragment["font"]:
                row["font_prefix"] = f"{row['font_prefix']} {fragment['font_prefix']}"
                row["single_font"] = fragment["single_font"]
            else:
                row["single_font"] = False
            row["text"] = f"{row['text']} {fragment['text']}"
            old_bbox = row["bbox"]
            row["bbox"] = [
                min(float(old_bbox[0]), float(bbox[0])),
                min(float(old_bbox[1]), float(bbox[1])),
                max(float(old_bbox[2]), float(bbox[2])),
                max(float(old_bbox[3]), float(bbox[3])),
            ]
        else:
            rows.append(fragment.copy())
    return rows


def _merge_wrapped_heading(rows: list[dict[str, object]], index: int) -> tuple[str, list[float]]:
    row = rows[index]
    text = str(row["text"])
    bbox = list(row["bbox"])
    cursor = index + 1
    while cursor < len(rows):
        candidate = rows[cursor]
        candidate_bbox = candidate["bbox"]
        vertical_gap = float(candidate_bbox[1]) - float(bbox[3])
        if abs(float(candidate["size"]) - float(row["size"])) > 0.6:
            break
        if vertical_gap < -1.0 or vertical_gap > float(row["size"]) * 0.8:
            break
        if NUMBERED_HEADING_RE.match(str(candidate["text"])) or SPECIAL_HEADING_RE.match(str(candidate["text"])):
            break
        if text.endswith("-"):
            text = f"{text[:-1]}{str(candidate['text']).lstrip()}"
        else:
            text = f"{text} {str(candidate['text']).lstrip()}"
        bbox = [
            min(float(bbox[0]), float(candidate_bbox[0])),
            min(float(bbox[1]), float(candidate_bbox[1])),
            max(float(bbox[2]), float(candidate_bbox[2])),
            max(float(bbox[3]), float(candidate_bbox[3])),
        ]
        cursor += 1
    return re.sub(r"\s+", " ", text).strip(), bbox


def _heading_level(numbering: str | None) -> int:
    if not numbering:
        return 1
    return min(6, numbering.rstrip(".").count(".") + 1)


def _normalized_title(title: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", title.lower()).split())


def _heading_words(text: str) -> str:
    return " ".join(re.sub(r"[\W_]+", " ", text.casefold()).split())


def _heading_key(title: str, raw_text: str) -> tuple[int, str]:
    if numbered := NUMBERED_HEADING_RE.match(title):
        return _heading_level(numbered.group("numbering")), _heading_words(numbered.group("title"))
    # A merged title may include the first citation, so prefer a row that is a complete heading.
    return 1, _heading_words(raw_text if SPECIAL_HEADING_RE.match(raw_text) else title)


def _is_whole_row(key: tuple[int, str], raw_text: str) -> bool:
    """Whether the row holds only the heading, optionally followed by a page number."""
    return bool(re.fullmatch(rf"{re.escape(key[1])}(?: \d+)?", _heading_words(raw_text)))


def _in_margin(page: fitz.Page, bbox: list[float]) -> bool:
    # Text boxes ignore page rotation, while page.rect includes it.
    displayed = fitz.Rect(bbox) * page.rotation_matrix
    return displayed.y1 < page.rect.height * 0.08 or displayed.y0 > page.rect.height * 0.92


def _detect_heading(
    rows: list[dict[str, object]], index: int, body_size: float
) -> tuple[str, list[float], re.Match[str] | None, bool] | None:
    """Return the title, box, numbering match and method flag of a heading row."""
    row = rows[index]
    raw_text = re.sub(r"\s+", " ", str(row["text"])).strip()
    numbered = NUMBERED_HEADING_RE.match(raw_text)
    special = SPECIAL_HEADING_RE.match(raw_text)
    prefix = str(row["font_prefix"]).rstrip(".")
    method = METHOD_HEADING_RE.match(prefix) and (
        bool(row["bold_prefix"]) or re.search(r"cmcsc|smallcaps?", str(row["font"]), re.I)
    )
    if AXIS_SCALE_RE.fullmatch(raw_text):
        return None
    if method:
        title, bbox = prefix, list(row["bbox"])
    elif special and raw_text.isupper():
        title, bbox = raw_text, list(row["bbox"])
    elif (numbered or special) and float(row["size"]) >= body_size + 0.8:
        title, bbox = _merge_wrapped_heading(rows, index)
    else:
        # Run-in heading at body size, e.g. bold "2.1. Rank-One Tensors." followed by body text.
        title = str(row["bold_prefix"]).rstrip(".").strip()
        numbered = NUMBERED_HEADING_RE.match(title)
        if not (numbered or SPECIAL_HEADING_RE.match(title) or APPENDIX_TITLE_RE.match(title)):
            return None
        bbox = list(row["bbox"])
    return title, bbox, numbered, bool(method)


def _visual_document_title(document: fitz.Document) -> tuple[str, list[float]] | None:
    rows = _page_rows(document[0])
    eligible = [
        (index, row)
        for index, row in enumerate(rows)
        if float(row["bbox"][1]) < document[0].rect.height * 0.6
        and not NUMBERED_HEADING_RE.match(str(row["text"]))
        and not SPECIAL_HEADING_RE.match(str(row["text"]))
    ]
    if not eligible:
        return None
    largest_size = max(float(row["size"]) for _, row in eligible)
    for index, row in eligible:
        if float(row["size"]) >= largest_size - 0.6:
            return _merge_wrapped_heading(rows, index)
    return None


def _document_title(document: fitz.Document) -> tuple[str, list[float]] | None:
    metadata_title = re.sub(r"\s+", " ", document.metadata.get("title", "")).strip()
    visual_title = _visual_document_title(document)
    if metadata_title and not FILE_TITLE_RE.search(metadata_title):
        bbox = visual_title[1] if visual_title else [0.0, 72.0, 0.0, 72.0]
        return metadata_title, bbox
    return visual_title


def _remove_document_title(
    document: fitz.Document,
    entries: list[TocEntry],
    destinations: list[DestinationResult],
) -> None:
    title_result = _document_title(document)
    if not title_result or not entries:
        return
    title, _bbox = title_result
    if _normalized_title(entries[0].title) != _normalized_title(title):
        return
    entries.pop(0)
    destinations.pop(0)
    for entry in entries:
        entry.level = max(1, entry.level - 1)
    for sequence, (entry, destination) in enumerate(zip(entries, destinations, strict=True), start=1):
        entry_id = f"outline-{sequence:04d}"
        entry.entry_id = entry_id
        destination.entry_id = entry_id


def extract_document_outline(pdf_path: str | Path) -> tuple[list[TocEntry], list[DestinationResult]]:
    entries: list[TocEntry] = []
    destinations: list[DestinationResult] = []
    last_seen: dict[tuple[int, str], int] = {}
    with fitz.open(str(pdf_path)) as document:
        body_size = _body_font_size(document)
        for page_index, page in enumerate(document):
            rows = _page_rows(page)
            headings = [
                (row, heading)
                for index, row in enumerate(rows)
                if (heading := _detect_heading(rows, index, body_size))
            ]
            body_keys = {
                _heading_key(title, " ".join(str(row["text"]).split()))
                for row, (title, bbox, _, _) in headings
                if not _in_margin(page, bbox)
            }
            for row, (title, bbox, numbered, method) in headings:
                raw_text = re.sub(r"\s+", " ", str(row["text"])).strip()
                key = _heading_key(title, raw_text)
                # Skip only clear running headers: small margin rows that repeat a heading on this
                # page or the last two (headers may alternate). When unsure, keep the bookmark.
                repeated = key in body_keys or page_index - last_seen.get(key, page_index - 3) <= 2
                last_seen[key] = page_index
                if (
                    repeated
                    and not numbered
                    and not method
                    and float(row["size"]) <= body_size - 0.5
                    and _is_whole_row(key, raw_text)
                    and _in_margin(page, bbox)
                ):
                    continue
                # Older TeX fonts encode an acute accent before its base letter.
                title = unicodedata.normalize("NFC", re.sub(r"´([A-Za-z])", r"\1" + "\u0301", title))
                numbering = numbered.group("numbering") if numbered else None
                entry_id = f"outline-{len(entries) + 1:04d}"
                entries.append(
                    TocEntry(
                        entry_id=entry_id,
                        title=title,
                        level=2 if method and entries else _heading_level(numbering),
                        printed_page_label=str(page_index + 1),
                        printed_page_number=page_index + 1,
                        page_number_style="arabic",
                        toc_page_index=page_index,
                        bbox=bbox,
                        source_lines=[raw_text],
                        numbering=numbering,
                        indent=float(bbox[0]),
                        font_size=float(row["size"]),
                        parse_confidence=0.9,
                    )
                )
                destinations.append(
                    DestinationResult(
                        entry_id=entry_id,
                        status="resolved",
                        selected_page_index=page_index,
                        confidence=0.9,
                        selected_heading=title,
                        destination_y=max(0.0, float(bbox[1]) - 12.0),
                    )
                )
    return entries, destinations


def read_existing_outline(pdf_path: str | Path) -> tuple[list[TocEntry], list[DestinationResult]]:
    entries: list[TocEntry] = []
    destinations: list[DestinationResult] = []
    with fitz.open(str(pdf_path)) as document:
        for level, title, page_number, details in document.get_toc(simple=False):
            page_index = page_number - 1
            if page_index < 0 or page_index >= document.page_count:
                continue
            entry_id = f"outline-{len(entries) + 1:04d}"
            entries.append(
                TocEntry(
                    entry_id=entry_id,
                    title=title,
                    level=level,
                    printed_page_label=str(page_number),
                    printed_page_number=page_number,
                    page_number_style="arabic",
                    toc_page_index=page_index,
                    bbox=[0.0, 0.0, 0.0, 0.0],
                    source_lines=[title],
                    parse_confidence=1.0,
                )
            )
            destinations.append(
                DestinationResult(
                    entry_id=entry_id,
                    status="resolved",
                    selected_page_index=page_index,
                    confidence=1.0,
                    selected_heading=title,
                    destination_y=(
                        float(details["to"].y)
                        if details.get("to") is not None
                        else 72.0
                    ),
                )
            )
        _remove_document_title(document, entries, destinations)
    return entries, destinations
