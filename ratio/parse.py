"""Parse a judgment PDF into numbered paragraphs.

Front matter (publisher headnotes, catchwords, "Held:" summaries, case
headings, coram) is detected and kept as one paragraph 0 with
kind="front_matter"; the judgment body starts at the first valid [1] marker
or a heading line matching JUDGMENT / GROUNDS OF JUDGMENT / ALASAN
PENGHAKIMAN / PENGHAKIMAN, whichever comes first.

A line-leading [n] marker counts when it continues the sequence: same
number as the previous marker plus a letter suffix (e.g. [12A] after [12]),
or n within prev+1..prev+3 (small gaps tolerated, recorded as warnings).
The first marker must be [1] and at most 2 gaps are tolerated, otherwise the
numbered path is rejected in favour of line geometry. Citations like
"[2019] 1 MLJ 123" never match the sequence and stay inside the running
paragraph.

Unnumbered fallback: a new paragraph starts when the vertical gap to the
previous line exceeds 1.5x the page's median line spacing or the line is
indented past the page's median left margin.

Header/footer lines that repeat on more than 50% of pages are stripped.
"""

import re
from dataclasses import dataclass, field as dc_field

import pdfplumber

MIN_CHARS_PER_PAGE_FOR_TEXT = 20  # below this, a page counts as having no text layer

# Paragraph marker styles at the start of a line: [1], [12A]; 1. 12.; (1) (12)
_MARKER_BRACKET = re.compile(r"^\[(\d+)([A-Za-z]?)\]")
_MARKER_DOT = re.compile(r"^(\d{1,3})\.\s")
_MARKER_PAREN = re.compile(r"^\((\d{1,3})\)\s")
_MARKER_BY_STYLE = {"bracket": _MARKER_BRACKET, "dot": _MARKER_DOT, "paren": _MARKER_PAREN}


def _match_marker(text: str) -> tuple[int, str, str] | None:
    """(number, suffix, style) for a line-leading paragraph marker, or None.

    style is "bracket" | "dot" | "paren". Dot/paren numbers are capped at 3
    digits so years ("1952.") and long numbers never look like markers here;
    the gap rules reject the rest.
    """
    for pattern, style in ((_MARKER_BRACKET, "bracket"), (_MARKER_DOT, "dot"), (_MARKER_PAREN, "paren")):
        m = pattern.match(text)
        if m:
            return int(m.group(1)), m.group(2) if style == "bracket" else "", style
    return None


# Judgment-body heading (case-insensitive, full line up to trailing colon)
_BODY_HEADING = re.compile(
    r"^\s*(judgment|grounds\s+of\s+judgment|alasan\s+penghakiman|penghakiman)\s*:?\s*$",
    re.IGNORECASE,
)

MAX_GAPS = 2
MAX_GAP = 3  # a marker may jump forward by at most this many numbers


@dataclass
class _Line:
    text: str
    x0: float
    top: float


@dataclass
class Paragraph:
    para_no: int
    text: str
    numbering: str  # "judgment" | "app"
    label: str = ""  # marker as printed, e.g. "12A"; "" when absent
    kind: str = "body"  # "front_matter" | "body"
    warnings: list[str] = dc_field(default_factory=list)


class ScannedPdfError(Exception):
    """Raised when a PDF page has no extractable text (scanned document)."""


def _has_body_text(page) -> bool:
    """True when the page has a real text layer, not just a scan stamp.

    A page counts as scanned when a full-page image covers the content area
    and the text sits in a narrow strip (the eFiling verification stamp on
    a rasterized judgment page) — the body exists only as pixels.
    """
    lines = page.extract_text_lines()
    if not lines:
        return False
    full_page_image = any(
        img["x0"] <= page.width * 0.05
        and img["top"] <= page.height * 0.05
        and img["x1"] >= page.width * 0.95
        and img["bottom"] >= page.height * 0.95
        for img in page.images
    )
    if not full_page_image:
        return True
    # text squeezed into a vertical strip < 5% of page height: a stamp
    text_tops = [line["top"] for line in lines]
    text_height = max(
        line["bottom"] for line in lines
    ) - min(text_tops)
    return text_height >= page.height * 0.05


def extract_pages(pdf_path: str) -> list[list[_Line]]:
    """Return per-page lines with geometry. Raises ScannedPdfError on scans."""
    pages: list[list[_Line]] = []
    with pdfplumber.open(pdf_path) as pdf:
        for page_no, page in enumerate(pdf.pages, start=1):
            text = page.extract_text() or ""
            if len(text.strip()) < MIN_CHARS_PER_PAGE_FOR_TEXT or not _has_body_text(page):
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


ZONE_LINES = 2  # a header/footer candidate must sit in the first/last N lines of its page


def strip_repeated_lines(pages: list[list[_Line]]) -> list[list[_Line]]:
    """Remove header/footer lines that repeat on >50% of pages.

    Lines are compared with every digit replaced by "#", so "Page 3 of 20"
    and "Page 4 of 20" count as the same repeated line. A repeated line
    only counts when it sits within the first or last few lines of every
    page it appears on, so body text that happens to repeat never gets
    stripped. With a single page there is nothing to compare against:
    nothing is stripped.
    """
    if len(pages) < 2:
        return pages
    threshold = len(pages) * 0.5
    counts: dict[str, int] = {}
    for lines in pages:
        for key in {_footer_key(line.text) for line in lines if line.text.strip()}:
            counts[key] = counts.get(key, 0) + 1
    candidates = {line for line, n in counts.items() if n > threshold}
    if not candidates:
        return pages

    stripped_pages: list[list[_Line]] = []
    for lines in pages:
        keep: list[_Line] = []
        for i, line in enumerate(lines):
            if not line.text.strip():
                keep.append(line)
                continue
            key = _footer_key(line.text)
            if key in candidates:
                # must be near the top or bottom of this page AND every other
                near_edge = i < ZONE_LINES or i >= len(lines) - ZONE_LINES
                if near_edge and _always_near_edge(key, pages):
                    continue  # header/footer: drop
            keep.append(line)
        stripped_pages.append(keep)
    return stripped_pages


def _footer_key(text: str) -> str:
    """Comparison key for header/footer lines: lowercased, digits -> '#'."""
    return re.sub(r"\d", "#", text.strip().lower())


def _always_near_edge(key: str, pages: list[list[_Line]]) -> bool:
    """True when the line with this key sits within ZONE_LINES of an edge
    on every page it appears on."""
    for lines in pages:
        normalized = [_footer_key(line.text) for line in lines]
        for i, t in enumerate(normalized):
            if t == key and not (i < ZONE_LINES or i >= len(normalized) - ZONE_LINES):
                return False
    return True


def _body_start(lines: list[_Line]) -> int | None:
    """Index of the first judgment-body line, or None when no marker found.

    With a JUDGMENT-style heading, the body starts at the first "1" marker
    (any style: [1], 1. or (1)) AFTER that heading. With no heading, the
    body starts at the first "1" marker anywhere.
    """
    heading_idx = None
    for i, line in enumerate(lines):
        if _BODY_HEADING.match(line.text.strip()):
            heading_idx = i
            break
    search_from = heading_idx + 1 if heading_idx is not None else 0
    for i in range(search_from, len(lines)):
        marker = _match_marker(lines[i].text.strip())
        if marker and marker[0] == 1:
            return i
    return None


def _split_numbered(lines: list[_Line]) -> list[Paragraph] | None:
    """Split on sequential numbered markers, with front matter as paragraph 0.

    Markers may be [n], n. or (n) at line start. The first accepted marker
    must be number 1 (a bracket letter suffix like [1A] is fine). Later
    markers continue the sequence in the SAME style: same number plus a
    letter suffix (bracket only), or n in prev+1..prev+3. Small gaps are
    recorded as warnings; more than 2 gaps rejects the numbered path
    (returns None). Non-sequential line-leading numbers (years "1952.",
    section numbers "180.", citations "[2019]") stay inside the running
    paragraph.
    """
    start = _body_start(lines)
    if start is None:
        return None

    front = [line.text.strip() for line in lines[:start]]
    front = [t for t in front if t]

    body = lines[start:]
    markers: list[tuple[int, str, str, str]] = []  # (index, label, warning, style)
    for i, line in enumerate(body):
        matched = _match_marker(line.text.strip())
        if not matched:
            continue
        n, suffix, style = matched
        label = f"{n}{suffix}"
        if not markers:
            if n != 1:  # first accepted marker must be 1 ([1A] is fine)
                return None
            markers.append((i, label, "", style))
            continue
        prev_label = markers[-1][1]
        prev_style = markers[-1][3]
        if style != prev_style:
            # different numbering style: quote of another judgment — not a marker here
            continue
        prev_num = int(re.match(r"\d+", prev_label).group(0))
        if suffix and n == prev_num:
            # [12A] right after [12]: new paragraph, no sequence change
            markers.append((i, label, "", style))
            continue
        gap = n - prev_num
        if 1 <= gap <= MAX_GAP:
            warning = "" if gap == 1 else f"paragraph numbering jumps from [{prev_label}] to [{label}]"
            markers.append((i, label, warning, style))
            continue
        # not sequential (e.g. [2019] citation, 1952. year): stays inside the paragraph

    gaps = sum(1 for _, _, w, _s in markers if w)
    if len(markers) < 3 or gaps > MAX_GAPS:
        return None

    paras: list[Paragraph] = []
    if front:
        paras.append(Paragraph(0, " ".join(front), "judgment", label="0", kind="front_matter"))
    for seq in range(len(markers)):
        start_i, label, warning, style = markers[seq]
        stop_i = markers[seq + 1][0] if seq + 1 < len(markers) else len(body)
        # First line of the paragraph is the marker line: drop its prefix
        first_text = _MARKER_BY_STYLE[style].sub("", body[start_i].text.strip(), count=1).strip()
        rest = [line.text.strip() for line in body[start_i + 1:stop_i] if line.text.strip()]
        para = Paragraph(
            int(re.match(r"\d+", label).group(0)),
            " ".join([first_text] + rest),
            "judgment",
            label=label,
            kind="body",
        )
        if warning:
            para.warnings.append(warning)
        paras.append(para)
    return paras


def _page_splits(page: list[_Line]) -> list[float]:
    """Return gaps between consecutive lines on a page."""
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
    """Indices where a new paragraph starts on this page, judged by geometry."""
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
    """Unnumbered fallback: split on paragraph breaks detected per page."""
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
    lines = [line for page in pages for line in page]
    paras = _split_numbered(lines)
    if paras is not None:
        return paras
    return _split_geometry(pages)


def collect_warnings(paragraphs: list[Paragraph]) -> list[str]:
    """All parse warnings, for the report."""
    return [w for p in paragraphs for w in p.warnings]
