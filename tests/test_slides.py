"""PHASE B tests: lecture slides (FEATURE_SLIDES, LLM mocked)."""

import io
import json
import os
from datetime import date, timedelta

import psycopg
import pytest
from fastapi.testclient import TestClient

os.environ["DATABASE_URL"] = "postgresql://ratio:ratio@localhost:5432/ratio_test"
os.environ["SESSION_SECRET"] = "test-secret"

from tests.test_web import _login, _make_user  # noqa: E402
from tests.conftest import make_pdf  # noqa: E402


SLIDE_PAGES = [
    [
        "Criminal Law Lecture 7",
        "\u2022 Trafficking under s 39B DDA 1952",
        "\u2022 Elements: possession, knowledge, quantity",
        "Presumption of knowledge under s 37",
    ],
    [
        "Case: Public Prosecutor v Julasiri",
        "Presumption rebutted where finding required",
    ],
]


def _slides_pdf(tmp_path):
    return make_pdf(tmp_path / "deck.pdf", SLIDE_PAGES)


class _FakeResponse:
    def __init__(self, content):
        from tests.test_llm import _FakeChoice

        self.choices = [_FakeChoice(content)]


class _ExtractionLLM:
    """Extraction mock: returns verbatim-quotable items per slide."""

    model = "mock-model"

    def __init__(self, items_by_slide):
        self.items_by_slide = items_by_slide

    def chat(self):
        raise AttributeError  # not used directly

    class chat_:  # noqa
        pass

    @property
    def chat(self):
        outer = self

        class _Completions:
            def create(self, **kwargs):
                prompt = kwargs["messages"][0]["content"]
                slide_no = _slide_no_from_prompt(prompt)
                items = outer.items_by_slide.get(slide_no, [])
                return _FakeResponse(json.dumps({"items": items}))

        class _Chat:
            completions = _Completions()

        return _Chat()

    def extract_brief(self, paragraphs, cache_key_str=None):
        from ratio.schema import Brief
        from ratio.llm import CallStats
        brief = Brief.model_validate(_JUDGMENT_BRIEF)
        return brief, CallStats(tokens_in=100, tokens_out=50, latency_ms=5)


def _slide_no_from_prompt(prompt):
    import re

    m = re.search(r"Slide (\d+):", prompt)
    return int(m.group(1)) if m else 0


_JUDGMENT_BRIEF = {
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
    "obiter": [],
    "decision_type": "unanimous",
    "dissent_present": False,
}

# items: slide 1 has a rule + definition + statute; slide 2 a case mention
# plus one item with a bad quote (not on the slide) to test dropping
GOOD_ITEMS = {
    1: [
        {"item_type": "rule", "name": "Trafficking under s 39B",
         "body": "possession, knowledge, quantity",
         "quote": "Elements: possession, knowledge, quantity"},
        {"item_type": "statute", "name": "s 39B DDA 1952",
         "body": "trafficking offence",
         "quote": "Trafficking under s 39B DDA 1952"},
        {"item_type": "definition", "name": "Presumption of knowledge",
         "body": "knowledge presumed under s 37",
         "quote": "Presumption of knowledge under s 37"},
    ],
    2: [
        {"item_type": "case", "name": "Public Prosecutor v Julasiri",
         "body": "presumption rebutted",
         "quote": "Presumption rebutted where finding required"},
        {"item_type": "rule", "name": "Invented rule",
         "body": "not on the slide",
         "quote": "This quote does not exist on any slide"},
    ],
}


@pytest.fixture()
def client(monkeypatch, tmp_path):
    from ratio.db import apply_migrations
    from ratio import web

    monkeypatch.setenv("FEATURE_SLIDES", "on")
    apply_migrations()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        for table in (
            "pretest_questions", "slide_items", "ratio_elements", "feedback",
            "attempts", "card_state", "cards", "subject_settings",
            "brief_fields", "briefs", "paragraphs", "documents", "events",
            "llm_calls", "users", "schema_migrations",
        ):
            conn.execute(f"TRUNCATE {table} RESTART IDENTITY CASCADE")

    extraction_llm = _ExtractionLLM(GOOD_ITEMS)
    monkeypatch.setattr(
        "ratio.llm.LLMClient.from_env", classmethod(lambda cls: extraction_llm)
    )

    # build a small slides pdf in samples-ish temp dir
    pdf_path = _slides_pdf(tmp_path)

    with TestClient(web.app) as c:
        c.pdf_path = str(pdf_path)
        yield c
    monkeypatch.delenv("FEATURE_SLIDES", raising=False)


def _upload_deck(client, lecture_date=""):
    _make_user("her@uni.edu")
    _login(client, "her@uni.edu")
    with open(client.pdf_path, "rb") as f:
        r = client.post(
            "/slides/upload",
            files={"file": ("lecture7.pdf", io.BytesIO(f.read()), "application/pdf")},
            data={"subject": "Criminal Law", "topic": "Trafficking",
                  "lecture_date": lecture_date},
            follow_redirects=False,
        )
    return r


# --- parsing ----------------------------------------------------------------------


def test_bullet_normalisation_lets_quote_verify():
    from ratio.slides import verify_slide_quote

    slide = "• Elements: possession, knowledge, quantity\n– Presumption of knowledge under s 37"
    # quote copied without the bullet
    assert verify_slide_quote("Elements: possession, knowledge, quantity", slide)
    assert verify_slide_quote("Presumption of knowledge under s 37", slide)
    # hyphen-broken words rejoin
    slide2 = "possession, knowl-\nedge, quantity"
    assert verify_slide_quote("possession, knowledge, quantity", slide2)
    # absent quote fails
    assert not verify_slide_quote("words that are not there", slide)


def test_image_only_deck_rejected(client, tmp_path):
    _make_user("her@uni.edu")
    _login(client, "her@uni.edu")
    blank = make_pdf(tmp_path / "blank.pdf", [[""], [""]])
    with open(str(blank), "rb") as f:
        r = client.post(
            "/slides/upload",
            files={"file": ("blank.pdf", io.BytesIO(f.read()), "application/pdf")},
            data={},
        )
    assert r.status_code == 200
    assert b"images only" in r.content
    assert b"PowerPoint" in r.content


def test_reading_order_top_to_bottom():
    from ratio.slides import _reading_order

    # two-column slide: left column lines 1,3 and right column lines 2,4
    # (by top position); reading order goes top band (left then right),
    # then the next band
    lines = [
        {"text": "left1", "top": 100, "bottom": 115, "x0": 50},
        {"text": "right2", "top": 100, "bottom": 115, "x0": 300},
        {"text": "left3", "top": 160, "bottom": 175, "x0": 50},
        {"text": "right4", "top": 160, "bottom": 175, "x0": 300},
    ]
    ordered = _reading_order(lines)
    assert [l["text"] for l in ordered] == ["left1", "right2", "left3", "right4"]


# --- extraction -------------------------------------------------------------------


def test_upload_extracts_and_drops_failed_quotes(client):
    r = _upload_deck(client)
    assert r.status_code == 200  # progress page
    # background extraction ran within the test client
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        items = conn.execute(
            "SELECT item_type, name, quote, verify_status FROM slide_items WHERE document_id = 1 ORDER BY position"
        ).fetchall()
        docs = conn.execute(
            "SELECT kind, subject, topic FROM documents WHERE id = 1"
        ).fetchone()
        slides = conn.execute(
            "SELECT label, text FROM paragraphs WHERE document_id = 1 ORDER BY para_no"
        ).fetchall()
        ev = conn.execute(
            "SELECT payload FROM events WHERE type = 'slides_extracted'"
        ).fetchone()
    # 5 raw items, 1 bad quote dropped -> 4 verified
    assert len(items) == 4
    assert all(i[3] == "verified" for i in items)
    assert [i[1] for i in items] == [
        "Trafficking under s 39B", "s 39B DDA 1952",
        "Presumption of knowledge", "Public Prosecutor v Julasiri",
    ]
    assert ev[0]["dropped"] == 1
    # document is a slides deck
    assert docs[0] == "slides"
    assert docs[1] == "Criminal Law"
    # units labelled Slide n
    assert slides[0][0] == "Slide 1"
    assert slides[1][0] == "Slide 2"


def test_cards_created_only_after_confirm(client):
    _upload_deck(client)  # draft state
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        cards = conn.execute("SELECT count(*) FROM cards WHERE document_id = 1").fetchone()[0]
    assert cards == 0  # cards only after confirm; pretest questions exist already

    # confirm: cards + pretest questions appear
    client.post("/slides/review/1/confirm", follow_redirects=False)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        cards = conn.execute(
            "SELECT type, count(*) FROM cards WHERE document_id = 1 GROUP BY type"
        ).fetchall()
        questions = conn.execute(
            "SELECT count(*) FROM pretest_questions WHERE document_id = 1"
        ).fetchone()[0]
        states = conn.execute(
            "SELECT due_on FROM card_state WHERE card_id IN (SELECT id FROM cards WHERE document_id = 1)"
        ).fetchall()
    assert dict(cards) == {
        "rule_to_elements": 1, "definition": 1, "statute": 1, "case_mention": 1,
    }
    assert questions == 4  # one per verified item (the invented rule was dropped)
    # cards scheduled from tomorrow (no lecture date)
    tomorrow = date.today() + timedelta(days=1)
    assert all(s[0] == tomorrow for s in states)


def test_cards_scheduled_from_future_lecture_date(client):
    future = (date.today() + timedelta(days=14)).isoformat()
    _upload_deck(client, lecture_date=future)
    client.post("/slides/review/1/confirm", follow_redirects=False)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        states = conn.execute(
            "SELECT due_on FROM card_state WHERE card_id IN (SELECT id FROM cards WHERE document_id = 1)"
        ).fetchall()
    assert all(s[0] == date.fromisoformat(future) for s in states)


def test_pretest_attempts_isolated(client):
    future = (date.today() + timedelta(days=3)).isoformat()
    _upload_deck(client, lecture_date=future)
    client.post("/slides/review/1/confirm", follow_redirects=False)

    r = client.get("/slides/deck/1/pretest")
    assert r.status_code == 200
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        q = conn.execute(
            "SELECT id FROM pretest_questions WHERE document_id = 1 ORDER BY position LIMIT 1"
        ).fetchone()
    r = client.post("/slides/deck/1/pretest/answer",
                    data={"question_id": q[0], "typed_answer": "a wild guess"})
    assert r.status_code == 200
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        attempts = conn.execute(
            "SELECT mode, first_attempt FROM attempts"
        ).fetchall()
        card_states = conn.execute(
            "SELECT box, due_on, last_reviewed_at FROM card_state"
        ).fetchall()
        events = conn.execute(
            "SELECT count(*) FROM events WHERE type = 'pretest_attempt'"
        ).fetchone()[0]
    # logged with mode='pretest', never first_attempt, schedule untouched
    assert len(attempts) == 1
    assert attempts[0] == ("pretest", False)
    assert all(cs[2] is None for cs in card_states)  # never reviewed
    assert events == 1


def test_pretest_only_before_lecture_date(client, tmp_path):
    # no lecture date: 404
    _upload_deck(client)
    client.post("/slides/review/1/confirm", follow_redirects=False)
    assert client.get("/slides/deck/1/pretest").status_code == 404

    # past lecture date: 404 too. Different bytes so the dedupe rule
    # doesn't redirect to the first deck.
    past = (date.today() - timedelta(days=1)).isoformat()
    extra_page = SLIDE_PAGES + [["Appendix slide unique to this deck"]]
    past_pdf = make_pdf(tmp_path / "past_deck.pdf", extra_page)
    with open(str(past_pdf), "rb") as f:
        r = client.post(
            "/slides/upload",
            files={"file": ("past.pdf", io.BytesIO(f.read()), "application/pdf")},
            data={"lecture_date": past},
            follow_redirects=False,
        )
    assert r.status_code == 200  # a NEW deck, not a dedupe redirect
    doc_id = 2
    # extraction ran; confirm it (cards from confirmed items)
    client.post(f"/slides/review/{doc_id}/confirm", follow_redirects=False)
    assert client.get(f"/slides/deck/{doc_id}/pretest").status_code == 404


def test_case_mention_links_via_uniqueness(client):
    _upload_deck(client)
    client.post("/slides/review/1/confirm", follow_redirects=False)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        # the case mention card exists
        card = conn.execute(
            "SELECT id, linked_document_id FROM cards WHERE document_id = 1 AND type = 'case_mention'"
        ).fetchone()
    # no judgment cases in her bank yet: unmatched (listed as Cases to brief)
    assert card[1] is None

    # now add a judgment case whose short name matches the mention
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        conn.execute(
            """
            INSERT INTO documents (user_id, title, file_sha256, numbering, short_name, kind)
            VALUES (1, 'case', 'deadbeef' || '1', 'judgment', 'Public Prosecutor v Julasiri', 'judgment')
            """
        )
    # re-confirm the deck: linking re-runs
    client.post("/slides/review/1/confirm", follow_redirects=False)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        linked = conn.execute(
            "SELECT linked_document_id FROM cards WHERE document_id = 1 AND type = 'case_mention'"
        ).fetchone()
    assert linked[0] is not None


def test_seed_demo_refuses_slides(client):
    _upload_deck(client)
    client.post("/slides/review/1/confirm", follow_redirects=False)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        conn.execute("UPDATE documents SET source_type = 'public' WHERE id = 1")
    from ratio.admin import seed_demo
    rc = seed_demo("her@uni.edu", [1])
    assert rc == 1
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        demo = conn.execute(
            "SELECT count(*) FROM users WHERE email = 'demo@ratio.app'"
        ).fetchone()[0]
    assert demo == 0  # refused before creating anything


def test_review_screen_renders(client):
    _upload_deck(client)
    r = client.get("/slides/review/1")
    assert r.status_code == 200
    assert b"Trafficking under s 39B" in r.content
    assert b"Slide 1" in r.content
    assert b"Confirm deck" in r.content


# --- flag off ----------------------------------------------------------------------


@pytest.fixture()
def client_slides_off(monkeypatch, tmp_path):
    from ratio.db import apply_migrations
    from ratio import web

    monkeypatch.setenv("FEATURE_SLIDES", "off")
    apply_migrations()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        for table in (
            "pretest_questions", "slide_items", "ratio_elements", "feedback",
            "attempts", "card_state", "cards", "subject_settings",
            "brief_fields", "briefs", "paragraphs", "documents", "events",
            "llm_calls", "users", "schema_migrations",
        ):
            conn.execute(f"TRUNCATE {table} RESTART IDENTITY CASCADE")

    extraction_llm = _ExtractionLLM(GOOD_ITEMS)
    monkeypatch.setattr(
        "ratio.llm.LLMClient.from_env", classmethod(lambda cls: extraction_llm)
    )
    with TestClient(web.app) as c:
        c.pdf_path = str(_slides_pdf(tmp_path))
        yield c
    monkeypatch.delenv("FEATURE_SLIDES", raising=False)


def test_flag_off_hides_and_404s(client_slides_off):
    _make_user("her@uni.edu")
    _login(client_slides_off, "her@uni.edu")
    r = client_slides_off.get("/cases")
    assert b'href="/slides"' not in r.content  # nav link hidden
    # every slides route 404s
    assert client_slides_off.get("/slides").status_code == 404
    assert client_slides_off.get("/slides/upload").status_code == 404
    with open(client_slides_off.pdf_path, "rb") as f:
        r = client_slides_off.post(
            "/slides/upload",
            files={"file": ("deck.pdf", io.BytesIO(f.read()), "application/pdf")},
            data={},
        )
    assert r.status_code == 404
    assert client_slides_off.get("/slides/review/1").status_code == 404
    assert client_slides_off.post("/slides/review/1/confirm").status_code == 404
    assert client_slides_off.get("/slides/deck/1/pretest").status_code == 404
    # judgments behave normally (spot check)
    r = client_slides_off.get("/upload")
    assert r.status_code == 200


# --- follow-up 1: slide-card upsert -------------------------------------------------


def test_double_confirm_no_duplicates_state_preserved(client):
    _upload_deck(client)
    client.post("/slides/review/1/confirm", follow_redirects=False)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        cards_before = conn.execute(
            "SELECT id FROM cards WHERE document_id = 1 ORDER BY id"
        ).fetchall()
        # advance one card to box 3 so we can see preservation
        conn.execute(
            """
            UPDATE card_state SET box = 3, due_on = CURRENT_DATE + 5
            WHERE card_id = %s
            """,
            (cards_before[0][0],),
        )
        state_before = conn.execute(
            "SELECT card_id, box, due_on FROM card_state ORDER BY card_id"
        ).fetchall()

    # confirm the same deck again
    client.post("/slides/review/1/confirm", follow_redirects=False)

    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        cards_after = conn.execute(
            "SELECT id FROM cards WHERE document_id = 1 ORDER BY id"
        ).fetchall()
        state_after = conn.execute(
            "SELECT card_id, box, due_on FROM card_state ORDER BY card_id"
        ).fetchall()
    assert cards_after == cards_before      # same rows, no duplicates
    assert state_after == state_before      # box/due untouched (incl. box 3)


# --- follow-up 3: pretest before confirmation ---------------------------------------


def test_pretest_available_on_unconfirmed_deck_no_cards(client):
    future = (date.today() + timedelta(days=5)).isoformat()
    _upload_deck(client, lecture_date=future)
    # NOT confirmed: pretest still available
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        status = conn.execute(
            "SELECT status FROM briefs WHERE document_id = 1"
        ).fetchone()[0]
        questions = conn.execute(
            "SELECT count(*) FROM pretest_questions WHERE document_id = 1"
        ).fetchone()[0]
        cards = conn.execute(
            "SELECT count(*) FROM cards WHERE document_id = 1"
        ).fetchone()[0]
    assert status == "draft"
    assert questions == 4            # built at extraction, before confirm
    assert cards == 0                # no cards until confirm

    r = client.get("/slides/deck/1/pretest")
    assert r.status_code == 200
    assert b"From your slides, not yet reviewed" in r.content
    # review screen offers pretest on the draft with the label
    r = client.get("/slides/review/1")
    assert b"Start pre-lecture questions" in r.content
    assert b"not yet reviewed" in r.content

    # answering still logs an isolated pretest attempt
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        q = conn.execute(
            "SELECT id FROM pretest_questions WHERE document_id = 1 LIMIT 1"
        ).fetchone()
    r = client.post("/slides/deck/1/pretest/answer",
                    data={"question_id": q[0], "typed_answer": "guess"})
    assert r.status_code == 200
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        attempts = conn.execute(
            "SELECT mode, first_attempt FROM attempts"
        ).fetchall()
        states = conn.execute("SELECT count(*) FROM card_state").fetchone()[0]
        cards = conn.execute(
            "SELECT count(*) FROM cards WHERE document_id = 1"
        ).fetchone()[0]
    assert attempts == [("pretest", False)]
    assert states == 0
    assert cards == 0                # still nothing until confirm

    # and confirm still creates the cards afterward
    client.post("/slides/review/1/confirm", follow_redirects=False)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        cards = conn.execute(
            "SELECT count(*) FROM cards WHERE document_id = 1"
        ).fetchone()[0]
    assert cards == 4
