"""Shared fixtures: build small synthetic judgment PDFs with pdfplumber-readable text."""

import io
from pathlib import Path

import pytest
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas


def make_pdf(path: Path, pages: list[list[str]]) -> Path:
    """Write a PDF with one page per list of lines, rendered as visible text."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    for lines in pages:
        y = 800
        for line in lines:
            c.drawString(72, y, line)
            y -= 18
        c.showPage()
    c.save()
    path.write_bytes(buf.getvalue())
    return path


NUMBERED_P1 = [
    "IN THE HIGH COURT OF MALAYSIA AT KUCHING",
    "COMMON PAGE HEADER LINE",  # repeats on every page
    "[1] This is an application for judicial review.",
    "The applicant seeks certiorari to quash a decision.",
    "[2] The applicant is a company incorporated in Sarawak.",
    "It carries on business as a timber contractor.",
    "[3] The respondent refused the renewal of a licence.",
    "The refusal was communicated by letter dated 1 March 2023.",
    "Page 1 of 2",  # digit-varying footer
]

NUMBERED_P2 = [
    "COMMON PAGE HEADER LINE",
    "[4] The issue is whether the refusal was irrational.",
    "The applicant says it was made without evidence.",
    "[5] I allow the application. The refusal is quashed.",
    "There is no order as to costs.",
    "Page 2 of 2",
]

UNNUMBERED_P1 = [
    "REPUBLIC OF SINGAPORE",
    "COMMON PAGE HEADER LINE",  # repeats on every page
    "The plaintiff sued the defendant for breach of contract.",
    "The contract was signed in Kuching in 2021.",
    "",
    "The defendant denied breach and counterclaimed.",
]

UNNUMBERED_P2 = [
    "COMMON PAGE HEADER LINE",
    "The counterclaim was abandoned at trial.",
    "Judgment was entered for the plaintiff.",
]


@pytest.fixture
def numbered_pdf(tmp_path: Path) -> Path:
    return make_pdf(tmp_path / "numbered.pdf", [NUMBERED_P1, NUMBERED_P2])


@pytest.fixture
def unnumbered_pdf(tmp_path: Path) -> Path:
    return make_pdf(tmp_path / "unnumbered.pdf", [UNNUMBERED_P1, UNNUMBERED_P2])


@pytest.fixture
def scanned_pdf(tmp_path: Path) -> Path:
    return make_pdf(tmp_path / "scanned.pdf", [[""], [""]])
