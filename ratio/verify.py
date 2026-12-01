"""Quote verification: a field counts as verified only when its quote is
found (exactly or fuzzily) in the paragraph it cites.

Bibliographic fields (case_name, citation, court, decision_date, judges)
may cite paragraph 0 (front matter: headnotes, case heading, coram).
Substantive fields (facts, issues, holding, ratio, obiter) must cite a body
paragraph: a substantive field citing paragraph 0 gets status
"unverified_front_matter" and counts as a failure.

normalize() lowercases, collapses whitespace, rejoins words hyphenated
across line breaks, and maps curly quotes to straight ones.
"""

import re

from rapidfuzz import fuzz

from ratio.parse import Paragraph
from ratio.schema import Brief, Field, VerifyResult

FUZZY_THRESHOLD = 90

_QUOTE_MAP = str.maketrans(
    {
        "\u201c": '"',
        "\u201d": '"',
        "\u2018": "'",
        "\u2019": "'",
        "\u2013": "-",
        "\u2014": "-",
        "\u00a0": " ",
    }
)


def normalize(text: str) -> str:
    text = text.translate(_QUOTE_MAP)
    # Rejoin words hyphenated across line breaks: "cas-\nes" -> "cases"
    text = re.sub(r"(\w)-\s*\n\s*(\w)", r"\1\2", text)
    # Whitespace (including single intra-word hyphen-newline leftovers) -> one space
    text = re.sub(r"\s+", " ", text)
    return text.strip().lower()


# Fields whose evidence may legitimately live in the front matter
BIBLIOGRAPHIC_FIELDS = {"case_name", "citation", "court", "decision_date", "judges"}


def verify_field(field: Field, field_name: str, paragraphs: dict[int, Paragraph]) -> VerifyResult:
    if not field.quote or field.para_no is None:
        return VerifyResult(field_name=field_name, para_no=field.para_no, status="null")
    para = paragraphs.get(field.para_no)
    if para is None:
        return VerifyResult(
            field_name=field_name,
            para_no=field.para_no,
            status="unverified: paragraph not found",
        )
    if para.kind == "front_matter" and field_name not in BIBLIOGRAPHIC_FIELDS:
        return VerifyResult(
            field_name=field_name,
            para_no=field.para_no,
            status="unverified_front_matter",
        )
    quote_n = normalize(field.quote)
    para_n = normalize(para.text)
    if quote_n in para_n:
        return VerifyResult(field_name=field_name, para_no=field.para_no, status="verified")
    score = int(fuzz.partial_ratio(quote_n, para_n))
    if score >= FUZZY_THRESHOLD:
        return VerifyResult(
            field_name=field_name,
            para_no=field.para_no,
            status="verified (fuzzy)",
            fuzzy_score=score,
        )
    return VerifyResult(
        field_name=field_name,
        para_no=field.para_no,
        status="unverified: quote not in paragraph",
        fuzzy_score=score,
    )


def brief_fields(brief: Brief) -> list[tuple[str, Field]]:
    """Flatten a Brief into (field_name, Field) pairs in a stable order."""
    items: list[tuple[str, Field]] = [
        ("case_name", brief.case_name),
        ("citation", brief.citation),
        ("court", brief.court),
        ("decision_date", brief.decision_date),
        ("judges", brief.judges),
        ("facts", brief.facts),
        ("holding", brief.holding),
        ("ratio", brief.ratio),
    ]
    for i, issue in enumerate(brief.issues, start=1):
        items.append((f"issue_{i}", issue))
    for i, obiter in enumerate(brief.obiter, start=1):
        items.append((f"obiter_{i}", obiter))
    return items


def verify_brief(brief: Brief, paragraphs: list[Paragraph]) -> list[VerifyResult]:
    by_no = {p.para_no: p for p in paragraphs}
    return [
        verify_field(field, name, by_no) for name, field in brief_fields(brief)
    ]
