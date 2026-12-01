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
