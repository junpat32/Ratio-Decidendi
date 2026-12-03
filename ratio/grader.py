"""Grounded AI grading for case_to_principle cards.

Elements: when a brief is confirmed, the LLM splits the confirmed ratio
into 2-4 key elements {label, quote}; every quote is verified verbatim
against the ratio text with the existing normalize() check — unverifiable
elements are dropped, and fewer than 2 survivors keeps the card on plain
self-grading.

Grading: her typed answer is checked against each element — the LLM
returns {element_id: covered|partly|missing}; correct when covered=1,
partly=0.5 totals >= 2/3. Fallbacks: 20 s timeout, invalid JSON, or any
error -> self-grade, and the failure is logged.
"""

import json
import os
import time
from datetime import date

from pydantic import BaseModel, Field as PydField, ValidationError

from ratio.verify import normalize

GRADER_TIMEOUT_S = 20
DEMO_DAILY_CAP = 20
PASS_FRACTION = 2 / 3


class RatioElement(BaseModel):
    label: str
    quote: str


class ElementList(BaseModel):
    elements: list[RatioElement] = PydField(default_factory=list)


class ElementGrades(BaseModel):
    """LLM verdict per element: element_id -> covered|partly|missing."""

    grades: dict[str, str]

    def score(self) -> tuple[float, int]:
        values = {"covered": 1.0, "partly": 0.5, "missing": 0.0}
        total = sum(values.get(v, 0.0) for v in self.grades.values())
        return total, len(self.grades)


EXTRACT_PROMPT = """You split a legal ratio into key elements.

Rules:
- Return 2-4 elements. Each label is at most 12 words.
- Each quote is 5-25 words copied WORD FOR WORD from the ratio text.
- Never invent text: every quote must appear in the ratio.

Ratio text:
{ratio}

Return JSON: {{"elements": [{{"label": "...", "quote": "..."}}]}}"""


GRADE_PROMPT = """A law student stated the principle of a case in her own words.
Check whether each key element of the case's ratio is covered.

Key elements:
{elements}

Her answer:
{answer}

For EACH element, reply exactly one of "covered", "partly", "missing".
Return JSON: {{"grades": {{"<element_id>": "covered|partly|missing", ...}}}}"""


def extract_elements(client, ratio_text: str) -> list[RatioElement]:
    """LLM call to split the ratio; quotes verified verbatim after."""
    response = client.chat.completions.create(
        model=client.model,
        temperature=0,
        messages=[{"role": "user", "content": EXTRACT_PROMPT.format(ratio=ratio_text)}],
        response_format={"type": "json_object"},
        timeout=GRADER_TIMEOUT_S,
    )
    content = response.choices[0].message.content or ""
    if content.lstrip().startswith("```"):
        content = content.lstrip().split("\n", 1)[1]
        if "```" in content:
            content = content.rsplit("```", 1)[0]
    data = json.loads(content)
    return ElementList.model_validate(data).elements


def verify_elements(elements: list[RatioElement], ratio_text: str) -> list[RatioElement]:
    """Drop elements whose quote is not in the (normalized) ratio text."""
    ratio_n = normalize(ratio_text)
    kept = []
    for el in elements:
        if el.quote and el.quote.strip() and normalize(el.quote) in ratio_n:
            kept.append(el)
    return kept


def grade_answer(client, elements: list[dict], answer: str) -> dict[str, str] | None:
    """LLM grading: returns {element_id: grade} or None on any failure."""
    try:
        element_text = "\n".join(f"{e['id']}: {e['label']}" for e in elements)
        response = client.chat.completions.create(
            model=client.model,
            temperature=0,
            messages=[
                {"role": "user", "content": GRADE_PROMPT.format(
                    elements=element_text, answer=answer)}
            ],
            response_format={"type": "json_object"},
            timeout=GRADER_TIMEOUT_S,
        )
        content = response.choices[0].message.content or ""
        if content.lstrip().startswith("```"):
            content = content.lstrip().split("\n", 1)[1]
            if "```" in content:
                content = content.rsplit("```", 1)[0]
        data = json.loads(content)
        graded = ElementGrades.model_validate(data)
        # only accept verdicts for known element ids with valid values
        valid = {"covered", "partly", "missing"}
        known = {str(e["id"]) for e in elements}
        cleaned = {k: v for k, v in graded.grades.items() if k in known and v in valid}
        return cleaned or None
    except Exception:
        return None


def grade_score(grades: dict[str, str]) -> tuple[float, int]:
    values = {"covered": 1.0, "partly": 0.5, "missing": 0.0}
    total = sum(values.get(v, 0.0) for v in grades.values())
    return total, len(grades)


def is_correct(grades: dict[str, str]) -> bool:
    total, count = grade_score(grades)
    if count == 0:
        return False
    return (total / count) >= PASS_FRACTION


def grader_effort() -> str:
    return os.environ.get("GRADER_REASONING_EFFORT", "low")


def demo_calls_today(cur, demo_user_id: int) -> int:
    """AI grading calls by the demo account today (for the cap)."""
    cur.execute(
        """
        SELECT count(*) FROM events
        WHERE user_id = %s AND type = 'ai_grade' AND at::date = CURRENT_DATE
        """,
        (demo_user_id,),
    )
    return cur.fetchone()[0]


def generate_ratio_elements(conn, document_id: int, brief_id: int, user_id: int):
    """Extract + verify elements for a confirmed brief; store them.

    Regenerates only when the ratio text changed since the last generation.
    Returns the stored element count, or None when extraction failed or
    fewer than 2 verified elements survived (card keeps self-grading).
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT value FROM brief_fields WHERE brief_id = %s AND name = 'ratio'",
            (brief_id,),
        )
        row = cur.fetchone()
        if row is None or not row[0].strip():
            return None
        ratio_text = row[0]

        # already generated for this exact ratio text?
        cur.execute(
            """
            SELECT count(*), MAX(quote) FROM ratio_elements WHERE document_id = %s
            """,
            (document_id,),
        )
        existing_count = cur.fetchone()[0]
        if existing_count > 0:
            # cheap change check: are the stored quotes still in the ratio?
            ratio_n = normalize(ratio_text)
            cur.execute(
                "SELECT quote FROM ratio_elements WHERE document_id = %s", (document_id,)
            )
            quotes = [r[0] for r in cur.fetchall()]
            if all(normalize(q) in ratio_n for q in quotes):
                return existing_count  # unchanged ratio: keep the elements
            # ratio changed: fall through and regenerate
            cur.execute("DELETE FROM ratio_elements WHERE document_id = %s", (document_id,))

    from ratio.llm import LLMClient, LlmError

    try:
        client = LLMClient.from_env()
        raw = extract_elements_llm(client, ratio_text)
    except (LlmError, Exception):
        return None
    verified = verify_elements(raw, ratio_text)
    if len(verified) < 2:
        return None
    with conn.cursor() as cur:
        for el in verified:
            cur.execute(
                "INSERT INTO ratio_elements (document_id, label, quote, verified) "
                "VALUES (%s, %s, %s, TRUE)",
                (document_id, el.label[:120], el.quote),
            )
    return len(verified)


def extract_elements_llm(client, ratio_text: str) -> list[RatioElement]:
    """The raw LLM element extraction (separated for testability)."""
    return extract_elements(client, ratio_text)
