"""Slides routes (FEATURE_SLIDES): upload, review, confirm, pre-lecture.

Slides are private to their owner — never shared or copied into demo.
All routes 404 when the flag is off.
"""

import tempfile
from datetime import date, datetime
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from ratio.auth import require_user, require_write_user
from ratio.db import connect, log_event
from ratio.template_env import shared_templates
templates = shared_templates()
from ratio.features import confidence_enabled_jinja
from ratio.llm import LLMClient, LlmError, PROMPT_VERSION, cache_key, file_sha256
from ratio.recall import make_short_name, grade_case_answer
from ratio.slides import (
    ImagesOnlyDeckError,
    extraction_prompt,
    parse_extraction_response,
    parse_slides,
    verify_items,
)

templates.env.globals["confidence_enabled"] = confidence_enabled_jinja
from ratio.features import mixed_enabled, slides_enabled  # noqa: E402
templates.env.globals["slides_enabled"] = slides_enabled
templates.env.globals["mixed_enabled"] = mixed_enabled

router = APIRouter(prefix="/slides")

MAX_SLIDES_BYTES = 25 * 1024 * 1024


@router.get("", response_class=HTMLResponse)
def slides_home(request: Request, user_id: int = Depends(require_user)):
    if not _slides_on():
        raise HTTPException(status_code=404)
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT d.id, d.title, d.subject, d.topic, d.lecture_date,
                       (SELECT count(*) FROM slide_items si WHERE si.document_id = d.id) AS items
                FROM documents d
                WHERE d.user_id = %s AND d.kind = 'slides'
                ORDER BY d.created_at DESC
                """,
                (user_id,),
            )
            rows = cur.fetchall()
    decks = [
        {"id": r[0], "title": (r[1] or "")[:60], "subject": r[2], "topic": r[3],
         "lecture_date": r[4], "items": r[5]}
        for r in rows
    ]
    return templates.TemplateResponse(
        request, "slides_home.html", {"decks": decks},
    )


@router.get("/upload", response_class=HTMLResponse)
def slides_upload_form(request: Request, user_id: int = Depends(require_user)):
    if not _slides_on():
        raise HTTPException(status_code=404)
    return templates.TemplateResponse(
        request, "slides_upload.html", {"error": None},
    )


@router.post("/upload")
async def slides_upload(
    request: Request,
    background_tasks: BackgroundTasks,
    user_id: int = Depends(require_write_user),
    file: UploadFile = Form(...),
    subject: str = Form(""),
    topic: str = Form(""),
    lecture_date: str = Form(""),
):
    if not _slides_on():
        raise HTTPException(status_code=404)
    pdf_bytes = await file.read()
    if not pdf_bytes:
        return templates.TemplateResponse(
            request, "slides_upload.html", {"error": "Please choose a PDF file."}
        )
    if len(pdf_bytes) > MAX_SLIDES_BYTES:
        return templates.TemplateResponse(
            request, "slides_upload.html", {"error": "That file is larger than 25 MB."}
        )
    if (file.filename or "").lower()[-4:] != ".pdf":
        return templates.TemplateResponse(
            request, "slides_upload.html", {"error": "Only PDF files are supported."}
        )

    parsed_date = None
    if lecture_date:
        try:
            parsed_date = datetime.strptime(lecture_date, "%Y-%m-%d").date()
        except ValueError:
            return templates.TemplateResponse(
                request, "slides_upload.html", {"error": "Lecture date must be YYYY-MM-DD."}
            )

    # parse now so image-only decks fail fast
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        tmp.write(pdf_bytes)
        tmp_path = tmp.name
    try:
        try:
            slides = parse_slides(tmp_path)
        except ImagesOnlyDeckError:
            return templates.TemplateResponse(
                request, "slides_upload.html",
                {"error": "This slide deck is images only; export it from PowerPoint as PDF instead."},
            )
    finally:
        Path(tmp_path).unlink(missing_ok=True)

    sha = file_sha256_of(pdf_bytes)
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM documents WHERE user_id = %s AND file_sha256 = %s",
                (user_id, sha),
            )
            existing = cur.fetchone()
            if existing:
                return RedirectResponse(f"/slides/review/{existing[0]}", status_code=303)
            title = Path(file.filename or "deck").stem
            cur.execute(
                """
                INSERT INTO documents (user_id, title, file_sha256, numbering,
                                       kind, subject, topic, lecture_date)
                VALUES (%s, %s, %s, 'app', 'slides', %s, %s, %s)
                RETURNING id
                """,
                (user_id, title, sha, subject.strip(), topic.strip(), parsed_date),
            )
            document_id = cur.fetchone()[0]
            for s in slides:
                cur.execute(
                    """
                    INSERT INTO paragraphs (document_id, para_no, label, text, numbering, kind)
                    VALUES (%s, %s, %s, %s, 'app', 'slides')
                    """,
                    (document_id, s["slide_no"], f"Slide {s['slide_no']}", s["text"]),
                )
            cur.execute(
                """
                INSERT INTO briefs (document_id, status, model, prompt_version)
                VALUES (%s, 'processing', '', %s)
                """,
                (document_id, PROMPT_VERSION),
            )
            log_event(cur, user_id, "upload", {
                "document_id": document_id, "kind": "slides",
            })
        conn.commit()

    from fastapi.concurrency import run_in_threadpool

    def job():
        with connect() as conn:
            run_slide_extraction(conn, document_id, user_id)

    background_tasks.add_task(run_in_threadpool, job)
    return templates.TemplateResponse(
        request, "slides_progress.html", {"document_id": document_id},
    )


def file_sha256_of(pdf_bytes: bytes) -> str:
    import hashlib

    return hashlib.sha256(pdf_bytes).hexdigest()


def _slides_on() -> bool:
    from ratio.features import mixed_enabled, slides_enabled

    return slides_enabled()


# --- grounded extraction ---------------------------------------------------------


def run_slide_extraction(conn, document_id: int, user_id: int) -> None:
    """Background job: extract items per slide, quote-check, store."""
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT para_no, text FROM paragraphs WHERE document_id = %s ORDER BY para_no",
                (document_id,),
            )
            slides = [
                {"slide_no": r[0], "text": r[1]} for r in cur.fetchall()
            ]
            if not slides:
                raise LlmError("no slides to extract")

            client = LLMClient.from_env()
            raw_items: list[dict] = []
            for slide in slides:
                response = client.chat.completions.create(
                    model=client.model,
                    temperature=0,
                    messages=[{"role": "user", "content": extraction_prompt(slide)}],
                    response_format={"type": "json_object"},
                )
                content = response.choices[0].message.content or ""
                for item in parse_extraction_response(content):
                    item["slide_no"] = slide["slide_no"]
                    raw_items.append(item)

            verified, dropped = verify_items(raw_items, slides)

            cur.execute("DELETE FROM slide_items WHERE document_id = %s", (document_id,))
            verified_rows = []
            for pos, item in enumerate(verified):
                cur.execute(
                    """
                    INSERT INTO slide_items
                        (document_id, item_type, name, body, slide_no, quote,
                         verify_status, position)
                    VALUES (%s, %s, %s, %s, %s, %s, 'verified', %s)
                    RETURNING id, item_type, name, body, slide_no, quote
                    """,
                    (document_id, item["item_type"], item["name"], item["body"],
                     item["slide_no"], item["quote"], pos),
                )
                verified_rows.append(cur.fetchone())
            cur.execute(
                """
                UPDATE briefs SET status = 'draft', finished_at = now()
                WHERE document_id = %s
                """,
                (document_id,),
            )
            # pre-lecture questions exist BEFORE confirmation, so she can
            # pretest before reviewing the answers
            _build_pretest_questions(cur, document_id, verified_rows)
            log_event(cur, user_id, "slides_extracted", {
                "document_id": document_id,
                "slides": len(slides), "items": len(verified), "dropped": dropped,
            })
        conn.commit()
    except Exception as exc:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE briefs SET status = 'failed', error = %s, finished_at = now() "
                "WHERE document_id = %s",
                ("The AI service could not read this deck. You can retry.", document_id),
            )
        try:
            log_event(conn, user_id, "slides_extraction_failed", {
                "document_id": document_id, "error": str(exc)[:200],
            })
        except Exception:
            pass
        conn.commit()


@router.get("/status/{document_id}", response_class=HTMLResponse)
def slides_status(document_id: int, request: Request, user_id: int = Depends(require_user)):
    if not _slides_on():
        raise HTTPException(status_code=404)
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM documents WHERE id = %s AND user_id = %s AND kind = 'slides'",
                (document_id, user_id),
            )
            if cur.fetchone() is None:
                raise HTTPException(status_code=404)
            cur.execute(
                "SELECT status, error FROM briefs WHERE document_id = %s ORDER BY id DESC LIMIT 1",
                (document_id,),
            )
            row = cur.fetchone()
    if row is None:
        raise HTTPException(status_code=404)
    status, error = row
    if status in ("draft", "confirmed"):
        response = HTMLResponse(
            f'<p class="status-confirmed">Done — opening…</p>'
        )
        response.headers["HX-Trigger"] = "slides-ready"
        return response
    if status == "failed":
        return templates.TemplateResponse(
            request, "slides_failed.html", {"document_id": document_id, "error": error},
        )
    return HTMLResponse('<p class="status-processing">Working…</p>')


@router.post("/retry/{document_id}")
def slides_retry(document_id: int, background_tasks: BackgroundTasks,
                 user_id: int = Depends(require_write_user)):
    if not _slides_on():
        raise HTTPException(status_code=404)
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM documents WHERE id = %s AND user_id = %s AND kind = 'slides'",
                (document_id, user_id),
            )
            if cur.fetchone() is None:
                raise HTTPException(status_code=404)
            cur.execute(
                "INSERT INTO briefs (document_id, status, model, prompt_version) "
                "SELECT document_id, 'processing', model, prompt_version FROM briefs "
                "WHERE document_id = %s ORDER BY id DESC LIMIT 1",
                (document_id,),
            )
        conn.commit()

    from fastapi.concurrency import run_in_threadpool

    def job():
        with connect() as conn:
            run_slide_extraction(conn, document_id, user_id)

    background_tasks.add_task(run_in_threadpool, job)
    return RedirectResponse(f"/slides/review/{document_id}", status_code=303)


# --- review ------------------------------------------------------------------------


@router.get("/review/{document_id}", response_class=HTMLResponse)
def slides_review(request: Request, document_id: int, user_id: int = Depends(require_user)):
    if not _slides_on():
        raise HTTPException(status_code=404)
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, title, subject, topic, lecture_date FROM documents "
                "WHERE id = %s AND user_id = %s AND kind = 'slides'",
                (document_id, user_id),
            )
            deck = cur.fetchone()
            if deck is None:
                raise HTTPException(status_code=404)
            cur.execute(
                "SELECT status FROM briefs WHERE document_id = %s ORDER BY id DESC LIMIT 1",
                (document_id,),
            )
            brief = cur.fetchone()
            status = brief[0] if brief else "processing"
            cur.execute(
                """
                SELECT id, item_type, name, body, slide_no, quote, verify_status, edited_by_user
                FROM slide_items WHERE document_id = %s ORDER BY position
                """,
                (document_id,),
            )
            items = cur.fetchall()
            cur.execute(
                "SELECT para_no, label, text FROM paragraphs WHERE document_id = %s ORDER BY para_no",
                (document_id,),
            )
            slides = cur.fetchall()
            log_event(cur, user_id, "slides_review_view", {"document_id": document_id})
        conn.commit()
    item_list = [
        {"id": r[0], "item_type": r[1], "name": r[2], "body": r[3],
         "slide_no": r[4], "quote": r[5], "status": r[6], "edited": r[7]}
        for r in items
    ]
    slide_list = [
        {"no": s[0], "label": s[1], "text": s[2]} for s in slides
    ]
    lecture_date = deck[4]
    today = date.today()
    pre_lecture = lecture_date is not None and lecture_date > today
    return templates.TemplateResponse(
        request, "slides_review.html",
        {
            "document_id": document_id, "title": deck[1], "subject": deck[2],
            "topic": deck[3], "lecture_date": lecture_date, "status": status,
            "items": item_list, "slides": slide_list,
            "pre_lecture": pre_lecture,
        },
    )


@router.post("/review/{document_id}/edit")
def slides_edit_item(
    document_id: int,
    item_id: int = Form(...),
    body: str = Form(...),
    user_id: int = Depends(require_write_user),
):
    if not _slides_on():
        raise HTTPException(status_code=404)
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM documents WHERE id = %s AND user_id = %s AND kind = 'slides'",
                (document_id, user_id),
            )
            if cur.fetchone() is None:
                raise HTTPException(status_code=404)
            cur.execute(
                """
                UPDATE slide_items SET body = %s, edited_by_user = TRUE
                WHERE id = %s AND document_id = %s
                """,
                (body, item_id, document_id),
            )
            log_event(cur, user_id, "slide_item_edit", {
                "document_id": document_id, "item_id": item_id,
            })
        conn.commit()
    return HTMLResponse("<span class='resolved-note'>Saved</span>")


@router.post("/review/{document_id}/looks-right")
def slides_looks_right(
    document_id: int,
    item_id: int = Form(...),
    user_id: int = Depends(require_user),
):
    if not _slides_on():
        raise HTTPException(status_code=404)
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM documents WHERE id = %s AND user_id = %s AND kind = 'slides'",
                (document_id, user_id),
            )
            if cur.fetchone() is None:
                raise HTTPException(status_code=404)
            log_event(cur, user_id, "slide_item_resolved", {
                "document_id": document_id, "item_id": item_id,
            })
        conn.commit()
    return HTMLResponse("<span class='resolved-note'>\u2713 Noted</span>")


# --- confirm: cards, pretest questions, case links ---------------------------------


@router.post("/review/{document_id}/confirm")
def slides_confirm(document_id: int, user_id: int = Depends(require_write_user)):
    if not _slides_on():
        raise HTTPException(status_code=404)
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, lecture_date FROM documents WHERE id = %s AND user_id = %s AND kind = 'slides'",
                (document_id, user_id),
            )
            deck = cur.fetchone()
            if deck is None:
                raise HTTPException(status_code=404)
            lecture_date = deck[1]

            cur.execute(
                "UPDATE briefs SET status = 'confirmed' "
                "WHERE document_id = %s AND status = 'draft'", (document_id,)
            )
            cur.execute(
                """
                SELECT id, item_type, name, body, slide_no, quote
                FROM slide_items WHERE document_id = %s ORDER BY position
                """,
                (document_id,),
            )
            items = cur.fetchall()
            created = _create_slide_cards(cur, document_id, user_id, items, lecture_date)
            _build_pretest_questions(cur, document_id, items)
            log_event(cur, user_id, "slides_confirmed", {
                "document_id": document_id, "cards": created,
            })
        conn.commit()
    return RedirectResponse("/slides", status_code=303)


def _create_slide_cards(cur, document_id: int, user_id: int, items, lecture_date) -> int:
    """Cards from confirmed slide items only.

    rule_to_elements: cue = rule name, answer = the elements (AI-graded).
    definition: cue = term, answer = meaning (AI-graded).
    statute: self-graded.
    case: linked to her case bank via the uniqueness matcher; unmatched
    ones are surfaced on the deck page as "Cases to brief".
    Scheduling starts at lecture_date (cards due then), else tomorrow.
    """
    from datetime import timedelta

    start = lecture_date or (date.today() + timedelta(days=1))
    created = 0
    for row in items:
        item_id, item_type, name, body, slide_no, quote = row
        if item_type == "rule":
            card_type = "rule_to_elements"
        elif item_type == "definition":
            card_type = "definition"
        elif item_type == "statute":
            card_type = "statute"
        elif item_type == "case":
            card_type = "case_mention"
        else:
            continue
        cur.execute(
            """
            INSERT INTO cards (document_id, type, cue_field_id, slide_item_id, active)
            VALUES (%s, %s, NULL, %s, TRUE)
            ON CONFLICT (document_id, type, slide_item_id)
            DO UPDATE SET active = TRUE
            RETURNING id
            """,
            (document_id, card_type, item_id),
        )
        card_id = cur.fetchone()[0]
        # scheduling: slide cards enter normal scheduling from lecture_date;
        # existing state (box/due) is never overwritten (DO NOTHING)
        cur.execute(
            """
            INSERT INTO card_state (user_id, card_id, box, due_on)
            VALUES (%s, %s, 1, %s)
            ON CONFLICT (user_id, card_id) DO NOTHING
            """,
            (user_id, card_id, start),
        )
        created += 1

    # case mentions: try linking each to her case bank (judgment
    # documents she owns, with their confirmed case names)
    cur.execute(
        """
        SELECT DISTINCT d.id, d.short_name, cn.value
        FROM documents d
        LEFT JOIN brief_fields cn ON cn.brief_id = (
            SELECT b.id FROM briefs b WHERE b.document_id = d.id
            ORDER BY b.id DESC LIMIT 1
        ) AND cn.name = 'case_name'
        WHERE d.user_id = %s AND d.kind = 'judgment'
        """,
        (user_id,),
    )
    candidates = [(r[0], r[1] or "", r[2] or "") for r in cur.fetchall()]
    for row in items:
        item_id, item_type, name, body, slide_no, quote = row
        if item_type != "case":
            continue
        ok, matched = grade_case_answer(name, candidates)
        if ok and matched:
            cur.execute(
                "UPDATE cards SET linked_document_id = %s WHERE document_id = %s AND slide_item_id = %s",
                (matched, document_id, item_id),
            )
    return created


def _build_pretest_questions(cur, document_id: int, items) -> int:
    """Pre-lecture questions from confirmed items (max 8)."""
    questions = []
    for row in items:
        item_id, item_type, name, body, slide_no, quote = row
        if item_type == "rule":
            questions.append((item_id,
                              f"What are the elements of {name}?" if name else
                              f"What rule does slide {slide_no} state?", body))
        elif item_type == "definition":
            questions.append((item_id, f"What does '{name}' mean?" if name else
                              f"What term does slide {slide_no} define?", body))
        elif item_type == "statute":
            questions.append((item_id, f"What does {name} concern?", body))
        # case mentions: she should try to recall what it holds
        elif item_type == "case":
            questions.append((item_id, f"What does the case {name} decide, per this deck?", body))
    cur.execute("DELETE FROM pretest_questions WHERE document_id = %s", (document_id,))
    for pos, (item_id, question, answer) in enumerate(questions[:8]):
        cur.execute(
            """
            INSERT INTO pretest_questions (document_id, item_id, question, answer, position)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (document_id, item_id, question, answer, pos),
        )
    return min(len(questions), 8)


@router.get("/deck/{document_id}/pretest", response_class=HTMLResponse)
def slides_pretest(request: Request, document_id: int, user_id: int = Depends(require_user)):
    """Before the lecture: up to 8 questions from this deck."""
    if not _slides_on():
        raise HTTPException(status_code=404)
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, lecture_date FROM documents WHERE id = %s AND user_id = %s AND kind = 'slides'",
                (document_id, user_id),
            )
            deck = cur.fetchone()
            if deck is None:
                raise HTTPException(status_code=404)
            lecture_date = deck[1]
            if lecture_date is None or lecture_date <= date.today():
                raise HTTPException(status_code=404)  # pre-lecture only before the date
            # available BEFORE confirmation: questions come from the
            # quote-checked extraction, not from confirmed review
            cur.execute(
                """
                SELECT q.id, q.question FROM pretest_questions q
                JOIN slide_items si ON si.id = q.item_id
                WHERE q.document_id = %s AND si.verify_status = 'verified'
                ORDER BY q.position LIMIT 8
                """,
                (document_id,),
            )
            rows = cur.fetchall()
    if not rows:
        raise HTTPException(status_code=404)
    return templates.TemplateResponse(
        request, "slides_pretest.html",
        {"document_id": document_id, "questions": [
            {"id": r[0], "question": r[1]} for r in rows
        ], "lecture_date": lecture_date},
    )


@router.post("/deck/{document_id}/pretest/answer")
def slides_pretest_answer(
    request: Request,
    document_id: int,
    question_id: int = Form(...),
    typed_answer: str = Form(...),
    user_id: int = Depends(require_user),
):
    """Pretest attempts: logged with mode='pretest', never scheduled, and
    excluded from first-attempt metrics (never marked first_attempt)."""
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM documents WHERE id = %s AND user_id = %s AND kind = 'slides'",
                (document_id, user_id),
            )
            if cur.fetchone() is None:
                raise HTTPException(status_code=404)
            cur.execute(
                "SELECT answer FROM pretest_questions WHERE id = %s AND document_id = %s",
                (question_id, document_id),
            )
            row = cur.fetchone()
            if row is None:
                raise HTTPException(status_code=404)
            answer = row[0]
            # the attempt logs against the card when one exists (after
            # confirm); before confirmation there is no card yet, so the
            # attempt is logged with card_id NULL — never scheduled,
            # never counted in first-attempt metrics
            cur.execute(
                "SELECT c.id FROM cards c JOIN pretest_questions q ON q.item_id = c.slide_item_id "
                "WHERE q.id = %s", (question_id,)
            )
            card_row = cur.fetchone()
            cur.execute(
                """
                INSERT INTO attempts (card_id, user_id, typed_answer, correct,
                                      hints_used, latency_ms, first_attempt, mode)
                VALUES (%s, %s, %s, FALSE, 0, 0, FALSE, 'pretest')
                """,
                (card_row[0] if card_row else None, user_id, typed_answer[:500]),
            )
            log_event(cur, user_id, "pretest_attempt", {
                "document_id": document_id, "question_id": question_id,
            })
        conn.commit()
    # self-graded reveal: she sees the answer and judges herself
    return templates.TemplateResponse(
        request, "slides_pretest_result.html",
        {"document_id": document_id, "question_id": question_id,
         "typed": typed_answer, "answer": answer},
    )
