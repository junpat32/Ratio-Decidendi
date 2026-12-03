"""PHASE A tests: confidence + calibration."""

import os

import psycopg
import pytest
from fastapi.testclient import TestClient

os.environ["DATABASE_URL"] = "postgresql://ratio:ratio@localhost:5432/ratio_test"
os.environ["SESSION_SECRET"] = "test-secret"

from tests.test_web import _login, _make_user, _upload  # noqa: E402


@pytest.fixture()
def client(monkeypatch):
    from ratio.db import apply_migrations
    from ratio import web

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


# --- scheduling rules ------------------------------------------------------------


def test_lucky_guess_rule_no_promotion():
    from ratio.recall import next_box

    # correct + guess: no promotion even with no hints
    assert next_box(3, True, 0, None, "guess") == 3
    # correct + unsure / sure: normal promotion
    assert next_box(3, True, 0, None, "unsure") == 4
    assert next_box(3, True, 0, None, "sure") == 4
    # correct + guess after soft hint: still same box
    seq = ["initials", "facts", "reveal"]
    assert next_box(3, True, 1, seq, "guess") == 3
    # no confidence given: legacy behaviour
    assert next_box(3, True, 0, None, None) == 4


def test_overconfident_flag():
    from ratio.recall import is_overconfident

    assert is_overconfident(False, "sure") is True    # wrong + sure
    assert is_overconfident(True, "sure") is False    # right + sure
    assert is_overconfident(False, "unsure") is False
    assert is_overconfident(False, "guess") is False
    assert is_overconfident(False, None) is False


# --- end to end ------------------------------------------------------------------


def test_confidence_stored_on_attempt(client):
    _confirmed(client)
    card = _card_id()
    client.post(f"/recall/card/{card}/submit",
                data={"typed_answer": "Julasiri Akilmara", "hints_used": 0,
                      "latency_ms": 100, "confidence": "sure"})
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        row = conn.execute(
            "SELECT confidence, overconfident, correct FROM attempts WHERE card_id = %s",
            (card,),
        ).fetchone()
    assert row[0] == "sure"
    assert row[1] is False  # right + sure: not overconfident
    assert row[2] is True


def test_sure_and_wrong_flags_overconfident_and_resets_box(client):
    _confirmed(client)
    card = _card_id()
    # first a correct answer to lift the box
    client.post(f"/recall/card/{card}/submit",
                data={"typed_answer": "Julasiri Akilmara", "hints_used": 0,
                      "latency_ms": 100, "confidence": "sure"})
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        box_before = conn.execute(
            "SELECT box FROM card_state WHERE card_id = %s", (card,)
        ).fetchone()[0]
    assert box_before == 2
    # then wrong + sure
    client.post(f"/recall/card/{card}/submit",
                data={"typed_answer": "totally wrong case", "hints_used": 0,
                      "latency_ms": 100, "confidence": "sure"})
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        row = conn.execute(
            "SELECT confidence, overconfident, correct FROM attempts "
            "WHERE card_id = %s ORDER BY id DESC LIMIT 1", (card,),
        ).fetchone()
        box = conn.execute(
            "SELECT box FROM card_state WHERE card_id = %s", (card,)
        ).fetchone()[0]
    assert row[0] == "sure"
    assert row[1] is True   # wrong + sure: overconfident
    assert row[2] is False
    assert box == 1         # wrong resets the box


def test_lucky_guess_keeps_box(client):
    _confirmed(client)
    card = _card_id()
    # correct + guess on a fresh (box 1) card: stays box 1, no promotion
    client.post(f"/recall/card/{card}/submit",
                data={"typed_answer": "Julasiri Akilmara", "hints_used": 0,
                      "latency_ms": 100, "confidence": "guess"})
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        box = conn.execute(
            "SELECT box FROM card_state WHERE card_id = %s", (card,)
        ).fetchone()[0]
        conf = conn.execute(
            "SELECT confidence FROM attempts WHERE card_id = %s", (card,)
        ).fetchone()[0]
    assert box == 1   # would have been 2 without the guess rule
    assert conf == "guess"


def test_invalid_confidence_ignored(client):
    _confirmed(client)
    card = _card_id()
    client.post(f"/recall/card/{card}/submit",
                data={"typed_answer": "Julasiri Akilmara", "hints_used": 0,
                      "latency_ms": 100, "confidence": "hacker-value"})
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        row = conn.execute(
            "SELECT confidence FROM attempts WHERE card_id = %s", (card,)
        ).fetchone()
    assert row[0] is None  # rejected, not stored


# --- calibration -----------------------------------------------------------------


def test_calibration_numbers(client):
    _confirmed(client)
    card = _card_id()
    answers = [
        ("Julasiri Akilmara", "guess"),     # right
        ("nonsense", "guess"),              # wrong
        ("Julasiri Akilmara", "unsure"),    # right
        ("Julasiri Akilmra", "unsure"),     # right (fuzzy)
        ("nonsense", "sure"),               # wrong  -> overconfident
    ]
    for typed, conf in answers:
        client.post(f"/recall/card/{card}/submit",
                    data={"typed_answer": typed, "hints_used": 0,
                          "latency_ms": 100, "confidence": conf})

    from ratio.metrics import calibration, sure_wrong_cards
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            calib = {c["confidence"]: c for c in calibration(cur, 1)}
            wrong_list = sure_wrong_cards(cur, 1)

    assert calib["guess"]["total"] == 2
    assert calib["guess"]["correct"] == 1
    assert calib["guess"]["rate"] == 0.5
    assert calib["unsure"]["total"] == 2
    assert calib["unsure"]["correct"] == 2
    assert calib["unsure"]["rate"] == 1.0
    assert calib["sure"]["total"] == 1
    assert calib["sure"]["correct"] == 0
    # the sure+wrong card is listed for review
    assert len(wrong_list) == 1
    assert wrong_list[0]["card_id"] == card


def test_calibration_on_progress_page(client):
    _confirmed(client)
    card = _card_id()
    client.post(f"/recall/card/{card}/submit",
                data={"typed_answer": "Julasiri Akilmara", "hints_used": 0,
                      "latency_ms": 100, "confidence": "sure"})
    r = client.get("/recall/progress")
    assert r.status_code == 200
    assert b"Calibration" in r.content
    assert b"Actually right" in r.content
    assert b"Sure" in r.content
    assert b"100%" in r.content


def test_self_grade_confidence_stored(client):
    _confirmed(client)
    card = _card_id("case_to_principle")
    client.post(f"/recall/card/{card}/self-grade",
                data={"got_it": "true", "hints_used": 0, "confidence": "unsure"},
                follow_redirects=False)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        row = conn.execute(
            "SELECT confidence, correct FROM attempts WHERE card_id = %s", (card,)
        ).fetchone()
    assert row == ("unsure", True)
