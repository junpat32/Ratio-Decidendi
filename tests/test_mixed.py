"""PHASE C tests: 'Which law applies?' mixed practice (FEATURE_MIXED)."""

import os
from datetime import date

import psycopg
import pytest
from fastapi.testclient import TestClient

os.environ["DATABASE_URL"] = "postgresql://ratio:ratio@localhost:5432/ratio_test"
os.environ["SESSION_SECRET"] = "test-secret"

from tests.test_web import _login, _make_user  # noqa: E402


# three docs with distinct topics across subjects: mixed practice is eligible
def _create_cards_for_docs():
    """Create judgment cards (incl. facts_to_case) for the seeded docs —
    the equivalent of what confirm would do."""
    from ratio.recall import create_cards_for_brief
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            docs = conn.execute(
                "SELECT id FROM documents WHERE file_sha256 LIKE 'mixedtest%' ORDER BY id"
            ).fetchall()
            for (doc_id,) in docs:
                brief_id = conn.execute(
                    "SELECT id FROM briefs WHERE document_id = %s ORDER BY id DESC LIMIT 1",
                    (doc_id,),
                ).fetchone()[0]
                create_cards_for_brief(conn, doc_id, brief_id)
        conn.commit()


def _seed_confirmed_docs(client, count=3):
    """Insert confirmed judgment documents with topics + facts fields."""
    subjects = ["Criminal Law", "Contract Law", "Tort Law"]
    topics = ["Trafficking", "Misrepresentation", "Negligence"]
    short_names = ["Julasiri Akilmara", "Khiew Ju Meng", "Tan Ah Kow"]
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        doc_ids = []
        for i in range(count):
            sha = f"mixedtest{i:04d}"
            conn.execute(
                """
                INSERT INTO documents (user_id, title, file_sha256, numbering, kind,
                                       short_name, subject, topic)
                VALUES (1, %s, %s, 'judgment', 'judgment', %s, %s, %s)
                """,
                (f"doc{i}", sha, short_names[i % 3], subjects[i % 3], topics[i % 3]),
            )
            doc_id = conn.execute(
                "SELECT id FROM documents WHERE file_sha256 = %s", (sha,)
            ).fetchone()[0]
            conn.execute(
                """
                INSERT INTO briefs (document_id, status, model, prompt_version)
                VALUES (%s, 'confirmed', 'mock', 'test')
                """,
                (doc_id,),
            )
            brief_id = conn.execute(
                "SELECT id FROM briefs WHERE document_id = %s ORDER BY id DESC LIMIT 1",
                (doc_id,),
            ).fetchone()[0]
            for name, value in (
                ("facts", f"Facts for case {i}: the plaintiff sued over contract {i}."),
                ("case_name", f"Public Prosecutor v {short_names[i % 3]}"),
                ("ratio", f"Ratio {i}"),
            ):
                conn.execute(
                    """
                    INSERT INTO brief_fields (brief_id, name, value, para_no, quote, verify_status, position)
                    VALUES (%s, %s, %s, 1, %s, 'verified', 0)
                    """,
                    (brief_id, name, value, value[:20]),
                )
            doc_ids.append(doc_id)
    return doc_ids


@pytest.fixture()
def client(monkeypatch):
    from ratio.db import apply_migrations
    from ratio import web

    monkeypatch.setenv("FEATURE_MIXED", "on")
    apply_migrations()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        for table in (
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
            brief = Brief.model_validate(_BRIEF)
            return brief, CallStats(tokens_in=1, tokens_out=1, latency_ms=1)

    monkeypatch.setattr(
        "ratio.llm.LLMClient.from_env", classmethod(lambda cls: _MockLLM())
    )
    with TestClient(web.app) as c:
        yield c
    monkeypatch.delenv("FEATURE_MIXED", raising=False)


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


# --- gate: minimum distinct topics -------------------------------------------------


def test_minimum_topics_gate(client):
    _login(client, "her@uni.edu")
    # 1 topic only: mode hidden (404 on session, "not available" on home)
    _seed_confirmed_docs(client, count=1)
    r = client.get("/mixed")
    assert r.status_code == 200
    assert b"Needs more topics" in r.content
    assert client.get("/mixed/session", follow_redirects=False).status_code == 404
    # 3 distinct topics: available (after the sanctioned backfill —
    # GET requests never write)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        conn.execute("DELETE FROM documents WHERE file_sha256 LIKE 'mixedtest%'")
    _seed_confirmed_docs(client, count=3)
    _create_cards_for_docs()
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            from ratio.web_mixed import backfill_topic_cards
            backfill_topic_cards(cur, 1)
        conn.commit()
    r = client.get("/mixed")
    assert b"Start mixed session" in r.content


# --- option list -------------------------------------------------------------------


def test_option_list_correct_topic_no_duplicates(client):
    _login(client, "her@uni.edu")
    _seed_confirmed_docs(client, count=3)
    from ratio.mixed import topic_options
    topics = {
        1: {"topic": "Trafficking", "subject": "Criminal Law"},
        2: {"topic": "Misrepresentation", "subject": "Contract Law"},
        3: {"topic": "Negligence", "subject": "Tort Law"},
    }
    options = topic_options(topics, 1)
    assert "Trafficking" in options          # correct topic present
    assert len(options) == len(set(options)) # no duplicates
    assert len(options) <= 8
    # distractors come from other subjects first
    assert "Misrepresentation" in options and "Negligence" in options


def test_option_list_prefers_other_subjects(client):
    from ratio.mixed import topic_options
    topics = {}
    for i in range(12):
        topics[i] = {"topic": f"Topic{i}", "subject": "A" if i < 8 else "B"}
    options = topic_options(topics, 0)  # correct: Topic0 (subject A)
    # 7 distractors: subject-B topics win over same-subject ones
    assert "Topic8" in options or "Topic9" in options or "Topic10" in options


# --- upsert --------------------------------------------------------------------------


def test_confirm_twice_same_cards_state_preserved(client):
    """Confirming a deck twice must not duplicate facts_to_topic cards and
    must preserve card_state."""
    _login(client, "her@uni.edu")
    _seed_confirmed_docs(client, count=3)
    # run card creation directly (the confirm path equivalent for
    # already-confirmed docs is the backfill, which also upserts)
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            from ratio.web_mixed import backfill_topic_cards
            backfill_topic_cards(cur, 1)
        conn.commit()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        before = conn.execute(
            "SELECT id FROM cards WHERE type = 'facts_to_topic' ORDER BY id"
        ).fetchall()
        # advance one card to box 3
        conn.execute(
            "INSERT INTO card_state (user_id, card_id, box, due_on) VALUES (1, %s, 3, CURRENT_DATE + 5)",
            (before[0][0],),
        )
        state_before = conn.execute(
            "SELECT card_id, box, due_on FROM card_state WHERE card_id = %s",
            (before[0][0],),
        ).fetchone()
    # re-backfill (idempotent upsert)
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            backfill_topic_cards(cur, 1)
        conn.commit()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        after = conn.execute(
            "SELECT id FROM cards WHERE type = 'facts_to_topic' ORDER BY id"
        ).fetchall()
        state_after = conn.execute(
            "SELECT card_id, box, due_on FROM card_state WHERE card_id = %s",
            (before[0][0],),
        ).fetchone()
    assert after == before
    assert state_after == state_before


# --- interleaving --------------------------------------------------------------------


def test_interleaving_constraints():
    from ratio.mixed import interleave_mixed

    cards = [
        {"card_id": i, "topic": t, "subject": s}
        for i, (t, s) in enumerate([
            ("T1", "A"), ("T1", "A"), ("T1", "A"),
            ("T2", "B"), ("T2", "B"),
            ("T3", "C"),
        ])
    ]
    ordered = interleave_mixed(cards)
    # never more than 2 consecutive same topic
    for i in range(len(ordered) - 2):
        trio = ordered[i:i + 3]
        assert len({c["topic"] for c in trio}) > 1
    # never 2 consecutive same subject when avoidable (C and B exist to
    # separate the A runs)
    for a, b in zip(ordered, ordered[1:]):
        if a["subject"] == b["subject"] == "A":
            # allowed only when nothing else remains
            remaining_after = [c for c in ordered[ordered.index(b) + 1:]]
            assert all(c["subject"] == "A" for c in [a, b] + remaining_after[:1])


def test_interleave_single_topic_falls_back():
    from ratio.mixed import interleave_mixed
    cards = [{"card_id": i, "topic": "T", "subject": "A"} for i in range(4)]
    ordered = interleave_mixed(cards)
    assert len(ordered) == 4  # nothing lost


# --- chaining -------------------------------------------------------------------------


def test_chaining_shows_facts_to_case_after_correct(client):
    _login(client, "her@uni.edu")
    _seed_confirmed_docs(client, count=3)
    _create_cards_for_docs()
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            from ratio.web_mixed import backfill_topic_cards
            backfill_topic_cards(cur, 1)
        conn.commit()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        card = conn.execute(
            "SELECT id, document_id FROM cards WHERE type = 'facts_to_topic' ORDER BY id LIMIT 1"
        ).fetchone()
        topic = conn.execute(
            "SELECT topic FROM documents WHERE id = %s", (card[1],)
        ).fetchone()[0]
    r = client.post(f"/mixed/card/{card[0]}/submit", data={
        "typed_answer": topic, "latency_ms": 100, "confidence": "",
    })
    assert r.status_code == 200
    assert b"Correct" in r.content
    assert b"Next: name the case" in r.content   # chaining message
    assert b"/recall/card/" in r.content          # chained facts_to_case link
    # the chained card IS that case's facts_to_case
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        facts_case = conn.execute(
            "SELECT id FROM cards WHERE document_id = %s AND type = 'facts_to_case'",
            (card[1],),
        ).fetchall()
    assert facts_case  # the chain target exists


def test_wrong_topic_answer_shows_topic_and_case(client):
    _login(client, "her@uni.edu")
    _seed_confirmed_docs(client, count=3)
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            from ratio.web_mixed import backfill_topic_cards
            backfill_topic_cards(cur, 1)
        conn.commit()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        card = conn.execute(
            "SELECT id, document_id FROM cards WHERE type = 'facts_to_topic' ORDER BY id LIMIT 1"
        ).fetchone()
    r = client.post(f"/mixed/card/{card[0]}/submit", data={
        "typed_answer": "Definitely Wrong Topic", "latency_ms": 100,
    })
    assert r.status_code == 200
    assert b"Not quite" in r.content
    assert b"Topic:" in r.content          # the correct topic revealed
    assert b"Case:" in r.content           # the case shown
    assert b"Next: name the case" not in r.content  # no chaining on wrong


# --- demo writes nothing ---------------------------------------------------------------


def test_demo_can_view_writes_nothing(client):
    _login(client, "her@uni.edu")
    _seed_confirmed_docs(client, count=3)
    _create_cards_for_docs()
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            from ratio.web_mixed import backfill_topic_cards
            backfill_topic_cards(cur, 1)
        conn.commit()
    # seed the demo account with one public doc (the supported path)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        conn.execute("UPDATE documents SET source_type = 'public' WHERE file_sha256 = 'mixedtest0000'")
    from ratio.admin import seed_demo
    seed_demo("her@uni.edu", [
        conn_closed_fetch(os.environ["DATABASE_URL"])
    ])
    client.post("/login/demo", follow_redirects=False)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        demo_doc = conn.execute(
            "SELECT id FROM documents WHERE user_id = (SELECT id FROM users WHERE email = 'demo@ratio.app')"
        ).fetchone()[0]
        card = conn.execute(
            "SELECT c.id, d.topic FROM cards c JOIN documents d ON d.id = c.document_id "
            "WHERE c.type = 'facts_to_topic' AND c.document_id = %s", (demo_doc,),
        ).fetchone()
    # demo can view
    assert client.get("/mixed").status_code == 200
    assert client.get("/mixed/card/%d" % card[0]).status_code == 200
    # demo submits (view-only answer): graded, nothing stored
    r = client.post(f"/mixed/card/{card[0]}/submit",
                    data={"typed_answer": card[1], "latency_ms": 5})
    assert r.status_code == 200
    assert b"Correct" in r.content
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        attempts = conn.execute("SELECT count(*) FROM attempts").fetchone()[0]
        states = conn.execute("SELECT count(*) FROM card_state").fetchone()[0]
    assert attempts == 0
    assert states == 0


def conn_closed_fetch(url):
    with psycopg.connect(url, autocommit=True) as conn:
        return conn.execute(
            "SELECT id FROM documents WHERE file_sha256 = 'mixedtest0000'"
        ).fetchone()[0]


# --- flag off ----------------------------------------------------------------------------


@pytest.fixture()
def client_mixed_off(monkeypatch):
    from ratio.db import apply_migrations
    from ratio import web

    monkeypatch.setenv("FEATURE_MIXED", "off")
    apply_migrations()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        for table in (
            "pretest_questions", "slide_items", "ratio_elements", "feedback",
            "attempts", "card_state", "cards", "subject_settings",
            "brief_fields", "briefs", "paragraphs", "documents", "events",
            "llm_calls", "users", "schema_migrations",
        ):
            conn.execute(f"TRUNCATE {table} RESTART IDENTITY CASCADE")
    with TestClient(web.app) as c:
        yield c
    monkeypatch.delenv("FEATURE_MIXED", raising=False)


def test_flag_off_no_nav_404_identical_recall(client_mixed_off):
    _make_user("her@uni.edu")
    _login(client_mixed_off, "her@uni.edu")
    r = client_mixed_off.get("/cases")
    assert b'href="/mixed"' not in r.content       # nav hidden
    assert client_mixed_off.get("/mixed").status_code == 404
    assert client_mixed_off.get("/mixed/session").status_code == 404
    assert client_mixed_off.post("/mixed/card/1/submit",
                                 data={"typed_answer": "x"}).status_code == 404
    # recall home unaffected (renders normally, no mixed elements)
    r = client_mixed_off.get("/recall")
    assert r.status_code == 200
    # confirm creates no facts_to_topic cards with the flag off
    from tests.test_web import _upload
    _upload(client_mixed_off)
    client_mixed_off.post("/review/1/confirm", follow_redirects=False)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        types = [r[0] for r in conn.execute(
            "SELECT DISTINCT type FROM cards"
        ).fetchall()]
    assert "facts_to_topic" not in types
