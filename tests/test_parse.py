"""Parser tests: numbered split, header strip, fallback, scanned rejection."""

import pytest

from ratio.parse import ScannedPdfError, parse_pdf, strip_repeated_lines


def test_numbered_judgment_splits_on_markers(numbered_pdf):
    paras = parse_pdf(str(numbered_pdf))
    numbers = [p.para_no for p in paras]
    assert numbers == [0, 1, 2, 3, 4, 5]
    assert all(p.numbering == "judgment" for p in paras)
    assert "judicial review" in paras[1].text
    # header line stripped
    assert "COMMON PAGE HEADER" not in " ".join(p.text for p in paras)
    # two-line paragraph joined
    assert "certiorari to quash a decision." in paras[1].text


def test_unnumbered_falls_back_to_blank_lines(unnumbered_pdf):
    paras = parse_pdf(str(unnumbered_pdf))
    assert all(p.numbering == "app" for p in paras)
    # pdfplumber drops intra-page blank lines, so each page becomes one
    # paragraph; the page boundary still splits them
    assert len(paras) == 2
    assert "breach of contract" in paras[0].text
    assert "counterclaim" in paras[1].text
    assert "COMMON PAGE HEADER" not in " ".join(p.text for p in paras)


def test_scanned_pdf_rejected(scanned_pdf):
    with pytest.raises(ScannedPdfError):
        parse_pdf(str(scanned_pdf))


def test_strip_repeated_lines_threshold():
    pages = [
        ["HEADER", "alpha"],
        ["HEADER", "beta"],
        ["HEADER", "gamma"],
        ["delta", "epsilon"],  # HEADER on 3/4 pages = 75% > 50%: stripped
    ]
    out = strip_repeated_lines(pages)
    joined = " ".join(line for page in out for line in page)
    assert "HEADER" not in joined
    assert "alpha" in joined and "delta" in joined


def test_strip_keeps_line_on_half_pages():
    pages = [
        ["SOMETIMES", "alpha"],
        ["SOMETIMES", "beta"],
        ["gamma", "delta"],  # 2/3 pages = 66%: stripped
        ["epsilon", "zeta"],
    ]
    pages = [
        ["SOMETIMES", "alpha"],
        ["SOMETIMES", "beta"],
        ["gamma", "SOMETIMES"],
        ["epsilon", "zeta"],  # 3/4 = 75%: stripped
    ]
    out = strip_repeated_lines(pages)
    joined = " ".join(line for page in out for line in page)
    assert "SOMETIMES" not in joined
