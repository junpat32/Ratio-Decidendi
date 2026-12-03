"""'Which law applies?' routes (FEATURE_MIXED). All 404 when off."""

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from ratio.auth import require_user, require_write_user
from ratio.db import connect, log_event
from ratio.features import (
    confidence_enabled_jinja,
    mixed_enabled,
    slides_enabled,
)
from ratio.mixed import (
    MIN_DISTINCT_TOPICS,
    MAX_OPTIONS,
    distinct_topics,
    grade_topic_answer,
    interleave_mixed,
    topic_options,
)
from ratio.recall import grade_case_answer
from ratio.recall import hint_sequence, next_box, next_due

templates = Jinja2Templates(directory="templates")
templates.env.globals["confidence_enabled"] = confidence_enabled_jinja
templates.env.globals["slides_enabled"] = slides_enabled
templates.env.globals["mixed_enabled"] = mixed_enabled

router = APIRouter(prefix="/mixed")


def _mixed_on() -> bool:
    return mixed_enabled()


def _user_topic_map(cur, user_id: int) -> dict[int, dict]:
    """{doc_id: {topic, subject}} for her confirmed judgment documents
    with a topic set."""
    cur.execute(
        """
        SELECT d.id, d.topic, d.subject
        FROM documents d
        WHERE d.user_id = %s AND d.kind = 'judgment'
          AND d.topic <> ''
        """,
        (user_id,),
    )
    return {r[0]: {"topic": r[1], "subject": r[2] or ""} for r in cur.fetchall()}


def backfill_topic_cards(cur, user_id: int) -> int:
    """Create facts_to_topic cards for already-confirmed briefs (runs when
    the flag is on). Upsert: no duplicates, card_state preserved."""
    cur.execute(
        """
        SELECT d.id, bf.id
        FROM documents d
        JOIN briefs b ON b.document_id = d.id AND b.status = 'confirmed'
        JOIN brief_fields bf ON bf.brief_id = b.id AND bf.name = 'facts'
        WHERE d.user_id = %s AND d.kind = 'judgment' AND d.topic <> ''
          AND bf.value <> ''
        """,
        (user_id,),
    )
    created = 0
    for doc_id, field_id in cur.fetchall():
        cur.execute(
            """
            INSERT INTO cards (document_id, type, cue_field_id, active)
            VALUES (%s, 'facts_to_topic', %s, TRUE)
            ON CONFLICT (document_id, type, cue_field_id)
            DO UPDATE SET active = TRUE
            """,
            (doc_id, field_id),
        )
        created += 1
    return created


@router.get("", response_class=HTMLResponse)
def mixed_home(request: Request, user_id: int = Depends(require_user)):
    if not _mixed_on():
        raise HTTPException(status_code=404)
    with connect() as conn:
        with conn.cursor() as cur:
            topics = _user_topic_map(cur, user_id)
            # ensure backfill so her confirmed briefs all have cards
            backfill_topic_cards(cur, user_id)
            # due facts_to_topic cards
            cur.execute(
                """
                SELECT ca.id
                FROM cards ca
                JOIN documents d ON d.id = ca.document_id
                LEFT JOIN card_state cs ON cs.card_id = ca.id AND cs.user_id = %s
                WHERE d.user_id = %s AND ca.type = 'facts_to_topic' AND ca.active
                  AND (cs.due_on IS NULL OR cs.due_on <= CURRENT_DATE)
                """,
                (user_id, user_id),
            )
            due = len(cur.fetchall())
        conn.commit()
    doc_rows = [{"topic": t["topic"]} for t in topics.values()]
    topic_count = distinct_topics(doc_rows)
    available = topic_count >= MIN_DISTINCT_TOPICS
    return templates.TemplateResponse(
        request, "mixed_home.html",
        {"due": due, "topic_count": topic_count,
         "available": available, "min_topics": MIN_DISTINCT_TOPICS},
    )


@router.get("/session", response_class=HTMLResponse)
def mixed_session(request: Request, user_id: int = Depends(require_user)):
    """Start a mixed session: due facts_to_topic cards, interleaved."""
    if not _mixed_on():
        raise HTTPException(status_code=404)
    with connect() as conn:
        with conn.cursor() as cur:
            topics = _user_topic_map(cur, user_id)
            if distinct_topics([{"topic": t["topic"]} for t in topics.values()]) < MIN_DISTINCT_TOPICS:
                raise HTTPException(status_code=404)
            backfill_topic_cards(cur, user_id)
            cur.execute(
                """
                SELECT ca.id, ca.document_id, d.topic, d.subject, bf.value AS cue_value
                FROM cards ca
                JOIN documents d ON d.id = ca.document_id
                JOIN brief_fields bf ON bf.id = ca.cue_field_id
                LEFT JOIN card_state cs ON cs.card_id = ca.id AND cs.user_id = %s
                WHERE d.user_id = %s AND ca.type = 'facts_to_topic' AND ca.active
                  AND bf.value <> ''
                  AND (cs.due_on IS NULL OR cs.due_on <= CURRENT_DATE)
                ORDER BY cs.due_on NULLS FIRST, ca.id
                """,
                (user_id, user_id),
            )
            keys = ["card_id", "document_id", "topic", "subject", "cue_value"]
            cards = [dict(zip(keys, r)) for r in cur.fetchall()]
        conn.commit()
    if not cards:
        return templates.TemplateResponse(
            request, "mixed_done.html", {"total": 0}
        )
    ordered = interleave_mixed(cards)
    request.session["mixed_queue"] = [c["card_id"] for c in ordered]
    return RedirectResponse(f"/mixed/card/{ordered[0]['card_id']}", status_code=303)


@router.get("/card/{card_id}", response_class=HTMLResponse)
def mixed_card(request: Request, card_id: int, user_id: int = Depends(require_user)):
    if not _mixed_on():
        raise HTTPException(status_code=404)
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT ca.id, ca.document_id, d.topic, d.subject, d.short_name,
                       bf.value AS cue_value
                FROM cards ca
                JOIN documents d ON d.id = ca.document_id
                JOIN brief_fields bf ON bf.id = ca.cue_field_id
                WHERE ca.id = %s AND ca.type = 'facts_to_topic' AND ca.active
                  AND d.user_id = %s AND bf.value <> ''
                """,
                (card_id, user_id),
            )
            row = cur.fetchone()
            if row is None:
                raise HTTPException(status_code=404)
            keys = ["card_id", "document_id", "topic", "subject", "short_name", "cue_value"]
            card = dict(zip(keys, row))
            topics = _user_topic_map(cur, user_id)
            options = topic_options(topics, card["document_id"])
            queue = request.session.get("mixed_queue") or []
            position = queue.index(card_id) + 1 if card_id in queue else 0
    return templates.TemplateResponse(
        request, "mixed_card.html",
        {"card": card, "options": options, "position": position,
         "total": len(queue)},
    )


@router.post("/card/{card_id}/submit")
def mixed_submit(
    request: Request,
    card_id: int,
    typed_answer: str = Form(...),
    confidence: str = Form(""),
    hints_used: int = Form(0),
    latency_ms: int = Form(0),
    user_id: int = Depends(require_user),
):
    """Grade a topic answer; record + schedule; chain to facts_to_case."""
    demo = request.session.get("role") == "demo"
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT ca.document_id, d.topic, d.subject, d.short_name
                FROM cards ca
                JOIN documents d ON d.id = ca.document_id
                WHERE ca.id = %s AND ca.type = 'facts_to_topic' AND ca.active
                  AND d.user_id = %s
                """,
                (card_id, user_id),
            )
            row = cur.fetchone()
            if row is None:
                raise HTTPException(status_code=404)
            doc_id, correct_topic, subject, short_name = row
            correct = grade_topic_answer(typed_answer, correct_topic)

            queue = request.session.get("mixed_queue") or []
            remaining = [c for c in queue if c != card_id]
            # chaining: after a correct answer, that case's facts_to_case
            # card comes next (same session)
            chain_card = None
            if correct:
                cur.execute(
                    """
                    SELECT c.id FROM cards c
                    WHERE c.document_id = %s AND c.type = 'facts_to_case' AND c.active
                    ORDER BY c.id LIMIT 1
                    """,
                    (doc_id,),
                )
                chain = cur.fetchone()
                if chain:
                    chain_card = chain[0]
                    if chain_card not in remaining:
                        remaining.insert(0, chain_card)
            request.session["mixed_queue"] = remaining

            if not demo:
                from ratio.recall import CONFIDENCE_LEVELS
                from ratio.features import confidence_enabled
                from ratio.recall import hint_sequence

                conf = None
                if confidence_enabled() and confidence in CONFIDENCE_LEVELS:
                    conf = confidence
                cur.execute(
                    "SELECT count(*) FROM attempts WHERE card_id = %s AND user_id = %s",
                    (card_id, user_id),
                )
                first_attempt = cur.fetchone()[0] == 0
                from ratio.recall import is_overconfident

                cur.execute(
                    """
                    INSERT INTO attempts (card_id, user_id, typed_answer, correct,
                                          hints_used, latency_ms, first_attempt,
                                          mode, confidence, overconfident)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, 'mixed', %s, %s)
                    """,
                    (card_id, user_id, typed_answer, correct, hints_used,
                     latency_ms, first_attempt, conf,
                     is_overconfident(correct, conf)),
                )
                log_event(cur, user_id, "attempt", {
                    "card_id": card_id, "document_id": doc_id, "correct": correct,
                    "mode": "mixed", "first_attempt": first_attempt,
                })
                # scheduling: existing Leitner rules
                cur.execute(
                    "SELECT box FROM card_state WHERE card_id = %s AND user_id = %s",
                    (card_id, user_id),
                )
                state = cur.fetchone()
                box = state[0] if state else 1
                hint_seq = hint_sequence("facts_to_topic", "")
                new_box = next_box(box, correct, hints_used, hint_seq, conf)
                cur.execute(
                    "SELECT exam_date FROM subject_settings WHERE user_id = %s AND subject = %s",
                    (user_id, subject or ""),
                )
                settings = cur.fetchone()
                exam_date = settings[0] if settings and settings[0] else None
                due = next_due(new_box, exam_date)
                cur.execute(
                    """
                    INSERT INTO card_state (user_id, card_id, box, due_on, last_reviewed_at)
                    VALUES (%s, %s, %s, %s, now())
                    ON CONFLICT (user_id, card_id)
                    DO UPDATE SET box = EXCLUDED.box, due_on = EXCLUDED.due_on,
                                  last_reviewed_at = now()
                    """,
                    (user_id, card_id, new_box, due),
                )
        conn.commit()

    next_card = remaining[0] if remaining else None
    return templates.TemplateResponse(
        request, "mixed_result.html",
        {
            "card": {
                "card_id": card_id, "document_id": doc_id,
                "topic": correct_topic, "subject": subject,
                "short_name": short_name,
            },
            "typed": typed_answer, "correct": correct,
            "next_card": next_card, "total": len(remaining),
            "chained": correct and chain_card is not None,
            "chain_card": chain_card,
        },
    )
