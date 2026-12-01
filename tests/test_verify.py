"""Verify tests: all statuses from the spec, including null fields."""

from ratio.parse import Paragraph
from ratio.schema import Brief, Field
from ratio.verify import normalize, verify_brief, verify_field


def _paras():
    return [
        Paragraph(0, "Tan Ah Kau v Public Prosecutor [2019] 1 MLJ 123 High Court at Kuching",
                  "judgment", label="0", kind="front_matter"),
        Paragraph(45, "I would allow the appeal on the ground that\n"
                      "the decision below was irrational.", "judgment", label="45"),
        Paragraph(38, "The test is whether the decision was one which no\n"
                      "rea-\nsonable authority could have reached.", "judgment", label="38"),
        Paragraph(52, "Costs are discretionary and follow the event.", "judgment", label="52"),
    ]


def test_exact_match_verified():
    f = Field(value="Appeal allowed", para_no=45,
              quote="I would allow the appeal on the ground that")
    r = verify_field(f, "holding", {p.para_no: p for p in _paras()})
    assert r.status == "verified"
    assert r.fuzzy_score is None


def test_fuzzy_match_tolerates_minor_noise():
    # the model's quote has one small deviation the normalizer can't fix
    f = Field(value="Irrationality test", para_no=38,
              quote="no reasonably authority could have reached")
    r = verify_field(f, "ratio", {p.para_no: p for p in _paras()})
    assert r.status == "verified (fuzzy)"
    assert r.fuzzy_score >= 90


def test_exact_match_when_hyphenation_rejoined():
    # normalize() rejoins "rea-\nsonable" into "reasonable": exact match
    f = Field(value="Test", para_no=38,
              quote="no reasonable authority could have reached")
    paras = {p.para_no: p for p in _paras()}
    assert "rea-\nsonable" in paras[38].text  # fixture still has the hyphenated break
    r = verify_field(f, "ratio", paras)
    assert r.status == "verified"


def test_quote_not_in_paragraph():
    f = Field(value="Costs", para_no=52, quote="costs are always payable immediately")
    r = verify_field(f, "obiter_1", {p.para_no: p for p in _paras()})
    assert r.status == "unverified: quote not in paragraph"
    assert r.fuzzy_score < 90


def test_paragraph_not_found():
    f = Field(value="Issue 2", para_no=120, quote="anything")
    r = verify_field(f, "issue_2", {p.para_no: p for p in _paras()})
    assert r.status == "unverified: paragraph not found"


def test_null_quote_is_null_status():
    f = Field(value="Unknown court", para_no=None, quote=None)
    r = verify_field(f, "court", {p.para_no: p for p in _paras()})
    assert r.status == "null"
    assert r.para_no is None


def test_bibliographic_field_from_front_matter_verifies():
    # court name quoted from the headnote/case heading: legitimate
    f = Field(value="High Court at Kuching", para_no=0,
              quote="High Court at Kuching")
    r = verify_field(f, "court", {p.para_no: p for p in _paras()})
    assert r.status == "verified"


def test_substantive_field_from_front_matter_fails():
    # a ratio whose quote comes from the headnote "Held:" summary must fail
    f = Field(value="Appeal allowed", para_no=0,
              quote="High Court at Kuching")
    r = verify_field(f, "ratio", {p.para_no: p for p in _paras()})
    assert r.status == "unverified_front_matter"


def test_empty_quote_is_null_status():
    f = Field(value="Unknown court", para_no=0, quote="")
    r = verify_field(f, "court", {p.para_no: p for p in _paras()})
    assert r.status == "null"


def test_normalize_handles_quotes_and_hyphenation():
    assert normalize("“Hello”  World ") == '"hello" world'
    assert normalize("rea-\nsonable") == "reasonable"
    assert normalize("rea- \n sonable") == "reasonable"
    assert normalize("A  B\tC") == "a b c"


def test_verify_brief_covers_all_fields():
    brief = Brief(
        case_name=Field(value="A v B", para_no=45, quote="I would allow the appeal"),
        citation=Field(value="[2023] 1 MLJ 1", para_no=45, quote="I would allow the appeal"),
        court=Field(value="High Court", para_no=45, quote="I would allow the appeal"),
        decision_date=Field(value="1 March 2023", para_no=38, quote="no reasonable authority"),
        judges=Field(value="Abang Iskandar CJ", para_no=52, quote="Costs are discretionary"),
        facts=Field(value="Timber licence refused", para_no=45, quote="I would allow the appeal"),
        holding=Field(value="Appeal allowed", para_no=45, quote="I would allow the appeal"),
        ratio=Field(value="Irrationality test", para_no=38, quote="no reasonable authority"),
        issues=[Field(value="Was refusal irrational?", para_no=45, quote="I would allow the appeal")],
        obiter=[Field(value="Costs", para_no=52, quote="Costs are discretionary and follow")],
    )
    results = verify_brief(brief, _paras())
    names = [r.field_name for r in results]
    assert names == [
        "case_name", "citation", "court", "decision_date", "judges",
        "facts", "holding", "ratio", "issue_1", "obiter_1",
    ]
    assert all(r.status == "verified" for r in results)
