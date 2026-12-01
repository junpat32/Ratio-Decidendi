"""Parse a judgment PDF into numbered paragraphs.

Uses the judgment's own [1], [2], ... numbering where present; otherwise
splits on blank lines and marks numbering="app". Header/footer lines that
repeat on more than 50% of pages are stripped.
"""

from dataclasses import dataclass

import re

import pdfplumber

MIN_CHARS_PER_PAGE_FOR_TEXT = 20  # below this, a page counts as having no text layer

# [12] or [12A] at the start of a paragraph
_NUMBERED_START = re.compile(r"^\[(\d+[A-Za-z]?)\]", re.MULTILINE)


class ScannedPdfError(Exception):
    """Raised when a PDF page has no extractable text (scanned document)."""


@dataclass
class Paragraph:
    para_no: int
    text: str
    numbering: str  # "judgment" | "app"


def extract_pages(pdf_path: str) -> list[list[str]]:
    """Return the text of each page as a list of lines.

    Raises ScannedPdfError if a page has no text layer (scanned PDF).
    """
    pages: list[list[str]] = []
    with pdfplumber.open(pdf_path) as pdf:
        for page_no, page in enumerate(pdf.pages, start=1):
            text = page.extract_text() or ""
            if len(text.strip()) < MIN_CHARS_PER_PAGE_FOR_TEXT:
                raise ScannedPdfError(
                    f"{pdf_path}: page {page_no} has no text layer "
                    f"({len(text.strip())} chars) — scanned PDF? OCR is out of scope."
                )
            pages.append(text.splitlines())
    return pages


def strip_repeated_lines(pages: list[list[str]]) -> list[list[str]]:
    """Remove header/footer lines that appear (case-insensitively) on >50% of pages."""
    if not pages:
        return pages
    threshold = len(pages) * 0.5
    counts: dict[str, int] = {}
    for lines in pages:
        for line in {line.strip().lower() for line in lines if line.strip()}:
            counts[line] = counts.get(line, 0) + 1
    repeated = {line for line, n in counts.items() if n > threshold}
    if not repeated:
        return pages
    return [
        [line for line in lines if line.strip().lower() not in repeated]
        for lines in pages
    ]


def _join_pages(lines_pages: list[list[str]]) -> list[str]:
    """Flatten pages into lines, inserting a blank line at page boundaries."""
    lines: list[str] = []
    for i, lines_page in enumerate(lines_pages):
        if i > 0:
            lines.append("")
        lines.extend(lines_page)
    return lines


# [12] or [12A] at the start of a paragraph
_NUMBERED_START = re.compile(r"^\[(\d+[A-Za-z]?)\]", re.MULTILINE)


def _split_numbered(lines: list[str]) -> list[Paragraph] | None:
    """Split on [n] markers. Returns None if the numbering is too sparse to rely on."""
    text = "\n".join(lines)
    pieces = _NUMBERED_START.split(text)
    # split with a capturing group gives [before, n1, body1, n2, body2, ...]
    marker_count = (len(pieces) - 1) // 2
    if marker_count < 3:
        return None
    paras: list[Paragraph] = []
    if pieces[0].strip():
        # Preamble text before the first [1]
        paras.append(Paragraph(0, pieces[0].strip(), "judgment"))
    for i in range(1, len(pieces), 2):
        num = pieces[i]
        para_no = int(re.match(r"\d+", num).group(0))
        paras.append(Paragraph(para_no, pieces[i + 1].strip(), "judgment"))
    return paras


def _split_blank_lines(lines: list[str]) -> list[Paragraph]:
    paras: list[Paragraph] = []
    current: list[str] = []
    for line in lines:
        if line.strip():
            current.append(line.strip())
        elif current:
            paras.append(" ".join(current))
            current = []
    if current:
        paras.append(" ".join(current))
    # extract_text() drops truly blank lines, so a single giant paragraph here
    # means the split never happened: fall back to one paragraph per line.
    if len(paras) <= 1 and len(lines) > 1:
        paras = [line.strip() for line in lines if line.strip()]
    return [
        Paragraph(i, text, "app") for i, text in enumerate(paras, start=1)
    ]


def parse_pdf(pdf_path: str) -> list[Paragraph]:
    """Full parse: text layer check, header/footer strip, paragraph split."""
    pages = extract_pages(pdf_path)
    pages = strip_repeated_lines(pages)
    lines = _join_pages(pages)
    paras = _split_numbered(lines)
    if paras is not None:
        return paras
    return _split_blank_lines(lines)
