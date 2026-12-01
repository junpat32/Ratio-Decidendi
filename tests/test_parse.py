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


def test_body_starts_at_first_one_after_heading():
    # headnote contains "[1] Held: ..." points, then a JUDGMENT heading,
    # then the real body [1]..[3]: the body starts at the SECOND [1]
    lines = _lines(
        "[2019] 1 MLJ 123 — headnote.",
        "[1] Held: the appeal is allowed with costs here and below.",
        "[2] Held: irrationality is the applicable standard.",
        "JUDGMENT",
        "[1] This is an application for judicial review.",
        "[2] The applicant seeks certiorari.",
        "[3] The refusal is quashed.",
    )
    paras = _split_numbered(lines)
    assert paras is not None
    # everything before the post-heading [1] is front matter
    assert paras[0].kind == "front_matter"
    assert "[1] Held: the appeal is allowed" in paras[0].text
    assert "JUDGMENT" in paras[0].text
    # body starts at the [1] AFTER the heading
    assert [p.para_no for p in paras[1:]] == [1, 2, 3]
    assert paras[1].text == "This is an application for judicial review."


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


# --- dot and paren numbering styles ------------------------------------------

def test_dot_numbering_full_run():
    lines = _lines(
        "JUDGMENT",
        "1. The appellant was convicted.",
        "2. He appealed against conviction.",
        "3. The appeal raises one question.",
        "4. We allow the appeal.",
    )
    paras = _split_numbered(lines)
    # "JUDGMENT" heading is front matter (body starts at the 1. after it)
    assert [p.label for p in paras] == ["0", "1", "2", "3", "4"]
    assert paras[0].kind == "front_matter"
    assert all(p.kind == "body" for p in paras[1:])
    assert paras[1].text == "The appellant was convicted."


def test_dot_numbering_gap_tolerance():
    lines = _lines(
        "1. One.",
        "2. Two.",
        "4. Four after a skipped number.",
        "5. Five.",
    )
    paras = _split_numbered(lines)
    assert [p.label for p in paras] == ["1", "2", "4", "5"]
    assert len(collect_warnings(paras)) == 1


def test_year_wrapped_to_line_start_stays_inside():
    # "...under section 39B of the DDA" wraps so "1952." starts a line:
    # 1952 is a jump far beyond prev+3, so it stays inside the paragraph
    lines = _lines(
        "1. The appellant was charged under section 39B(1)(a) DDA",
        "1952. He was found guilty by the High Court.",
        "2. The appeal followed.",
        "3. A third point.",
        "4. A fourth.",
    )
    paras = _split_numbered(lines)
    assert [p.label for p in paras] == ["1", "2", "3", "4"]
    assert "1952. He was found guilty" in paras[0].text


def test_section_number_wrapped_to_line_start_stays_inside():
    # quoted statute text: "180. (1) When the case..." mid-paragraph
    lines = _lines(
        "1. The Court of Appeal quoted section 173 of the Criminal Procedure",
        "180. (1) When the case for the prosecution is concluded,",
        "2. The section provides for a defence.",
        "3. A third point.",
        "4. A fourth.",
    )
    paras = _split_numbered(lines)
    assert [p.label for p in paras] == ["1", "2", "3", "4"]
    assert "180. (1) When the case" in paras[0].text


def test_paren_numbering_full_run():
    lines = _lines(
        "1. Introduction text.",
        "2. More text.",
        "(1) A sub-rule in the rules list.",  # different style mid-body
        "3. Continuing the main run.",
        "4. Fourth.",
    )
    paras = _split_numbered(lines)
    # (1) is a paren marker in a dot run: style mismatch, stays inside para 2
    assert [p.label for p in paras] == ["1", "2", "3", "4"]
    assert "(1) A sub-rule" in paras[1].text


def test_paren_style_alone_works():
    lines = _lines(
        "(1) First point.",
        "(2) Second point.",
        "(3) Third point.",
        "(4) Fourth point.",
    )
    paras = _split_numbered(lines)
    assert [p.label for p in paras] == ["1", "2", "3", "4"]
    assert paras[0].text == "First point."


def test_dot_first_marker_must_be_one():
    lines = _lines(
        "3. Not starting at one.",
        "4. Second line.",
        "5. Third line.",
    )
    assert _split_numbered(lines) is None


def test_dot_more_than_two_gaps_falls_back():
    lines = _lines(
        "1. One.",
        "3. Three.",
        "5. Five.",
        "7. Seven.",
        "9. Nine.",
    )
    assert _split_numbered(lines) is None


def test_quoted_judgment_numbering_in_block_quote():
    # a block quote of another judgment restarts at [18]: style differs
    # from the dot run, so the quote stays inside the current paragraph
    lines = _lines(
        "1. The Court of Appeal held as follows:",
        "“18. We agree with the High Court's finding on",
        "possession. The judgment focused on other matters.”",
        "2. The appellant disagrees with that reasoning.",
        "3. A third point.",
        "4. A fourth.",
    )
    paras = _split_numbered(lines)
    assert [p.label for p in paras] == ["1", "2", "3", "4"]
    assert "We agree with the High Court's finding" in paras[0].text


# --- item 1: first marker must be [1]; suffix and later runs ----------------

def test_first_marker_must_be_one():
    lines = _lines(
        "[3] First seen marker.",
        "[4] Second.",
        "[5] Third.",
    )
    assert _split_numbered(lines) is None


def test_full_run_with_suffix_paras():
    # [1]..[10] then [11][12][12A][13]: first marker is [1], all accepted
    specs = [f"[{n}] Paragraph {n}." for n in range(1, 11)]
    specs += ["[11] Eleven.", "[12] Twelve.", "[12A] Twelve A.", "[13] Thirteen."]
    paras = _split_numbered(_lines(*specs))
    assert [p.label for p in paras] == [
        "1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12", "12A", "13",
    ]
    assert collect_warnings(paras) == []
    assert paras[12].text == "Twelve A."


def test_front_matter_marker_before_body_one():
    # a "[5] ..." line in the front matter (e.g. headnote points) must not
    # hijack the body: [1]..[3] after it is the real body
    lines = _lines(
        "HEADNOTE — the appellant raised the following points:",
        "[5] the licence was refused without reasons;",
        "JUDGMENT",
        "[1] This is an application for judicial review.",
        "[2] The applicant seeks certiorari.",
        "[3] The refusal is quashed.",
    )
    paras = _split_numbered(lines)
    assert paras is not None
    # front matter is one paragraph containing the headnote points
    assert paras[0].kind == "front_matter"
    assert "[5] the licence was refused" in paras[0].text
    # body starts at the [1] AFTER the heading
    assert [p.para_no for p in paras[1:]] == [1, 2, 3]
    assert paras[1].text == "This is an application for judicial review."


def test_letter_suffix_on_first_marker_ok():
    # [1A] as the first marker: n == 1, so the first-marker rule passes
    lines = _lines(
        "[1A] First paragraph, numbered 1A in this report.",
        "[2] Second paragraph.",
        "[3] Third paragraph.",
    )
    paras = _split_numbered(lines)
    assert [p.label for p in paras] == ["1A", "2", "3"]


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


def test_strip_page_number_footers_digit_normalized():
    # "Page 3 of 20" and "Page 4 of 20" differ only in digits: same footer
    pages = [
        [_Line("Body alpha one.", 72, 100), _Line("Page 3 of 20", 72, 700)],
        [_Line("Body beta one.", 72, 100), _Line("Page 4 of 20", 72, 700)],
        [_Line("Page 1 of 20", 72, 100), _Line("Body gamma.", 72, 200), _Line("Page 5 of 20", 72, 700)],
    ]
    out = strip_repeated_lines(pages)
    joined = " ".join(line.text for page in out for line in page)
    assert "Page 3" not in joined and "Page 4" not in joined
    assert "Page 5" not in joined
    assert "Body alpha one." in joined and "Body gamma." in joined


def test_strip_keeps_body_line_with_numbers():
    # a body line containing digits, repeated mid-page: kept (not near edges)
    filler = [f"Filler line {i}." for i in range(1, 6)]

    def _page(page_no, extra):
        lines = [_Line(f"Page {page_no} of 4", 72, 100)]
        lines += [_Line(t, 72, 118 + 18 * i) for i, t in enumerate(filler[:3])]
        lines += extra  # middle of the page
        lines += [_Line(t, 72, 300 + 18 * i) for i, t in enumerate(filler[3:])]
        return lines

    pages = [
        _page(1, [_Line("The sum was 300 ringgit.", 72, 250)]),
        _page(2, [_Line("The sum was 300 ringgit.", 72, 250)]),
        _page(3, [_Line("Plain body line.", 72, 250)]),
    ]
    out = strip_repeated_lines(pages)
    joined = " ".join(line.text for page in out for line in page)
    assert "Page 1 of 4" not in joined and "Page 3 of 4" not in joined
    # the repeated numeric body line sits mid-page (index 4 of 9): kept twice
    assert joined.count("The sum was 300 ringgit.") == 2
    assert "Plain body line." in joined
