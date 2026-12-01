"""Web app tests: upload flow with mocked LLM, dedupe, edit protection,
per-user isolation. Runs against the ratio_test Postgres database."""

import os

import psycopg
import pytest
from fastapi.testclient import TestClient

os.environ["DATABASE_URL"] = "postgresql://ratio:ratio@localhost:5432/ratio_test"
os.environ["SESSION_SECRET"] = "test-secret"

from tests.conftest import make_pdf, NUMBERED_P1, NUMBERED_P2  # noqa: E402


@pytest.fixture()
def client(monkeypatch):
    from ratio.db import apply_migrations
    from ratio import web

    # fresh schema per run (tables are IF NOT EXISTS; truncate data instead)
    apply_migrations()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        for table in (
            "brief_fields", "briefs", "paragraphs", "documents", "events",
            "llm_calls", "users", "schema_migrations",
        ):
            conn.execute(f"TRUNCATE {table} RESTART IDENTITY CASCADE")
        # re-record migrations so startup doesn't re-apply
        conn.execute(
            "INSERT INTO schema_migrations (name) VALUES ('001_init.sql'), ('002_events_llm_calls.sql')"
        )

    # mock the LLM: a valid brief whose quotes match the fixture paragraphs
    from ratio.schema import Brief
    from ratio.llm import CallStats

    mock_brief = Brief.model_validate({
        "case_name": {"value": "A v B", "para_no": 1,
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
        "ratio": {"value": "Irrationality", "para_no": 4,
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


def _make_user(email: str, password: str = "password123") -> None:
    from argon2 import PasswordHasher

    ph = PasswordHasher()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        conn.execute(
            "INSERT INTO users (email, password_hash) VALUES (%s, %s)",
            (email, ph.hash(password)),
        )


def _login(client, email, password="password123"):
    r = client.post("/login", data={"email": email, "password": password}, follow_redirects=False)
    assert r.status_code == 303
    return r


def _upload(client, pdf_bytes=None):
    import io

    if pdf_bytes is None:
        pdf_bytes = make_pdf_bytes([NUMBERED_P1, NUMBERED_P2])
    r = client.post(
        "/upload",
        files={"file": ("case.pdf", io.BytesIO(pdf_bytes), "application/pdf")},
        follow_redirects=False,
    )
    return r


def make_pdf_bytes(pages):
    import io

    from tests.conftest import make_pdf as _make
    import tempfile
    from pathlib import Path

    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        _make(Path(tmp.name), pages)
        return Path(tmp.name).read_bytes()


def test_upload_to_brief_flow(client):
    _make_user("her@uni.edu")
    _login(client, "her@uni.edu")
    r = _upload(client)
    assert r.status_code == 200
    assert b"Extracting" in r.content

    # background task ran inside TestClient (lifespan-managed)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        row = conn.execute(
            """
            SELECT b.status,
                   (SELECT count(*) FROM brief_fields f WHERE f.brief_id = b.id),
                   (SELECT count(*) FROM brief_fields f
                     WHERE f.brief_id = b.id AND f.verify_status = 'verified')
            FROM briefs b
            """
        ).fetchone()
    assert row[0] == "draft"
    assert row[1] == 10  # 8 single fields + 1 issue + 1 obiter
    assert row[2] == 10

    # events: login, upload, extraction_done
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        types = [r[0] for r in conn.execute("SELECT type FROM events ORDER BY id").fetchall()]
        assert "login" in types and "upload" in types and "extraction_done" in types
        llm = conn.execute(
            "SELECT tokens_in, tokens_out, ok FROM llm_calls"
        ).fetchone()
    assert llm == (100, 50, True)

    # review screen renders with statuses and paragraphs
    r = client.get("/review/1")
    assert r.status_code == 200
    assert b"Verified" in r.content
    assert b"I allow the application" in r.content
    assert b"para-4" in r.content  # anchor present
    page_text = " ".join(r.text.split())
    assert "10 of 10 verified" in page_text  # progress line


def test_dedupe_same_pdf_opens_existing_brief(client):
    _make_user("her@uni.edu")
    _login(client, "her@uni.edu")
    same_bytes = make_pdf_bytes([NUMBERED_P1, NUMBERED_P2])
    _upload(client, pdf_bytes=same_bytes)
    # second upload of the identical bytes: redirect to review, no new document
    r = _upload(client, pdf_bytes=same_bytes)
    assert r.status_code == 303
    assert r.headers["location"] == "/review/1"
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        count = conn.execute("SELECT count(*) FROM documents").fetchone()[0]
        briefs = conn.execute("SELECT count(*) FROM briefs").fetchone()[0]
    assert count == 1
    assert briefs == 1


def test_edited_field_survives_re_extraction(client, monkeypatch):
    _make_user("her@uni.edu")
    _login(client, "her@uni.edu")
    _upload(client)

    # she edits the holding
    r = client.post("/review/1/edit", data={"name": "holding", "value": "Appeal allowed with costs"})
    assert r.status_code == 200

    # re-extraction (retry): LLM returns the original value again
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        conn.execute("UPDATE briefs SET status = 'failed', error = 'x' WHERE document_id = 1")
    r = client.post("/retry/1", follow_redirects=False)
    assert r.status_code == 200

    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        row = conn.execute(
            "SELECT value, original_value, edited_by_user FROM brief_fields "
            "WHERE name = 'holding' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert row[0] == "Appeal allowed with costs"  # her edit kept
    assert row[1] == "Allowed"  # original preserved
    assert row[2] is True

    # unedited fields take the fresh extraction value
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        row = conn.execute(
            "SELECT edited_by_user FROM brief_fields WHERE name = 'ratio' "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert row[0] is False


def test_user_isolation(client):
    _make_user("a@uni.edu")
    _make_user("b@uni.edu")
    _login(client, "a@uni.edu")
    _upload(client)

    # b cannot see a's document
    _login(client, "b@uni.edu")
    r = client.get("/review/1")
    assert r.status_code == 404
    r = client.get("/upload/status/1")
    assert r.status_code == 404
    r = client.post("/review/1/edit", data={"name": "holding", "value": "hack"})
    assert r.status_code == 404
    r = client.post("/review/1/confirm", follow_redirects=False)
    assert r.status_code == 404
    r = client.post("/retry/1")
    assert r.status_code == 404

    # b's case list is empty
    r = client.get("/cases")
    assert b"Nothing here yet" in r.content


def test_bad_login(client):
    _make_user("her@uni.edu")
    r = client.post("/login", data={"email": "her@uni.edu", "password": "wrong"})
    assert r.status_code == 401
    assert b"Wrong email or password" in r.content


def test_unauthenticated_redirected(client):
    r = client.get("/cases", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"


def test_scanned_pdf_friendly_error(client):
    _make_user("her@uni.edu")
    _login(client, "her@uni.edu")
    import io

    scanned = make_pdf_bytes([[""], [""]])
    r = client.post(
        "/upload",
        files={"file": ("scan.pdf", io.BytesIO(scanned), "application/pdf")},
    )
    assert r.status_code == 200
    assert b"scanned copy" in r.content
    assert b"Traceback" not in r.content


def test_looks_right_records_event(client):
    _make_user("her@uni.edu")
    _login(client, "her@uni.edu")
    _upload(client)
    # resolve an amber field (quote deliberately broken so it's unverified)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        conn.execute(
            "UPDATE brief_fields SET verify_status = 'unverified: quote not in paragraph' "
            "WHERE name = 'holding'"
        )
    r = client.post("/review/1/looks-right", data={"name": "holding"})
    assert r.status_code == 200
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        row = conn.execute(
            "SELECT type, payload FROM events WHERE type = 'field_resolved'"
        ).fetchone()
    assert row is not None
    assert row[1]["field"] == "holding"
    assert row[1]["choice"] == "looks_right"
    # resolving a field of a document she does not own: 404
    _make_user("b@uni.edu")
    _login(client, "b@uni.edu")
    r = client.post("/review/1/looks-right", data={"name": "holding"})
    assert r.status_code == 404


def test_stuck_processing_brief_marked_failed_on_startup(client):
    _make_user("her@uni.edu")
    _login(client, "her@uni.edu")
    _upload(client)
    # simulate a brief stuck in processing for over 10 minutes
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        conn.execute(
            """
            UPDATE briefs SET status = 'processing',
                started_at = now() - interval '15 minutes'
            WHERE document_id = 1
            """
        )
    # restart the app (lifespan startup runs the recovery)
    from ratio import web
    web.startup()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        status, error = conn.execute(
            "SELECT status, error FROM briefs WHERE document_id = 1"
        ).fetchone()
    assert status == "failed"
    assert error is not None and "retry" in error.lower()


def test_llm_failure_marks_brief_failed_with_friendly_message(client, monkeypatch):
    _make_user("her@uni.edu")
    _login(client, "her@uni.edu")

    from ratio.llm import LlmError

    class _BrokenLLM:
        model = "mock-model"

        def extract_brief(self, paragraphs, cache_key_str=None):
            raise LlmError("boom")

    monkeypatch.setattr("ratio.llm.LLMClient.from_env", classmethod(lambda cls: _BrokenLLM()))
    r = _upload(client)
    assert r.status_code == 200  # progress page renders
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        status, error = conn.execute(
            "SELECT status, error FROM briefs WHERE document_id = 1"
        ).fetchone()
        llm_ok = conn.execute("SELECT ok FROM llm_calls ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert status == "failed"
    assert "AI service" in error
    assert llm_ok is False
    # friendly retry UI on status poll
    r = client.get("/upload/status/1")
    assert b"Retry" in r.content
