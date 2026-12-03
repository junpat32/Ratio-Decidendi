"""Extraction service: web layer glue around parse/llm/verify.

The web layer calls only this module; parse.py, llm.py and verify.py stay
framework-free.
"""

import time
from pathlib import Path

from ratio.db import connect, log_event, log_llm_call
from ratio.llm import LLMClient, LlmError, PROMPT_VERSION, cache_key, file_sha256
from ratio.parse import Paragraph, ScannedPdfError, collect_warnings, parse_pdf
from ratio.schema import Brief
from ratio.verify import brief_fields, verify_brief


def ingest_document(conn, pdf_bytes: bytes, user_id: int) -> tuple[int, str]:
    """Create a document (or return the existing one) + brief row.

    Dedupe: unique (user_id, file_sha256). The paragraphs are stored on
    first ingest. Returns (document_id, status) where status is the
    existing brief's status, or "new" for a fresh ingest.
    """
    sha = file_sha256_of(pdf_bytes)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, title FROM documents WHERE user_id = %s AND file_sha256 = %s",
            (user_id, sha),
        )
        row = cur.fetchone()
        if row:
            document_id, title = row
            cur.execute(
                "SELECT status FROM briefs WHERE document_id = %s ORDER BY id DESC LIMIT 1",
                (document_id,),
            )
            brief_row = cur.fetchone()
            status = brief_row[0] if brief_row else "new"
            return document_id, status

        # parse now so scanned PDFs fail fast (before any LLM cost)
        paras = parse_pdf_bytes(pdf_bytes)

        cur.execute(
            """
            INSERT INTO documents (user_id, title, file_sha256, numbering)
            VALUES (%s, %s, %s, %s) RETURNING id
            """,
            (user_id, Path(title_of(paras)).stem or "judgment", sha,
             paras[0].numbering if paras else "app"),
        )
        document_id = cur.fetchone()[0]

        for p in paras:
            cur.execute(
                """
                INSERT INTO paragraphs (document_id, para_no, label, text, numbering, kind)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (document_id, p.para_no, p.label or str(p.para_no), p.text, p.numbering, p.kind),
            )

        cur.execute(
            """
            INSERT INTO briefs (document_id, status, model, prompt_version)
            VALUES (%s, 'processing', %s, %s) RETURNING id
            """,
            (document_id, current_model(), PROMPT_VERSION),
        )
        log_event(conn, user_id, "upload", {"document_id": document_id, "sha256": sha})
        return document_id, "new"


def file_sha256_of(pdf_bytes: bytes) -> str:
    import hashlib

    return hashlib.sha256(pdf_bytes).hexdigest()


def title_of(paras: list[Paragraph]) -> str:
    # best effort: front matter text head as the working title
    if paras and paras[0].kind == "front_matter":
        return paras[0].text[:120]
    return "judgment"


def current_model() -> str:
    import os

    return os.environ.get("LLM_MODEL", "")


def parse_pdf_bytes(pdf_bytes: bytes) -> list[Paragraph]:
    import tempfile

    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        tmp.write(pdf_bytes)
        tmp_path = tmp.name
    try:
        return parse_pdf(tmp_path)
    finally:
        Path(tmp_path).unlink(missing_ok=True)


def run_extraction(conn, document_id: int, user_id: int) -> None:
    """Background job: extract the brief, verify, store fields.

    Fetches paragraphs from the DB (parse already happened at upload).
    Marks the brief draft on success, failed on error. Re-extraction
    (retry) never overwrites fields she edited.
    """
    started = time.perf_counter()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT text, para_no, label, numbering, kind FROM paragraphs "
                "WHERE document_id = %s ORDER BY para_no",
                (document_id,),
            )
            rows = cur.fetchall()
        paras = [
            Paragraph(para_no=r[1], text=r[0], numbering=r[3], label=r[2], kind=r[4])
            for r in rows
        ]
        client = LLMClient.from_env()
        # cache key from the document sha
        with conn.cursor() as cur:
            cur.execute("SELECT file_sha256 FROM documents WHERE id = %s", (document_id,))
            sha = cur.fetchone()[0]
        key = cache_key(sha, PROMPT_VERSION, client.model)
        brief, stats = client.extract_brief(paras, cache_key_str=key)
        log_llm_call(
            conn, document_id, stats.tokens_in, stats.tokens_out,
            stats.reasoning_tokens, stats.latency_ms, True, stats.cached,
        )

        results = verify_brief(brief, paras)
        status_by_name = {r.field_name: r.status for r in results}
        para_labels = {p.para_no: p.label or str(p.para_no) for p in paras}

        with conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM briefs WHERE document_id = %s ORDER BY id DESC LIMIT 1",
                (document_id,),
            )
            brief_id = cur.fetchone()[0]

            # fields she edited on ANY earlier brief keep their value on
            # re-extraction; original_value always preserves the model's text
            cur.execute(
                """
                SELECT DISTINCT ON (name) name, value, original_value, edited_by_user
                FROM brief_fields
                WHERE brief_id IN (SELECT id FROM briefs WHERE document_id = %s)
                ORDER BY name, brief_id DESC
                """,
                (document_id,),
            )
            existing = {r[0]: (r[1], r[2], r[3]) for r in cur.fetchall()}
            # cards reference brief_fields by id; deactivating them first
            # lets the field rows be replaced without cascade or FK failure
            # (learning history — card_state, attempts — is preserved)
            cur.execute(
                """
                UPDATE cards SET active = FALSE
                WHERE cue_field_id IN (
                    SELECT id FROM brief_fields WHERE brief_id = %s
                )
                """,
                (brief_id,),
            )
            cur.execute("DELETE FROM brief_fields WHERE brief_id = %s", (brief_id,))

            for pos, (name, field) in enumerate(brief_fields(brief)):
                if name in existing and existing[name][2]:
                    # she edited this field: keep her value
                    value, edited = existing[name][0], True
                    original = existing[name][1] or field.value
                else:
                    value, edited = field.value, False
                    original = field.value
                cur.execute(
                    """
                    INSERT INTO brief_fields
                        (brief_id, name, value, para_no, para_label, quote,
                         verify_status, edited_by_user, original_value, position)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (brief_id, name, value, field.para_no,
                     para_labels.get(field.para_no, "") if field.para_no is not None else "",
                     field.quote, status_by_name.get(name, ""), edited,
                     original, pos),
                )
            cur.execute(
                """
                UPDATE briefs SET status = 'draft', decision_type = %s,
                    dissent_present = %s, model = %s, prompt_version = %s,
                    error = NULL, finished_at = now()
                WHERE id = %s
                """,
                (brief.decision_type, brief.dissent_present, client.model,
                 PROMPT_VERSION, brief_id),
            )
            log_event(conn, user_id, "extraction_done", {
                "document_id": document_id,
                "duration_s": round(time.perf_counter() - started, 2),
                "cached": stats.cached,
            })
        conn.commit()
    except (ScannedPdfError, LlmError, Exception) as exc:
        friendly = friendly_error(exc)
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM briefs WHERE document_id = %s ORDER BY id DESC LIMIT 1",
                (document_id,),
            )
            brief_id = cur.fetchone()[0]
            cur.execute(
                "UPDATE briefs SET status = 'failed', error = %s, finished_at = now() WHERE id = %s",
                (friendly, brief_id),
            )
        try:
            log_llm_call(conn, document_id, None, None, None, None, False, False)
        except Exception:
            pass
        conn.commit()


def friendly_error(exc: Exception) -> str:
    """User-facing message; never a stack trace."""
    if isinstance(exc, ScannedPdfError):
        return (
            "This is a scanned copy, so Ratio can't read its text yet. "
            "Download the same case from CLJ or LexisNexis, or look for a "
            "text version on the e-Judgment Portal."
        )
    if isinstance(exc, LlmError):
        return (
            "The AI service could not draft this brief. Nothing was lost — "
            "you can retry, and if it keeps failing, check the API settings."
        )
    if isinstance(exc, Exception) and "DATABASE_URL" in str(exc):
        return "The app database is not configured."
    return "Something went wrong while extracting this judgment. You can retry."
