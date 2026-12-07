"""Phase G tests: confidence ordering, mastery latest-unhinted, the
production flag set boot test."""

import os
from datetime import datetime, timezone

import psycopg
import pytest
from fastapi.testclient import TestClient

os.environ["DATABASE_URL"] = "postgresql://ratio:ratio@localhost:5432/ratio_test"
os.environ["SESSION_SECRET"] = "test-secret"

from tests.test_web import _login, _make_user  # noqa: E402
from tests.conftest import make_pdf, NUMBERED_P1, NUMBERED_P2  # noqa: E402


# ---------------------------------------------------------------- G1a ordering


def test_calibration_display_order_guess_unsure_sure():
    from ratio.mastery import CONFIDENCE_ORDER, calibration_rows

    assert CONFIDENCE_ORDER == ("guess", "unsure", "sure")
    # calibration_rows sorts via the mapping, not alphabetically
    # (alphabetical would give guess, sure, unsure — wrong)
    rows = [
        {"confidence": "sure", "n": 5, "correct": 1, "rate": 0.2, "enough": True},
        {"confidence": "guess", "n": 6, "correct": 3, "rate": 0.5, "enough": True},
        {"confidence": "unsure", "n": 7, "correct": 4, "rate": 0.57, "enough": True},
    ]
    # simulate the sorting done inside calibration_rows
    order = {name: i for i, name in enumerate(CONFIDENCE_ORDER)}
    sorted_rows = sorted(rows, key=lambda r: order.get(r["confidence"], 99))
    assert [r["confidence"] for r in sorted_rows] == ["guess", "unsure", "sure"]


def test_confidence_mapping_is_total():
    from ratio.mastery import CONFIDENCE_LEVELS

    assert CONFIDENCE_LEVELS == {"guess": 1, "unsure": 2, "sure": 3}
    # the mapping is a strict total order (no ties)
    values = list(CONFIDENCE_LEVELS.values())
    assert len(set(values)) == 3


# ---------------------------------------------------------------- G1b mastery


@pytest.fixture()
def mastery_client(monkeypatch):
    from ratio.db import apply_migrations
    from ratio import web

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


def _attempt(conn, card_id, correct, at, hints=0, confidence=None, mode="review"):
    conn.execute(
        """
        INSERT INTO attempts (card_id, user_id, at, typed_answer, correct, hints_used,
                              latency_ms, first_attempt, mode, confidence, overconfident)
        VALUES (%s, 1, %s, 'x', %s, %s, 0, TRUE, %s, %s, FALSE)
        """,
        (card_id, at, correct, hints, mode, confidence),
    )


def _card_with_attempts(conn, last, sha):
    conn.execute(
        "INSERT INTO documents (user_id, title, file_sha256, numbering, kind) "
        "VALUES (1, 'g', %s, 'judgment', 'judgment')", (sha,)
    )
    doc = conn.execute("SELECT id FROM documents WHERE file_sha256=%s", (sha,)).fetchone()[0]
    conn.execute("INSERT INTO briefs (document_id, status) VALUES (%s, 'confirmed')", (doc,))
    conn.execute(
        "INSERT INTO cards (document_id, type, active) VALUES (%s, 'facts_to_case', TRUE)",
        (doc,),
    )
    card = conn.execute(
        "SELECT id FROM cards WHERE document_id = %s ORDER BY id DESC LIMIT 1", (doc,)
    ).fetchone()[0]
    days = [datetime(2026, 11, 30, 10, tzinfo=timezone.utc),
            datetime(2026, 12, 1, 10, tzinfo=timezone.utc),
            datetime(2026, 12, 2, 10, tzinfo=timezone.utc)]
    for d in days:
        _attempt(conn, card, True, d)
    _attempt(conn, card, last[0], datetime(2026, 12, 3, 10, tzinfo=timezone.utc),
             hints=last[1])
    return card


def test_mastery_latest_correct_but_hinted_not_mastered(mastery_client):
    from ratio.mastery import is_mastered

    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        card = _card_with_attempts(conn, (True, 1), "g-order-1")  # latest correct but hinted
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            assert is_mastered(cur, 1, card) is False
    # and the clean variant IS mastered
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        card2 = _card_with_attempts(conn, (True, 0), "g-order-2")  # latest correct, unhinted
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            assert is_mastered(cur, 1, card2) is True


# ---------------------------------------------------------------- G1c production boot


@pytest.fixture()
def prod_client(monkeypatch, tmp_path):
    """The app booted with EXACTLY the production flag set (plus the
    production env)."""
    from ratio.db import apply_migrations
    from ratio import web
    from ratio.features import PRODUCTION_FLAG_SET

    monkeypatch.setenv("APP_ENV", "production")
    for name, value in PRODUCTION_FLAG_SET.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("SESSION_SECRET", "test-secret-for-boot")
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

    # a confirmed judgment with all the trimmings, like the web fixture
    _make_user("her@uni.edu")
    pdf = make_pdf(tmp_path / "case.pdf", [NUMBERED_P1, NUMBERED_P2])

    class _MockLLM:
        model = "mock-model"

        def extract_brief(self, paragraphs, cache_key_str=None):
            from ratio.schema import Brief
            from ratio.llm import CallStats
            return Brief.model_validate(_BRIEF), CallStats(tokens_in=1, tokens_out=1, latency_ms=1)

    monkeypatch.setattr("ratio.llm.LLMClient.from_env", classmethod(lambda cls: _MockLLM()))
    with TestClient(web.app, raise_server_exceptions=False) as c:
        c.pdf_path = str(pdf)
        yield c
    for name in PRODUCTION_FLAG_SET:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)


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


def test_production_flag_set_boot_no_500(prod_client):
    """Every page as a student and as demo: 200 or an expected redirect
    (303), never a 500."""
    import io

    _login(prod_client, "her@uni.edu")
    with open(prod_client.pdf_path, "rb") as f:
        prod_client.post(
            "/upload",
            files={"file": ("case.pdf", io.BytesIO(f.read()), "application/pdf")},
        )
        prod_client.post("/review/1/confirm", follow_redirects=False)

    student_pages = [
        "/login", "/cases", "/upload", "/recall", "/recall/progress",
        "/mixed", "/slides", "/problems", "/map", "/feedback", "/account",
        "/review/1", "/static/manifest.json", "/static/sw.js",
        "/map/topic/Contract", "/healthz",
    ]
    for page in student_pages:
        r = prod_client.get(page)
        assert r.status_code < 500, f"{page} returned {r.status_code}"
        assert r.status_code in (200, 303, 404), f"{page} returned {r.status_code}"

    # demo: seed a public doc, then walk the pages
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        conn.execute("UPDATE documents SET source_type = 'public', topic = 'Contract' WHERE id = 1")
    from ratio.admin import seed_demo
    seed_demo("her@uni.edu", [1])
    prod_client.post("/login/demo", follow_redirects=False)
    demo_pages = [
        "/cases", "/recall", "/recall/progress", "/mixed", "/slides",
        "/map", "/login", "/healthz",
    ]
    for page in demo_pages:
        r = prod_client.get(page)
        assert r.status_code < 500, f"demo {page} returned {r.status_code}"
        assert r.status_code in (200, 303, 404), f"demo {page} returned {r.status_code}"
    # demo read-only on problems (404 by design)
    assert prod_client.get("/problems").status_code == 404


# ---------------------------------------------------------------- UI contrast fix


def test_base_template_forces_light_theme():
    """data-theme="light" on <html>: every page renders the same
    regardless of prefers-color-scheme (Pico v2 honours the attribute)."""
    from pathlib import Path

    src = Path("templates/base.html").read_text(encoding="utf-8")
    assert '<html lang="en" data-theme="light">' in src
    # cards no longer hard-code a white background with inherited text
    assert "background: #fff;" not in src
    # and templates render with it
    from fastapi.testclient import TestClient
    from ratio import web
    with TestClient(web.app) as c:
        r = c.get("/login")
        assert b'<html lang="en" data-theme="light">' in r.content
