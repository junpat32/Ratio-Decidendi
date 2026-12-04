"""Ratio web app: FastAPI + Jinja2 + HTMX + Pico.css (CDN).

Server-rendered pages; extraction runs as a BackgroundTask and the upload
page polls status every 3 s. Only parse/llm/verify (via ratio.service)
are used — no extraction logic lives here.
"""

import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import BackgroundTasks, Depends, FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from psycopg import Connection
from starlette.middleware.sessions import SessionMiddleware

from ratio.auth import current_user_id, require_user, require_write_user
from ratio.db import connect, log_event, apply_migrations
from ratio.template_env import shared_templates
templates = shared_templates()
from ratio.grader import generate_ratio_elements
from ratio.parse import ScannedPdfError
from ratio.recall import create_cards_for_brief, make_short_name
from ratio.service import friendly_error, ingest_document, run_extraction

load_dotenv()

BASE_DIR = Path(__file__).parent.parent


IS_PRODUCTION = os.environ.get("APP_ENV") == "production"

if IS_PRODUCTION and not os.environ.get("SESSION_SECRET"):
    raise RuntimeError(
        "SESSION_SECRET must be set when APP_ENV=production. "
        "Generate one with: python -c \"import secrets; print(secrets.token_urlsafe(32))\""
    )

app = FastAPI(title="Ratio")
app.add_middleware(
    SessionMiddleware,
    secret_key=os.environ.get("SESSION_SECRET", "dev-secret-change-me"),
    https_only=IS_PRODUCTION,  # secure cookies: only sent over HTTPS
    same_site="lax",
)

from ratio.web_recall import router as recall_router  # noqa: E402
from ratio.web_account import router as account_router  # noqa: E402
from ratio.web_slides import router as slides_router  # noqa: E402
from ratio.web_mixed import router as mixed_router  # noqa: E402
from ratio.web_problems import router as problems_router  # noqa: E402
from ratio.web_case_map import router as case_map_router  # noqa: E402

app.include_router(recall_router)
app.include_router(account_router)
app.include_router(slides_router)
app.include_router(mixed_router)
app.include_router(problems_router)
app.include_router(case_map_router)

# installable web app assets (manifest, icons, service worker)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")

MAX_UPLOAD_BYTES = 25 * 1024 * 1024


# --- dependencies -----------------------------------------------------------


def db() -> Connection:
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


@app.on_event("startup")
def startup() -> None:
    apply_migrations()
    # briefs stuck in processing for > 10 minutes are marked failed
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE briefs SET status = 'failed',
                    error = 'Extraction timed out. You can retry.',
                    finished_at = now()
                WHERE status = 'processing' AND started_at < now() - interval '10 minutes'
                RETURNING document_id
                """
            )
            for (document_id,) in cur.fetchall():
                cur.execute(
                    "UPDATE documents SET title = title WHERE id = %s", (document_id,)
                )
        conn.commit()


@app.get("/healthz")
def healthz():
    """Render health check: 200 when the app and database respond."""
    try:
        with connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
    except Exception:
        return JSONResponse(status_code=503, content={"status": "db-down"})
    return {"status": "ok"}


# --- auth -------------------------------------------------------------------


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    if current_user_id(request) is None:
        return RedirectResponse("/login", status_code=303)
    return RedirectResponse("/cases", status_code=303)


@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request, error: str | None = None):
    if current_user_id(request) is not None:
        return RedirectResponse("/cases", status_code=303)
    return templates.TemplateResponse(
        request, "login.html", {"error": error}
    )


@app.post("/login")
def login(request: Request, email: str = Form(...), password: str = Form(...)):
    from argon2 import PasswordHasher
    from argon2.exceptions import VerifyMismatchError

    ph = PasswordHasher()
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, password_hash, role FROM users WHERE email = %s",
                (email.strip().lower(),),
            )
            row = cur.fetchone()
    if row is None:
        return templates.TemplateResponse(
            request, "login.html", {"error": "Wrong email or password."}, status_code=401
        )
    user_id, password_hash, role = row
    try:
        ph.verify(password_hash, password)
    except VerifyMismatchError:
        return templates.TemplateResponse(
            request, "login.html", {"error": "Wrong email or password."}, status_code=401
        )
    request.session["user_id"] = user_id
    request.session["role"] = role
    with connect() as conn:
        log_event(conn, user_id, "login", {"email": email.strip().lower()})
        conn.commit()
    return RedirectResponse("/cases", status_code=303)


@app.post("/login/demo")
def login_demo(request: Request):
    """One-click demo: shared read-only account for public judgments."""
    DEMO_LOGIN_EMAIL = "demo@ratio.app"
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM users WHERE email = %s AND role = 'demo'", (DEMO_LOGIN_EMAIL,))
            row = cur.fetchone()
    if row is None:
        return templates.TemplateResponse(
            request, "login.html",
            {"error": "Demo isn't set up yet — ask the administrator to seed it."},
            status_code=503,
        )
    request.session["user_id"] = row[0]
    request.session["role"] = "demo"
    with connect() as conn:
        log_event(conn, row[0], "login", {"email": DEMO_LOGIN_EMAIL, "demo": True})
        conn.commit()
    return RedirectResponse("/cases", status_code=303)


@app.post("/logout")
def logout(request: Request):
    request.session.pop("user_id", None)
    return RedirectResponse("/login", status_code=303)


# --- my cases ---------------------------------------------------------------


@app.get("/cases", response_class=HTMLResponse)
def cases(request: Request, user_id: int = Depends(require_user)):
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT d.id, d.title, b.status, d.created_at,
                       (SELECT count(*) FROM brief_fields f
                         WHERE f.brief_id = b.id AND f.verify_status LIKE 'verified%%') AS verified,
                       (SELECT count(*) FROM brief_fields f WHERE f.brief_id = b.id) AS total,
                       (SELECT f.value FROM brief_fields f
                         WHERE f.brief_id = b.id AND f.name = 'case_name') AS case_name,
                       (SELECT f.value FROM brief_fields f
                         WHERE f.brief_id = b.id AND f.name = 'court') AS court,
                       (SELECT f.value FROM brief_fields f
                         WHERE f.brief_id = b.id AND f.name = 'decision_date') AS decided
                FROM documents d
                JOIN briefs b ON b.id = (
                    SELECT id FROM briefs WHERE document_id = d.id ORDER BY id DESC LIMIT 1
                )
                WHERE d.user_id = %s
                ORDER BY d.created_at DESC
                """,
                (user_id,),
            )
            rows = cur.fetchall()
    items = [
        {
            "id": r[0],
            "title": (r[6] or r[1])[:60],  # case name when known, else the stored title
            "status": r[2], "created": r[3].strftime("%d %b %Y"),
            "verified": r[4], "total": r[5],
            "court": (r[7] or "")[:40], "date": (r[8] or "")[:24],
        }
        for r in rows
    ]
    return templates.TemplateResponse(request, "cases.html", {"items": items})


# --- upload -----------------------------------------------------------------


@app.get("/upload", response_class=HTMLResponse)
def upload_form(request: Request, user_id: int = Depends(require_user)):
    return templates.TemplateResponse(request, "upload.html", {"error": None})


@app.post("/upload")
async def upload(
    request: Request,
    background_tasks: BackgroundTasks,
    user_id: int = Depends(require_write_user),
    file: UploadFile = Form(...),
):
    pdf_bytes = await file.read()
    if not pdf_bytes:
        return templates.TemplateResponse(
            request, "upload.html", {"error": "Please choose a PDF file."}
        )
    if len(pdf_bytes) > MAX_UPLOAD_BYTES:
        return templates.TemplateResponse(
            request, "upload.html",
            {"error": "That file is larger than 25 MB. Try a smaller PDF — or split the judgment."},
        )
    if (file.filename or "").lower()[-4:] != ".pdf":
        return templates.TemplateResponse(
            request, "upload.html", {"error": "Only PDF files are supported."}
        )

    try:
        with connect() as conn:
            document_id, status = ingest_document(conn, pdf_bytes, user_id)
            conn.commit()
    except ScannedPdfError:
        return templates.TemplateResponse(
            request, "upload.html", {"error": friendly_error(ScannedPdfError())}
        )
    except Exception:
        return templates.TemplateResponse(
            request, "upload.html", {"error": "Could not read that PDF. Is it a valid judgment file?"}
        )

    if status in ("draft", "confirmed"):
        return RedirectResponse(f"/review/{document_id}", status_code=303)

    # status == "new" or "failed": run extraction in the background
    from fastapi.concurrency import run_in_threadpool

    def job():
        with connect() as conn:
            run_extraction(conn, document_id, user_id)

    background_tasks.add_task(run_in_threadpool, job)
    return templates.TemplateResponse(
        request, "upload_progress.html", {"document_id": document_id, "elapsed": 0}
    )


@app.get("/upload/status/{document_id}", response_class=HTMLResponse)
def upload_status(document_id: int, request: Request, user_id: int = Depends(require_user)):
    # ownership check
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM documents WHERE id = %s AND user_id = %s",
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
    if status == "draft":
        response = templates.TemplateResponse(request, "_status_done.html", {"document_id": document_id})
        response.headers["HX-Trigger"] = "brief-ready"
        return response
    if status == "confirmed":
        response = templates.TemplateResponse(request, "_status_done.html", {"document_id": document_id})
        response.headers["HX-Trigger"] = "brief-ready"
        return response
    if status == "failed":
        return templates.TemplateResponse(
            request, "_status_failed.html", {"document_id": document_id, "error": error}
        )
    return templates.TemplateResponse(request, "_status_processing.html", {"document_id": document_id})


@app.post("/retry/{document_id}")
def retry(request: Request, document_id: int, background_tasks: BackgroundTasks, user_id: int = Depends(require_write_user)):
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM documents WHERE id = %s AND user_id = %s",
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
            run_extraction(conn, document_id, user_id)

    background_tasks.add_task(run_in_threadpool, job)
    return templates.TemplateResponse(
        request, "upload_progress.html", {"document_id": document_id, "elapsed": 0}
    )


def _request_stub(session: dict | None = None):
    """Minimal request for rendering partial templates (session included so
    templates can check the demo role)."""
    from starlette.requests import Request

    scope = {
        "type": "http", "method": "GET", "path": "/", "headers": [],
        "query_string": b"", "session": session or {},
    }
    return Request(scope)


# --- review -----------------------------------------------------------------


@app.get("/review/{document_id}", response_class=HTMLResponse)
def review(request: Request, document_id: int, user_id: int = Depends(require_user)):
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, title, short_name, subject, topic, my_hook FROM documents "
                "WHERE id = %s AND user_id = %s",
                (document_id, user_id),
            )
            doc = cur.fetchone()
            if doc is None:
                raise HTTPException(status_code=404)
            cur.execute(
                "SELECT id, status, decision_type, dissent_present FROM briefs "
                "WHERE document_id = %s ORDER BY id DESC LIMIT 1",
                (document_id,),
            )
            brief = cur.fetchone()
            if brief is None:
                raise HTTPException(status_code=404)
            brief_id, status, decision_type, dissent = brief
            cur.execute(
                "SELECT name, value, para_no, para_label, quote, verify_status, "
                "edited_by_user, original_value FROM brief_fields "
                "WHERE brief_id = %s ORDER BY position",
                (brief_id,),
            )
            fields = cur.fetchall()
            cur.execute(
                "SELECT para_no, label, text FROM paragraphs WHERE document_id = %s ORDER BY para_no",
                (document_id,),
            )
            paras = cur.fetchall()
            cur.execute(
                "SELECT label, quote FROM ratio_elements WHERE document_id = %s ORDER BY id",
                (document_id,),
            )
            key_points = cur.fetchall()
            log_event(conn, user_id, "review_view", {"document_id": document_id})
        conn.commit()

    field_items = [
        {
            "name": f[0], "label": pretty_name(f[0]), "value": f[1], "para_no": f[2],
            "para_label": f[3], "quote": f[4] or "", "status": f[5], "edited": f[6],
        }
        for f in fields
    ]
    para_items = [
        {"no": p[0], "label": p[1] or str(p[0]), "text": p[2]} for p in paras
    ]

    def _field_value(name: str) -> str:
        for item in field_items:
            if item["name"] == name:
                return item["value"]
        return ""

    verified_count = sum(1 for f in field_items if f["status"].startswith("verified"))
    amber_count = len(field_items) - verified_count
    return templates.TemplateResponse(
        request,
        "review.html",
        {
            "document_id": document_id,
            "title": _field_value("case_name") or doc[1][:60],
            "citation": _field_value("citation"),
            "court": _field_value("court"),
            "decision_date": _field_value("decision_date"),
            "short_name": doc[2],
            "subject": doc[3],
            "topic": doc[4],
            "my_hook": doc[5],
            "verified_count": verified_count,
            "amber_count": amber_count,
            "status": status,
            "decision_type": decision_type,
            "dissent": dissent,
            "fields": field_items,
            "paragraphs": para_items,
            "quote_json": _quote_json(field_items),
            "key_points": [
                {"label": r[0], "quote": r[1]} for r in key_points
            ],
        },
    )


def _quote_json(fields: list[dict]) -> str:
    import json

    highlights = {}
    for f in fields:
        if f["para_no"] is not None and f["quote"]:
            highlights.setdefault(f["para_no"], []).append(
                {"field": f["name"], "quote": f["quote"]}
            )
    return json.dumps(highlights)


def pretty_name(name: str) -> str:
    return name.replace("_", " ").title()


@app.post("/review/{document_id}/edit")
def edit_field(
    request: Request,
    document_id: int,
    name: str = Form(...),
    value: str = Form(...),
    user_id: int = Depends(require_write_user),
):
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT b.id FROM briefs b JOIN documents d ON d.id = b.document_id "
                "WHERE d.id = %s AND d.user_id = %s ORDER BY b.id DESC LIMIT 1",
                (document_id, user_id),
            )
            row = cur.fetchone()
            if row is None:
                raise HTTPException(status_code=404)
            brief_id = row[0]
            cur.execute(
                """
                UPDATE brief_fields
                SET value = %s,
                    edited_by_user = TRUE,
                    original_value = CASE WHEN original_value = '' THEN %s ELSE original_value END
                WHERE brief_id = %s AND name = %s
                RETURNING name, value, verify_status, para_no, para_label
                """,
                (value, value, brief_id, name),
            )
            updated = cur.fetchone()
            if updated is None:
                raise HTTPException(status_code=404)
            log_event(conn, user_id, "field_edit", {
                "document_id": document_id, "field": name,
            })
        conn.commit()
    return templates.TemplateResponse(
        _request_stub(request.session), "_field_row.html",
        {
            "document_id": document_id,
            "field": {
                "name": updated[0], "label": pretty_name(updated[0]), "value": updated[1],
                "status": updated[2], "para_no": updated[3], "para_label": updated[4],
                "quote": "", "edited": True,
            },
        },
    )


@app.post("/review/{document_id}/looks-right")
def looks_right(
    document_id: int,
    name: str = Form(...),
    user_id: int = Depends(require_write_user),
):
    """She accepts an unverified field as-is after checking the source."""
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT b.id FROM briefs b JOIN documents d ON d.id = b.document_id "
                "WHERE d.id = %s AND d.user_id = %s ORDER BY b.id DESC LIMIT 1",
                (document_id, user_id),
            )
            row = cur.fetchone()
            if row is None:
                raise HTTPException(status_code=404)
            cur.execute(
                "SELECT name FROM brief_fields WHERE brief_id = %s AND name = %s",
                (row[0], name),
            )
            if cur.fetchone() is None:
                raise HTTPException(status_code=404)
            log_event(conn, user_id, "field_resolved", {
                "document_id": document_id, "field": name, "choice": "looks_right",
            })
        conn.commit()
    return HTMLResponse("<span class='resolved-note'>\u2713 Looks right — noted</span>")


@app.post("/review/{document_id}/confirm")
def confirm(document_id: int, user_id: int = Depends(require_write_user)):
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT b.id FROM briefs b JOIN documents d ON d.id = b.document_id "
                "WHERE d.id = %s AND d.user_id = %s ORDER BY b.id DESC LIMIT 1",
                (document_id, user_id),
            )
            row = cur.fetchone()
            if row is None:
                raise HTTPException(status_code=404)
            cur.execute(
                "UPDATE briefs SET status = 'confirmed' WHERE id = %s", (row[0],)
            )
            log_event(conn, user_id, "confirm", {"document_id": document_id})
            # recall cards are built from the confirmed fields only
            created = create_cards_for_brief(conn, document_id, row[0])
            log_event(conn, user_id, "cards_created", {
                "document_id": document_id, "cards": created,
            })
            # FEATURE_MIXED: backfill facts_to_topic cards on confirm
            from ratio.features import mixed_enabled

            if mixed_enabled():
                from ratio.web_mixed import backfill_topic_cards

                backfill_topic_cards(cur, user_id)
            # FEATURE_CASE_MAP: suggest links for this confirmed brief
            from ratio.features import case_map_enabled

            if case_map_enabled():
                from ratio.web_case_map import scan_document_links

                try:
                    suggestions = scan_document_links(conn, document_id, user_id)
                    log_event(conn, user_id, "case_links_suggested", {
                        "document_id": document_id, "suggestions": suggestions,
                    })
                except Exception:
                    log_event(conn, user_id, "case_links_scan_failed", {
                        "document_id": document_id,
                    })
            # grounded key elements for AI grading (regenerates only when
            # the ratio text changed; failures just leave the old set)
            try:
                elements = generate_ratio_elements(conn, document_id, row[0], user_id)
                if elements is not None:
                    log_event(conn, user_id, "ratio_elements", {
                        "document_id": document_id, "count": len(elements),
                    })
            except Exception:
                log_event(conn, user_id, "ratio_elements_failed", {
                    "document_id": document_id,
                })
            # default short_name from the case name if not yet set
            cur.execute(
                "SELECT short_name FROM documents WHERE id = %s", (document_id,)
            )
            if not cur.fetchone()[0]:
                cur.execute(
                    "SELECT value FROM brief_fields WHERE brief_id = %s AND name = 'case_name'",
                    (row[0],),
                )
                case_name_row = cur.fetchone()
                if case_name_row:
                    cur.execute(
                        "UPDATE documents SET short_name = %s WHERE id = %s",
                        (make_short_name(case_name_row[0]), document_id),
                    )
        conn.commit()
    return RedirectResponse("/cases", status_code=303)
