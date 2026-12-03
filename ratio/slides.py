"""Lecture slide parsing and grounded extraction (FEATURE_SLIDES).

Parsing: each PDF page becomes one unit labelled "Slide n". Text boxes are
read top-to-bottom by vertical position, then left-to-right within a
vertical band — the natural reading order of slide layouts. Bullets and
arrows are stripped before quote checking so a quote copied without
bullets still verifies. Image-only decks are rejected.

GROUNDING: every extracted item carries a verbatim quote from its slide;
items are verified against the slide's normalised text with the existing
normalize() check — failures are dropped and counted, never shown.
"""

import re

import pdfplumber

from ratio.verify import normalize

# bullet symbols and decorative prefixes stripped before matching
_BULLET_PREFIX = re.compile(
    r"^[\s\u2022\u25aa\u25e6\u2013\u2014\u2192\u2192\u2713\u2714\u25cf\u25a0\u25a1"
    r"\u00b7>\-\u2043\u2219]+",
    re.UNICODE,
)


class ImagesOnlyDeckError(Exception):
    """The slide deck has no extractable text layer."""


def normalise_slide_text(text: str) -> str:
    """Strip bullet symbols, collapse whitespace, rejoin hyphen-broken
    words. Applied to slide text before quote checking, so quotes copied
    without bullets verify."""
    import re

    # line-level bullet stripping first
    lines = [_BULLET_PREFIX.sub("", line) for line in text.splitlines()]
    joined = " ".join(line.strip() for line in lines if line.strip())
    # rejoin words hyphen-broken across lines (now spaces, not newlines)
    joined = re.sub(r"(\w)-\s+(\w)", r"\1\2", joined)
    # then the standard normalizer handles case/whitespace
    return normalize(joined)


def verify_slide_quote(quote: str, slide_text: str) -> bool:
    """Quote check against the normalised slide text (existing verify
    functions' normalize, plus bullet stripping)."""
    return bool(quote and quote.strip()) and normalize(quote) in normalise_slide_text(slide_text)


def parse_slides(pdf_path: str) -> list[dict]:
    """Parse a slide deck into [{slide_no, text}].

    Reading order: within each page, lines are grouped into vertical bands
    (lines whose tops are within 1.5x the median line spacing of each
    other), and bands are ordered top-to-bottom; within a band, lines are
    ordered left-to-right (x0). This reads slide titles before body text
    and handles two-column layouts without hard-coding column counts.
    Raises ImagesOnlyDeckError when a page has no text.
    """
    slides: list[dict] = []
    with pdfplumber.open(pdf_path) as pdf:
        for page_no, page in enumerate(pdf.pages, start=1):
            text = page.extract_text() or ""
            if len(text.strip()) < 5:
                raise ImagesOnlyDeckError(
                    f"slide {page_no} has no text layer"
                )
            lines = page.extract_text_lines()
            if not lines:
                raise ImagesOnlyDeckError(f"slide {page_no} has no text lines")
            ordered = _reading_order(lines)
            slide_text = " ".join(l["text"].strip() for l in ordered if l["text"].strip())
            slides.append({"slide_no": page_no, "text": slide_text})
    return slides


def _reading_order(lines: list[dict]) -> list[dict]:
    """Top-to-bottom by vertical band, left-to-right within a band."""
    if not lines:
        return []
    heights = sorted(l["bottom"] - l["top"] for l in lines if l["bottom"] > l["top"])
    median_h = heights[len(heights) // 2] if heights else 12.0
    band_tol = max(median_h * 1.5, 6.0)

    # group into bands by top position
    bands: list[list[dict]] = []
    for line in sorted(lines, key=lambda l: l["top"]):
        if bands:
            band_top = sum(b["top"] for b in bands[-1]) / len(bands[-1])
            if abs(line["top"] - band_top) <= band_tol:
                bands[-1].append(line)
                continue
        bands.append([line])

    result: list[dict] = []
    for band in bands:
        result.extend(sorted(band, key=lambda l: l["x0"]))
    return result


# --- grounded extraction ---------------------------------------------------------

EXTRACT_PROMPT = """You extract study items from ONE lecture slide. Everything
must be copied from the slide — never invent legal content.

Slide {n}:
{slide}

Extract items found on this slide as JSON:
{{"items": [
  {{"item_type": "rule", "name": "rule name (short)", "body": "the 2-6 elements, comma separated", "quote": "5-25 words copied WORD FOR WORD from the slide"}},
  {{"item_type": "definition", "name": "term", "body": "the meaning", "quote": "verbatim quote from the slide"}},
  {{"item_type": "statute", "name": "e.g. s 39B DDA 1952", "body": "what it concerns", "quote": "verbatim quote"}},
  {{"item_type": "case", "name": "case name as printed", "body": "how the slide uses it", "quote": "verbatim quote"}}
]}}

Rules:
- quote is the evidence: 5-25 words copied exactly from the slide text above.
- Only include an item when the slide actually states it.
- No commentary, no free-form text, no items you cannot quote."""


def extraction_prompt(slide: dict) -> str:
    return EXTRACT_PROMPT.format(n=slide["slide_no"], slide=slide["text"])


def parse_extraction_response(content: str) -> list[dict]:
    """Parse the LLM JSON (tolerating markdown fences) into raw items."""
    if content.lstrip().startswith("```"):
        content = content.lstrip().split("\n", 1)[1]
        if "```" in content:
            content = content.rsplit("```", 1)[0]
    import json

    data = json.loads(content)
    valid_types = {"rule", "definition", "statute", "case"}
    items = []
    for raw in data.get("items", []):
        if not isinstance(raw, dict):
            continue
        if raw.get("item_type") not in valid_types:
            continue
        if not raw.get("quote", "").strip():
            continue
        items.append({
            "item_type": raw["item_type"],
            "name": (raw.get("name") or "").strip()[:120],
            "body": (raw.get("body") or "").strip()[:600],
            "quote": raw["quote"].strip(),
        })
    return items


def verify_items(items: list[dict], slides: list[dict]) -> tuple[list[dict], int]:
    """Quote-check each item against its slide; drop failures.

    Items must carry slide_no. Returns (verified_items, dropped_count).
    """
    by_no = {s["slide_no"]: s["text"] for s in slides}
    kept, dropped = [], 0
    for item in items:
        slide_text = by_no.get(item.get("slide_no"), "")
        if slide_text and verify_slide_quote(item["quote"], slide_text):
            kept.append(item)
        else:
            dropped += 1
    return kept, dropped
