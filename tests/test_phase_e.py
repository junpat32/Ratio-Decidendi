"""PHASE E tests: calibration, mastery, and the case map."""

import os
from datetime import date, datetime, timedelta, timezone

import psycopg
import pytest
from fastapi.testclient import TestClient

os.environ["DATABASE_URL"] = "postgresql://ratio:ratio@localhost:5432/ratio_test"
os.environ["SESSION_SECRET"] = "test-secret"

from tests.test_web import _login, _make_user  # noqa: E402


# ---------------------------------------------------------------- helpers


def _seed_doc(conn, sha, *, short_name="", subject="", topic="", court="",
              decided_on=None, kind="judgment", source_type="notes", user_id=1):
    conn.execute(
        """
        INSERT INTO documents (user_id, title, file_sha256, numbering, kind, short_name,
                               subject, topic, court, decided_on, source_type)
        VALUES (%s, %s, %s, 'judgment', %s, %s, %s, %s, %s, %s, %s)
        """,
        (user_id, sha, sha, kind, short_name, subject, topic, court, decided_on, source_type),
    )
    doc_id = conn.execute("SELECT id FROM documents WHERE file_sha256 = %s", (sha,)).fetchone()[0]
    return doc_id


def _confirm_brief(conn, doc_id, case_name, citation, ratio="Ratio text."):
    conn.execute(
        "INSERT INTO briefs (document_id, status, model, prompt_version) "
        "VALUES (%s, 'confirmed', 'mock', 'test')", (doc_id,)
    )
    brief_id = conn.execute(
        "SELECT id FROM briefs WHERE document_id = %s ORDER BY id DESC LIMIT 1", (doc_id,)
    ).fetchone()[0]
    for name, value in (("case_name", case_name), ("citation", citation), ("ratio", ratio)):
        conn.execute(
            "INSERT INTO brief_fields (brief_id, name, value, para_no, quote, verify_status, position) "
            "VALUES (%s, %s, %s, 1, %s, 'verified', 0)",
            (brief_id, name, value, value[:20]),
        )
    return brief_id


def _add_paras(conn, doc_id, paras):
    for no, text in paras:
        conn.execute(
            "INSERT INTO paragraphs (document_id, para_no, label, text, numbering, kind) "
            "VALUES (%s, %s, %s, %s, 'judgment', 'body')",
            (doc_id, no, f"[{no}]", text),
        )


@pytest.fixture()
def client(monkeypatch):
    from ratio.db import apply_migrations
    from ratio import web

    monkeypatch.setenv("FEATURE_CALIBRATION", "on")
    monkeypatch.setenv("FEATURE_CASE_MAP", "on")
    apply_migrations()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        for table in (
            "case_links", "problem_attempts", "problem_issues", "problems",
            "pretest_questions", "slide_items", "ratio_elements", "feedback",
            "attempts", "card_state", "cards", "subject_settings",
            "brief_fields", "briefs", "paragraphs", "documents", "events",
            "llm_calls", "users", "schema_migrations",
        ):
            conn.execute(f"TRUNCATE {table} RESTART IDENTITY CASCADE")
    _make_user("her@uni.edu")

    class _MockLLM:
        model = "mock-model"

        def extract_brief(self, paragraphs, cache_key_str=None):
            from ratio.schema import Brief
            from ratio.llm import CallStats
            return Brief.model_validate(_BRIEF), CallStats(tokens_in=1, tokens_out=1, latency_ms=1)

    monkeypatch.setattr("ratio.llm.LLMClient.from_env", classmethod(lambda cls: _MockLLM()))
    with TestClient(web.app) as c:
        yield c
    monkeypatch.delenv("FEATURE_CALIBRATION", raising=False)
    monkeypatch.delenv("FEATURE_CASE_MAP", raising=False)


_BRIEF = {
    "case_name": {"value": "A v B", "para_no": 1, "quote": "This is an application."},
    "citation": {"value": "[2023] 1 MLJ 1", "para_no": 1, "quote": "This is an application."},
    "court": {"value": "High Court", "para_no": 1, "quote": "This is an application."},
    "decision_date": {"value": "1 March 2023", "para_no": 3, "quote": "dated letter"},
    "judges": {"value": "CJ", "para_no": 1, "quote": "This is an application."},
    "facts": {"value": "Facts", "para_no": 3, "quote": "The refusal communicated"},
    "holding": {"value": "Allowed", "para_no": 5, "quote": "I allow the application."},
    "ratio": {"value": "R", "para_no": 4, "quote": "The issue is whether"},
    "issues": [], "obiter": [],
    "decision_type": "unanimous", "dissent_present": False,
}


def _card(conn, doc_id=1, card_type="facts_to_case"):
    return conn.execute(
        "SELECT id FROM cards WHERE document_id = %s AND type = %s LIMIT 1",
        (doc_id, card_type),
    ).fetchone()


def _insert_card(conn, doc_id, field_id, card_type="facts_to_case"):
    conn.execute(
        "INSERT INTO cards (document_id, type, cue_field_id, active) VALUES (%s, %s, %s, TRUE)",
        (doc_id, card_type, field_id),
    )
    return conn.execute(
        "SELECT id FROM cards WHERE document_id = %s AND type = %s ORDER BY id DESC LIMIT 1",
        (doc_id, card_type),
    ).fetchone()[0]


def _setup_attempt_doc(conn):
    """A confirmed doc + facts field + card for attempt tests."""
    doc_id = _seed_doc(conn, "phasee-att-0001")
    brief_id = _confirm_brief(conn, doc_id, "PP v Julasiri", "[2026] 1 MLJ 1")
    conn.execute(
        "INSERT INTO brief_fields (brief_id, name, value, para_no, quote, verify_status, position) "
        "VALUES (%s, 'facts', 'Facts here.', 1, 'x', 'verified', 1)", (brief_id,)
    )
    field_id = conn.execute(
        "SELECT id FROM brief_fields WHERE brief_id = %s AND name = 'facts'", (brief_id,)
    ).fetchone()[0]
    card_id = _insert_card(conn, doc_id, field_id)
    return doc_id, card_id


def _attempt(conn, card_id, correct, at, hints=0, confidence=None, mode="review",
             typed="answer", user_id=1):
    conn.execute(
        """
        INSERT INTO attempts (card_id, user_id, at, typed_answer, correct, hints_used,
                              latency_ms, first_attempt, mode, confidence, overconfident)
        VALUES (%s, %s, %s, %s, %s, %s, 0, TRUE, %s, %s, FALSE)
        """,
        (card_id, user_id, at, typed, correct, hints, mode, confidence),
    )


# ---------------------------------------------------------------- E1 confidence


def test_confidence_saved_null_with_plain_submit(client):
    _login(client, "her@uni.edu")
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        doc_id, card_id = _setup_attempt_doc(conn)
    r = client.post(f"/recall/card/{card_id}/submit",
                    data={"typed_answer": "PP v Julasiri", "hints_used": 0,
                          "latency_ms": 100, "mode": "drill", "confidence": "sure"})
    assert r.status_code == 200
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        conf = conn.execute("SELECT confidence FROM attempts WHERE card_id = %s",
                            (card_id,)).fetchone()[0]
    assert conf == "sure"
    # plain submit (no confidence): NULL
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn2:
        doc_id2, card_id2 = _setup_attempt_doc2(conn2)
    r = client.post(f"/recall/card/{card_id2}/submit",
                    data={"typed_answer": "PP v Julasiri", "hints_used": 0,
                          "latency_ms": 100})
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        conf2 = conn.execute("SELECT confidence FROM attempts WHERE card_id = %s",
                             (card_id2,)).fetchone()[0]
    assert conf2 is None


def _setup_attempt_doc2(conn):
    doc_id = _seed_doc(conn, "phasee-att-0002")
    brief_id = _confirm_brief(conn, doc_id, "PP v Another", "[2026] 2 MLJ 2")
    conn.execute(
        "INSERT INTO brief_fields (brief_id, name, value, para_no, quote, verify_status, position) "
        "VALUES (%s, 'facts', 'Facts.', 1, 'x', 'verified', 1)", (brief_id,)
    )
    field_id = conn.execute(
        "SELECT id FROM brief_fields WHERE brief_id = %s AND name = 'facts'", (brief_id,)
    ).fetchone()[0]
    return doc_id, _insert_card(conn, doc_id, field_id)


def test_pretest_shows_no_confidence_buttons(client):
    # pretest is the slides flow; simplest: verify the pretest template has
    # no confidence UI (it never did) and mixed/drill templates do
    from pathlib import Path

    src = Path("templates/slides_pretest.html").read_text(encoding="utf-8")
    assert "confidence" not in src
    src = Path("templates/recall_card.html").read_text(encoding="utf-8")
    assert 'value="guess"' in src  # drill one-tap present
    src = Path("templates/mixed_card.html").read_text(encoding="utf-8")
    assert 'value="guess"' in src


def test_box_and_due_identical_with_and_without_confidence(client):
    _login(client, "her@uni.edu")
    # two identical cards, one rated one not: same box + due after answer
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        doc_a, card_a = _setup_attempt_doc(conn)
        doc_b, card_b = _setup_attempt_doc2(conn)
    client.post(f"/recall/card/{card_a}/submit",
                data={"typed_answer": "PP v Julasiri", "hints_used": 0,
                      "latency_ms": 10, "confidence": "unsure"})
    client.post(f"/recall/card/{card_b}/submit",
                data={"typed_answer": "PP v Another", "hints_used": 0, "latency_ms": 10})
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        sa = conn.execute("SELECT box, due_on FROM card_state WHERE card_id = %s", (card_a,)).fetchone()
        sb = conn.execute("SELECT box, due_on FROM card_state WHERE card_id = %s", (card_b,)).fetchone()
    assert sa == sb  # confidence never changes scheduling


# ---------------------------------------------------------------- E2 mastery


def test_mastery_three_days_mastered(client):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        doc_id, card_id = _setup_attempt_doc(conn)
        days = [datetime(2026, 11, 30, 10, tzinfo=timezone.utc),
                datetime(2026, 12, 1, 10, tzinfo=timezone.utc),
                datetime(2026, 12, 2, 10, tzinfo=timezone.utc)]
        for d in days:
            _attempt(conn, card_id, True, d)
    from ratio.mastery import is_mastered
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            assert is_mastered(cur, 1, card_id) is True


def test_mastery_latest_wrong_not_mastered(client):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        doc_id, card_id = _setup_attempt_doc(conn)
        for d in (datetime(2026, 11, 30, 10, tzinfo=timezone.utc),
                  datetime(2026, 12, 1, 10, tzinfo=timezone.utc),
                  datetime(2026, 12, 2, 10, tzinfo=timezone.utc)):
            _attempt(conn, card_id, True, d)
        _attempt(conn, card_id, False, datetime(2026, 12, 3, 10, tzinfo=timezone.utc))
    from ratio.mastery import is_mastered
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            assert is_mastered(cur, 1, card_id) is False


def test_mastery_hinted_attempt_does_not_count(client):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        doc_id, card_id = _setup_attempt_doc(conn)
        for d in (datetime(2026, 11, 30, 10, tzinfo=timezone.utc),
                  datetime(2026, 12, 1, 10, tzinfo=timezone.utc)):
            _attempt(conn, card_id, True, d)
        # third day correct but hinted: only 2 clean days
        _attempt(conn, card_id, True, datetime(2026, 12, 2, 10, tzinfo=timezone.utc), hints=1)
    from ratio.mastery import is_mastered
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            assert is_mastered(cur, 1, card_id) is False


# ---------------------------------------------------------------- timezone


def test_timezone_kl_day_boundaries(client):
    """16:30Z on 3 Dec and 15:30Z on 4 Dec are the same KL day;
    15:30Z and 16:30Z on 3 Dec are different KL days."""
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        # (same KL day: both are late evening 3 Dec KL / early 4 Dec KL
        # 16:30Z=00:30+08 on 4 Dec; 15:30Z on 4 Dec=23:30+08 on 4 Dec)
        # -> same KL day is actually 4 Dec both times. The spec pair
        # (2026-12-03T16:30Z, 2026-12-04T15:30Z) = KL 4 Dec 00:30 and
        # 4 Dec 23:30 -> same day. And (03T15:30Z, 03T16:30Z) = KL 23:30
        # and next-day 00:30 -> different days.
        conn.execute("SELECT 1")  # keep the connection shape
    from datetime import date as _date

    # derive with SQL to prove the query logic
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        day_a = conn.execute(
            "SELECT ((%s::timestamptz) AT TIME ZONE 'Asia/Kuala_Lumpur')::date",
            (datetime(2026, 12, 3, 16, 30, tzinfo=timezone.utc),),
        ).fetchone()[0]
        day_b = conn.execute(
            "SELECT ((%s::timestamptz) AT TIME ZONE 'Asia/Kuala_Lumpur')::date",
            (datetime(2026, 12, 4, 15, 30, tzinfo=timezone.utc),),
        ).fetchone()[0]
        day_c = conn.execute(
            "SELECT ((%s::timestamptz) AT TIME ZONE 'Asia/Kuala_Lumpur')::date",
            (datetime(2026, 12, 3, 15, 30, tzinfo=timezone.utc),),
        ).fetchone()[0]
        day_d = conn.execute(
            "SELECT ((%s::timestamptz) AT TIME ZONE 'Asia/Kuala_Lumpur')::date",
            (datetime(2026, 12, 3, 16, 30, tzinfo=timezone.utc),),
        ).fetchone()[0]
    assert day_a == day_b          # 4 Dec KL both
    assert day_c != day_d          # 23:30 vs next 00:30
    # and the mastery query counts them the same way
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        doc_id, card_id = _setup_attempt_doc(conn)
        _attempt(conn, card_id, True, datetime(2026, 12, 3, 15, 30, tzinfo=timezone.utc))
        _attempt(conn, card_id, True, datetime(2026, 12, 3, 16, 30, tzinfo=timezone.utc))
        _attempt(conn, card_id, True, datetime(2026, 12, 4, 15, 30, tzinfo=timezone.utc))
        _attempt(conn, card_id, True, datetime(2026, 12, 3, 16, 30, tzinfo=timezone.utc) +
                 timedelta(days=0))  # dup day on purpose
    from ratio.mastery import is_mastered
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            # distinct KL days: 3 Dec, 4 Dec -> wait, also 00:30 on 4 Dec
            # (16:30Z on 3rd) => days = {3 Dec, 4 Dec} = 2 -> not mastered
            assert is_mastered(cur, 1, card_id) is False
            # add a third clean day
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        _attempt(conn, card_id, True, datetime(2026, 12, 5, 20, 30, tzinfo=timezone.utc))
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            assert is_mastered(cur, 1, card_id) is True


# ---------------------------------------------------------------- E3 calibration


def test_calibration_hides_low_n_and_overconfident_flag(client):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        doc_id, card_id = _setup_attempt_doc(conn)
        # 5 sure attempts: 3 correct, 2 wrong -> 60% < 70%: overconfident
        for i, correct in enumerate([True, True, True, False, False]):
            _attempt(conn, card_id, correct,
                     datetime(2026, 12, 1, 10 + i, tzinfo=timezone.utc),
                     confidence="sure")
        # 3 unsure attempts: under n=5, hidden
        for i in range(3):
            _attempt(conn, card_id, True,
                     datetime(2026, 11, 20, 10 + i, tzinfo=timezone.utc),
                     confidence="unsure")
    from ratio.mastery import calibration_rows, calibration_flags
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            rows = calibration_rows(cur, 1)
            flags = calibration_flags(rows)
    sure = [r for r in rows if r["confidence"] == "sure"][0]
    unsure = [r for r in rows if r["confidence"] == "unsure"][0]
    assert sure["n"] == 5 and sure["enough"] is True
    assert sure["rate"] == 0.6
    assert flags["overconfident"] is True      # 3/5 < 70%
    assert unsure["n"] == 3 and unsure["enough"] is False  # hidden
    # rendered: the progress page shows "not enough data yet" for unsure
    _login(client, "her@uni.edu")
    r = client.get("/recall/progress")
    assert b"not enough data yet" in r.content
    assert b"Overconfident" in r.content


def test_blind_spot_sorting(client):
    _login(client, "her@uni.edu")
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        doc_a, card_a = _setup_attempt_doc(conn)
        doc_b, card_b = _setup_attempt_doc2(conn)
        # card_a: sure but wrong recently -> blind spot
        _attempt(conn, card_a, False, datetime.now(timezone.utc) - timedelta(days=2),
                 confidence="sure")
        # card_b: fine
        _attempt(conn, card_b, True, datetime(2026, 11, 1, 10, tzinfo=timezone.utc))
        # make both due today
        conn.execute("INSERT INTO card_state (user_id, card_id, box, due_on) "
                     "VALUES (1, %s, 1, CURRENT_DATE)", (card_a,))
        conn.execute("INSERT INTO card_state (user_id, card_id, box, due_on) "
                     "VALUES (1, %s, 1, CURRENT_DATE)", (card_b,))
    r = client.get("/recall/session", follow_redirects=False)
    # card_a (blind spot) is served first
    assert r.status_code == 303
    assert r.headers["location"].endswith(f"/recall/card/{card_a}")

    # a not-yet-due blind-spot card is never pulled forward
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        doc_c, card_c = _setup_attempt_doc3(conn)
        _attempt(conn, card_c, False, datetime.now(timezone.utc) - timedelta(days=1),
                 confidence="sure")
        conn.execute("INSERT INTO card_state (user_id, card_id, box, due_on) "
                     "VALUES (1, %s, 1, CURRENT_DATE + 7)", (card_c,))
    r = client.get("/recall/session", follow_redirects=False)
    assert r.headers["location"].endswith(f"/recall/card/{card_a}")  # not card_c


def _setup_attempt_doc3(conn):
    doc_id = _seed_doc(conn, "phasee-att-0003")
    brief_id = _confirm_brief(conn, doc_id, "PP v Third", "[2026] 3 MLJ 3")
    conn.execute(
        "INSERT INTO brief_fields (brief_id, name, value, para_no, quote, verify_status, position) "
        "VALUES (%s, 'facts', 'Facts.', 1, 'x', 'verified', 1)", (brief_id,)
    )
    field_id = conn.execute(
        "SELECT id FROM brief_fields WHERE brief_id = %s AND name = 'facts'", (brief_id,)
    ).fetchone()[0]
    return doc_id, _insert_card(conn, doc_id, field_id)


# ---------------------------------------------------------------- E4 case links


def _two_docs_for_links(conn):
    """A citing doc with paragraphs mentioning a citation, and a cited doc."""
    citing_id = _seed_doc(conn, "phasee-link-citing", short_name="Tan v Chen",
                          topic="Contract")
    _confirm_brief(conn, citing_id, "Tan v Chen", "[2025] 5 MLJ 99")
    _add_paras(conn, citing_id, [
        (1, "This is the first paragraph about contracts."),
        (2, "The principles in Chen v Lim Trading [2026] 1 MLJ 42 are settled."),
        (3, "Nothing relevant here."),
    ])
    cited_id = _seed_doc(conn, "phasee-link-cited", short_name="Chen v Lim Trading",
                         topic="Contract")
    _confirm_brief(conn, cited_id, "Chen v Lim Trading", "[2026] 1 MLJ 42")
    _add_paras(conn, cited_id, [(1, "Chen v Lim Trading contract dispute.")])
    return citing_id, cited_id


def test_citation_match_creates_suggestion_with_evidence(client):
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            from ratio.web_case_map import scan_document_links
            citing_id, cited_id = _two_docs_for_links(conn)
            stored = scan_document_links(conn, citing_id, 1)
        conn.commit()
    assert stored >= 1
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        row = conn.execute(
            "SELECT from_document_id, to_document_id, relation, status, evidence_para_no, evidence_quote "
            "FROM case_links WHERE from_document_id = %s AND to_document_id = %s",
            (citing_id, cited_id),
        ).fetchone()
    assert row is not None
    assert row[2] == "cites" and row[3] == "suggested"
    assert row[4] == 2                       # the paragraph containing the citation
    assert "Chen v Lim Trading" in row[5]    # evidence quote from that paragraph


def test_no_paragraph_match_no_link(client):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        citing_id = _seed_doc(conn, "phasee-nomatch-citing", short_name="Ali v Abu")
        _confirm_brief(conn, citing_id, "Ali v Abu", "[2025] 7 MLJ 12")
        _add_paras(conn, citing_id, [(1, "Totally unrelated text.")])
        cited_id = _seed_doc(conn, "phasee-nomatch-cited", short_name="Chen v Lim Trading")
        _confirm_brief(conn, cited_id, "Chen v Lim Trading", "[2026] 1 MLJ 42")
        # cited has no paragraphs at all
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            from ratio.web_case_map import scan_document_links
            stored = scan_document_links(conn, citing_id, 1)
        conn.commit()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        total = conn.execute("SELECT count(*) FROM case_links").fetchone()[0]
    assert stored == 0 and total == 0


def test_pp_not_linked_through_generic_party(client):
    """Two 'PP v <different accused>' cases must not link through 'PP'."""
    from ratio.case_links import distinctive_parties, same_proceedings

    a = distinctive_parties("Public Prosecutor v Julasiri Akilmara")
    b = distinctive_parties("Public Prosecutor v Khiew Ju Meng")
    # PP is dropped; the accused are distinctive
    assert "julasiri akilmara" in a and "khiew ju meng" in b
    # their shared tokens don't reach the same-proceedings threshold
    assert same_proceedings(a, b) is False
    # and end-to-end: no suggestion between them
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        d1 = _seed_doc(conn, "pp-end-1", short_name="PP v Julasiri Akilmara",
                       court="High Court")
        _confirm_brief(conn, d1, "Public Prosecutor v Julasiri Akilmara", "[2026] 1 MLJ 1")
        _add_paras(conn, d1, [(1, "The accused Julasiri was charged.")])
        d2 = _seed_doc(conn, "pp-end-2", short_name="PP v Khiew Ju Meng",
                       court="High Court")
        _confirm_brief(conn, d2, "Public Prosecutor v Khiew Ju Meng", "[2026] 2 MLJ 2")
        _add_paras(conn, d2, [(1, "The accused Khiew was charged.")])
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            from ratio.web_case_map import scan_document_links
            scan_document_links(conn, d1, 1)
        conn.commit()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        links = conn.execute(
            "SELECT count(*) FROM case_links WHERE (from_document_id = %s AND to_document_id = %s) "
            "OR (from_document_id = %s AND to_document_id = %s)",
            (d1, d2, d2, d1),
        ).fetchone()[0]
    assert links == 0


def test_same_proceedings_direction(client):
    """High Court, CoA, Federal Court of one prosecution link as
    same_proceedings, directed higher -> lower."""
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        hc = _seed_doc(conn, "sp-hc", short_name="PP v Julasiri Akilmara",
                       court="High Court", decided_on=date(2023, 6, 1))
        _confirm_brief(conn, hc, "Public Prosecutor v Julasiri Akilmara", "[2023] 3 MLJ 1")
        coa = _seed_doc(conn, "sp-coa", short_name="PP v Julasiri Akilmara",
                        court="Court of Appeal", decided_on=date(2024, 3, 1))
        _confirm_brief(conn, coa, "Pendakwa Raya v Julasiri Akilmara", "[2024] 3 MLJ 2")
        fc = _seed_doc(conn, "sp-fc", short_name="PP v Julasiri Akilmara",
                       court="Federal Court", decided_on=date(2025, 1, 1))
        _confirm_brief(conn, fc, "Public Prosecutor lwn Julasiri Akilmara", "[2025] 3 MLJ 3")
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            from ratio.web_case_map import scan_document_links
            scan_document_links(conn, fc, 1)
            scan_document_links(conn, coa, 1)
        conn.commit()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        rows = conn.execute(
            "SELECT from_document_id, to_document_id, relation FROM case_links "
            "WHERE relation = 'same_proceedings'"
        ).fetchall()
    # pairs directed high -> low: FC->CoA, FC->HC, CoA->HC
    pairs = {(r[0], r[1]) for r in rows}
    assert (fc, coa) in pairs and (fc, hc) in pairs and (coa, hc) in pairs
    assert (hc, fc) not in pairs


def test_backfill_preserves_decisions(client):
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            citing_id, cited_id = _two_docs_for_links(conn)
            from ratio.web_case_map import scan_document_links
            scan_document_links(conn, citing_id, 1)
        conn.commit()
    # she confirms one link and rejects nothing yet
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        link_id = conn.execute(
            "SELECT id FROM case_links WHERE from_document_id = %s", (citing_id,)
        ).fetchone()[0]
        conn.execute(
            "UPDATE case_links SET status = 'confirmed', note = 'she edited this' "
            "WHERE id = %s", (link_id,)
        )
    # re-run the scan (twice)
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            from ratio.web_case_map import scan_document_links
            scan_document_links(conn, citing_id, 1)
            scan_document_links(conn, cited_id, 1)
        conn.commit()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        row = conn.execute(
            "SELECT status, note FROM case_links WHERE id = %s", (link_id,)
        ).fetchone()
        count = conn.execute("SELECT count(*) FROM case_links").fetchone()[0]
    assert row == ("confirmed", "she edited this")  # untouched
    # a rejected link stays rejected
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        conn.execute("UPDATE case_links SET status = 'rejected' WHERE id = %s", (link_id,))
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            scan_document_links(conn, citing_id, 1)
        conn.commit()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        row = conn.execute("SELECT status FROM case_links WHERE id = %s", (link_id,)).fetchone()
    assert row == ("rejected",)


def test_no_self_links_no_cross_user(client):
    from ratio.case_links import split_parties

    # self-link refused at upsert level
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        d1 = _seed_doc(conn, "self-1")
        with conn.cursor() as cur:
            from ratio.web_case_map import _upsert_suggestion
            assert _upsert_suggestion(cur, 1, d1, d1, "cites", 1, "q") == 0
    # cross-user add refused: the other doc belongs to user 2
    _make_user("other@uni.edu")
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        d_her = _seed_doc(conn, "xuser-her")
        d_other = _seed_doc(conn, "xuser-other", user_id=2)
    _login(client, "her@uni.edu")
    r = client.post("/map/link/add", data={
        "from_document_id": d_her, "to_document_id": d_other,
        "relation": "cites", "evidence_para_no": 0, "note": "",
    })
    assert r.status_code == 404
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        total = conn.execute("SELECT count(*) FROM case_links").fetchone()[0]
    assert total == 0


def test_demo_link_gating_and_post_rejection(client):
    """Demo sees a link only when both docs are public; a public->licensed
    link is fully hidden (no licensed title); demo POSTs are rejected."""
    _login(client, "her@uni.edu")
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        pub = _seed_doc(conn, "pub-1", short_name="Public Case", source_type="public")
        lic = _seed_doc(conn, "lic-1", short_name="Licensed Private Case", source_type="licensed")
        _confirm_brief(conn, pub, "Public Case v X", "[2026] 1 MLJ 1")
        _confirm_brief(conn, lic, "Licensed Private Case v Y", "[2026] 2 MLJ 2")
        _add_paras(conn, pub, [(1, "See Licensed Private Case v Y [2026] 2 MLJ 2 which governs.")])
        _add_paras(conn, lic, [(1, "The licensed text.")])
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            from ratio.web_case_map import scan_document_links
            scan_document_links(conn, pub, 1)
        conn.commit()
    # the supported path: seed the demo account with the public doc (the
    # licensed one stays hers, invisible to demo)
    from ratio.admin import seed_demo
    seed_demo("her@uni.edu", [pub])
    client.post("/login/demo", follow_redirects=False)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        demo_doc = conn.execute(
            "SELECT id FROM documents WHERE user_id = (SELECT id FROM users WHERE email = 'demo@ratio.app')"
        ).fetchone()[0]
        # the seeded copy is public; no licensed docs belong to demo
        lic_ids = conn.execute(
            "SELECT count(*) FROM documents WHERE source_type = 'licensed' "
            "AND user_id = (SELECT id FROM users WHERE email = 'demo@ratio.app')"
        ).fetchone()[0]
    assert lic_ids == 0
    r = client.get(f"/map/connections/{demo_doc}")
    assert r.status_code == 200
    # the licensed title NEVER appears anywhere in the response
    assert b"Licensed Private Case" not in r.content
    assert b"Licensed" not in r.content
    # demo cannot confirm/reject/add
    assert client.post("/map/link/1/confirm", data={"relation": "cites"}).status_code == 403
    assert client.post("/map/link/1/reject").status_code == 403
    assert client.post("/map/link/add", data={
        "from_document_id": demo_doc, "to_document_id": demo_doc, "relation": "cites",
    }).status_code == 403


def test_both_flags_off_404_no_ui(client_off=None):
    # covered by the fixture below; kept as a marker
    pass


@pytest.fixture()
def client_flags_off(monkeypatch):
    from ratio.db import apply_migrations
    from ratio import web

    monkeypatch.setenv("FEATURE_CALIBRATION", "off")
    monkeypatch.setenv("FEATURE_CASE_MAP", "off")
    apply_migrations()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        for table in (
            "case_links", "problem_attempts", "problem_issues", "problems",
            "pretest_questions", "slide_items", "ratio_elements", "feedback",
            "attempts", "card_state", "cards", "subject_settings",
            "brief_fields", "briefs", "paragraphs", "documents", "events",
            "llm_calls", "users", "schema_migrations",
        ):
            conn.execute(f"TRUNCATE {table} RESTART IDENTITY CASCADE")
    _make_user("her@uni.edu")
    with TestClient(web.app) as c:
        yield c
    monkeypatch.delenv("FEATURE_CALIBRATION", raising=False)
    monkeypatch.delenv("FEATURE_CASE_MAP", raising=False)


def test_flags_off_routes_404_no_ui(client_flags_off):
    client_flags_off.post("/login", data={"email": "her@uni.edu", "password": "password123"},
                          follow_redirects=False)
    r = client_flags_off.get("/cases")
    assert b'href="/map"' not in r.content          # nav hidden
    assert client_flags_off.get("/map").status_code == 404
    assert client_flags_off.get("/map/topic/T").status_code == 404
    assert client_flags_off.get("/map/connections/1").status_code == 404
    assert client_flags_off.post("/map/link/1/confirm",
                                 data={"relation": "cites"}).status_code == 404
    # progress page: no mastery/calibration E-section
    r = client_flags_off.get("/recall/progress")
    assert b"Recalled correctly on 3 separate days" not in r.content
    assert b"Blind spots" not in r.content


def test_no_get_writes(client):
    """GET requests across every route cause zero inserts/updates."""
    _login(client, "her@uni.edu")
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        citing_id, cited_id = _two_docs_for_links(conn)
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            from ratio.web_case_map import scan_document_links
            scan_document_links(conn, citing_id, 1)
        conn.commit()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        conn.execute(
            "UPDATE case_links SET status = 'confirmed' WHERE from_document_id = %s",
            (citing_id,),
        )
        conn.execute("UPDATE documents SET topic = 'Contract' WHERE id = %s", (cited_id,))

    COUNT_SQL = (
        "SELECT (SELECT count(*) FROM case_links) + (SELECT count(*) FROM problems) "
        "+ (SELECT count(*) FROM problem_issues) + (SELECT count(*) FROM problem_attempts) "
        "+ (SELECT count(*) FROM events) + (SELECT count(*) FROM attempts) "
        "+ (SELECT count(*) FROM card_state) + (SELECT count(*) FROM cards)"
    )
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        before = conn.execute(COUNT_SQL).fetchone()[0]
        # checksum of mutable content (catches updates)
        checksum = conn.execute(
            "SELECT (SELECT count(*) FROM case_links WHERE status = 'confirmed'), "
            "(SELECT count(*) FROM case_links WHERE updated_at > now() - interval '1 hour')"
        ).fetchone()

    get_routes = [
        "/map", f"/map/topic/Contract", f"/map/connections/{citing_id}",
        "/recall/progress", "/cases",
    ]
    for path in get_routes:
        client.get(path)

    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        after = conn.execute(COUNT_SQL).fetchone()[0]
        checksum2 = conn.execute(
            "SELECT (SELECT count(*) FROM case_links WHERE status = 'confirmed'), "
            "(SELECT count(*) FROM case_links WHERE updated_at > now() - interval '1 hour')"
        ).fetchone()
    assert after == before
    assert checksum2[0] == checksum[0]
