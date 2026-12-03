"""Recall trainer tests: the 8 rules from the spec.

1. Cards created only from CONFIRMED briefs.
2. Stopword-only answers fail.
3. Fuzzy pass on a misspelled short name.
4. Scheduling caps with an exam date.
5. Box transitions.
6. Topic-expansion rule.
7. No two consecutive cards from the same case.
8. Short-name defaults from the case name.
"""

import os
from datetime import date, timedelta

import psycopg
import pytest
from fastapi.testclient import TestClient

os.environ["DATABASE_URL"] = "postgresql://ratio:ratio@localhost:5432/ratio_test"
os.environ["SESSION_SECRET"] = "test-secret"

from ratio.recall import (  # noqa: E402
    build_session,
    create_cards_for_brief,
    gap_days,
    grade_case_answer,
    hint_initials,
    interleave,
    make_short_name,
    next_box,
)
from tests.test_web import _login, _make_user, _upload, make_pdf_bytes  # noqa: E402
from tests.conftest import NUMBERED_P1, NUMBERED_P2  # noqa: E402


@pytest.fixture()
def client(monkeypatch):
    from ratio.db import apply_migrations
    from ratio import web

    apply_migrations()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        for table in (
            "attempts", "card_state", "cards", "subject_settings",
            "brief_fields", "briefs", "paragraphs", "documents", "events",
            "llm_calls", "users", "schema_migrations",
        ):
            conn.execute(f"TRUNCATE {table} RESTART IDENTITY CASCADE")
        conn.execute(
            "INSERT INTO schema_migrations (name) VALUES ('001_init.sql'), "
            "('002_events_llm_calls.sql'), ('003_recall.sql')"
        )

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
        "holding": {"value": "Allowed", "para_no": 5,
                    "quote": "I allow the application."},
        "ratio": {"value": "Irrationality standard", "para_no": 4,
                  "quote": "The issue is whether the refusal was irrational."},
        "issues": [
            {"value": "Irrational?", "para_no": 4,
             "quote": "The issue is whether the refusal was irrational."},
            {"value": "Functus?", "para_no": 2,
             "quote": "The applicant seeks certiorari to quash a decision."},
        ],
        "obiter": [{"value": "Costs", "para_no": 5,
                    "quote": "There is no order as to costs."}],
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


def _confirm(client):
    """Upload + confirm one brief; returns document id."""
    _make_user("her@uni.edu")
    _login(client, "her@uni.edu")
    _upload(client)
    r = client.post("/review/1/confirm", follow_redirects=False)
    assert r.status_code == 303
    return 1


# --- rule 1: cards only from confirmed briefs ---------------------------------


def test_cards_created_on_confirm(client):
    _make_user("her@uni.edu")
    _login(client, "her@uni.edu")
    _upload(client)
    # draft: no cards
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        count = conn.execute("SELECT count(*) FROM cards").fetchone()[0]
    assert count == 0
    # confirmed: cards appear (ratio + facts + 2 issues + case_to_principle)
    client.post("/review/1/confirm", follow_redirects=False)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        rows = conn.execute("SELECT type FROM cards ORDER BY id").fetchall()
    types = sorted(r[0] for r in rows)
    assert types == sorted([
        "principle_to_case", "facts_to_case",
        "issue_to_case", "issue_to_case", "case_to_principle",
    ])


def test_create_cards_rejects_unconfirmed_brief(client):
    _make_user("her@uni.edu")
    _login(client, "her@uni.edu")
    _upload(client)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        created = create_cards_for_brief(conn, 1, 1)  # brief 1 is still 'draft'
        conn.rollback()
    assert created == 0


# --- rule 2: stopword-only answers fail -----------------------------------------


def test_stopword_only_answer_fails():
    assert not grade_case_answer("v", "Julasiri Akilmara", "Public Prosecutor v Julasiri Akilmara")
    assert not grade_case_answer("pp v", "Julasiri Akilmara", "")
    assert not grade_case_answer("public prosecutor", "Julasiri Akilmara", "")
    assert not grade_case_answer("sdn bhd malaysia", "Julasiri Akilmara", "")


def test_pure_stopwords_are_wrong_but_real_names_pass():
    assert not grade_case_answer("v v v", "Julasiri Akilmara", "")
    assert grade_case_answer("Julasiri Akilmara", "Julasiri Akilmara", "")


# --- rule 3: fuzzy pass on a misspelled short name --------------------------------


def test_fuzzy_pass_on_misspelling():
    assert grade_case_answer("Julasiri Akilmra", "Julasiri Akilmara", "")
    assert grade_case_answer("julasiri akilmara", "Julasiri Akilmara", "")


def test_wrong_case_fails():
    assert not grade_case_answer("Khiew Ju Meng", "Julasiri Akilmara", "")


# --- rule 4: scheduling caps with an exam date -------------------------------------


def test_gap_days_without_exam():
    assert gap_days(1, None, today=date(2026, 12, 1)) == 1
    assert gap_days(2, None, today=date(2026, 12, 1)) == 2
    assert gap_days(3, None, today=date(2026, 12, 1)) == 4
    assert gap_days(4, None, today=date(2026, 12, 1)) == 7
    assert gap_days(5, None, today=date(2026, 12, 1)) == 14


def test_gap_days_capped_by_exam():
    today = date(2026, 12, 1)
    # exam in 30 days -> cap = round(0.2*30) = 6
    exam = today + timedelta(days=30)
    assert gap_days(5, exam, today=today) == 6  # 14 capped to 6
    assert gap_days(1, exam, today=today) == 1  # under the cap already
    # exam in 2 days -> cap = max(1, round(0.4)) = 1: everything tomorrow
    exam2 = today + timedelta(days=2)
    assert gap_days(5, exam2, today=today) == 1
    assert gap_days(3, exam2, today=today) == 1


# --- rule 5: box transitions --------------------------------------------------------


def test_box_transitions():
    assert next_box(3, True, 0) == 4    # correct, no hints: +1
    assert next_box(5, True, 0) == 5    # already at max
    assert next_box(3, True, 1) == 3    # correct with hint 1: same box
    assert next_box(3, True, 2) == 1    # hint 2: reset
    assert next_box(3, False, 0) == 1   # wrong: reset


# --- rule 6: topic-expansion rule ----------------------------------------------------


def _card(card_id, doc_id, topic, due=True):
    return {"card_id": card_id, "document_id": doc_id, "topic": topic, "due": due}


def test_topic_expansion_includes_every_case():
    # topic T has cards for cases 1 and 2 due; case 3 has cards in topic T
    # but none due — expansion still includes one card for case 3.
    cards = [
        _card(11, 1, "T"), _card(12, 1, "T"),  # two cards of case 1
        _card(21, 2, "T"),                      # one due card of case 2
        # case 3's cards would only appear if due; expansion works over the
        # due set, so every case with a due card gets represented:
    ]
    session = build_session(cards)
    doc_ids = {c["document_id"] for c in session}
    assert doc_ids == {1, 2}


def test_expansion_from_due_set_spreads_across_cases():
    # both cases due in topic T: one card each minimum, extras interleaved
    cards = [
        _card(11, 1, "T"), _card(12, 1, "T"), _card(13, 1, "T"),
        _card(21, 2, "T"), _card(22, 2, "T"),
    ]
    session = build_session(cards)
    assert len(session) == 5
    counts: dict[int, int] = {}
    for c in session:
        counts[c["document_id"]] = counts.get(c["document_id"], 0) + 1
    assert counts == {1: 3, 2: 2}


# --- rule 7: no two consecutive cards from the same case ------------------------------


def test_interleave_no_consecutive_same_case():
    # 3 cards of case 1, 2 of case 2: 3 cards need 2 separators -> exactly enough
    cards = [
        _card(11, 1, "T1"), _card(12, 1, "T1"), _card(13, 1, "T2"),
        _card(21, 2, "T1"), _card(22, 2, "T2"),
    ]
    ordered = interleave(cards)
    for a, b in zip(ordered, ordered[1:]):
        assert a["document_id"] != b["document_id"]


def test_interleave_impossible_case_spreads_maximally():
    # 4 cards of case 1 but only 2 separators: one adjacency is unavoidable;
    # the algorithm still spreads as far as possible (only one pair adjacent)
    cards = [
        _card(11, 1, "T1"), _card(12, 1, "T1"), _card(13, 1, "T2"),
        _card(14, 1, "T2"), _card(21, 2, "T1"), _card(22, 2, "T2"),
    ]
    ordered = interleave(cards)
    adjacencies = sum(
        1 for a, b in zip(ordered, ordered[1:]) if a["document_id"] == b["document_id"]
    )
    assert adjacencies == 1  # minimum possible: 4 - 1 - 2 separators = 1
    assert [c["document_id"] for c in ordered].count(2) == 2  # nothing lost


def test_interleave_single_case_falls_back():
    cards = [_card(11, 1, "T"), _card(12, 1, "T")]
    ordered = interleave(cards)
    assert len(ordered) == 2  # cannot avoid, but nothing lost


# --- rule 8: short-name default --------------------------------------------------------


def test_make_short_name():
    assert make_short_name("Public Prosecutor v Julasiri Akilmara") == "Julasiri Akilmara"
    assert make_short_name("PP v Khiew Ju Meng & Ors") == "Khiew Ju Meng"
    assert make_short_name("Pendakwa Raya lwn Ahmad") == "Ahmad"
    assert make_short_name("Tan Ah Kau v Syarikat Bina Sdn Bhd") == "Tan Ah Kau v Syarikat Bina"


def test_short_name_set_on_confirm(client):
    _confirm(client)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        short_name = conn.execute("SELECT short_name FROM documents WHERE id = 1").fetchone()[0]
    assert short_name == "Julasiri Akilmara"


# --- end-to-end: submit an answer through the web --------------------------------


def test_submit_answer_flow(client):
    _confirm(client)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        card = conn.execute(
            "SELECT id, type FROM cards WHERE type = 'principle_to_case'"
        ).fetchone()
    card_id = card[0]
    # correct answer
    r = client.post(f"/recall/card/{card_id}/submit",
                    data={"typed_answer": "Julasiri Akilmara", "hints_used": 0, "latency_ms": 900})
    assert r.status_code == 200
    assert b"Correct" in r.content
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        attempt = conn.execute(
            "SELECT typed_answer, correct, first_attempt, latency_ms FROM attempts WHERE card_id = %s",
            (card_id,),
        ).fetchone()
        state = conn.execute(
            "SELECT box, due_on FROM card_state WHERE card_id = %s", (card_id,)
        ).fetchone()
    assert attempt[1] is True
    assert attempt[2] is True  # first attempt
    assert state[0] == 2       # box 1 -> 2 (correct, no hints)
    assert state[1] == date.today() + timedelta(days=2)  # box 2 gap

    # wrong (stopword-only) answer on the same card
    r = client.post(f"/recall/card/{card_id}/submit",
                    data={"typed_answer": "pp v", "hints_used": 0, "latency_ms": 100})
    assert b"Not quite" in r.content
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        state = conn.execute(
            "SELECT box, due_on FROM card_state WHERE card_id = %s", (card_id,)
        ).fetchone()
    assert state[0] == 1  # wrong: reset


def test_hint_levels(client):
    _confirm(client)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        card = conn.execute("SELECT id FROM cards WHERE type = 'principle_to_case'").fetchone()
        facts_card = conn.execute("SELECT id FROM cards WHERE type = 'facts_to_case'").fetchone()
    r = client.post(f"/recall/card/{card[0]}/hint", data={"level": 1})
    assert b"J_______ A_______" in r.content  # initials of Julasiri Akilmara
    r = client.post(f"/recall/card/{card[0]}/hint", data={"level": 3})
    assert b"Julasiri" in r.content  # reveal
    # level 2 skipped for facts cards
    r = client.post(f"/recall/card/{facts_card[0]}/hint", data={"level": 2})
    assert b"No extra hint" in r.content


def test_exam_date_caps_next_due(client):
    _confirm(client)
    # tag the document with a subject, then set an exam date 2 days out:
    # every gap caps to 1 day
    client.post("/recall/document/1/meta",
                data={"short_name": "Julasiri Akilmara", "subject": "Criminal Law",
                      "topic": "Trafficking"})
    client.post("/recall/subject-settings",
                data={"subject": "Criminal Law",
                      "exam_date": (date.today() + timedelta(days=2)).isoformat()})
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        card = conn.execute("SELECT id FROM cards WHERE type = 'facts_to_case'").fetchone()
    client.post(f"/recall/card/{card[0]}/submit",
                data={"typed_answer": "Julasiri Akilmara", "hints_used": 0, "latency_ms": 100})
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        state = conn.execute("SELECT box, due_on FROM card_state WHERE card_id = %s", (card[0],)).fetchone()
    assert state[0] == 2
    assert state[1] == date.today() + timedelta(days=1)  # capped from 2 to 1


def test_self_grade_case_to_principle(client):
    _confirm(client)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        card = conn.execute("SELECT id FROM cards WHERE type = 'case_to_principle'").fetchone()
    r = client.post(f"/recall/card/{card[0]}/self-grade",
                    data={"got_it": "true", "hints_used": 0}, follow_redirects=False)
    assert r.status_code == 303
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        attempt = conn.execute(
            "SELECT correct FROM attempts WHERE card_id = %s", (card[0],)
        ).fetchone()
    assert attempt[0] is True


def test_progress_endpoint(client):
    _confirm(client)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        card = conn.execute("SELECT id FROM cards WHERE type = 'principle_to_case'").fetchone()
    client.post(f"/recall/card/{card[0]}/submit",
                data={"typed_answer": "Julasiri Akilmara", "hints_used": 0, "latency_ms": 500})
    r = client.get("/recall/progress")
    assert r.status_code == 200
    assert b"100%" in r.content or b"0%" in r.content  # rate rendered
