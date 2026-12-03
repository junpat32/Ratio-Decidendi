"""Phase 2 tests: grounded AI grading for case_to_principle (LLM mocked)."""

import json
import os

import psycopg
import pytest
from fastapi.testclient import TestClient

os.environ["DATABASE_URL"] = "postgresql://ratio:ratio@localhost:5432/ratio_test"
os.environ["SESSION_SECRET"] = "test-secret"

from ratio.grader import (  # noqa: E402
    grade_answer,
    grade_score,
    is_correct,
    verify_elements,
    RatioElement,
)
from tests.test_web import _login, _make_user, _upload  # noqa: E402

RATIO_TEXT = (
    "A court is only functus officio once a single order encompassing both the "
    "liability and quantum stages has been drawn up and sealed. Because the "
    "parties had agreed to postpone perfection until the close of both stages, "
    "the judge retained the liberty to correct his judgment. The justice of "
    "the case turned on a question of fact, not any novel question of law."
)

ELEMENTS_OK = [
    {"label": "Functus only on sealing", "quote": "functus officio once a single order encompassing both the liability and quantum stages has been drawn up and sealed"},
    {"label": "Postponement preserves liberty", "quote": "the parties had agreed to postpone perfection until the close of both stages"},
    {"label": "Question of fact", "quote": "turned on a question of fact, not any novel question of law"},
]

ELEMENTS_BAD_QUOTE = ELEMENTS_OK + [
    {"label": "Invented element", "quote": "the court loves puppies and ice cream"},  # not in ratio
]


class _FakeMessage:
    def __init__(self, content):
        self.content = content


class _FakeChoice:
    def __init__(self, content):
        self.message = _FakeMessage(content)


class _FakeResponse:
    def __init__(self, content):
        self.choices = [_FakeChoice(content)]


class _FakeCompletions:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        if callable(step):
            return step(kwargs)
        return _FakeResponse(step)


class _FakeLLM:
    model = "mock-model"

    def __init__(self, script):
        self.chat = type("Chat", (), {})()
        self.chat.completions = _FakeCompletions(script)

    def extract_brief(self, paragraphs, cache_key_str=None):
        from ratio.schema import Brief
        from ratio.llm import CallStats
        brief = Brief.model_validate(MOCK_BRIEF)
        return brief, CallStats(tokens_in=100, tokens_out=50, latency_ms=5)


MOCK_BRIEF = {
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
    "ratio": {"value": RATIO_TEXT, "para_no": 4,
              "quote": "The issue is whether the refusal was irrational."},
    "issues": [{"value": "Irrational?", "para_no": 4,
                "quote": "The issue is whether the refusal was irrational."}],
    "obiter": [{"value": "Costs", "para_no": 5, "quote": "There is no order as to costs."}],
    "decision_type": "unanimous",
    "dissent_present": False,
}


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
        conn.execute(
            "INSERT INTO schema_migrations (name) SELECT name FROM generate_series(1,1) g, "
            "unnest(ARRAY['001_init.sql','002_events_llm_calls.sql','003_recall.sql',"
            "'004_uniqueness_history.sql','005_demo_feedback.sql','006_cards_survive_documents.sql',"
            "'007_hook_drill.sql','008_ratio_elements.sql']) AS name"
        )
    from ratio import llm as llm_mod
    from ratio import grader as grader_mod

    # element extraction happens at confirm; grading on submit
    extraction = json.dumps({"elements": ELEMENTS_BAD_QUOTE})
    llm_for_confirm = _FakeLLM([extraction])

    monkeypatch.setattr(
        llm_mod.LLMClient, "from_env", classmethod(lambda cls: llm_for_confirm)
    )
    with TestClient(web.app) as c:
        yield c


def _setup_confirmed(client):
    _make_user("her@uni.edu")
    _login(client, "her@uni.edu")
    _upload(client)
    client.post("/review/1/confirm", follow_redirects=False)


def _elements_in_db():
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        return conn.execute(
            "SELECT label, verified FROM ratio_elements WHERE document_id = 1 ORDER BY id"
        ).fetchall()


# --- element extraction --------------------------------------------------------


def test_failing_element_quotes_are_dropped(client):
    _setup_confirmed(client)
    rows = _elements_in_db()
    # the invented quote was dropped; the 3 verbatim ones kept, verified
    assert [r[0] for r in rows] == [e["label"] for e in ELEMENTS_OK]
    assert all(r[1] is True for r in rows)


def test_fewer_than_two_elements_falls_back_to_self_grade(client):
    # only one verbatim element survives -> no elements stored
    from ratio.grader import generate_ratio_elements
    one_good = [RatioElement(label="l", quote="functus officio once a single order")]
    kept = verify_elements(one_good + [RatioElement(label="x", quote="not present")], RATIO_TEXT)
    assert len(kept) == 1  # would fall back

    # and end-to-end: empty extraction -> no elements, card self-grades
    from ratio import llm as llm_mod
    from ratio.grader import generate_ratio_elements as gen
    import psycopg as p
    _setup_confirmed(client)  # already generated 3 elements in fixture flow
    # simulate regeneration with a broken LLM: wipe + fail
    with p.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        conn.execute("DELETE FROM ratio_elements WHERE document_id = 1")
    broken = _FakeLLM([RuntimeError("nope")])
    llm_mod.LLMClient.from_env = classmethod(lambda cls: broken)
    with p.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE briefs SET status = 'confirmed' WHERE document_id = 1")
        result = gen(conn, 1, 1, 1)
        conn.rollback()
    assert result is None
    assert _elements_in_db() == []


# --- scoring --------------------------------------------------------------------


def test_scoring_threshold():
    # 3 elements: covered+covered+missing = 2/3 -> pass
    assert is_correct({"1": "covered", "2": "covered", "3": "missing"})
    # covered+missing+missing = 1/3 -> fail
    assert not is_correct({"1": "covered", "2": "missing", "3": "missing"})
    # partly everywhere = 1.5/3 = 0.5 -> fail
    assert not is_correct({"1": "partly", "2": "partly", "3": "partly"})
    # covered + partly + missing = 1.5/3 -> fail
    assert not is_correct({"1": "covered", "2": "partly", "3": "missing"})
    # covered + covered + partly = 2.5/3 -> pass
    assert is_correct({"1": "covered", "2": "covered", "3": "partly"})
    assert grade_score({"1": "covered", "2": "covered"}) == (2.0, 2)


# --- grading route ---------------------------------------------------------------


def _principle_card_id():
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        return conn.execute(
            "SELECT id FROM cards WHERE document_id = 1 AND type = 'case_to_principle'"
        ).fetchone()[0]


def test_ai_grade_full_flow_with_override(client, monkeypatch):
    _setup_confirmed(client)
    card_id = _principle_card_id()

    # grading LLM: 2 covered, 1 missing -> correct (2/3)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        element_ids = [str(r[0]) for r in conn.execute(
            "SELECT id FROM ratio_elements WHERE document_id = 1 ORDER BY id"
        ).fetchall()]
    grade_json = json.dumps({"grades": {
        element_ids[0]: "covered",
        element_ids[1]: "covered",
        element_ids[2]: "missing",
    }})
    grading_llm = _FakeLLM([grade_json])
    from ratio import llm as llm_mod
    monkeypatch.setattr(llm_mod.LLMClient, "from_env", classmethod(lambda cls: grading_llm))

    r = client.post(f"/recall/card/{card_id}/ai-grade",
                    data={"typed_answer": "the court is functus officio only after the "
                                          "order is sealed and the case is a question of fact",
                          "hints_used": 0, "latency_ms": 500})
    assert r.status_code == 200
    assert b"Covered the principle" in r.content  # AI marked it correct
    assert b"I was wrong" in r.content  # override offered

    # she overrides to wrong: scheduling uses her final decision
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        state_before = conn.execute(
            "SELECT box FROM card_state WHERE card_id = %s", (card_id,)
        ).fetchone()
    r = client.post(f"/recall/card/{card_id}/final-decision",
                    data={"final": "wrong", "ai_decision": "true",
                          "typed_answer": "her answer", "hints_used": 0,
                          "latency_ms": 500},
                    follow_redirects=False)
    assert r.status_code == 303
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        attempt = conn.execute(
            "SELECT correct, ai_decision, final_decision, overridden "
            "FROM attempts WHERE card_id = %s", (card_id,)
        ).fetchone()
        box = conn.execute("SELECT box FROM card_state WHERE card_id = %s", (card_id,)).fetchone()
    assert attempt[0] is False        # her decision: wrong
    assert attempt[1] is True         # AI said correct
    assert attempt[2] is False        # final: wrong
    assert attempt[3] is True         # overridden
    assert box[0] == 1                # wrong -> box 1


def test_ai_grade_timeout_falls_back(client, monkeypatch):
    _setup_confirmed(client)
    card_id = _principle_card_id()
    slow = _FakeLLM([TimeoutError("timed out")])
    from ratio import llm as llm_mod
    monkeypatch.setattr(llm_mod.LLMClient, "from_env", classmethod(lambda cls: slow))

    r = client.post(f"/recall/card/{card_id}/ai-grade",
                    data={"typed_answer": "the court is functus officio only after the "
                                          "order is sealed and the case is a question of fact",
                          "hints_used": 0, "latency_ms": 500})
    assert r.status_code == 200
    assert b"self-grade" in r.content  # friendly fallback
    # nothing recorded yet (waiting for her decision)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        attempts = conn.execute(
            "SELECT count(*) FROM attempts WHERE card_id = %s", (card_id,)
        ).fetchone()[0]
    assert attempts == 0


def test_ai_grade_too_short_answer_falls_back(client):
    _setup_confirmed(client)
    card_id = _principle_card_id()
    r = client.post(f"/recall/card/{card_id}/ai-grade",
                    data={"typed_answer": "too short", "hints_used": 0, "latency_ms": 100})
    assert r.status_code == 200
    assert b"self-grade" in r.content


def test_demo_ai_grade_cap(client, monkeypatch):
    from ratio.db import connect

    _make_user("her@uni.edu")
    _login(client, "her@uni.edu")
    _upload(client)
    client.post("/review/1/confirm", follow_redirects=False)
    # seed demo with this doc
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        conn.execute("UPDATE documents SET source_type = 'public' WHERE id = 1")
    from ratio.admin import seed_demo
    seed_demo("her@uni.edu", [1])
    client.post("/login/demo", follow_redirects=False)

    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        demo_doc = conn.execute(
            "SELECT id FROM documents WHERE user_id = (SELECT id FROM users WHERE email = 'demo@ratio.app')"
        ).fetchone()[0]
        demo_id = conn.execute(
            "SELECT id FROM users WHERE email = 'demo@ratio.app'"
        ).fetchone()[0]
        card_id = conn.execute(
            "SELECT id FROM cards WHERE document_id = %s AND type = 'case_to_principle'", (demo_doc,)
        ).fetchone()[0]
        # pretend the demo already used its 20 AI grades today
        for _ in range(20):
            conn.execute(
                "INSERT INTO events (user_id, type) VALUES (%s, 'ai_grade')", (demo_id,)
            )

    grade_json = json.dumps({"grades": {"1": "covered", "2": "covered", "3": "covered"}})
    grading_llm = _FakeLLM([grade_json])
    from ratio import llm as llm_mod
    monkeypatch.setattr(llm_mod.LLMClient, "from_env", classmethod(lambda cls: grading_llm))

    r = client.post(f"/recall/card/{card_id}/ai-grade",
                    data={"typed_answer": "the court is functus officio only after the "
                                          "order is sealed and the case is a question of fact",
                          "hints_used": 0, "latency_ms": 500})
    assert r.status_code == 200
    assert b"daily AI grading limit" in r.content  # capped -> self-grade
    # and no ai_grade event was logged for the capped call
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        count = conn.execute(
            "SELECT count(*) FROM events WHERE user_id = %s AND type = 'ai_grade' AND at::date = CURRENT_DATE",
            (demo_id,),
        ).fetchone()[0]
    assert count == 20


def test_grade_answer_invalid_json_returns_none():
    class _Broken:
        model = "m"

        class chat:  # noqa
            class completions:
                @staticmethod
                def create(**kw):
                    raise json.JSONDecodeError("bad", "x", 0)

    elements = [{"id": 1, "label": "a", "quote": "q"}, {"id": 2, "label": "b", "quote": "r"}]
    assert grade_answer(_Broken(), elements, "some answer") is None


def test_grader_override_rate_metric(client, monkeypatch):
    _setup_confirmed(client)
    card_id = _principle_card_id()
    # one AI-graded attempt with an override
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        conn.execute(
            """
            INSERT INTO attempts (card_id, user_id, typed_answer, correct, ai_decision,
                                  final_decision, overridden)
            VALUES (%s, 1, 'x', TRUE, TRUE, FALSE, TRUE)
            """,
            (card_id,),
        )
    from ratio.metrics import grader_override_rate
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            rate = grader_override_rate(cur, 1)
    assert rate["ai_graded"] == 1
    assert rate["overridden"] == 1
    assert rate["override_rate"] == 1.0
    assert rate["overridden_to_wrong"] == 1
