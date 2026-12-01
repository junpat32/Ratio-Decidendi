"""Parser tests: front matter, sequential markers, gaps, labels, geometry."""

import pytest

from ratio.parse import (
    Paragraph,
    ScannedPdfError,
    _Line,
    _paragraph_breaks,
    _split_geometry,
    _split_numbered,
    collect_warnings,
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


# --- item 1: front matter vs judgment body ----------------------------------

def test_headnote_becomes_front_matter_paragraph():
    lines = _lines(
        "[2019] 1 MLJ 123 — headnote and catchwords follow.",
        "Held: the appeal is allowed with costs here and below.",
        "[1] First body paragraph.",
        "[2] Second body paragraph.",
        "[3] Third body paragraph.",
    )
    paras = _split_numbered(lines)
    assert [p.para_no for p in paras] == [0, 1, 2, 3]
    front = paras[0]
    assert front.kind == "front_matter"
    assert front.label == "0"
    assert "Held: the appeal is allowed" in front.text
    assert all(p.kind == "body" for p in paras[1:])


def test_body_heading_triggers_front_matter():
    lines = _lines(
        "TAN AH KAU v. PUBLIC PROSECUTOR",
        "Coram: Abang Iskandar CJ,",
        "JUDGMENT",
        "[1] The applicant seeks judicial review.",
        "[2] The applicant is a company.",
        "[3] The refusal is quashed.",
    )
    paras = _split_numbered(lines)
    assert paras[0].kind == "front_matter"
    assert "Coram" in paras[0].text
    assert paras[1].text == "The applicant seeks judicial review."


def test_body_heading_malay_alasan_penghakiman():
    lines = _lines(
        "MAHKAMAH TINGGI SABAH DAN SARAWAK",
        "ALASAN PENGHAKIMAN",
        "[1] Permohonan ini dibenarkan.",
        "[2] Kos ditetapkan.",
        "[3] Sebab-sebab berikut.",
    )
    paras = _split_numbered(lines)
    assert paras[0].kind == "front_matter"
    assert "ALASAN PENGHAKIMAN" not in paras[1].text


def test_no_front_matter_when_body_starts_immediately():
    lines = _lines(
        "[1] First body paragraph.",
        "[2] Second body paragraph.",
        "[3] Third body paragraph.",
    )
    paras = _split_numbered(lines)
    assert [p.para_no for p in paras] == [1, 2, 3]
    assert all(p.kind == "body" for p in paras)


# --- item 2: gap tolerance ---------------------------------------------------

def test_gap_within_3_stays_numbered_with_warning():
    lines = _lines(
        "[1] One.",
        "[2] Two.",
        "[4] Four after a skipped number.",
        "[5] Five.",
    )
    paras = _split_numbered(lines)
    assert paras is not None
    labels = [p.label for p in paras]
    assert labels == ["1", "2", "4", "5"]
    warnings = collect_warnings(paras)
    assert len(warnings) == 1
    assert "[2]" in warnings[0] and "[4]" in warnings[0]


def test_citation_2019_stays_inside_paragraph_despite_gap_tolerance():
    # [2019] is a jump of 2019-2: way beyond prev+3, stays inside para 2
    lines = _lines(
        "[1] The plaintiff cited the case of",
        "[2019] 1 MLJ 123 which is the leading authority.",
        "[2] The defendant relied on other cases.",
        "[3] And a third point.",
        "[4] A fourth.",
    )
    paras = _split_numbered(lines)
    assert [p.label for p in paras] == ["1", "2", "3", "4"]
    assert "[2019] 1 MLJ 123" in paras[0].text


def test_more_than_two_gaps_falls_back():
    lines = _lines(
        "[1] One.",
        "[3] Three.",
        "[5] Five.",
        "[7] Seven.",
        "[9] Nine.",
    )
    assert _split_numbered(lines) is None


def test_first_marker_year_falls_back():
    # a leading year citation (4 digits) never starts a body; [1] takes over
    lines = _lines(
        "[2019] 1 MLJ 123 cited at the top.",
        "[1] Body starts here in fact.",
        "[2] Second body paragraph.",
        "[3] Third body paragraph.",
    )
    paras = _split_numbered(lines)
    assert paras is not None
    assert "[2019]" in paras[0].text  # stays in front matter
    assert paras[1].text == "Body starts here in fact."


# --- item 3: labels ----------------------------------------------------------

def test_letter_suffix_labels():
    lines = _lines(
        "[11] Eleven.",
        "[12] Twelve.",
        "[12A] Twelve A, a separate paragraph.",
        "[13] Thirteen.",
    )
    paras = _split_numbered(lines)
    assert [p.label for p in paras] == ["11", "12", "12A", "13"]
    # seq is reading order
    assert [p.para_no for p in paras] == [11, 12, 12, 13]
    assert paras[2].text == "Twelve A, a separate paragraph."
    assert collect_warnings(paras) == []  # no gap: 12A same number as 12


def test_sequential_run_no_warnings():
    lines = _lines(
        "IN THE HIGH COURT",
        "[1] First.",
        "[2] Second.",
        "[3] Third.",
        "[4] Fourth.",
    )
    paras = _split_numbered(lines)
    assert [p.para_no for p in paras] == [0, 1, 2, 3, 4]
    assert collect_warnings(paras) == []


# --- geometry fallback -------------------------------------------------------

def test_paragraph_breaks_on_double_gap():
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


# --- PDF-level tests (synthetic PDFs) ----------------------------------------

def test_numbered_judgment_pdf(numbered_pdf):
    paras = parse_pdf(str(numbered_pdf))
    assert [p.para_no for p in paras] == [0, 1, 2, 3, 4, 5]
    assert paras[0].kind == "front_matter"  # court heading before [1]
    assert all(p.kind == "body" for p in paras[1:])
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
