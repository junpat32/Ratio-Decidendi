"""PHASE D tests: problem-question practice (FEATURE_PROBLEMS, LLM mocked)."""

import io
import json
import os

import psycopg
import pytest
from fastapi.testclient import TestClient

os.environ["DATABASE_URL"] = "postgresql://ratio:ratio@localhost:5432/ratio_test"
os.environ["SESSION_SECRET"] = "test-secret"

from tests.test_web import _login, _make_user  # noqa: E402


class _FakeChoice:
    def __init__(self, content):
        self.message = type("M", (), {"content": content})()


class _FakeResponse:
    def __init__(self, content):
        self.choices = [_FakeChoice(content)]


class _ScriptLLM:
    """Yields queued responses for chat.completions.create; also serves
    extract_brief (unused here)."""

    model = "mock-model"

    def __init__(self, responses):
        self.responses = list(responses)

    @property
    def chat(self):
        outer = self

        class _Completions:
            def create(self, **kwargs):
                step = outer.responses.pop(0)
                if isinstance(step, Exception):
                    raise step
                if callable(step):
                    return _FakeResponse(step(kwargs))
                return _FakeResponse(step)

        class _Chat:
            completions = _Completions()

        return _Chat()

    def extract_brief(self, paragraphs, cache_key_str=None):
        from ratio.schema import Brief
        from ratio.llm import CallStats
        return Brief.model_validate(_BRIEF), CallStats(tokens_in=1, tokens_out=1, latency_ms=1)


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

# her confirmed case: id 1 (the fixture inserts it)
ISSUE_PROPOSAL_OK = json.dumps({"issues": [
    {"label": "Whether the presumption was rebutted",
     "linked_kind": "case", "linked_id": 1},
    {"label": "Foreign id", "linked_kind": "case", "linked_id": 999},   # dropped
    {"label": "Wrong kind", "linked_kind": "statute", "linked_id": 1},  # dropped
]})

GRADE_OK = json.dumps({"marks": {
    "1": {"spotted": "yes", "rule_stated": "partly", "applied_to_facts": "no",
          "conclusion": "no"},
}})


@pytest.fixture()
def client(monkeypatch):
    from ratio.db import apply_migrations
    from ratio import web

    monkeypatch.setenv("FEATURE_PROBLEMS", "on")
    apply_migrations()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        for table in (
            "problem_attempts", "problem_issues", "problems",
            "pretest_questions", "slide_items", "ratio_elements", "feedback",
            "attempts", "card_state", "cards", "subject_settings",
            "brief_fields", "briefs", "paragraphs", "documents", "events",
            "llm_calls", "users", "schema_migrations",
        ):
            conn.execute(f"TRUNCATE {table} RESTART IDENTITY CASCADE")
    _make_user("her@uni.edu")
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        # one confirmed case: doc 1 with a ratio field (user 1 = her)
        conn.execute(
            "INSERT INTO documents (user_id, title, file_sha256, numbering, kind, short_name) "
            "VALUES (1, 'c', 'probtest0001', 'judgment', 'judgment', 'PP v Julasiri')"
        )
        conn.execute(
            "INSERT INTO briefs (document_id, status, model, prompt_version) "
            "VALUES (1, 'confirmed', 'mock', 'test')"
        )
        conn.execute(
            "INSERT INTO brief_fields (brief_id, name, value, para_no, quote, verify_status, position) "
            "VALUES (1, 'ratio', 'A court is functus officio once the order is sealed.', 1, 'x', 'verified', 0)"
        )
    llm = _ScriptLLM([])
    monkeypatch.setattr("ratio.llm.LLMClient.from_env", classmethod(lambda cls: llm))
    with TestClient(web.app) as c:
        c.llm = llm
        yield c
    monkeypatch.delenv("FEATURE_PROBLEMS", raising=False)


def _create_problem(client, question="Adam is charged with trafficking…"):
    client.llm.responses.append(ISSUE_PROPOSAL_OK)
    client.post("/login", data={"email": "her@uni.edu", "password": "password123"},
                follow_redirects=False)
    return client.post("/problems/new", data={
        "text": question, "subject": "Criminal Law", "time_limit_minutes": "0",
    }, follow_redirects=False)


# --- issue checklist grounding -----------------------------------------------------


def test_invalid_links_dropped_valid_kept(client):
    r = _create_problem(client)
    assert r.status_code == 303
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        issues = conn.execute(
            "SELECT label, linked_id FROM problem_issues WHERE active"
        ).fetchall()
    # only the proposal linking to HER confirmed case survives
    assert issues == [("Whether the presumption was rebutted", 1)]


def test_no_valid_issues_message(client):
    client.llm.responses.append(json.dumps({"issues": [
        {"label": "Foreign", "linked_kind": "case", "linked_id": 42},
    ]}))
    client.post("/login", data={"email": "her@uni.edu", "password": "password123"},
                follow_redirects=False)
    client.post("/problems/new", data={"text": "q", "subject": "", "time_limit_minutes": "0"},
                follow_redirects=False)
    r = client.get("/problems/1")
    assert r.status_code == 200
    assert b"couldn't match this question to your materials" in r.content
    assert b"Add issues yourself" in r.content


def test_checklist_banner(client):
    _create_problem(client)
    r = client.get("/problems/1")
    assert b"This checklist only uses your confirmed materials." in r.content


def test_user_can_add_own_issue_with_validated_id(client):
    _create_problem(client)
    r = client.post("/problems/1/issues/add", data={
        "label": "My issue", "linked_kind": "case", "linked_id": 1,
    }, follow_redirects=False)
    assert r.status_code == 303
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        row = conn.execute(
            "SELECT source, linked_id FROM problem_issues WHERE label = 'My issue'"
        ).fetchone()
    assert row == ("user", 1)
    # invalid id refused
    r = client.post("/problems/1/issues/add", data={
        "label": "Bad", "linked_kind": "case", "linked_id": 77,
    })
    assert r.status_code == 404


# --- grading + feedback -------------------------------------------------------------


def test_feedback_renders_confirmed_text_and_templates(client):
    _create_problem(client)
    client.llm.responses.append(GRADE_OK)
    r = client.post("/problems/1/submit", data={
        "answer_text": "The court is only functus once sealed, so the judge could correct it.",
    })
    assert r.status_code == 200
    # her confirmed ratio is quoted on the feedback screen
    assert b"functus officio once the order is sealed" in r.content
    # marks rendered, templated
    assert b"Spotted:" in r.content
    assert b"partly" in r.content
    # banners
    assert b"Practice feedback, not a grade." in r.content
    # no free-form AI text: nothing outside the known labels
    assert b"In my opinion" not in r.content
    # attempt stored
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        row = conn.execute(
            "SELECT fallback, ai_result_json FROM problem_attempts"
        ).fetchone()
    assert row[0] is False
    assert row[1]["1"]["spotted"] == "yes"


def test_unknown_issue_ids_in_grading_rejected(client):
    _create_problem(client)
    grading = json.dumps({"marks": {
        "1": {"spotted": "yes", "rule_stated": "yes", "applied_to_facts": "yes",
              "conclusion": "yes"},
        "999": {"spotted": "yes", "rule_stated": "yes", "applied_to_facts": "yes",
                "conclusion": "yes"},  # unknown -> rejected
    }})
    client.llm.responses.append(grading)
    r = client.post("/problems/1/submit", data={"answer_text": "my answer " * 3})
    assert r.status_code == 200
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        row = conn.execute("SELECT ai_result_json FROM problem_attempts").fetchone()
    assert set(row[0].keys()) == {"1"}  # only the known issue stored


def test_fallback_on_timeout(client):
    _create_problem(client)
    client.llm.responses.append(TimeoutError("timed out"))
    r = client.post("/problems/1/submit", data={"answer_text": "my answer " * 3})
    assert r.status_code == 200
    assert b"Self-review mode" in r.content
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        row = conn.execute("SELECT fallback, ai_result_json FROM problem_attempts").fetchone()
        events = conn.execute(
            "SELECT count(*) FROM events WHERE type = 'problem_grading_failed'"
        ).fetchone()[0]
    assert row[0] is True
    assert row[1] is None
    assert events == 1


def test_fallback_on_invalid_json(client):
    _create_problem(client)
    client.llm.responses.append("not json {{{")
    r = client.post("/problems/1/submit", data={"answer_text": "my answer " * 3})
    assert r.status_code == 200
    assert b"Self-review mode" in r.content


def test_override_logged(client):
    _create_problem(client)
    client.llm.responses.append(GRADE_OK)
    client.post("/problems/1/submit", data={"answer_text": "my answer " * 3})
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        issue_id = conn.execute(
            "SELECT id FROM problem_issues WHERE active LIMIT 1"
        ).fetchone()[0]
        attempt_id = conn.execute(
            "SELECT id FROM problem_attempts LIMIT 1"
        ).fetchone()[0]
    r = client.post(f"/problems/1/attempt/{attempt_id}/override",
                    data={"issue_id": issue_id})
    assert r.status_code == 200
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        row = conn.execute(
            "SELECT overrides_json FROM problem_attempts WHERE id = %s", (attempt_id,)
        ).fetchone()
        events = conn.execute(
            "SELECT count(*) FROM events WHERE type = 'problem_override'"
        ).fetchone()[0]
    assert row[0] == {str(issue_id): True}
    assert events == 1


# --- access control -----------------------------------------------------------------


def test_owner_only_and_demo_hidden(client):
    _make_user("other@uni.edu")
    _create_problem(client)
    # another user cannot see it
    client.post("/login", data={"email": "other@uni.edu", "password": "password123"},
                follow_redirects=False)
    assert client.get("/problems/1").status_code == 404
    assert client.post("/problems/1/submit",
                       data={"answer_text": "x"}).status_code in (403, 404)
    # demo cannot see or create problems at all
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        conn.execute(
            "INSERT INTO users (email, password_hash, role) VALUES ('demo@ratio.app', 'x', 'demo')"
        )
    client.post("/login/demo", follow_redirects=False)
    assert client.get("/problems").status_code == 404
    assert client.get("/problems/new").status_code == 404
    assert client.get("/problems/1").status_code == 404


# --- no writes on GET ----------------------------------------------------------------


def test_no_writes_on_get(client):
    """GET requests across the app cause zero inserts or updates."""
    _create_problem(client)
    client.llm.responses.append(GRADE_OK)
    client.post("/problems/1/submit", data={"answer_text": "my answer " * 3})
    client.post("/login", data={"email": "her@uni.edu", "password": "password123"},
                follow_redirects=False)

    COUNT_SQL = (
        "SELECT (SELECT count(*) FROM problems) + (SELECT count(*) FROM problem_issues) "
        "+ (SELECT count(*) FROM problem_attempts) + (SELECT count(*) FROM events) "
        "+ (SELECT count(*) FROM attempts) + (SELECT count(*) FROM card_state) "
        "+ (SELECT count(*) FROM cards)"
    )
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        before = conn.execute(COUNT_SQL).fetchone()[0]

    get_routes = [
        "/", "/cases", "/upload", "/recall", "/recall/progress", "/mixed",
        "/slides", "/problems", "/problems/1", "/problems/1/answer",
        "/feedback", "/account",
    ]
    for path in get_routes:
        client.get(path)

    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        after = conn.execute(COUNT_SQL).fetchone()[0]
    assert after == before  # zero inserts/updates across every GET


# --- flag off --------------------------------------------------------------------------


@pytest.fixture()
def client_problems_off(monkeypatch):
    from ratio.db import apply_migrations
    from ratio import web

    monkeypatch.setenv("FEATURE_PROBLEMS", "off")
    apply_migrations()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        for table in (
            "problem_attempts", "problem_issues", "problems",
            "pretest_questions", "slide_items", "ratio_elements", "feedback",
            "attempts", "card_state", "cards", "subject_settings",
            "brief_fields", "briefs", "paragraphs", "documents", "events",
            "llm_calls", "users", "schema_migrations",
        ):
            conn.execute(f"TRUNCATE {table} RESTART IDENTITY CASCADE")
    _make_user("her@uni.edu")
    with TestClient(web.app) as c:
        yield c
    monkeypatch.delenv("FEATURE_PROBLEMS", raising=False)


def test_flag_off_no_nav_404_unchanged(client_problems_off):
    client_problems_off.post("/login",
                             data={"email": "her@uni.edu", "password": "password123"},
                             follow_redirects=False)
    r = client_problems_off.get("/cases")
    assert b'href="/problems"' not in r.content   # nav hidden
    assert client_problems_off.get("/problems").status_code == 404
    assert client_problems_off.get("/problems/new").status_code == 404
    assert client_problems_off.post("/problems/new",
                                    data={"text": "x"}).status_code == 404
    # everything else unchanged
    assert client_problems_off.get("/recall").status_code == 200
    assert client_problems_off.get("/mixed").status_code == 200
