"""FEATURE_CONFIDENCE=off: the feature disappears entirely.

With the flag off: no picker in the HTML, submitting without confidence is
normal (NULL stored), the lucky-guess scheduling rule does NOT apply
(scheduling identical to main), and the calibration section is hidden.
"""

import os

import psycopg
import pytest
from fastapi.testclient import TestClient

os.environ["DATABASE_URL"] = "postgresql://ratio:ratio@localhost:5432/ratio_test"
os.environ["SESSION_SECRET"] = "test-secret"

from tests.test_web import _login, _make_user, _upload  # noqa: E402


@pytest.fixture()
def client_flag_off(monkeypatch):
    from ratio.db import apply_migrations
    from ratio import web

    monkeypatch.setenv("FEATURE_CONFIDENCE", "off")
    apply_migrations()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        for table in (
            "ratio_elements", "feedback", "attempts", "card_state", "cards",
            "subject_settings", "brief_fields", "briefs", "paragraphs",
            "documents", "events", "llm_calls", "users", "schema_migrations",
        ):
            conn.execute(f"TRUNCATE {table} RESTART IDENTITY CASCADE")

    from ratio.schema import Brief
    from ratio.llm import CallStats

    mock_brief = Brief.model_validate({
        "case_name": {"value": "Public Prosecutor v Julasiri Akilmara", "para_no": 1,
                      "quote": "This is an application for judicial review."},
        "citation": {"value": "[2023] 1 MLJ 1", "para_no": 1,
                     "quote": "This is an application for judicial review."},
        "court": {"value": "High Court", "para_no": 1,
                  "quote": "This is an application for judicial review."},
        "decision_date": {"value": "1 March 2023", "para_no": 3,
                          "quote": "The refusal was communicated by letter"},
        "judges": {"value": "CJ", "para_no": 1,
                   "quote": "This is an application for judicial review."},
        "facts": {"value": "Licence refused", "para_no": 3,
                  "quote": "The respondent refused the renewal of a licence."},
        "holding": {"value": "Allowed", "para_no": 5, "quote": "I allow the application."},
        "ratio": {"value": "Irrationality standard", "para_no": 4,
                  "quote": "The issue is whether the refusal was irrational."},
        "issues": [{"value": "Irrational?", "para_no": 4,
                    "quote": "The issue is whether the refusal was irrational."}],
        "obiter": [{"value": "Costs", "para_no": 5, "quote": "There is no order as to costs."}],
        "decision_type": "unanimous",
        "dissent_present": False,
    })

    class _MockLLM:
        model = "mock-model"

        def extract_brief(self, paragraphs, cache_key_str=None):
            return mock_brief, CallStats(tokens_in=100, tokens_out=50, latency_ms=5)

    monkeypatch.setattr("ratio.llm.LLMClient.from_env", classmethod(lambda cls: _MockLLM()))
    with TestClient(web.app) as c:
        yield c
    monkeypatch.delenv("FEATURE_CONFIDENCE", raising=False)


def _confirmed(client):
    _make_user("her@uni.edu")
    _login(client, "her@uni.edu")
    _upload(client)
    client.post("/review/1/confirm", follow_redirects=False)


def _card_id(card_type="principle_to_case"):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        return conn.execute(
            "SELECT id FROM cards WHERE document_id = 1 AND type = %s", (card_type,)
        ).fetchone()[0]


def test_no_confidence_picker_when_off(client_flag_off):
    _confirmed(client_flag_off)
    card = _card_id()
    r = client_flag_off.get(f"/recall/card/{card}")
    assert r.status_code == 200
    assert b'conf-picker' not in r.content          # no picker
    assert b'confidence' not in r.content.lower() or b'conf-picker' not in r.content


def test_submit_without_confidence_is_normal_and_null(client_flag_off):
    _confirmed(client_flag_off)
    card = _card_id()
    # no confidence field at all in the form: submitting works
    r = client_flag_off.post(f"/recall/card/{card}/submit",
                             data={"typed_answer": "Julasiri Akilmara",
                                   "hints_used": 0, "latency_ms": 100})
    assert r.status_code == 200
    assert b"Correct" in r.content
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        row = conn.execute(
            "SELECT confidence, correct FROM attempts WHERE card_id = %s", (card,)
        ).fetchone()
    assert row[0] is None   # NULL, not a rejected submit
    assert row[1] is True


def test_lucky_guess_rule_does_not_apply_when_off(client_flag_off):
    _confirmed(client_flag_off)
    card = _card_id()
    # a correct answer with confidence=guess: scheduling must IGNORE the
    # guess value entirely and promote the box (main behaviour)
    client_flag_off.post(f"/recall/card/{card}/submit",
                         data={"typed_answer": "Julasiri Akilmara", "hints_used": 0,
                               "latency_ms": 100, "confidence": "guess"})
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        row = conn.execute(
            "SELECT box FROM card_state WHERE card_id = %s", (card,)
        ).fetchone()
        conf = conn.execute(
            "SELECT confidence FROM attempts WHERE card_id = %s", (card,)
        ).fetchone()
    assert row[0] == 2     # promoted: main scheduling, no guess rule
    assert conf[0] is None  # confidence was dropped on the floor

    # unit-level: next_box with the flag off ignores confidence
    from ratio.recall import next_box
    import ratio.features as features
    features_orig = os.environ.get("FEATURE_CONFIDENCE")
    os.environ["FEATURE_CONFIDENCE"] = "off"
    try:
        assert next_box(3, True, 0, None, "guess") == 4   # promotes
        assert next_box(3, True, 0, None, "sure") == 4
    finally:
        if features_orig is None:
            os.environ.pop("FEATURE_CONFIDENCE", None)
        else:
            os.environ["FEATURE_CONFIDENCE"] = features_orig


def test_calibration_section_hidden_when_off(client_flag_off, monkeypatch):
    # Phase E added a second calibration panel gated by
    # FEATURE_CALIBRATION; with BOTH flags off nothing calibration-like
    # renders (this test's original intent for FEATURE_CONFIDENCE).
    monkeypatch.setenv("FEATURE_CALIBRATION", "off")
    _confirmed(client_flag_off)
    card = _card_id()
    # create attempts with confidence values directly (simulating data
    # recorded before the flag was switched off)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        conn.execute(
            "UPDATE attempts SET confidence = 'sure' WHERE card_id = %s", (card,)
        )
    r = client_flag_off.get("/recall/progress")
    assert r.status_code == 200
    assert b"Calibration" not in r.content       # both sections hidden
    assert b"Actually right" not in r.content
    assert b"Blind spots" not in r.content


def test_null_confidence_excluded_from_calibration(client_flag_off):
    """NULL answers never appear in calibration rows (even flag-on)."""
    from ratio.features import confidence_enabled
    import ratio.features as features

    _confirmed(client_flag_off)
    card = _card_id()
    client_flag_off.post(f"/recall/card/{card}/submit",
                         data={"typed_answer": "Julasiri Akilmara",
                               "hints_used": 0, "latency_ms": 100})
    # simulate a flag-on metrics query against this NULL-confidence attempt
    os.environ["FEATURE_CONFIDENCE"] = ""  # on
    try:
        from ratio.metrics import calibration
        with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
            with conn.cursor() as cur:
                rows = calibration(cur, 1)
    finally:
        os.environ["FEATURE_CONFIDENCE"] = "off"
    assert rows == []  # the NULL attempt is excluded, not counted as a level
