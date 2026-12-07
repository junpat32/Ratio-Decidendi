"""Recall trainer routes (FastAPI APIRouter), included by ratio.web.

Every cue and answer is read live from confirmed brief fields — cards
reference brief_fields ids, never copies.
"""

from datetime import datetime

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from ratio.auth import require_user, require_write_user
from ratio.db import connect, log_event
from ratio.template_env import shared_templates
templates = shared_templates()
from ratio.features import confidence_enabled
from ratio.grader import DEMO_DAILY_CAP, demo_calls_today
from ratio.recall import CONFIDENCE_LEVELS
from ratio.recall import (
    HINT_FACTS,
    HINT_HOOK,
    HINT_INITIALS,
    HINT_REVEAL,
    build_session,
    grade_case_answer,
    hint_initials,
    hint_sequence,
    next_box,
    next_due,
)

from ratio.features import mixed_enabled, slides_enabled  # noqa: E402
templates.env.globals["slides_enabled"] = slides_enabled
templates.env.globals["mixed_enabled"] = mixed_enabled



def _maybe_confidence(confidence: str | None) -> str | None:
    """Confidence only counts when the feature is on."""
    if not confidence_enabled():
        return None
    return confidence if confidence in CONFIDENCE_LEVELS else None

router = APIRouter(prefix="/recall")


def _due_cards(cur, user_id: int) -> list[dict]:
    """Due cards with case/topic/field data joined in (confirmed briefs only)."""
    cur.execute(
        """
        SELECT ca.id, ca.document_id, ca.type,
               d.short_name, d.topic, d.subject,
               COALESCE(bf.value, si.name) AS cue_value, bf.para_no, bf.para_label,
               cn.value AS case_name, fx.value AS facts_value,
               si.body AS answer_value, d.kind AS doc_kind
        FROM cards ca
        JOIN documents d ON d.id = ca.document_id
        LEFT JOIN brief_fields bf ON bf.id = ca.cue_field_id
        LEFT JOIN slide_items si ON si.id = ca.slide_item_id
        LEFT JOIN briefs b ON b.id = bf.brief_id
        LEFT JOIN brief_fields cn ON cn.brief_id = bf.brief_id AND cn.name = 'case_name'
        LEFT JOIN brief_fields fx ON fx.brief_id = bf.brief_id AND fx.name = 'facts'
        LEFT JOIN card_state cs ON cs.card_id = ca.id AND cs.user_id = %(uid)s
        WHERE d.user_id = %(uid)s
          AND ca.active
          AND (bf.value IS NOT NULL OR si.name IS NOT NULL)
          AND (d.kind = 'slides' OR b.status = 'confirmed')
          AND (cs.due_on IS NULL OR cs.due_on <= CURRENT_DATE)
          AND (bf.value IS NULL OR bf.value <> '')
        ORDER BY cs.due_on NULLS FIRST, ca.id
        """,
        {"uid": user_id},
    )
    keys = [
        "card_id", "document_id", "type", "short_name", "topic", "subject",
        "cue_value", "para_no", "para_label", "case_name", "facts_value",
        "answer_value", "doc_kind",
    ]
    return [dict(zip(keys, r)) for r in cur.fetchall()]


@router.get("", response_class=HTMLResponse)
def recall_home(request: Request, user_id: int = Depends(require_user)):
    with connect() as conn:
        with conn.cursor() as cur:
            cards = _due_cards(cur, user_id)
            cur.execute(
                "SELECT subject, exam_date FROM subject_settings WHERE user_id = %s ORDER BY subject",
                (user_id,),
            )
            settings = cur.fetchall()
    by_subject: dict[str, int] = {}
    for c in cards:
        subject = c["subject"] or "Untagged"
        by_subject[subject] = by_subject.get(subject, 0) + 1
    exam_dates = {r[0]: r[1] for r in settings}
    with connect() as conn:
        with conn.cursor() as cur:
            hardest = _hardest_cases(cur, user_id)
    return templates.TemplateResponse(
        request, "recall_home.html",
        {"by_subject": by_subject, "exam_dates": exam_dates, "hardest": hardest},
    )


@router.get("/session", response_class=HTMLResponse)
def recall_session(request: Request, user_id: int = Depends(require_user)):
    with connect() as conn:
        with conn.cursor() as cur:
            cards = _due_cards(cur, user_id)
            session_cards = build_session(cards)
            # FEATURE_CALIBRATION: due blind-spot cards (Sure but wrong
            # recently) sort first; nothing outside the due list moves
            from ratio.features import calibration_enabled

            if calibration_enabled() and session_cards:
                from ratio.mastery import blind_spot_card_ids, order_due_cards

                blind = blind_spot_card_ids(cur, user_id)
                # keep the interleave, then lift blind spots to the front
                first = [c for c in session_cards if c["card_id"] in set(blind)]
                rest = [c for c in session_cards if c["card_id"] not in set(blind)]
                session_cards = first + rest
    if not session_cards:
        return templates.TemplateResponse(request, "recall_done.html", {"total": 0})
    return RedirectResponse(f"/recall/card/{session_cards[0]['card_id']}", status_code=303)


def _load_card(cur, card_id: int, user_id: int) -> dict | None:
    cur.execute(
        """
        SELECT ca.id, ca.document_id, ca.type,
               d.short_name, d.topic, d.subject,
               COALESCE(bf.value, si.name) AS cue_value, bf.para_no, bf.para_label, d.my_hook,
               si.body AS answer_value, d.kind AS doc_kind
        FROM cards ca
        JOIN documents d ON d.id = ca.document_id
        LEFT JOIN brief_fields bf ON bf.id = ca.cue_field_id
        LEFT JOIN slide_items si ON si.id = ca.slide_item_id
        WHERE ca.id = %s AND ca.active AND d.user_id = %s
        """,
        (card_id, user_id),
    )
    row = cur.fetchone()
    if row is None:
        return None
    keys = [
        "card_id", "document_id", "type", "short_name", "topic", "subject",
        "cue_value", "para_no", "para_label", "my_hook", "answer_value", "doc_kind",
    ]
    return dict(zip(keys, row))


@router.get("/card/{card_id}", response_class=HTMLResponse)
def recall_card(request: Request, card_id: int, mode: str = "review",
                user_id: int = Depends(require_user)):
    with connect() as conn:
        with conn.cursor() as cur:
            card = _load_card(cur, card_id, user_id)
            if card is None:
                raise HTTPException(status_code=404)
            elements = []
            if card["type"] == "case_to_principle":
                elements = _load_elements(cur, card["document_id"])
            cards = _due_cards(cur, user_id)
            session_cards = build_session(cards)
    ids = [c["card_id"] for c in session_cards]
    position = ids.index(card_id) + 1 if card_id in ids else 0
    return templates.TemplateResponse(
        request, "recall_card.html",
        {"card": card, "position": position, "total": len(session_cards),
         "mode": "drill" if mode == "drill" else "review",
         "elements": elements},
    )


@router.post("/card/{card_id}/hint")
def recall_hint(card_id: int, level: int = Form(...), user_id: int = Depends(require_user)):
    """level = number of hints requested so far along the ladder."""
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT ca.type, d.short_name, d.my_hook, fx.value
                FROM cards ca
                JOIN documents d ON d.id = ca.document_id
                LEFT JOIN brief_fields fx ON fx.brief_id = (
                    SELECT b.id FROM briefs b WHERE b.document_id = ca.document_id
                    ORDER BY b.id DESC LIMIT 1
                ) AND fx.name = 'facts'
                WHERE ca.id = %s AND ca.active AND d.user_id = %s
                """,
                (card_id, user_id),
            )
            row = cur.fetchone()
    if row is None:
        raise HTTPException(status_code=404)
    card_type, short_name, my_hook, facts_value = row
    seq = hint_sequence(card_type, my_hook or "")
    # clamp the requested level onto the ladder
    level = max(1, min(level, len(seq)))
    hint = seq[level - 1]
    if hint == HINT_INITIALS:
        return HTMLResponse(f"Initials: <strong>{hint_initials(short_name or '')}</strong>")
    if hint == HINT_HOOK:
        return HTMLResponse(f"Her hook: <em>{(my_hook or '')[:140]}</em>")
    if hint == HINT_FACTS:
        text = (facts_value or "No facts recorded.")[:220]
        return HTMLResponse(f"Facts: <em>{text}</em>")
    return HTMLResponse(f"Answer: <strong>{short_name or '(no short name set)'}</strong>")


def _record_attempt_and_schedule(
    cur, user_id: int, card_id: int, typed: str, correct: bool, hints_used: int,
    latency_ms: int, mode: str = "review", ai_decision: bool | None = None,
    overridden: bool = False, confidence: str | None = None,
) -> list[int]:
    """Insert the attempt, update Leitner state, return remaining session ids.

    mode='drill': log the attempt but never touch card_state, and never
    count as a first attempt for metrics (mode is filtered out there).
    """
    cur.execute(
        """
        SELECT ca.document_id, d.subject, d.my_hook, ca.type
        FROM cards ca JOIN documents d ON d.id = ca.document_id
        WHERE ca.id = %s AND ca.active AND d.user_id = %s
        """,
        (card_id, user_id),
    )
    doc_row = cur.fetchone()
    if doc_row is None:
        raise HTTPException(status_code=404)
    doc_id, subject, my_hook, card_type = doc_row

    cur.execute(
        "SELECT count(*) FROM attempts WHERE card_id = %s AND user_id = %s",
        (card_id, user_id),
    )
    first_attempt = cur.fetchone()[0] == 0

    from ratio.recall import is_overconfident

    overconfident = is_overconfident(correct, confidence)
    cur.execute(
        """
        INSERT INTO attempts (card_id, user_id, typed_answer, correct, hints_used,
                              latency_ms, first_attempt, mode,
                              ai_decision, final_decision, overridden,
                              confidence, overconfident)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (card_id, user_id, typed, correct, hints_used, latency_ms,
         first_attempt and mode != "drill", mode,
         ai_decision, correct, overridden, confidence, overconfident),
    )
    log_event(cur, user_id, "attempt", {
        "card_id": card_id, "document_id": doc_id, "correct": correct,
        "hints_used": hints_used, "first_attempt": first_attempt, "mode": mode,
    })

    if mode == "drill":
        # drill never changes the schedule; just advance the session
        cards = _due_cards(cur, user_id)
        session_cards = build_session(cards)
        return [c["card_id"] for c in session_cards if c["card_id"] != card_id]

    cur.execute(
        "SELECT box FROM card_state WHERE card_id = %s AND user_id = %s",
        (card_id, user_id),
    )
    state = cur.fetchone()
    box = state[0] if state else 1
    hint_seq = hint_sequence(card_type, my_hook or "")
    new_box = next_box(box, correct, hints_used, hint_seq, confidence)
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

    cards = _due_cards(cur, user_id)
    session_cards = build_session(cards)
    return [c["card_id"] for c in session_cards if c["card_id"] != card_id]


@router.post("/card/{card_id}/submit")
def recall_submit(
    request: Request,
    card_id: int,
    typed_answer: str = Form(...),
    hints_used: int = Form(0),
    latency_ms: int = Form(0),
    mode: str = Form("review"),
    confidence: str = Form(""),
    user_id: int = Depends(require_user),
):
    demo = request.session.get("role") == "demo"
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT ca.document_id, ca.type, d.short_name, bf.para_no, bf.para_label, d.my_hook
                FROM cards ca
                JOIN documents d ON d.id = ca.document_id
                JOIN brief_fields bf ON bf.id = ca.cue_field_id
                WHERE ca.id = %s AND ca.active AND d.user_id = %s
                """,
                (card_id, user_id),
            )
            row = cur.fetchone()
            if row is None:
                raise HTTPException(status_code=404)
            doc_id, card_type, short_name, para_no, para_label, my_hook = row
            # grade against every case the user has cards for (uniqueness)
            cur.execute(
                """
                SELECT DISTINCT d.id, d.short_name, cn.value
                FROM cards ca
                JOIN documents d ON d.id = ca.document_id
                LEFT JOIN brief_fields cn ON cn.brief_id = (
                    SELECT b.id FROM briefs b WHERE b.document_id = d.id
                    ORDER BY b.id DESC LIMIT 1
                ) AND cn.name = 'case_name'
                WHERE d.user_id = %s AND ca.active
                """,
                (user_id,),
            )
            candidates = [(r[0], r[1] or "", r[2] or "") for r in cur.fetchall()]
            correct, matched_doc = grade_case_answer(typed_answer, candidates)
            if demo:
                # stateless: grade and show the result, store nothing
                remaining = [c["card_id"] for c in _due_cards(cur, user_id)
                             if c["card_id"] != card_id]
            else:
                remaining = _record_attempt_and_schedule(
                    cur, user_id, card_id, typed_answer, correct, hints_used,
                    latency_ms, mode="review" if mode != "drill" else "drill",
                    confidence=_maybe_confidence(confidence),
                )
        conn.commit()
    return templates.TemplateResponse(
        request, "recall_result.html",
        {
            "card": {
                "card_id": card_id, "type": card_type,
                "short_name": short_name,
                "para_no": para_no, "para_label": para_label,
                "document_id": doc_id, "my_hook": my_hook,
            },
            "typed": typed_answer, "correct": correct,
            "next_card": remaining[0] if remaining else None,
            "total": len(remaining),
            "self_graded": card_type == "case_to_principle",
        },
    )


@router.post("/card/{card_id}/self-grade")
def recall_self_grade(
    request: Request,
    card_id: int,
    got_it: str = Form(...),
    hints_used: int = Form(0),
    mode: str = Form("review"),
    confidence: str = Form(""),
    user_id: int = Depends(require_user),
):
    demo = request.session.get("role") == "demo"
    with connect() as conn:
        with conn.cursor() as cur:
            if demo:
                # stateless: record nothing, just advance
                remaining = [c["card_id"] for c in _due_cards(cur, user_id)
                             if c["card_id"] != card_id]
            else:
                remaining = _record_attempt_and_schedule(
                    cur, user_id, card_id, "", got_it == "true", hints_used, 0,
                    mode="review" if mode != "drill" else "drill",
                    confidence=_maybe_confidence(confidence),
                )
        conn.commit()
    return RedirectResponse(
        f"/recall/card/{remaining[0]}" if remaining else "/recall", status_code=303
    )


@router.get("/progress", response_class=HTMLResponse)
def recall_progress(request: Request, user_id: int = Depends(require_user)):
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT to_char(a.at, 'YYYY-MM-DD') AS day,
                       count(*) FILTER (WHERE a.first_attempt AND a.mode <> 'drill') AS first_total,
                       count(*) FILTER (WHERE a.first_attempt AND a.mode <> 'drill' AND a.correct) AS first_correct
                FROM attempts a
                WHERE a.user_id = %s
                GROUP BY 1 ORDER BY 1 DESC LIMIT 14
                """,
                (user_id,),
            )
            by_day = [
                {"day": r[0], "total": r[1], "correct": r[2],
                 "rate": (r[2] / r[1]) if r[1] else 0.0}
                for r in cur.fetchall()
            ]
            cur.execute(
                """
                SELECT d.subject, d.topic,
                       count(*) FILTER (WHERE a.first_attempt AND a.mode <> 'drill') AS first_total,
                       count(*) FILTER (WHERE a.first_attempt AND a.mode <> 'drill' AND a.correct) AS first_correct
                FROM attempts a
                JOIN cards ca ON ca.id = a.card_id
                JOIN documents d ON d.id = ca.document_id
                WHERE a.user_id = %s
                GROUP BY 1, 2 ORDER BY 1, 2
                """,
                (user_id,),
            )
            by_topic = [
                {"subject": r[0] or "Untagged", "topic": r[1] or "—",
                 "total": r[2], "correct": r[3],
                 "rate": (r[3] / r[2]) if r[2] else 0.0}
                for r in cur.fetchall()
            ]
    from ratio.metrics import calibration, grader_override_rate, sure_wrong_cards
    from ratio.features import mixed_enabled, problems_enabled, calibration_enabled
    mixed_stats = None
    problem_stats = None
    mastery_rows = calib_rows = blind_spots = None
    calib_flags = {}
    with connect() as conn:
        with conn.cursor() as cur:
            override = grader_override_rate(cur, user_id)
            calib = calibration(cur, user_id)
            sure_wrong = sure_wrong_cards(cur, user_id)
            if mixed_enabled():
                from ratio.metrics import mixed_topic_accuracy
                mixed_stats = mixed_topic_accuracy(cur, user_id)
            if problems_enabled():
                from ratio.metrics import problems_stats
                problem_stats = problems_stats(cur, user_id)
            if calibration_enabled():
                from ratio.mastery import (
                    blind_spot_card_ids,
                    calibration_flags,
                    calibration_rows,
                    topic_mastery,
                )

                mastery_rows = topic_mastery(cur, user_id)
                calib_rows = calibration_rows(cur, user_id)
                calib_flags = calibration_flags(calib_rows)
                blind_spots = blind_spot_card_ids(cur, user_id)
    return templates.TemplateResponse(
        request, "recall_progress.html",
        {"by_day": by_day, "by_topic": by_topic, "grader": override,
         "calibration": calib, "sure_wrong": sure_wrong, "mixed": mixed_stats,
         "problems": problem_stats,
         "mastery": mastery_rows, "calib_rows": calib_rows,
         "calib_flags": calib_flags, "blind_spots": blind_spots},
    )


@router.post("/subject-settings")
def set_subject_settings(
    request: Request,
    subject: str = Form(...),
    exam_date: str = Form(""),
    user_id: int = Depends(require_write_user),
):
    parsed = None
    if exam_date:
        try:
            parsed = datetime.strptime(exam_date, "%Y-%m-%d").date()
        except ValueError:
            return RedirectResponse("/recall", status_code=303)
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO subject_settings (user_id, subject, exam_date)
                VALUES (%s, %s, %s)
                ON CONFLICT (user_id, subject)
                DO UPDATE SET exam_date = EXCLUDED.exam_date
                """,
                (user_id, subject.strip(), parsed),
            )
        conn.commit()
    return RedirectResponse("/recall", status_code=303)


@router.post("/document/{document_id}/meta")
def update_document_meta(
    document_id: int,
    short_name: str = Form(""),
    subject: str = Form(""),
    topic: str = Form(""),
    my_hook: str = Form(""),
    user_id: int = Depends(require_write_user),
):
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM documents WHERE id = %s AND user_id = %s",
                (document_id, user_id),
            )
            if cur.fetchone() is None:
                raise HTTPException(status_code=404)
            cur.execute(
                "UPDATE documents SET short_name = %s, subject = %s, topic = %s, "
                "my_hook = %s WHERE id = %s",
                (short_name.strip(), subject.strip(), topic.strip(),
                 my_hook.strip()[:140], document_id),
            )
        conn.commit()
    return RedirectResponse(f"/review/{document_id}", status_code=303)


# --- my hook -------------------------------------------------------------------


@router.post("/document/{document_id}/hook")
def set_my_hook(
    document_id: int,
    my_hook: str = Form(""),
    user_id: int = Depends(require_write_user),
):
    """Her own memory aid — never AI-generated. Demo cannot edit."""
    my_hook = my_hook.strip()[:140]
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM documents WHERE id = %s AND user_id = %s",
                (document_id, user_id),
            )
            if cur.fetchone() is None:
                raise HTTPException(status_code=404)
            cur.execute(
                "UPDATE documents SET my_hook = %s WHERE id = %s",
                (my_hook, document_id),
            )
        conn.commit()
    return RedirectResponse(f"/review/{document_id}", status_code=303)


# --- hardest cases + drill ---------------------------------------------------------


def _hardest_cases(cur, user_id: int, limit: int = 5) -> list[dict]:
    """Cases with the lowest success rate over their last 5 attempts
    (at least 2 attempts each)."""
    cur.execute(
        """
        WITH case_attempts AS (
            SELECT a.at, a.correct, ca.document_id
            FROM attempts a
            JOIN cards ca ON ca.id = a.card_id
            WHERE a.user_id = %s
        ),
        ranked AS (
            SELECT document_id, correct,
                   row_number() OVER (PARTITION BY document_id ORDER BY at DESC) AS rn
            FROM case_attempts
        ),
        last5 AS (
            SELECT document_id, correct FROM ranked WHERE rn <= 5
        )
        SELECT d.id, d.short_name,
               count(*) AS attempts,
               count(*) FILTER (WHERE l.correct) AS correct
        FROM last5 l
        JOIN documents d ON d.id = l.document_id
        GROUP BY d.id, d.short_name
        HAVING count(*) >= 2
        ORDER BY count(*) FILTER (WHERE l.correct)::float / count(*) ASC, d.id
        LIMIT %s
        """,
        (user_id, limit),
    )
    rows = cur.fetchall()
    return [
        {"document_id": r[0], "short_name": r[1] or "(unnamed)",
         "attempts": r[2], "correct": r[3],
         "rate": (r[3] / r[2]) if r[2] else 0.0}
        for r in rows
    ]


@router.get("/drill", response_class=HTMLResponse)
def drill_start(request: Request, user_id: int = Depends(require_user)):
    """Session over only the hardest cases' cards."""
    with connect() as conn:
        with conn.cursor() as cur:
            hardest = _hardest_cases(cur, user_id)
            doc_ids = [h["document_id"] for h in hardest]
            cards = _due_cards(cur, user_id)
            drill_cards = [c for c in cards if c["document_id"] in doc_ids]
            if not drill_cards and doc_ids:
                # nothing due: drill any active card of those cases
                cur.execute(
                    """
                    SELECT ca.id, ca.document_id, ca.type, d.short_name, d.topic, d.subject,
                           bf.value AS cue_value, bf.para_no, bf.para_label
                    FROM cards ca
                    JOIN documents d ON d.id = ca.document_id
                    JOIN brief_fields bf ON bf.id = ca.cue_field_id
                    WHERE d.user_id = %s AND ca.active
                      AND ca.document_id = ANY(%s) AND bf.value <> ''
                    """,
                    (user_id, doc_ids),
                )
                keys = ["card_id", "document_id", "type", "short_name", "topic",
                        "subject", "cue_value", "para_no", "para_label"]
                drill_cards = [dict(zip(keys, r)) for r in cur.fetchall()]
    if not drill_cards:
        return templates.TemplateResponse(
            request, "recall_done.html", {"total": 0}
        )
    return RedirectResponse(f"/recall/card/{drill_cards[0]['card_id']}?mode=drill", status_code=303)


# --- AI grading for case_to_principle -------------------------------------------

def _load_elements(cur, document_id: int) -> list[dict]:
    cur.execute(
        "SELECT id, label, quote FROM ratio_elements WHERE document_id = %s ORDER BY id",
        (document_id,),
    )
    return [{"id": r[0], "label": r[1], "quote": r[2]} for r in cur.fetchall()]


@router.post("/card/{card_id}/ai-grade")
def recall_ai_grade(
    request: Request,
    card_id: int,
    typed_answer: str = Form(...),
    hints_used: int = Form(0),
    latency_ms: int = Form(0),
    mode: str = Form("review"),
    confidence: str = Form(""),
    user_id: int = Depends(require_user),
):
    """AI grading of a case_to_principle answer against the ratio elements.

    Falls back to self-grading on: no elements, < 5 words, timeout/invalid
    JSON/any LLM error, or the demo daily cap. The result screen offers
    'I was right' / 'I was wrong' overrides before scheduling.
    """
    demo = request.session.get("role") == "demo"
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT ca.document_id, d.short_name, d.my_hook, ca.type
                FROM cards ca JOIN documents d ON d.id = ca.document_id
                WHERE ca.id = %s AND ca.active AND d.user_id = %s
                """,
                (card_id, user_id),
            )
            row = cur.fetchone()
            if row is None:
                raise HTTPException(status_code=404)
            doc_id, short_name, my_hook, card_type = row
            elements = _load_elements(cur, doc_id)

            grades = None
            fallback_reason = None
            if len(typed_answer.split()) < 5:
                fallback_reason = "answer too short (min 5 words) — self-grade"
            elif not elements or len(elements) < 2:
                fallback_reason = "no verified key elements — self-grade"
            elif demo and demo_calls_today(cur, user_id) >= DEMO_DAILY_CAP:
                fallback_reason = "demo daily AI grading limit reached — self-grade"
            else:
                from ratio.grader import grade_answer as llm_grade
                from ratio.llm import LLMClient, LlmError

                try:
                    client = LLMClient.from_env()
                    grades = llm_grade(client, elements, typed_answer)
                    log_event(cur, user_id, "ai_grade", {
                        "card_id": card_id, "document_id": doc_id,
                        "graded": grades is not None,
                    })
                except (LlmError, Exception):
                    grades = None
                if grades is None:
                    fallback_reason = "grading failed or timed out — self-grade"
                    log_event(cur, user_id, "ai_grade_failed", {
                        "card_id": card_id, "document_id": doc_id,
                    })
        conn.commit()

    if grades is not None:
        from ratio.grader import is_correct, grade_score

        correct = is_correct(grades)
        total, count = grade_score(grades)
        # nothing scheduled yet: the result screen waits for her override
        return templates.TemplateResponse(
            request, "ai_grade_result.html",
            {
                "card": {
                    "card_id": card_id, "document_id": doc_id,
                    "short_name": short_name, "my_hook": my_hook,
                    "type": card_type,
                },
                "typed": typed_answer, "correct": correct,
                "elements": elements, "grades": grades,
                "score": total, "count": count,
                "hints_used": hints_used, "latency_ms": latency_ms,
                "mode": mode, "fallback_reason": None, "confidence": confidence,
            },
        )

    # fallback: self-grading flow — nothing is recorded here; the result
    # screen collects her decision and final-decision records exactly once
    with connect() as conn:
        with conn.cursor() as cur:
            remaining = [c["card_id"] for c in _due_cards(cur, user_id)
                         if c["card_id"] != card_id]
        conn.commit()
    return templates.TemplateResponse(
        request, "ai_grade_result.html",
        {
            "card": {"card_id": card_id, "document_id": doc_id,
                     "short_name": short_name, "my_hook": my_hook, "type": card_type},
            "typed": typed_answer, "correct": None,
            "elements": elements, "grades": {},
            "score": 0, "count": 0,
            "hints_used": hints_used, "latency_ms": latency_ms,
            "mode": mode, "fallback_reason": fallback_reason,
            "confidence": confidence,
            "self_grade_remaining": remaining,
        },
    )


@router.post("/card/{card_id}/final-decision")
def recall_final_decision(
    request: Request,
    card_id: int,
    final: str = Form(...),          # "correct" | "wrong"
    ai_decision: str = Form(""),     # "true" | "false" | "" (unknown)
    typed_answer: str = Form(""),
    hints_used: int = Form(0),
    latency_ms: int = Form(0),
    mode: str = Form("review"),
    confidence: str = Form(""),
    user_id: int = Depends(require_user),
):
    """Scheduling uses her final decision; overrides are logged."""
    demo = request.session.get("role") == "demo"
    correct = final == "correct"
    ai_dec = None
    if ai_decision in ("true", "false"):
        ai_dec = ai_decision == "true"
    overridden = ai_dec is not None and ai_dec != correct
    with connect() as conn:
        with conn.cursor() as cur:
            if demo:
                remaining = [c["card_id"] for c in _due_cards(cur, user_id)
                             if c["card_id"] != card_id]
            else:
                remaining = _record_attempt_and_schedule(
                    cur, user_id, card_id, typed_answer, correct,
                    hints_used, latency_ms,
                    mode="review" if mode != "drill" else "drill",
                    ai_decision=ai_dec, overridden=overridden,
                    confidence=_maybe_confidence(confidence),
                )
        conn.commit()
    return RedirectResponse(
        f"/recall/card/{remaining[0]}" if remaining else "/recall", status_code=303
    )


@router.post("/card/{card_id}/ai-grade-slide")
def recall_ai_grade_slide(
    request: Request,
    card_id: int,
    typed_answer: str = Form(...),
    hints_used: int = Form(0),
    latency_ms: int = Form(0),
    mode: str = Form("review"),
    confidence: str = Form(""),
    user_id: int = Depends(require_user),
):
    """AI grading for slide cards (rule_to_elements, definition).

    Grounded: the item's stored body (verbatim from the slide) is the
    element list; the LLM grades coverage against it. Fallback on any
    error: self-grade. Same override, timeout and demo-cap rules as the
    case_to_principle grader."""
    demo = request.session.get("role") == "demo"
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT ca.document_id, si.body, d.my_hook, ca.type
                FROM cards ca
                JOIN documents d ON d.id = ca.document_id
                LEFT JOIN slide_items si ON si.id = ca.slide_item_id
                WHERE ca.id = %s AND ca.active AND d.user_id = %s
                """,
                (card_id, user_id),
            )
            row = cur.fetchone()
            if row is None or not row[1]:
                raise HTTPException(status_code=404)
            doc_id, body, my_hook, card_type = row

            grades = None
            fallback_reason = None
            if len(typed_answer.split()) < 5:
                fallback_reason = "answer too short (min 5 words) — self-grade"
            elif demo and demo_calls_today(cur, user_id) >= DEMO_DAILY_CAP:
                fallback_reason = "demo daily AI grading limit reached — self-grade"
            else:
                from ratio.grader import grade_answer as llm_grade
                from ratio.llm import LLMClient, LlmError

                elements = [{"id": 1, "label": body[:200]}]
                try:
                    client = LLMClient.from_env()
                    grades = llm_grade(client, elements, typed_answer)
                    log_event(cur, user_id, "ai_grade", {
                        "card_id": card_id, "document_id": doc_id,
                        "graded": grades is not None, "kind": "slides",
                    })
                except (LlmError, Exception):
                    grades = None
                if grades is None:
                    fallback_reason = "grading failed or timed out — self-grade"
                    log_event(cur, user_id, "ai_grade_failed", {
                        "card_id": card_id, "document_id": doc_id, "kind": "slides",
                    })
        conn.commit()

    if grades is not None:
        from ratio.grader import is_correct

        correct = is_correct(grades)
        return templates.TemplateResponse(
            request, "ai_slide_result.html",
            {
                "card": {"card_id": card_id, "document_id": doc_id, "my_hook": my_hook,
                         "type": card_type, "answer_value": body},
                "typed": typed_answer, "correct": correct,
                "grades": grades, "fallback_reason": None,
                "hints_used": hints_used, "latency_ms": latency_ms,
                "mode": mode, "confidence": confidence,
            },
        )

    with connect() as conn:
        with conn.cursor() as cur:
            remaining = [c["card_id"] for c in _due_cards(cur, user_id)
                         if c["card_id"] != card_id]
        conn.commit()
    return templates.TemplateResponse(
        request, "ai_slide_result.html",
        {
            "card": {"card_id": card_id, "document_id": doc_id, "my_hook": my_hook,
                     "type": card_type, "answer_value": body},
            "typed": typed_answer, "correct": None, "grades": {},
            "fallback_reason": fallback_reason,
            "hints_used": hints_used, "latency_ms": latency_ms,
            "mode": mode, "confidence": confidence,
            "self_grade_remaining": remaining,
        },
    )


@router.post("/card/{card_id}/final-decision-slide")
def recall_final_decision_slide(
    request: Request,
    card_id: int,
    final: str = Form(...),
    ai_decision: str = Form(""),
    typed_answer: str = Form(""),
    hints_used: int = Form(0),
    latency_ms: int = Form(0),
    mode: str = Form("review"),
    confidence: str = Form(""),
    user_id: int = Depends(require_user),
):
    """Scheduling for slide cards uses her final decision (same rules and
    logging as case_to_principle)."""
    return recall_final_decision(
        request, card_id, final, ai_decision, typed_answer, hints_used,
        latency_ms, mode, confidence, user_id,
    )
