"""End-to-end CLI test with a fake LLM backend (no network)."""

import json

from ratio.cli import main
from tests.conftest import make_pdf, NUMBERED_P1, NUMBERED_P2
from tests.test_llm import _FakeClient, GOOD_BRIEF


def test_cli_full_pipeline(tmp_path, monkeypatch):
    samples = tmp_path / "samples"
    out = tmp_path / "out"
    samples.mkdir()
    make_pdf(samples / "case.pdf", [NUMBERED_P1, NUMBERED_P2])

    # Brief whose quotes exist in paragraphs [1] and [4] of the fixture
    brief = {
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

    from ratio import llm as llm_mod

    class _StubLLM:
        def extract_brief(self, paragraphs):
            from ratio.schema import Brief
            return Brief.model_validate(brief)

    monkeypatch.setattr(llm_mod.LLMClient, "from_env", classmethod(lambda cls: _StubLLM()))

    rc = main([str(samples), "--out", str(out)])
    assert rc == 0  # all fields verified -> gate passes

    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert report["overall_pass_rate"] == 1.0
    assert report["gate"] == "PASS (>= 50%)"
    assert report["documents"][0]["paragraph_count"] == 6

    brief_out = json.loads((out / "case.brief.json").read_text(encoding="utf-8"))
    assert brief_out["case_name"]["value"] == "A v B"
    assert brief_out["_verify"]["holding"] == "verified"
    assert brief_out["_meta"]["pass_rate"] == 1.0


def test_cli_gate_fails_below_50(tmp_path, monkeypatch):
    samples = tmp_path / "samples"
    out = tmp_path / "out"
    samples.mkdir()
    make_pdf(samples / "case.pdf", [NUMBERED_P1, NUMBERED_P2])

    brief = json.loads(json.dumps(GOOD_BRIEF))
    # every quote is invented -> nothing verifies
    for key in ("case_name", "citation", "court", "decision_date", "judges",
                "facts", "holding", "ratio"):
        brief[key] = {"value": "x", "para_no": 99, "quote": "totally made up text"}

    from ratio import llm as llm_mod

    class _StubLLM:
        def extract_brief(self, paragraphs):
            from ratio.schema import Brief
            return Brief.model_validate(brief)

    monkeypatch.setattr(llm_mod.LLMClient, "from_env", classmethod(lambda cls: _StubLLM()))

    rc = main([str(samples), "--out", str(out)])
    assert rc == 1  # below the gate

    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert report["overall_pass_rate"] == 0.0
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
