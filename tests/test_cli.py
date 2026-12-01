"""End-to-end CLI tests with a fake LLM backend (no network)."""

import json

from ratio.cli import main
from tests.conftest import make_pdf, NUMBERED_P1, NUMBERED_P2


def _full_brief():
    return {
        "case_name": {"value": "A v B", "para_no": 1,
                      "quote": "This is an application for judicial review."},
        "citation": {"value": "[2023] 1 MLJ 1", "para_no": 1,
                     "quote": "This is an application for judicial review."},
        "court": {"value": "High Court", "para_no": 1,
                  "quote": "This is an application for judicial review."},
        "decision_date": {"value": "1 March 2023", "para_no": 3,
                          "quote": "The refusal was communicated by letter"},
        "judges": {"value": "CJ", "para_no": 5,
                   "quote": "I allow the application."},
        "facts": {"value": "Licence refused", "para_no": 3,
                  "quote": "The respondent refused the renewal of a licence."},
        "holding": {"value": "Allowed", "para_no": 5,
                    "quote": "I allow the application."},
        "ratio": {"value": "Irrationality", "para_no": 4,
                  "quote": "The issue is whether the refusal was irrational."},
        "issues": [{"value": "Irrational?", "para_no": 4,
                    "quote": "The issue is whether the refusal was irrational."}],
        "obiter": [{"value": "Costs", "para_no": 5,
                    "quote": "There is no order as to costs."}],
        "decision_type": "unanimous",
        "dissent_present": False,
    }


def _install_stub_llm(monkeypatch, brief, stats=None):
    from ratio import llm as llm_mod

    class _StubLLM:
        model = "stub-model"

        def extract_brief(self, paragraphs, cache_key_str=None):
            from ratio.schema import Brief
            from ratio.llm import CallStats
            s = stats or CallStats(tokens_in=100, tokens_out=50, latency_ms=1234)
            return Brief.model_validate(brief), s

    monkeypatch.setattr(llm_mod.LLMClient, "from_env", classmethod(lambda cls: _StubLLM()))
    return _StubLLM


def test_cli_full_pipeline(tmp_path, monkeypatch):
    samples = tmp_path / "samples"
    out = tmp_path / "out"
    samples.mkdir()
    make_pdf(samples / "case.pdf", [NUMBERED_P1, NUMBERED_P2])

    _install_stub_llm(monkeypatch, _full_brief())

    rc = main([str(samples), "--out", str(out)])
    assert rc == 0  # all fields verified -> gate passes

    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert report["overall_pass_rate"] == 1.0
    assert report["gate"] == "PASS (>= 50%)"
    assert report["documents"][0]["paragraph_count"] == 6
    assert report["documents"][0]["verified"] == 10
    assert report["documents"][0]["null"] == 0
    assert report["field_pass_rates"]["holding"]["pass_rate"] == 1.0
    assert report["llm_total"]["tokens_in"] == 100
    assert report["llm_total"]["latency_ms"] == 1234
    assert report["model"] == "stub-model"
    assert report["prompt_version"]  # recorded

    brief_out = json.loads((out / "case.brief.json").read_text(encoding="utf-8"))
    assert brief_out["case_name"]["value"] == "A v B"
    assert brief_out["_verify"]["holding"] == "verified"
    assert brief_out["_meta"]["pass_rate"] == 1.0

    md = (out / "case.brief.md").read_text(encoding="utf-8")
    assert md.startswith("# A v B")
    assert "[2023] 1 MLJ 1" in md
    assert "VERIFIED" in md and "CHECK SOURCE" not in md
    assert "## Holding" in md and "## Ratio" in md
    # source paragraph quoted below the field
    assert "I allow the application." in md


HEADNOTE_P1 = [
    "TAN AH KAU v PUBLIC PROSECUTOR",
    "[2019] 1 MLJ 123, High Court at Kuching,",
    "Coram: Abang Iskandar CJ",
    "Held: the appeal is allowed with costs here and below.",
    "[1] This is an application for judicial review.",
    "[2] The applicant seeks certiorari to quash a decision.",
    "[3] The respondent refused the renewal of a licence.",
    "[4] The issue is whether the refusal was irrational.",
    "[5] I allow the application. The refusal is quashed.",
]


def _headnote_brief():
    return {
        "case_name": {"value": "Tan Ah Kau v PP", "para_no": 0,
                      "quote": "TAN AH KAU v PUBLIC PROSECUTOR"},
        "citation": {"value": "[2019] 1 MLJ 123", "para_no": 0,
                     "quote": "High Court at Kuching"},
        "court": {"value": "High Court at Kuching", "para_no": 0,
                  "quote": "High Court at Kuching"},
        "decision_date": {"value": "1 March 2023", "para_no": 0,
                          "quote": "Coram: Abang Iskandar CJ"},
        "judges": {"value": "Abang Iskandar CJ", "para_no": 0,
                   "quote": "Coram: Abang Iskandar CJ"},
        # ratio quote lifted from the headnote "Held:" summary -> must FAIL
        "facts": {"value": "Licence refused", "para_no": 3,
                  "quote": "The respondent refused the renewal of a licence."},
        "holding": {"value": "Allowed", "para_no": 5,
                    "quote": "I allow the application."},
        "ratio": {"value": "Appeal allowed", "para_no": 0,
                  "quote": "the appeal is allowed with costs here and below."},
        "issues": [{"value": "Irrational?", "para_no": 4,
                    "quote": "The issue is whether the refusal was irrational."}],
        "obiter": [{"value": "Costs", "para_no": 5,
                    "quote": "I allow the application."}],
        "decision_type": "unanimous",
        "dissent_present": False,
    }


def test_cli_front_matter_rules(tmp_path, monkeypatch):
    samples = tmp_path / "samples"
    out = tmp_path / "out"
    samples.mkdir()
    make_pdf(samples / "case.pdf", [HEADNOTE_P1])

    _install_stub_llm(monkeypatch, _headnote_brief())

    rc = main([str(samples), "--out", str(out)])
    # 9 of 10 verified; the headnote-sourced ratio fails as front matter
    assert rc == 0

    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    doc = report["documents"][0]
    assert doc["verified"] + doc["verified_fuzzy"] == 9
    statuses = {r["field_name"]: r["status"] for r in doc["field_results"]}
    assert statuses["ratio"] == "unverified_front_matter"
    assert statuses["court"] == "verified"
    assert statuses["case_name"] == "verified"
    # paragraph 0 exists and is front matter
    assert doc["paragraph_count"] == 6

    md = (out / "case.brief.md").read_text(encoding="utf-8")
    assert "# Tan Ah Kau v PP" in md
    # ratio section flagged for checking
    assert "CHECK SOURCE" in md


def test_cli_gap_warning_in_report(tmp_path, monkeypatch):
    samples = tmp_path / "samples"
    out = tmp_path / "out"
    samples.mkdir()
    make_pdf(samples / "case.pdf", [
        ["[1] One.", "[2] Two.", "[4] Four after a skip.", "[5] Five."],
    ])

    _install_stub_llm(monkeypatch, _full_brief())  # quotes won't match; only warnings checked

    main([str(samples), "--out", str(out)])
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    warnings = report["documents"][0]["warnings"]
    assert len(warnings) == 1
    assert "[2]" in warnings[0] and "[4]" in warnings[0]


def test_cli_null_fields_count_as_failures(tmp_path, monkeypatch):
    samples = tmp_path / "samples"
    out = tmp_path / "out"
    samples.mkdir()
    make_pdf(samples / "case.pdf", [NUMBERED_P1, NUMBERED_P2])

    brief = _full_brief()
    brief["court"] = {"value": "High Court", "para_no": None, "quote": None}
    brief["judges"] = {"value": "CJ", "para_no": None, "quote": None}
    _install_stub_llm(monkeypatch, brief)

    rc = main([str(samples), "--out", str(out)])
    assert rc == 0  # 8/10 = 80%: still passes, but nulls are failures

    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    doc = report["documents"][0]
    assert doc["null"] == 2
    assert doc["verified"] == 8
    assert report["overall_pass_rate"] == 0.8

    md = (out / "case.brief.md").read_text(encoding="utf-8")
    assert "CHECK SOURCE" in md  # null fields flagged for her to check
    assert "paragraph [—]" in md


def test_cli_gate_fails_below_50(tmp_path, monkeypatch):
    samples = tmp_path / "samples"
    out = tmp_path / "out"
    samples.mkdir()
    make_pdf(samples / "case.pdf", [NUMBERED_P1, NUMBERED_P2])

    brief = _full_brief()
    for key in ("case_name", "citation", "court", "decision_date", "judges",
                "facts", "holding", "ratio"):
        brief[key] = {"value": "x", "para_no": 99, "quote": "totally made up text"}

    _install_stub_llm(monkeypatch, brief)

    rc = main([str(samples), "--out", str(out)])
    assert rc == 1  # below the gate

    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert report["overall_pass_rate"] == 0.2  # issues/obiter still verify
    assert report["gate"] == "FAIL (< 50%)"


def test_cli_scanned_pdf_rejected_not_fatal(tmp_path):
    samples = tmp_path / "samples"
    out = tmp_path / "out"
    samples.mkdir()
    make_pdf(samples / "scanned.pdf", [[""], [""]])
    rc = main([str(samples), "--out", str(out), "--dry-run"])
    assert rc == 0  # dry run never fails the gate
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert report["documents"][0]["file"] == "scanned.pdf"
