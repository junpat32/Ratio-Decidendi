"""Problem-question practice (FEATURE_PROBLEMS). All 404 when off.

GROUNDING: the LLM may classify and link, never introduce legal content.
Issue checklists link only to HER confirmed items — confirmed cases or
Phase B slide rules — by id from a whitelist sent with the prompt; invalid
ids are dropped. Feedback renders only the linked items' confirmed text
plus fixed templates. No free-form AI feedback text.
"""

import json

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ratio.auth import require_user, require_write_user
from ratio.db import connect, log_event
from ratio.features import problems_enabled
from ratio.template_env import shared_templates

templates = shared_templates()

router = APIRouter(prefix="/problems")

GRADER_TIMEOUT_S = 30


def _problems_on() -> bool:
    return problems_enabled()


# --- grounded material for the LLM ------------------------------------------------


def _confirmed_materials(cur, user_id: int) -> tuple[list[dict], list[dict]]:
    """(cases, rules) she owns that are CONFIRMED — the only things the
    LLM may link to. Cases: confirmed judgment briefs (short name + ratio).
    Rules: confirmed slide rule items (name + elements)."""
    cur.execute(
        """
        SELECT d.id, d.short_name, bf.value
        FROM documents d
        JOIN briefs b ON b.document_id = d.id AND b.status = 'confirmed'
        JOIN brief_fields bf ON bf.brief_id = b.id AND bf.name = 'ratio'
        WHERE d.user_id = %s AND d.kind = 'judgment' AND bf.value <> ''
        """,
        (user_id,),
    )
    cases = [
        {"id": r[0], "kind": "case", "short_name": r[1] or "", "ratio": r[2]}
        for r in cur.fetchall()
    ]
    cur.execute(
        """
        SELECT si.id, si.name, si.body, si.quote
        FROM slide_items si
        JOIN documents d ON d.id = si.document_id
        JOIN briefs b ON b.document_id = d.id AND b.status = 'confirmed'
        WHERE d.user_id = %s AND si.item_type = 'rule' AND si.verify_status = 'verified'
        """,
        (user_id,),
    )
    rules = [
        {"id": r[0], "kind": "rule", "name": r[1], "elements": r[2], "quote": r[3]}
        for r in cur.fetchall()
    ]
    return cases, rules


ISSUE_PROMPT = """A law student is practising a problem question. Propose the
issues it raises. You may ONLY link each issue to one of her confirmed
materials, by id from the lists below — never invent cases or rules.

Her confirmed cases (id — short name — ratio):
{cases}

Her confirmed slide rules (id — name — elements):
{rules}

The problem question:
{question}

Return JSON:
{{"issues": [
  {{"label": "the issue in one line",
    "linked_kind": "case" or "rule",
    "linked_id": <an id from the lists above>}}
]}}

Rules:
- Use ONLY ids from the lists. If an issue does not map to one of her
  materials, do not include it.
- No commentary, no free-form text."""


def issue_prompt(question: str, cases: list[dict], rules: list[dict]) -> str:
    case_lines = "\n".join(
        f"{c['id']} — {c['short_name'] or '(unnamed)'} — {c['ratio'][:120]}" for c in cases
    ) or "(none)"
    rule_lines = "\n".join(
        f"{r['id']} — {r['name'] or '(unnamed)'} — {r['elements'][:120]}" for r in rules
    ) or "(none)"
    return ISSUE_PROMPT.format(cases=case_lines, rules=rule_lines, question=question[:4000])


def parse_issue_proposal(content: str) -> list[dict]:
    """Parse the LLM JSON (fence-tolerant) into raw proposals."""
    from pydantic import BaseModel, Field as PydField, ValidationError

    class Proposal(BaseModel):
        issues: list[dict] = PydField(default_factory=list)

    if content.lstrip().startswith("```"):
        content = content.lstrip().split("\n", 1)[1]
        if "```" in content:
            content = content.rsplit("```", 1)[0]
    data = Proposal.model_validate(json.loads(content))
    return [i for i in data.issues if isinstance(i, dict)]


def validate_proposals(
    proposals: list[dict], cases: list[dict], rules: list[dict]
) -> list[dict]:
    """Drop any proposal whose linked id is not hers and confirmed."""
    case_ids = {c["id"] for c in cases}
    rule_ids = {r["id"] for r in rules}
    valid = []
    for p in proposals:
        kind, linked_id = p.get("linked_kind"), p.get("linked_id")
        label = (p.get("label") or "").strip()
        if not label:
            continue
        if kind == "case" and linked_id in case_ids:
            valid.append({"label": label[:200], "linked_kind": "case", "linked_id": linked_id})
        elif kind == "rule" and linked_id in rule_ids:
            valid.append({"label": label[:200], "linked_kind": "rule", "linked_id": linked_id})
    return valid


# --- grading -----------------------------------------------------------------------


GRADE_PROMPT = """A law student answered a problem question. For each issue
in her checklist, judge whether her answer covered it.

The problem question:
{question}

Her answer:
{answer}

Checklist issues (issue_id — label):
{issues}

For EACH issue return exactly:
spotted: "yes" | "partly" | "no" (did she spot the issue at all)
rule_stated: "yes" | "partly" | "no" (did she state the relevant rule)
applied_to_facts: "yes" | "partly" | "no" (did she apply it to the facts)
conclusion: "yes" | "no" (did she reach a conclusion on it)

Return JSON:
{{"marks": {{"<issue_id>": {{"spotted": "...", "rule_stated": "...",
 "applied_to_facts": "...", "conclusion": "..."}}}}}}

Rules: use ONLY issue ids from the checklist. No commentary."""


def grade_prompt(question: str, answer: str, issues: list[dict]) -> str:
    lines = "\n".join(f"{i['id']} — {i['label']}" for i in issues)
    return GRADE_PROMPT.format(question=question[:2000], answer=answer[:4000], issues=lines)


def parse_grade_output(content: str, known_ids: set[int]) -> dict | None:
    """Validate grading JSON: reject unknown issue ids and bad values."""
    from pydantic import BaseModel, ValidationError

    class Mark(BaseModel):
        spotted: str
        rule_stated: str
        applied_to_facts: str
        conclusion: str

    try:
        if content.lstrip().startswith("```"):
            content = content.lstrip().split("\n", 1)[1]
            if "```" in content:
                content = content.rsplit("```", 1)[0]
        data = json.loads(content)
        raw = data.get("marks", {})
        valid_sets = {"spotted": {"yes", "partly", "no"},
                      "rule_stated": {"yes", "partly", "no"},
                      "applied_to_facts": {"yes", "partly", "no"},
                      "conclusion": {"yes", "no"}}
        marks = {}
        for key, value in raw.items():
            try:
                issue_id = int(key)
            except (TypeError, ValueError):
                continue
            if issue_id not in known_ids or not isinstance(value, dict):
                continue
            if not all(value.get(f) in valid_sets[f] for f in valid_sets):
                continue
            marks[str(issue_id)] = {f: value[f] for f in valid_sets}
        return marks or None
    except (json.JSONDecodeError, ValidationError, Exception):
        return None


# --- routes ------------------------------------------------------------------------


@router.get("", response_class=HTMLResponse)
def problems_home(request: Request, user_id: int = Depends(require_user)):
    if not _problems_on():
        raise HTTPException(status_code=404)
    # problems are private to their owner — hidden for demo users
    if request.session.get("role") == "demo":
        raise HTTPException(status_code=404)
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT p.id, p.subject, p.text, p.created_at,
                       (SELECT count(*) FROM problem_issues i
                         WHERE i.problem_id = p.id AND i.active) AS issues
                FROM problems p
                WHERE p.user_id = %s
                ORDER BY p.created_at DESC
                """,
                (user_id,),
            )
            rows = cur.fetchall()
    problems = [
        {"id": r[0], "subject": r[1], "text": r[2][:120],
         "created": r[3].strftime("%d %b %Y"), "issues": r[4]}
        for r in rows
    ]
    return templates.TemplateResponse(
        request, "problems_home.html", {"problems": problems},
    )


@router.get("/new", response_class=HTMLResponse)
def problems_new_form(request: Request, user_id: int = Depends(require_user)):
    if not _problems_on():
        raise HTTPException(status_code=404)
    if request.session.get("role") == "demo":
        raise HTTPException(status_code=404)
    return templates.TemplateResponse(
        request, "problems_new.html", {"error": None},
    )


@router.post("/new")
def problems_create(
    request: Request,
    text: str = Form(...),
    subject: str = Form(""),
    time_limit_minutes: int = Form(0),
    user_id: int = Depends(require_write_user),
):
    if not _problems_on():
        raise HTTPException(status_code=404)
    text = text.strip()
    if not text:
        return templates.TemplateResponse(
            request, "problems_new.html", {"error": "Paste the question text first."},
            status_code=400,
        )
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO problems (user_id, subject, text, time_limit_minutes)
                VALUES (%s, %s, %s, %s) RETURNING id
                """,
                (user_id, subject.strip()[:60], text[:8000],
                 time_limit_minutes if time_limit_minutes > 0 else None),
            )
            problem_id = cur.fetchone()[0]

            # grounded issue checklist from her confirmed materials
            cases, rules = _confirmed_materials(cur, user_id)
            issues, note = [], None
            if cases or rules:
                from ratio.llm import LLMClient, LlmError

                try:
                    client = LLMClient.from_env()
                    response = client.chat.completions.create(
                        model=client.model,
                        temperature=0,
                        messages=[{"role": "user", "content": issue_prompt(text, cases, rules)}],
                        response_format={"type": "json_object"},
                        timeout=GRADER_TIMEOUT_S,
                    )
                    proposals = parse_issue_proposal(response.choices[0].message.content or "")
                    issues = validate_proposals(proposals, cases, rules)
                except (LlmError, Exception):
                    issues = []
            if not issues:
                note = "Ratio couldn't match this question to your materials yet. Add issues yourself."
            for pos, issue in enumerate(issues):
                cur.execute(
                    """
                    INSERT INTO problem_issues (problem_id, label, linked_kind, linked_id, source)
                    VALUES (%s, %s, %s, %s, 'ai')
                    """,
                    (problem_id, issue["label"], issue["linked_kind"], issue["linked_id"]),
                )
            log_event(cur, user_id, "problem_created", {
                "problem_id": problem_id, "issues": len(issues),
            })
        conn.commit()
    return RedirectResponse(f"/problems/{problem_id}", status_code=303)


@router.get("/{problem_id}", response_class=HTMLResponse)
def problems_view(request: Request, problem_id: int, user_id: int = Depends(require_user)):
    if not _problems_on():
        raise HTTPException(status_code=404)
    if request.session.get("role") == "demo":
        raise HTTPException(status_code=404)
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, subject, text, time_limit_minutes FROM problems "
                "WHERE id = %s AND user_id = %s",
                (problem_id, user_id),
            )
            problem = cur.fetchone()
            if problem is None:
                raise HTTPException(status_code=404)
            cur.execute(
                """
                SELECT i.id, i.label, i.linked_kind, i.linked_id, i.source
                FROM problem_issues i
                WHERE i.problem_id = %s AND i.active
                ORDER BY i.id
                """,
                (problem_id,),
            )
            issues = cur.fetchall()
            # linked item display info from her confirmed bank
            issue_items = []
            for row in issues:
                label = row[1]
                kind, linked_id = row[2], row[3]
                if kind == "case":
                    cur.execute(
                        """
                        SELECT d.short_name, bf.value FROM documents d
                        JOIN briefs b ON b.document_id = d.id AND b.status = 'confirmed'
                        JOIN brief_fields bf ON bf.brief_id = b.id AND bf.name = 'ratio'
                        WHERE d.id = %s AND d.user_id = %s
                        """,
                        (linked_id, user_id),
                    )
                    linked = cur.fetchone()
                    detail = linked[0] if linked else "(case no longer confirmed)"
                    ratio = linked[1] if linked else ""
                else:
                    cur.execute(
                        """
                        SELECT si.name, si.body, si.quote FROM slide_items si
                        JOIN documents d ON d.id = si.document_id
                        JOIN briefs b ON b.document_id = d.id AND b.status = 'confirmed'
                        WHERE si.id = %s AND d.user_id = %s AND si.verify_status = 'verified'
                        """,
                        (linked_id, user_id),
                    )
                    linked = cur.fetchone()
                    detail = linked[0] if linked else "(rule no longer confirmed)"
                    ratio = linked[2] if linked else ""
                issue_items.append({
                    "id": row[0], "label": label, "kind": kind, "linked_id": linked_id,
                    "source": row[4], "linked_name": detail, "linked_quote": ratio,
                })
            cur.execute(
                "SELECT count(*) FROM problem_attempts WHERE problem_id = %s",
                (problem_id,),
            )
            attempts = cur.fetchone()[0]
    return templates.TemplateResponse(
        request, "problems_view.html",
        {
            "problem": {
                "id": problem[0], "subject": problem[1], "text": problem[2],
                "time_limit": problem[3],
            },
            "issues": issue_items, "attempts": attempts,
        },
    )


@router.post("/{problem_id}/issues/add")
def problems_add_issue(
    request: Request,
    problem_id: int,
    label: str = Form(...),
    linked_kind: str = Form(...),
    linked_id: int = Form(...),
    user_id: int = Depends(require_write_user),
):
    """She adds her own issue by choosing a case or rule from her bank."""
    if not _problems_on():
        raise HTTPException(status_code=404)
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM problems WHERE id = %s AND user_id = %s",
                (problem_id, user_id),
            )
            if cur.fetchone() is None:
                raise HTTPException(status_code=404)
            # validate the linked id belongs to her and is confirmed
            cases, rules = _confirmed_materials(cur, user_id)
            known = {c["id"] for c in cases} if linked_kind == "case" else {r["id"] for r in rules}
            if linked_id not in known:
                raise HTTPException(status_code=404)
            cur.execute(
                """
                INSERT INTO problem_issues (problem_id, label, linked_kind, linked_id, source)
                VALUES (%s, %s, %s, %s, 'user')
                """,
                (problem_id, label.strip()[:200], linked_kind, linked_id),
            )
            log_event(cur, user_id, "problem_issue_added", {
                "problem_id": problem_id, "source": "user",
            })
        conn.commit()
    return RedirectResponse(f"/problems/{problem_id}", status_code=303)


@router.post("/{problem_id}/issues/{issue_id}/remove")
def problems_remove_issue(
    request: Request,
    problem_id: int,
    issue_id: int,
    user_id: int = Depends(require_write_user),
):
    if not _problems_on():
        raise HTTPException(status_code=404)
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM problems WHERE id = %s AND user_id = %s",
                (problem_id, user_id),
            )
            if cur.fetchone() is None:
                raise HTTPException(status_code=404)
            cur.execute(
                "UPDATE problem_issues SET active = FALSE WHERE id = %s AND problem_id = %s",
                (issue_id, problem_id),
            )
        conn.commit()
    return RedirectResponse(f"/problems/{problem_id}", status_code=303)


@router.post("/{problem_id}/issues/{issue_id}/label")
def problems_rename_issue(
    request: Request,
    problem_id: int,
    issue_id: int,
    label: str = Form(...),
    user_id: int = Depends(require_write_user),
):
    if not _problems_on():
        raise HTTPException(status_code=404)
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM problems WHERE id = %s AND user_id = %s",
                (problem_id, user_id),
            )
            if cur.fetchone() is None:
                raise HTTPException(status_code=404)
            cur.execute(
                "UPDATE problem_issues SET label = %s WHERE id = %s AND problem_id = %s",
                (label.strip()[:200], issue_id, problem_id),
            )
        conn.commit()
    return RedirectResponse(f"/problems/{problem_id}", status_code=303)


@router.get("/{problem_id}/answer", response_class=HTMLResponse)
def problems_answer_form(request: Request, problem_id: int,
                         user_id: int = Depends(require_user)):
    if not _problems_on():
        raise HTTPException(status_code=404)
    if request.session.get("role") == "demo":
        raise HTTPException(status_code=404)
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT text, time_limit_minutes FROM problems WHERE id = %s AND user_id = %s",
                (problem_id, user_id),
            )
            problem = cur.fetchone()
            if problem is None:
                raise HTTPException(status_code=404)
            cur.execute(
                "SELECT count(*) FROM problem_issues WHERE problem_id = %s AND active",
                (problem_id,),
            )
            issue_count = cur.fetchone()[0]
    if issue_count == 0:
        return RedirectResponse(f"/problems/{problem_id}", status_code=303)
    return templates.TemplateResponse(
        request, "problems_answer.html",
        {
            "problem": {"id": problem_id, "text": problem[0], "time_limit": problem[1]},
            "issue_count": issue_count,
        },
    )


@router.post("/{problem_id}/submit")
def problems_submit(
    request: Request,
    problem_id: int,
    answer_text: str = Form(...),
    user_id: int = Depends(require_write_user),
):
    if not _problems_on():
        raise HTTPException(status_code=404)
    answer_text = answer_text.strip()
    if not answer_text:
        return RedirectResponse(f"/problems/{problem_id}/answer", status_code=303)

    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT text FROM problems WHERE id = %s AND user_id = %s",
                (problem_id, user_id),
            )
            problem = cur.fetchone()
            if problem is None:
                raise HTTPException(status_code=404)
            question = problem[0]
            cur.execute(
                """
                SELECT i.id, i.label, i.linked_kind, i.linked_id
                FROM problem_issues i
                WHERE i.problem_id = %s AND i.active
                ORDER BY i.id
                """,
                (problem_id,),
            )
            issue_rows = cur.fetchall()

            marks = None
            if issue_rows:
                issues = [
                    {"id": r[0], "label": r[1], "linked_kind": r[2], "linked_id": r[3]}
                    for r in issue_rows
                ]
                from ratio.llm import LLMClient, LlmError

                try:
                    client = LLMClient.from_env()
                    response = client.chat.completions.create(
                        model=client.model,
                        temperature=0,
                        messages=[{"role": "user", "content": grade_prompt(question, answer_text, issues)}],
                        response_format={"type": "json_object"},
                        timeout=GRADER_TIMEOUT_S,
                    )
                    marks = parse_grade_output(
                        response.choices[0].message.content or "",
                        {i["id"] for i in issues},
                    )
                except (LlmError, Exception):
                    marks = None

            fallback = marks is None
            if fallback:
                log_event(cur, user_id, "problem_grading_failed", {
                    "problem_id": problem_id,
                })
            cur.execute(
                """
                INSERT INTO problem_attempts (problem_id, answer_text, ai_result_json,
                                              overrides_json, fallback)
                VALUES (%s, %s, %s, '{}'::jsonb, %s)
                """,
                (problem_id, answer_text[:8000],
                 json.dumps(marks) if marks else None, fallback),
            )
            log_event(cur, user_id, "problem_attempted", {
                "problem_id": problem_id, "fallback": fallback,
            })
        conn.commit()

    # feedback screen: rebuild issue detail from her confirmed bank
    with connect() as conn:
        with conn.cursor() as cur:
            issue_items = _issue_display(cur, user_id, problem_id)
    return templates.TemplateResponse(
        request, "problems_feedback.html",
        {
            "problem": {"id": problem_id, "text": question},
            "issues": issue_items,
            "marks": marks or {},
            "fallback": fallback,
            "answer_text": answer_text,
        },
    )


def _issue_display(cur, user_id: int, problem_id: int) -> list[dict]:
    """Issues with linked items' confirmed text for display."""
    cur.execute(
        """
        SELECT i.id, i.label, i.linked_kind, i.linked_id
        FROM problem_issues i
        WHERE i.problem_id = %s AND i.active
        ORDER BY i.id
        """,
        (problem_id,),
    )
    items = []
    for row in cur.fetchall():
        kind, linked_id = row[2], row[3]
        if kind == "case":
            cur.execute(
                """
                SELECT d.short_name, bf.value FROM documents d
                JOIN briefs b ON b.document_id = d.id AND b.status = 'confirmed'
                JOIN brief_fields bf ON bf.brief_id = b.id AND bf.name = 'ratio'
                WHERE d.id = %s AND d.user_id = %s
                """,
                (linked_id, user_id),
            )
            linked = cur.fetchone()
            name = linked[0] if linked else "(case no longer confirmed)"
            quote = linked[1] if linked else ""
        else:
            cur.execute(
                """
                SELECT si.name, si.quote FROM slide_items si
                JOIN documents d ON d.id = si.document_id
                JOIN briefs b ON b.document_id = d.id AND b.status = 'confirmed'
                WHERE si.id = %s AND d.user_id = %s AND si.verify_status = 'verified'
                """,
                (linked_id, user_id),
            )
            linked = cur.fetchone()
            name = linked[0] if linked else "(rule no longer confirmed)"
            quote = linked[1] if linked else ""
        items.append({
            "id": row[0], "label": row[1], "kind": kind,
            "linked_name": name, "linked_quote": quote,
        })
    return items


@router.post("/{problem_id}/attempt/{attempt_id}/override")
def problems_override(
    request: Request,
    problem_id: int,
    attempt_id: int,
    issue_id: int = Form(...),
    user_id: int = Depends(require_write_user),
):
    """'I did cover this' — logged per issue on the attempt."""
    if not _problems_on():
        raise HTTPException(status_code=404)
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM problems WHERE id = %s AND user_id = %s",
                (problem_id, user_id),
            )
            if cur.fetchone() is None:
                raise HTTPException(status_code=404)
            cur.execute(
                "SELECT overrides_json FROM problem_attempts WHERE id = %s AND problem_id = %s",
                (attempt_id, problem_id),
            )
            row = cur.fetchone()
            if row is None:
                raise HTTPException(status_code=404)
            overrides = row[0] or {}
            overrides[str(issue_id)] = True
            cur.execute(
                "UPDATE problem_attempts SET overrides_json = %s::jsonb WHERE id = %s",
                (json.dumps(overrides), attempt_id),
            )
            log_event(cur, user_id, "problem_override", {
                "problem_id": problem_id, "attempt_id": attempt_id, "issue_id": issue_id,
            })
        conn.commit()
    return HTMLResponse("<span class='resolved-note'>\u2713 Noted</span>")
