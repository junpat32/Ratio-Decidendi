"""Parse a judgment PDF into numbered paragraphs.

Uses the judgment's own [1], [2], ... numbering where present — a marker
counts only when it starts a line AND continues the sequence (first marker
must be [1], each next is previous + 1), so citations like "[2019] 1 MLJ
123" and footnote cross-references stay inside the running paragraph.
Otherwise paragraphs come from line geometry: a new paragraph starts when
the vertical gap to the previous line exceeds 1.5x the page's median line
spacing or the line is indented past the page's median left margin.

Header/footer lines that repeat on more than 50% of pages are stripped.
"""

import re
from dataclasses import dataclass

import pdfplumber

MIN_CHARS_PER_PAGE_FOR_TEXT = 20  # below this, a page counts as having no text layer

# A potential paragraph marker at the start of a line: [1], [12], [12A]
_MARKER = re.compile(r"^\[(\d+)([A-Za-z]?)\]")

# Paragraphs per page as (line, x0, top) geometry
@dataclass
class _Line:
    text: str
    x0: float
    top: float


class ScannedPdfError(Exception):
    """Raised when a PDF page has no extractable text (scanned document)."""


@dataclass
class Paragraph:
    para_no: int
    text: str
    numbering: str  # "judgment" | "app"


def extract_pages(pdf_path: str) -> list[list[_Line]]:
    """Return per-page lines with geometry. Raises ScannedPdfError on scans."""
    pages: list[list[_Line]] = []
    with pdfplumber.open(pdf_path) as pdf:
        for page_no, page in enumerate(pdf.pages, start=1):
            text = page.extract_text() or ""
            if len(text.strip()) < MIN_CHARS_PER_PAGE_FOR_TEXT:
                raise ScannedPdfError(
                    f"{pdf_path}: page {page_no} has no text layer "
                    f"({len(text.strip())} chars) — scanned PDF? OCR is out of scope."
                )
            lines = [
                _Line(text=l["text"], x0=l["x0"], top=l["top"])
                for l in page.extract_text_lines()
            ]
            pages.append(lines)
    return pages


def strip_repeated_lines(pages: list[list[_Line]]) -> list[list[_Line]]:
    """Remove header/footer lines that appear (case-insensitively) on >50% of pages."""
    if not pages:
        return pages
    threshold = len(pages) * 0.5
    counts: dict[str, int] = {}
    for lines in pages:
        for line in {line.text.strip().lower() for line in lines if line.text.strip()}:
            counts[line] = counts.get(line, 0) + 1
    repeated = {line for line, n in counts.items() if n > threshold}
    if not repeated:
        return pages
    return [
        [line for line in lines if line.text.strip().lower() not in repeated]
        for lines in pages
    ]


def _join_pages(pages: list[list[_Line]]) -> list[_Line]:
    """Flatten pages into lines; page boundaries behave as blank separators."""
    lines: list[_Line] = []
    for page in pages:
        lines.extend(page)
    return lines


def _split_numbered(lines: list[_Line]) -> list[Paragraph] | None:
    """Split on [n] markers that continue the sequence [1], [2], ...

    A line-leading [n] only counts as a marker when it is exactly the next
    number in sequence. Anything else — citations like "[2019] 1 MLJ 123",
    footnote-style "[3]" out of sequence — stays inside the current paragraph.
    Returns None when fewer than 3 sequential markers are found.
    """
    markers: list[int] = []  # indices into `lines` where a real marker starts
    next_expected = 1
    for i, line in enumerate(lines):
        m = _MARKER.match(line.text.strip())
        if not m:
            continue
        n = int(m.group(1))
        if n == next_expected:
            markers.append(i)
            next_expected += 1
    if len(markers) < 3:
        return None

    paras: list[Paragraph] = []
    preamble = [line.text.strip() for line in lines[: markers[0]]]
    preamble = [t for t in preamble if t]
    if preamble:
        paras.append(Paragraph(0, " ".join(preamble), "judgment"))
    for seq, (start, marker) in enumerate(zip(markers, markers[1:] + [len(lines)]), start=1):
        body_lines = [line.text.strip() for line in lines[start:marker]]
        body_lines = [t for t in body_lines if t]
        paras.append(Paragraph(seq, " ".join(body_lines), "judgment"))
    return paras


def _page_splits(page: list[_Line]) -> list[tuple[float, float]]:
    """Return (top_i+1 - top_i) gaps between consecutive lines on a page."""
    gaps = []
    for a, b in zip(page, page[1:]):
        gaps.append(b.top - a.top)
    return [g for g in gaps if g > 0]


def _median(values: list[float]) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    mid = len(s) // 2
    return s[mid] if len(s) % 2 else (s[mid - 1] + s[mid]) / 2


def _paragraph_breaks(page: list[_Line]) -> list[int]:
    """Indices where a new paragraph starts on this page, judged by geometry.

    A break occurs before line i when the gap from line i-1 exceeds 1.5x the
    median gap, or the line is indented > 6pt past the median left margin.
    """
    if not page:
        return []
    med_gap = _median(_page_splits(page))
    med_x0 = _median([line.x0 for line in page])
    breaks: list[int] = [0]
    for i in range(1, len(page)):
        gap = page[i].top - page[i - 1].top
        indented = page[i].x0 - med_x0 > 6.0
        if gap > 1.5 * med_gap or indented:
            breaks.append(i)
    return breaks


def _split_geometry(pages: list[list[_Line]]) -> list[Paragraph]:
    """Unnumbered fallback: split on paragraph breaks detected per page.

    Page boundaries always start a new paragraph, so a paragraph never spans
    pages here (headers/footers would otherwise merge across them).
    """
    texts: list[str] = []
    for page in pages:
        if not page:
            continue
        breaks = _paragraph_breaks(page)
        for start, stop in zip(breaks, breaks[1:] + [len(page)]):
            chunk = " ".join(line.text.strip() for line in page[start:stop] if line.text.strip())
            if chunk:
                texts.append(chunk)
    return [Paragraph(i, t, "app") for i, t in enumerate(texts, start=1)]


def parse_pdf(pdf_path: str) -> list[Paragraph]:
    """Full parse: text layer check, header/footer strip, paragraph split."""
    pages = extract_pages(pdf_path)
    pages = strip_repeated_lines(pages)
    paras = _split_numbered(_join_pages(pages))
    if paras is not None:
        return paras
    return _split_geometry(pages)
