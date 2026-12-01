"""Parser tests: sequential markers, geometry fallback, header strip, scans."""

import pytest

from ratio.parse import (
    Paragraph,
    ScannedPdfError,
    _Line,
    _paragraph_breaks,
    _split_geometry,
    _split_numbered,
    parse_pdf,
    strip_repeated_lines,
)


def _lines(*specs: str) -> list[_Line]:
    """'text|x0|top' specs -> _Line list. Defaults x0=72, top increments 18."""
    out = []
    top = 100.0
    for spec in specs:
        parts = spec.split("|")
        text = parts[0]
        x0 = float(parts[1]) if len(parts) > 1 and parts[1] else 72.0
        top = float(parts[2]) if len(parts) > 2 and parts[2] else top + 18.0
        out.append(_Line(text=text, x0=x0, top=top))
    return out


# --- item 1: sequential [n] markers only -----------------------------------

def test_sequential_run_splits():
    lines = _lines(
        "IN THE HIGH COURT",
        "[1] First paragraph.",
        "[2] Second paragraph.",
        "[3] Third paragraph.",
        "[4] Fourth paragraph.",
    )
    paras = _split_numbered(lines)
    assert [p.para_no for p in paras] == [0, 1, 2, 3, 4]
    assert all(p.numbering == "judgment" for p in paras)


def test_citation_at_line_start_stays_inside_paragraph():
    # "[2019] 1 MLJ 123" wraps to the start of a line mid-paragraph:
    # not sequential (2019 != 2), so it must NOT split
    lines = _lines(
        "[1] The plaintiff cited the case of",
        "[2019] 1 MLJ 123 which is the leading authority.",
        "[2] The defendant relied on other cases.",
        "[3] And a third point.",
        "[4] A fourth.",
    )
    paras = _split_numbered(lines)
    assert [p.para_no for p in paras] == [1, 2, 3, 4]
    assert "[2019] 1 MLJ 123" in paras[0].text


def test_footnote_marker_out_of_sequence_stays_inside():
    # back-reference to [1] mid-document (footnote style) stays inside
    lines = _lines(
        "[1] First paragraph with a footnote reference",
        "to an earlier paragraph.",
        "[2] Second paragraph, see footnote [1].",
        "[3] Third.",
        "[4] Fourth.",
    )
    paras = _split_numbered(lines)
    assert [p.para_no for p in paras] == [1, 2, 3, 4]
    assert "see footnote [1]" in paras[1].text


def test_non_sequential_run_falls_back():
    # numbering jumps (2, 4, 7): too few sequential markers -> None
    lines = _lines(
        "[2] Not starting at one.",
        "[4] Jumps.",
        "[7] Jumps again.",
        "Body text follows.",
    )
    assert _split_numbered(lines) is None


def test_first_marker_must_be_one():
    # starts at [3] and continues 4, 5 — first must be [1], so no split
    lines = _lines(
        "[3] First seen marker.",
        "[4] Second.",
        "[5] Third.",
    )
    assert _split_numbered(lines) is None


# --- item 2: geometry-based unnumbered fallback ----------------------------

def test_paragraph_breaks_on_double_gap():
    page = _lines(
        "First para line one.",
        "First para line two.",
        "Second para line one.|72|200",  # gap 82 vs median 18: break
        "Second para line two.",
    )
    # recompute tops: lines 1-3 tight, then a big gap
    page = [
        _Line("First para line one.", 72.0, 100.0),
        _Line("First para line two.", 72.0, 118.0),
        _Line("Second para line one.", 72.0, 190.0),  # gap 72 = 4x median
        _Line("Second para line two.", 72.0, 208.0),
    ]
    breaks = _paragraph_breaks(page)
    assert breaks == [0, 2]


def test_paragraph_breaks_on_indent():
    page = [
        _Line("First para line one.", 72.0, 100.0),
        _Line("First para line two.", 72.0, 118.0),
        _Line("Indented new paragraph.", 100.0, 136.0),  # x0 100 vs median 72
        _Line("Continues here.", 72.0, 154.0),
    ]
    breaks = _paragraph_breaks(page)
    assert breaks == [0, 2]


def test_geometry_split_spans_lines_within_paragraph():
    pages = [[
        _Line("The plaintiff sued the defendant", 72.0, 100.0),
        _Line("for breach of contract.", 72.0, 118.0),
        _Line("The contract was signed in 2021.", 72.0, 190.0),  # big gap
        _Line("It concerned timber.", 72.0, 208.0),
    ]]
    paras = _split_geometry(pages)
    assert len(paras) == 2
    assert all(p.numbering == "app" for p in paras)
    assert paras[0].text == "The plaintiff sued the defendant for breach of contract."
    assert paras[1].text == "The contract was signed in 2021. It concerned timber."


def test_geometry_split_page_boundary_new_paragraph():
    p1 = [[_Line("End of page one para.", 72.0, 100.0)]]
    p2 = [[_Line("Start of page two para.", 72.0, 100.0)]]
    paras = _split_geometry(p1 + p2)
    assert len(paras) == 2
    assert paras[0].text == "End of page one para."
    assert paras[1].text == "Start of page two para."


# --- PDF-level tests (synthetic PDFs) --------------------------------------

def test_numbered_judgment_pdf(numbered_pdf):
    paras = parse_pdf(str(numbered_pdf))
    assert [p.para_no for p in paras] == [0, 1, 2, 3, 4, 5]
    assert all(p.numbering == "judgment" for p in paras)
    assert "judicial review" in paras[1].text
    # header line stripped
    assert "COMMON PAGE HEADER" not in " ".join(p.text for p in paras)
    # two-line paragraph joined
    assert "certiorari to quash a decision." in paras[1].text


def test_unnumbered_pdf_uses_geometry(unnumbered_pdf):
    paras = parse_pdf(str(unnumbered_pdf))
    assert all(p.numbering == "app" for p in paras)
    assert len(paras) >= 2
    assert "breach of contract" in " ".join(p.text for p in paras)
    assert "COMMON PAGE HEADER" not in " ".join(p.text for p in paras)


def test_scanned_pdf_rejected(scanned_pdf):
    with pytest.raises(ScannedPdfError):
        parse_pdf(str(scanned_pdf))


def test_strip_repeated_lines_threshold():
    pages = [
        [_Line("HEADER", 72, 100), _Line("alpha", 72, 118)],
        [_Line("HEADER", 72, 100), _Line("beta", 72, 118)],
        [_Line("HEADER", 72, 100), _Line("gamma", 72, 118)],
        [_Line("delta", 72, 100), _Line("epsilon", 72, 118)],
    ]  # HEADER on 3/4 pages = 75% > 50%: stripped
    out = strip_repeated_lines(pages)
    joined = " ".join(line.text for page in out for line in page)
    assert "HEADER" not in joined
    assert "alpha" in joined and "delta" in joined


def test_strip_keeps_line_on_half_pages():
    pages = [
        [_Line("SOMETIMES", 72, 100), _Line("alpha", 72, 118)],
        [_Line("SOMETIMES", 72, 100), _Line("beta", 72, 118)],
        [_Line("gamma", 72, 100), _Line("SOMETIMES", 72, 118)],
        [_Line("epsilon", 72, 100), _Line("zeta", 72, 118)],
    ]  # 3/4 = 75%: stripped
    out = strip_repeated_lines(pages)
    joined = " ".join(line.text for page in out for line in page)
    assert "SOMETIMES" not in joined
