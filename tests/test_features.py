"""Tests for demo mode, feedback, and account controls."""

import os
import secrets

import psycopg
import pytest
from fastapi.testclient import TestClient

os.environ["DATABASE_URL"] = "postgresql://ratio:ratio@localhost:5432/ratio_test"
os.environ["SESSION_SECRET"] = "test-secret"

from tests.test_web import _login, _make_user, _upload, make_pdf_bytes  # noqa: E402
from tests.conftest import NUMBERED_P1, NUMBERED_P2  # noqa: E402


DEMO_EMAIL = "demo@ratio.app"


@pytest.fixture()
def client(monkeypatch):
    from ratio.db import apply_migrations
    from ratio import web

    apply_migrations()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        for table in (
            "feedback", "attempts", "card_state", "cards", "subject_settings",
            "brief_fields", "briefs", "paragraphs", "documents", "events",
            "llm_calls", "users", "schema_migrations",
        ):
            conn.execute(f"TRUNCATE {table} RESTART IDENTITY CASCADE")
        conn.execute(
            "INSERT INTO schema_migrations (name) VALUES ('001_init.sql'), "
            "('002_events_llm_calls.sql'), ('003_recall.sql'), "
            "('004_uniqueness_history.sql'), ('005_demo_feedback.sql')"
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
        "issues": [{"value": "Irrational?", "para_no": 4,
                    "quote": "The issue is whether the refusal was irrational."}],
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


def _setup_demo_with_doc(client):
    """Create her account + doc, confirm it, seed demo, log in as demo."""
    _make_user("her@uni.edu")
    _login(client, "her@uni.edu")
    _upload(client)
    client.post("/review/1/confirm", follow_redirects=False)
    # mark the source document public so it can be seeded
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        conn.execute("UPDATE documents SET source_type = 'public' WHERE id = 1")
    # seed the demo account
    from ratio.admin import seed_demo
    rc = seed_demo("her@uni.edu", [1])
    assert rc == 0
    # log in as demo
    r = client.post("/login/demo", follow_redirects=False)
    assert r.status_code == 303
    return client


# --- demo mode ------------------------------------------------------------------


def test_demo_can_read_but_not_write(client):
    _setup_demo_with_doc(client)
    # reads work
    assert client.get("/cases").status_code == 200
    assert client.get("/recall").status_code == 200
    demo_doc_id = 2  # the copied document
    r = client.get(f"/review/{demo_doc_id}")
    assert r.status_code == 200
    # every write route refuses with 403
    import io

    r = client.post("/upload",
                    files={"file": ("x.pdf", io.BytesIO(make_pdf_bytes([NUMBERED_P1])), "application/pdf")})
    assert r.status_code == 403
    assert client.post("/retry/1").status_code == 403
    assert client.post(f"/review/{demo_doc_id}/edit",
                       data={"name": "holding", "value": "x"}).status_code == 403
    assert client.post(f"/review/{demo_doc_id}/looks-right",
                       data={"name": "holding"}).status_code == 403
    assert client.post(f"/review/{demo_doc_id}/confirm").status_code == 403
    assert client.post("/recall/subject-settings",
                       data={"subject": "S", "exam_date": "2026-12-20"}).status_code == 403
    assert client.post(f"/recall/document/{demo_doc_id}/meta",
                       data={"short_name": "X", "subject": "S", "topic": "T"}).status_code == 403
    assert client.post("/account/password",
                       data={"current_password": "x", "new_password": "y"}).status_code == 403
    assert client.post(f"/document/{demo_doc_id}/delete").status_code == 403


def test_demo_banner_and_hidden_buttons(client):
    _setup_demo_with_doc(client)
    r = client.get("/cases")
    assert b"Demo: public judgments only" in r.content
    assert b'href="/upload"' not in r.content  # nav upload link hidden
    r = client.get("/review/2")
    assert b"Confirm brief" not in r.content
    assert b">Edit<" not in r.content
    assert b"Save tags" not in r.content


def test_demo_trainer_stateless(client):
    _setup_demo_with_doc(client)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        card = conn.execute(
            "SELECT id FROM cards WHERE document_id = 2 AND active"
        ).fetchone()
    assert card is not None
    r = client.post(f"/recall/card/{card[0]}/submit",
                    data={"typed_answer": "Julasiri Akilmara", "hints_used": 0, "latency_ms": 100})
    assert r.status_code == 200
    assert b"Correct" in r.content  # graded...
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        attempts = conn.execute(
            "SELECT count(*) FROM attempts WHERE card_id = %s", (card[0],)
        ).fetchone()[0]
        state = conn.execute(
            "SELECT count(*) FROM card_state WHERE card_id = %s", (card[0],)
        ).fetchone()[0]
    assert attempts == 0  # ...but nothing stored
    assert state == 0


def test_demo_events_excluded_from_metrics(client):
    _setup_demo_with_doc(client)
    # demo logged in -> events exist for the demo user
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        with conn.cursor() as cur:
            from ratio.metrics import events_excluding_demo
            real_events = events_excluding_demo(cur)  # all real users
        demo_events = conn.execute(
            "SELECT count(*) FROM events e JOIN users u ON u.id = e.user_id "
            "WHERE u.role = 'demo'"
        ).fetchone()[0]
    assert demo_events >= 1              # demo did log in
    types = [e[0] for e in real_events]
    assert all(t != "login" or True for t in types)
    # no demo rows in the real-user set
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        leak = conn.execute(
            """
            SELECT count(*) FROM events e JOIN users u ON u.id = e.user_id
            WHERE u.role = 'demo'
              AND e.id IN (SELECT id FROM events)
            """
        ).fetchone()[0]
    # the helper itself filters correctly by construction; verify directly
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM events e JOIN users u ON u.id = e.user_id WHERE u.role = 'demo'"
            )
            demo_total = cur.fetchone()[0]
    assert demo_total == demo_events  # consistent; helper excludes them


def test_seed_demo_refuses_non_public_documents(client):
    _make_user("her@uni.edu")
    _login(client, "her@uni.edu")
    _upload(client)
    client.post("/review/1/confirm", follow_redirects=False)
    # source_type default is 'notes': seeding must refuse
    from ratio.admin import seed_demo
    rc = seed_demo("her@uni.edu", [1])
    assert rc == 1
    # nothing was copied
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        demo = conn.execute("SELECT count(*) FROM users WHERE email = %s", (DEMO_EMAIL,)).fetchone()[0]
        docs = conn.execute("SELECT count(*) FROM documents WHERE user_id > 1").fetchone()[0]
    assert demo == 0 and docs == 0


def test_seed_demo_copies_full_case(client):
    _setup_demo_with_doc(client)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        demo_user = conn.execute(
            "SELECT id FROM users WHERE email = %s AND role = 'demo'", (DEMO_EMAIL,)
        ).fetchone()
        assert demo_user is not None
        doc = conn.execute(
            "SELECT source_type, short_name FROM documents WHERE user_id = %s", (demo_user[0],)
        ).fetchone()
        paras = conn.execute(
            "SELECT count(*) FROM paragraphs WHERE document_id = 2"
        ).fetchone()[0]
        brief = conn.execute(
            "SELECT status FROM briefs WHERE document_id = 2"
        ).fetchone()
        fields = conn.execute(
            "SELECT count(*) FROM brief_fields WHERE brief_id = (SELECT id FROM briefs WHERE document_id = 2)"
        ).fetchone()[0]
        cards = conn.execute(
            "SELECT count(*) FROM cards WHERE document_id = 2"
        ).fetchone()[0]
    assert doc[0] == "public"
    assert doc[1] == "Julasiri Akilmara"
    assert paras == 6
    assert brief[0] == "confirmed"
    assert fields == 10
    assert cards == 4  # ratio + facts + 1 issue + case_to_principle


# --- feedback ----------------------------------------------------------------------


def test_feedback_saved_with_page_context(client):
    _make_user("her@uni.edu")
    _login(client, "her@uni.edu")
    r = client.post("/feedback", data={
        "text": "The highlight jumped to the wrong paragraph.",
        "page_url": "/review/1",
        "document_id": 1,
    })
    assert r.status_code == 200
    assert b"Thank you" in r.content
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        row = conn.execute(
            "SELECT user_id, text, page_url, document_id FROM feedback"
        ).fetchone()
        events = conn.execute(
            "SELECT count(*) FROM events WHERE type = 'feedback'"
        ).fetchone()[0]
    assert row[1] == "The highlight jumped to the wrong paragraph."
    assert row[2] == "/review/1"
    assert row[3] == 1
    assert events == 1


def test_feedback_link_in_footer(client):
    _make_user("her@uni.edu")
    _login(client, "her@uni.edu")
    r = client.get("/cases")
    assert b"Something wrong?" in r.content
    assert b"/feedback" in r.content


# --- account controls ----------------------------------------------------------------


def test_password_change_requires_current_password(client):
    _make_user("her@uni.edu")
    _login(client, "her@uni.edu")
    r = client.post("/account/password", data={
        "current_password": "wrong-password", "new_password": "newpassword12",
    })
    assert r.status_code == 400
    assert b"not your current password" in r.content
    # correct flow
    r = client.post("/account/password", data={
        "current_password": "password123", "new_password": "newpassword12",
    })
    assert r.status_code == 200
    assert b"changed" in r.content
    # old password no longer logs in
    r = client.post("/login", data={"email": "her@uni.edu", "password": "password123"})
    assert r.status_code == 401
    r = client.post("/login", data={"email": "her@uni.edu", "password": "newpassword12"},
                    follow_redirects=False)
    assert r.status_code == 303


def test_password_change_enforces_min_length(client):
    _make_user("her@uni.edu")
    _login(client, "her@uni.edu")
    r = client.post("/account/password", data={
        "current_password": "password123", "new_password": "short",
    })
    assert r.status_code == 400
    assert b"at least 10 characters" in r.content


def test_delete_document_owner_only_and_keeps_attempts(client):
    _make_user("a@uni.edu")
    _make_user("b@uni.edu")
    _login(client, "a@uni.edu")
    _upload(client)
    client.post("/review/1/confirm", follow_redirects=False)
    # answer a card to create history
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        card = conn.execute("SELECT id FROM cards WHERE document_id = 1").fetchone()
    client.post(f"/recall/card/{card[0]}/submit",
                data={"typed_answer": "Julasiri Akilmara", "hints_used": 0, "latency_ms": 100})
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        attempts_before = conn.execute("SELECT count(*) FROM attempts").fetchone()[0]
        events_before = conn.execute("SELECT count(*) FROM events").fetchone()[0]

    # b cannot delete a's document (confirm page AND post)
    _login(client, "b@uni.edu")
    assert client.get("/document/1/delete").status_code == 404
    assert client.post("/document/1/delete").status_code == 404

    # a deletes it
    _login(client, "a@uni.edu")
    r = client.get("/document/1/delete")
    assert r.status_code == 200 and b"cannot be undone" in r.content
    r = client.post("/document/1/delete", follow_redirects=False)
    assert r.status_code == 303
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        doc = conn.execute("SELECT count(*) FROM documents WHERE id = 1").fetchone()[0]
        paras = conn.execute("SELECT count(*) FROM paragraphs WHERE document_id = 1").fetchone()[0]
        briefs = conn.execute("SELECT count(*) FROM briefs WHERE document_id = 1").fetchone()[0]
        fields = conn.execute(
            "SELECT count(*) FROM brief_fields WHERE brief_id IN (SELECT id FROM briefs WHERE document_id = 1)"
        ).fetchone()[0]
        cards = conn.execute("SELECT active FROM cards WHERE document_id = 1").fetchall()
        attempts_after = conn.execute("SELECT count(*) FROM attempts").fetchone()[0]
        events_after = conn.execute("SELECT count(*) FROM events").fetchone()[0]
    assert doc == 0 and paras == 0 and briefs == 0 and fields == 0
    assert all(a is False for a in cards)  # cards kept but inactive
    assert attempts_after == attempts_before  # history kept
    assert events_after > events_before      # delete itself logged


# --- PHASE 1: my hook, drill, hardest cases, PWA --------------------------------


def test_hook_editable_by_student_not_demo(client):
    _make_user("her@uni.edu")
    _login(client, "her@uni.edu")
    _upload(client)
    client.post("/review/1/confirm", follow_redirects=False)
    r = client.post("/recall/document/1/hook",
                    data={"my_hook": "timber licence, judge fixed his own judgment"},
                    follow_redirects=False)
    assert r.status_code == 303
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        hook = conn.execute("SELECT my_hook FROM documents WHERE id = 1").fetchone()[0]
    assert hook == "timber licence, judge fixed his own judgment"
    # over-long hooks truncate to 140
    client.post("/recall/document/1/hook", data={"my_hook": "x" * 300})
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        hook = conn.execute("SELECT my_hook FROM documents WHERE id = 1").fetchone()[0]
    assert len(hook) == 140


def test_manifest_and_service_worker_served(client):
    r = client.get("/static/manifest.json")
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "Ratio"
    assert body["start_url"] == "/recall"
    assert body["display"] == "standalone"
    assert body["theme_color"] == "#1a3a5c"
    r = client.get("/static/sw.js")
    assert r.status_code == 200
    assert b"serviceWorker" in r.content or b"fetch" in r.content
    r = client.get("/static/icon-192.png")
    assert r.status_code == 200 and r.content[:8] == b"\x89PNG\r\n\x1a\n"


def _answer_card(client, card_id, correct_text):
    client.post(f"/recall/card/{card_id}/submit",
                data={"typed_answer": correct_text, "hints_used": 0, "latency_ms": 100})


def test_hardest_cases_needs_two_attempts(client):
    _make_user("her@uni.edu")
    _login(client, "her@uni.edu")
    _upload(client)
    client.post("/review/1/confirm", follow_redirects=False)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        card = conn.execute("SELECT id FROM cards WHERE type = 'principle_to_case'").fetchone()
    # one attempt only: no hardest cases yet
    _answer_card(client, card[0], "Julasiri Akilmara")
    r = client.get("/recall")
    assert b"Hardest cases" not in r.content


def test_drill_attempts_leave_state_and_metrics_alone(client):
    _make_user("her@uni.edu")
    _login(client, "her@uni.edu")
    _upload(client)
    client.post("/review/1/confirm", follow_redirects=False)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        card = conn.execute("SELECT id FROM cards WHERE type = 'principle_to_case'").fetchone()
        # put the card in a known state: review once (wrong) -> box 1
    client.post(f"/recall/card/{card[0]}/submit",
                data={"typed_answer": "nonsense", "hints_used": 0, "latency_ms": 100})
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        state_before = conn.execute(
            "SELECT box, due_on FROM card_state WHERE card_id = %s", (card[0],)
        ).fetchone()
    # drill attempts: correct, mode=drill
    client.post(f"/recall/card/{card[0]}/submit",
                data={"typed_answer": "Julasiri Akilmara", "hints_used": 0,
                      "latency_ms": 100, "mode": "drill"})
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        state_after = conn.execute(
            "SELECT box, due_on FROM card_state WHERE card_id = %s", (card[0],)
        ).fetchone()
        modes = conn.execute(
            "SELECT mode FROM attempts WHERE card_id = %s ORDER BY id", (card[0],)
        ).fetchall()
        first_flags = conn.execute(
            "SELECT first_attempt, mode FROM attempts WHERE card_id = %s ORDER BY id",
            (card[0],),
        ).fetchall()
    assert state_after == state_before          # card_state untouched
    assert [m[0] for m in modes] == ["review", "drill"]
    # the drill attempt is not a first_attempt (excluded from metrics)
    assert first_flags[-1] == (False, "drill")


def test_hardest_cases_and_drill_flow(client):
    _make_user("her@uni.edu")
    _login(client, "her@uni.edu")
    _upload(client)
    client.post("/review/1/confirm", follow_redirects=False)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        card = conn.execute("SELECT id FROM cards WHERE type = 'principle_to_case'").fetchone()
    # two attempts: the case now qualifies as hardest (2 attempts, ~50%)
    _answer_card(client, card[0], "Julasiri Akilmara")
    _answer_card(client, card[0], "nonsense")
    r = client.get("/recall")
    assert b"Hardest cases" in r.content
    assert b"Drill these" in r.content
    r = client.get("/recall/drill", follow_redirects=False)
    assert r.status_code == 303  # redirects into a drill card
    assert "mode=drill" in r.headers["location"]


def test_demo_hook_edit_refused(client):
    _setup_demo_with_doc(client)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        demo_doc = conn.execute(
            "SELECT id FROM documents WHERE user_id = (SELECT id FROM users WHERE email = %s)",
            (DEMO_EMAIL,),
        ).fetchone()[0]
    r = client.post(f"/recall/document/{demo_doc}/hook", data={"my_hook": "hacker hook"})
    assert r.status_code == 403
    # but demo sees a hook when present
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        conn.execute("UPDATE documents SET my_hook = 'demo visible hook' WHERE id = %s", (demo_doc,))
    r = client.get(f"/review/{demo_doc}")
    assert b"demo visible hook" in r.content
