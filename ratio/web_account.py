"""Feedback, account controls, and document deletion routes.

Feedback is open to everyone including the demo user (she may be reporting
a bug). Account changes and deletes are write operations: demo is refused.
"""

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from ratio.auth import require_user, require_write_user
from ratio.db import connect, log_event

templates = Jinja2Templates(directory="templates")
from ratio.features import confidence_enabled_jinja  # noqa: E402
templates.env.globals["confidence_enabled"] = confidence_enabled_jinja
from ratio.features import mixed_enabled, slides_enabled  # noqa: E402
templates.env.globals["slides_enabled"] = slides_enabled
templates.env.globals["mixed_enabled"] = mixed_enabled


router = APIRouter()


# --- feedback ------------------------------------------------------------------


@router.get("/feedback", response_class=HTMLResponse)
def feedback_form(request: Request, page_url: str = "", document_id: int | None = None,
                  user_id: int = Depends(require_user)):
    return templates.TemplateResponse(
        request, "feedback.html",
        {"page_url": page_url, "document_id": document_id, "saved": False},
    )


@router.post("/feedback")
def feedback_submit(
    request: Request,
    text: str = Form(...),
    page_url: str = Form(""),
    document_id: int | None = Form(None),
    user_id: int = Depends(require_user),
):
    text = text.strip()
    if not text:
        return templates.TemplateResponse(
            request, "feedback.html",
            {"page_url": page_url, "document_id": document_id, "saved": False,
             "error": "Please write a sentence about what went wrong."},
            status_code=400,
        )
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO feedback (user_id, text, page_url, document_id) VALUES (%s, %s, %s, %s)",
                (user_id, text[:2000], page_url[:500], document_id),
            )
            log_event(cur, user_id, "feedback", {
                "page_url": page_url[:200], "document_id": document_id,
            })
        conn.commit()
    return templates.TemplateResponse(
        request, "feedback.html",
        {"page_url": page_url, "document_id": document_id, "saved": True},
    )


# --- account ---------------------------------------------------------------------


@router.get("/account", response_class=HTMLResponse)
def account_page(request: Request, user_id: int = Depends(require_user)):
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT email, role FROM users WHERE id = %s", (user_id,))
            row = cur.fetchone()
    return templates.TemplateResponse(
        request, "account.html",
        {"email": row[0], "role": row[1], "error": None, "changed": False},
    )


@router.post("/account/password")
def change_password(
    request: Request,
    current_password: str = Form(...),
    new_password: str = Form(...),
    user_id: int = Depends(require_write_user),
):
    from argon2 import PasswordHasher
    from argon2.exceptions import VerifyMismatchError

    ph = PasswordHasher()
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT email, role, password_hash FROM users WHERE id = %s", (user_id,))
            row = cur.fetchone()
            email, role, password_hash = row
            error = None
            try:
                ph.verify(password_hash, current_password)
            except VerifyMismatchError:
                error = "That's not your current password."
            if error is None and len(new_password) < 10:
                error = "New password must be at least 10 characters."
            if error is None:
                cur.execute(
                    "UPDATE users SET password_hash = %s WHERE id = %s",
                    (ph.hash(new_password), user_id),
                )
                log_event(cur, user_id, "password_changed", {})
            changed = error is None
        conn.commit()
    return templates.TemplateResponse(
        request, "account.html",
        {"email": email, "role": role, "error": error, "changed": changed},
        status_code=200 if changed else 400,
    )


# --- delete document ---------------------------------------------------------------


@router.get("/document/{document_id}/delete", response_class=HTMLResponse)
def delete_confirm(
    request: Request, document_id: int, user_id: int = Depends(require_write_user)
):
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT title FROM documents WHERE id = %s AND user_id = %s",
                (document_id, user_id),
            )
            row = cur.fetchone()
    if row is None:
        raise HTTPException(status_code=404)
    return templates.TemplateResponse(
        request, "delete_document.html",
        {"document_id": document_id, "title": row[0]},
    )


@router.post("/document/{document_id}/delete")
def delete_document(
    request: Request, document_id: int, user_id: int = Depends(require_write_user)
):
    """Delete a document: rows go (paragraphs, briefs, brief_fields via
    cascade); cards are marked inactive (not deleted) so attempts and
    events survive for metrics."""
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM documents WHERE id = %s AND user_id = %s",
                (document_id, user_id),
            )
            if cur.fetchone() is None:
                raise HTTPException(status_code=404)
            cur.execute(
                "UPDATE cards SET active = FALSE WHERE document_id = %s",
                (document_id,),
            )
            # attempts reference cards; cards stay (inactive), so attempts
            # survive. paragraphs/briefs/brief_fields cascade from documents.
            cur.execute("DELETE FROM documents WHERE id = %s", (document_id,))
            log_event(cur, user_id, "document_deleted", {"document_id": document_id})
        conn.commit()
    return RedirectResponse("/cases", status_code=303)
