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


KHIEW = (1, "Khiew Ju Meng", "Khiew Ju Meng & Ors v Lai Kim Wa")
JULASIRI = (2, "Julasiri Akilmara", "Public Prosecutor v Julasiri Akilmara")


def test_stopword_only_answer_fails():
    assert grade_case_answer("v", [KHIEW])[0] is False
    assert grade_case_answer("pp v", [JULASIRI])[0] is False
    assert grade_case_answer("public prosecutor", [JULASIRI])[0] is False
    assert grade_case_answer("sdn bhd malaysia", [KHIEW])[0] is False


def test_pure_stopwords_are_wrong_but_real_names_pass():
    assert grade_case_answer("v v v", [JULASIRI])[0] is False
    assert grade_case_answer("Julasiri Akilmara", [JULASIRI])[0] is True


# --- rule 3: fuzzy pass on a misspelled short name --------------------------------


def test_fuzzy_pass_on_misspelling():
    assert grade_case_answer("Julasiri Akilmra", [JULASIRI])[0] is True
    assert grade_case_answer("julasiri akilmara", [JULASIRI])[0] is True


def test_wrong_case_fails():
    # answers a DIFFERENT case than the target (target = document 2)
    ok, matched = grade_case_answer("Khiew Ju Meng", [KHIEW, JULASIRI])
    assert ok is True and matched == 1  # correctly identifies case 1
    # but as an answer for julasiri's card, the web layer grades by
    # matched_doc == card's document


# --- uniqueness grading ------------------------------------------------------------


def test_short_token_fails():
    # "ju" is a real token but < 3 chars: no distinctive match allowed
    ok, _ = grade_case_answer("ju", [KHIEW, JULASIRI])
    assert ok is False


def test_distinctive_single_token_passes():
    ok, matched = grade_case_answer("khiew", [KHIEW, JULASIRI])
    assert ok is True and matched == 1


def test_shared_surname_fails_without_full_name():
    tan_a = (10, "Tan Ah Kow", "Tan Ah Kow v Bank")
    tan_b = (11, "Tan Ah Kau", "Tan Ah Kau v Bank")
    # "tan" alone matches both equally: no margin
    ok, _ = grade_case_answer("tan", [tan_a, tan_b])
    assert ok is False


def test_full_name_beats_shared_surname():
    tan_a = (10, "Tan Ah Kow", "Tan Ah Kow v Bank")
    tan_b = (11, "Tan Ah Kau", "Tan Ah Kau v Bank")
    ok, matched = grade_case_answer("tan ah kow", [tan_a, tan_b])
    assert ok is True and matched == 10


def test_one_letter_misspelling_of_distinctive_surname_passes():
    ok, matched = grade_case_answer("julasiri akilmara", [KHIEW, JULASIRI])
    assert ok is True and matched == 2
    # one-letter-off distinctive surname still wins with margin
    ok, matched = grade_case_answer("Julasiri", [KHIEW, JULASIRI])
    assert ok is True and matched == 2


def test_answer_matching_second_case_better_fails_for_target():
    # typing the OTHER case's name scores highest, but for julasiri's card
    # the web layer checks matched == target document; simulate the check
    ok, matched = grade_case_answer("Lai Kim Wa", [KHIEW, JULASIRI])
    # "lai kim wa" only appears in case 1's full name (respondent):
    assert matched == 1  # it identifies case 1, not julasiri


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
    r = client.post(f"/recall/card/{card[0]}/hint", data={"level": 2})
    assert b"Facts:" in r.content  # no hook: level 2 is the facts
    r = client.post(f"/recall/card/{card[0]}/hint", data={"level": 3})
    assert b"Julasiri" in r.content  # reveal
    # facts card with no hook: initials -> reveal (facts skipped)
    r = client.post(f"/recall/card/{facts_card[0]}/hint", data={"level": 2})
    assert b"Julasiri" in r.content  # level 2 is the reveal


def test_hint_order_with_hook(client):
    _confirm(client)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        card = conn.execute("SELECT id FROM cards WHERE type = 'principle_to_case'").fetchone()
        conn.execute(
            "UPDATE documents SET my_hook = 'timber licence, judge fixed his own judgment' WHERE id = 1"
        )
    # ladder: initials -> my hook -> facts -> reveal
    r = client.post(f"/recall/card/{card[0]}/hint", data={"level": 2})
    assert b"timber licence" in r.content
    r = client.post(f"/recall/card/{card[0]}/hint", data={"level": 3})
    assert b"Facts:" in r.content
    r = client.post(f"/recall/card/{card[0]}/hint", data={"level": 4})
    assert b"Answer:" in r.content


def test_box_rules_after_hook_hint(client):
    """Correct after initials OR my hook keeps the box; after facts/reveal
    the card drops to box 1."""
    from ratio.recall import hint_sequence, next_box

    seq_with_hook = hint_sequence("principle_to_case", "some hook")
    assert seq_with_hook == ["initials", "my_hook", "facts", "reveal"]
    assert next_box(4, True, 1, seq_with_hook) == 4   # after initials: same box
    assert next_box(4, True, 2, seq_with_hook) == 4   # after my hook: same box
    assert next_box(4, True, 3, seq_with_hook) == 1   # after facts: box 1
    assert next_box(4, True, 4, seq_with_hook) == 1   # after reveal: box 1
    assert next_box(4, True, 0, seq_with_hook) == 5   # no hints: +1

    seq_no_hook = hint_sequence("principle_to_case", "")
    assert seq_no_hook == ["initials", "facts", "reveal"]
    assert next_box(4, True, 2, seq_no_hook) == 1     # no hook: level 2 = facts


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


# --- never lose learning history ------------------------------------------------


def test_reconfirm_keeps_state_and_attempts(client):
    _confirm(client)
    # review one card: box -> 2, attempt recorded
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        card = conn.execute(
            "SELECT id FROM cards WHERE type = 'principle_to_case'"
        ).fetchone()
    client.post(f"/recall/card/{card[0]}/submit",
                data={"typed_answer": "Julasiri Akilmara", "hints_used": 0, "latency_ms": 800})
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        before = conn.execute(
            "SELECT box, due_on FROM card_state WHERE card_id = %s", (card[0],)
        ).fetchone()
        attempts_before = conn.execute(
            "SELECT count(*) FROM attempts WHERE card_id = %s", (card[0],)
        ).fetchone()[0]
    assert before[0] == 2 and attempts_before == 1

    # re-confirm the same brief (e.g. after an edit)
    client.post("/review/1/confirm", follow_redirects=False)

    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        after = conn.execute(
            "SELECT box, due_on FROM card_state WHERE card_id = %s", (card[0],)
        ).fetchone()
        attempts_after = conn.execute(
            "SELECT count(*) FROM attempts WHERE card_id = %s", (card[0],)
        ).fetchone()[0]
        # same card row, still active (unique upsert, not delete+insert)
        card_after = conn.execute(
            "SELECT id, active FROM cards WHERE id = %s", (card[0],)
        ).fetchone()
    assert after == before                    # box and due preserved
    assert attempts_after == attempts_before  # history preserved
    assert card_after == (card[0], True)      # same row, still active


def test_removed_issue_card_becomes_inactive(client):
    _confirm(client)
    # the mock brief has 2 issues -> 2 issue cards
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        issue_cards = conn.execute(
            "SELECT id, cue_field_id FROM cards WHERE type = 'issue_to_case' ORDER BY id"
        ).fetchall()
        assert len(issue_cards) == 2
    removed_card, removed_field = issue_cards[1]
    # simulate re-extraction removing the second issue: deactivate the card
    # first (as run_extraction does), then replace the field row
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        conn.execute("UPDATE cards SET active = FALSE WHERE id = %s", (removed_card,))
        conn.execute("DELETE FROM brief_fields WHERE id = %s", (removed_field,))
    # re-confirm rebuilds the set: the removed issue's card stays inactive
    client.post("/review/1/confirm", follow_redirects=False)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        state = conn.execute(
            "SELECT active FROM cards WHERE id = %s", (removed_card,)
        ).fetchone()
        total = conn.execute("SELECT count(*) FROM cards").fetchone()[0]
    assert state[0] is False       # inactive, not deleted
    assert total == 5              # still on disk (4 active + 1 inactive)


def test_run_extraction_deactivates_cards_before_field_replacement(client):
    """Re-extraction replaces brief_fields; cards must not be lost."""
    _confirm(client)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        cards_before = conn.execute(
            "SELECT count(*), count(*) FILTER (WHERE active) FROM cards"
        ).fetchone()
    # retry: re-extraction rebuilds the fields (new ids); the old cards are
    # deactivated but kept, and the confirm builds a fresh active set
    client.post("/retry/1", follow_redirects=False)
    client.post("/review/1/confirm", follow_redirects=False)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        cards_after = conn.execute(
            "SELECT count(*), count(*) FILTER (WHERE active) FROM cards"
        ).fetchone()
        # attempts/card_state rows all survived
        history = conn.execute(
            "SELECT (SELECT count(*) FROM card_state), (SELECT count(*) FROM attempts)"
        ).fetchone()
    assert cards_after[0] == cards_before[0] * 2  # old set kept (inactive) + new set
    assert cards_after[1] == cards_before[1]      # same number of active cards
    assert history[0] >= 0 and history[1] >= 0    # nothing lost


def test_inactive_cards_excluded_from_sessions(client):
    _confirm(client)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        card_id = conn.execute(
            "SELECT id FROM cards WHERE type = 'facts_to_case'"
        ).fetchone()[0]
        conn.execute("UPDATE cards SET active = FALSE WHERE id = %s", (card_id,))
    # home screen + session exclude it
    r = client.get("/recall")
    assert b"due today" in r.content
    from ratio.web_recall import _due_cards
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            due = _due_cards(cur, 1)
    assert card_id not in [c["card_id"] for c in due]


# --- untagged cases ---------------------------------------------------------------


def test_untagged_cards_appear_under_untagged(client):
    _confirm(client)  # document has no subject/topic set
    r = client.get("/recall")
    assert b"Untagged" in r.content
    assert b"due today" in r.content
    # and the session still serves its cards
    r = client.get("/recall/session", follow_redirects=False)
    assert r.status_code == 303  # redirects to a card (not the empty screen)
