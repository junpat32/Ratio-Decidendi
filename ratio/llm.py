"""One OpenAI-compatible chat client, configured only via env vars.

LLM_BASE_URL, LLM_API_KEY, LLM_MODEL. Tries JSON-schema structured output
first; on providers that reject the schema, falls back to JSON mode plus
Pydantic validation, with one retry.

Extractions are cached on disk keyed by SHA-256(file bytes) + PROMPT_VERSION
+ LLM_MODEL, so re-running the spike on the same judgments costs nothing and
is reproducible. Every call records tokens and latency.
"""

import hashlib
import json
import os
import time
from collections.abc import Callable
from pathlib import Path

from openai import OpenAI
from pydantic import BaseModel, Field as PydField, ValidationError

from ratio.parse import Paragraph
from ratio.schema import Brief

PROMPT_VERSION = "spike-5"

CACHE_DIR = Path("outputs/.cache")

SYSTEM_PROMPT = """You are a precise legal assistant. You draft a case brief from a court judgment.

Hard rules:
- Copy every quote WORD FOR WORD from the cited paragraph. Do not paraphrase, do not fix grammar.
- Each quote must be 5-30 words long and must appear in the paragraph with that para_no.
- Cite a real paragraph number from the judgment. Never invent one.
- Paragraph 0 is front matter (publisher headnotes, case heading, coram). Only case_name, citation, court, decision_date and judges may cite paragraph 0. facts, issues, holding, ratio and obiter must cite a numbered body paragraph.
- issues: list EVERY distinct issue the court decided, up to 6, as separate array items, each with its own para_no and quote.
- obiter: list every distinct obiter remark (statements not necessary to the decision), up to 4, as separate array items, each with its own para_no and quote. Use an empty array if there are none.
- For fields with no basis in the text, return an empty quote and para_no 0 only for the five front-matter fields; otherwise return an empty quote and para_no null.
- decision_type is "unanimous", "majority" or "unclear".
- Write values in the language of the judgment (English or Bahasa Malaysia)."""

USER_PROMPT = """Draft the case brief for this judgment, as JSON matching the schema.

Paragraphs are given as "para_no | text". The judgment has {para_count} paragraphs.

{paragraphs}"""


class LlmError(Exception):
    """Extraction could not be completed after retries."""


class _UnsupportedSchemaError(Exception):
    """Provider does not support json_schema response_format."""


class CallStats(BaseModel):
    """Cost and latency for one extraction (cached hits cost nothing)."""

    cached: bool = False
    tokens_in: int | None = None
    tokens_out: int | None = None
    reasoning_tokens: int | None = None
    latency_ms: int | None = None
    coercions: list[str] = PydField(default_factory=list)


def file_sha256(path: Path | str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def cache_key(sha: str, prompt_version: str, model: str) -> str:
    effort = os.environ.get("LLM_REASONING_EFFORT") or "default"
    return hashlib.sha256(f"{sha}|{prompt_version}|{model}|{effort}".encode()).hexdigest()


class LLMClient:
    def __init__(self, base_url: str, api_key: str, model: str, temperature: float = 0.0):
        self.client = OpenAI(base_url=base_url, api_key=api_key)
        self.model = model
        self.temperature = temperature

    @classmethod
    def from_env(cls) -> "LLMClient":
        missing = [
            name
            for name in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL")
            if not os.environ.get(name)
        ]
        if missing:
            raise LlmError(
                "Missing env vars: " + ", ".join(missing)
                + ". Copy .env.example to .env and fill them in."
            )
        return cls(
            base_url=os.environ["LLM_BASE_URL"],
            api_key=os.environ["LLM_API_KEY"],
            model=os.environ["LLM_MODEL"],
            temperature=float(os.environ.get("LLM_TEMPERATURE", "0")),
        )

    def _create(self, **kwargs):
        effort = os.environ.get("LLM_REASONING_EFFORT")
        if effort:
            kwargs["extra_body"] = {"reasoning_effort": effort}
        return self.client.chat.completions.create(**kwargs)

    def extract_brief(
        self, paragraphs: list[Paragraph], cache_key_str: str | None = None
    ) -> tuple[Brief, CallStats]:
        """Extract a Brief. Returns (brief, stats).

        Structured output first, JSON mode fallback, one retry each. When
        cache_key_str is given, a disk cache is consulted before any call.
        Shape coercions performed during parsing are recorded in
        CallStats.coercions.
        """
        COERCION_WARNINGS.clear()
        stats = CallStats()
        if cache_key_str is not None:
            cached = _cache_load(cache_key_str)
            if cached is not None:
                stats.cached = True
                return Brief.model_validate(cached), stats

        start = time.perf_counter()
        try:
            brief, usage = self._with_structured_output(paragraphs)
        except (_UnsupportedSchemaError, ValidationError, LlmError):
            brief, usage = self._with_json_mode(paragraphs)
        stats.latency_ms = int((time.perf_counter() - start) * 1000)
        if usage is not None:
            stats.tokens_in = usage.get("prompt_tokens")
            stats.tokens_out = usage.get("completion_tokens")
            details = usage.get("completion_tokens_details") or {}
            stats.reasoning_tokens = details.get("reasoning_tokens")
        stats.coercions = list(COERCION_WARNINGS)

        if cache_key_str is not None:
            _cache_store(cache_key_str, brief.model_dump(mode="json"))
        return brief, stats

    def _with_structured_output(self, paragraphs: list[Paragraph]) -> tuple[Brief, dict | None]:
        try:
            response = self._create(
                model=self.model,
                temperature=self.temperature,
                messages=_messages(paragraphs),
                response_format={
                    "type": "json_schema",
                    "json_schema": {
                        "name": "brief",
                        "strict": True,
                        "schema": _brief_json_schema(),
                    },
                },
            )
        except Exception as exc:  # provider rejected structured output
            raise _UnsupportedSchemaError(str(exc)) from exc
        return self._parse_content(response), _usage(response)

    def _with_json_mode(self, paragraphs: list[Paragraph]) -> tuple[Brief, dict | None]:
        last_error: Exception | None = None
        for attempt in (1, 2):  # one retry on failure
            try:
                response = self._create(
                    model=self.model,
                    temperature=self.temperature,
                    messages=_messages(paragraphs, json_mode=True),
                    response_format={"type": "json_object"},
                )
                return self._parse_content(response), _usage(response)
            except (ValidationError, LlmError) as exc:
                last_error = exc
        raise LlmError(f"JSON-mode extraction failed twice: {last_error}")

    def _parse_content(self, response) -> Brief:
        content = response.choices[0].message.content
        if not content:
            raise LlmError("empty response from model")
        # some OpenAI-compatible providers wrap JSON in a markdown code fence
        if content.lstrip().startswith("```"):
            content = content.lstrip().split("\n", 1)[1] if "\n" in content else content
            if "```" in content:
                content = content.rsplit("```", 1)[0]
        try:
            data = json.loads(content)
        except json.JSONDecodeError as exc:
            raise LlmError(f"invalid JSON from model: {exc}") from exc
        return Brief.model_validate(_coerce_field_lists(data))


def _usage(response) -> dict | None:
    usage = getattr(response, "usage", None)
    if usage is None:
        return None
    data = getattr(usage, "model_dump", None)
    return data() if callable(data) else dict(usage)


_LIST_FIELDS = ("issues", "obiter")

# Coercion warnings accumulated for the current extraction; reset per call.
# The CLI folds these into the report and prints them as WARN lines.
COERCION_WARNINGS: list[str] = []


def _coerce_field_lists(data: dict) -> dict:
    """Normalise provider deviations before Pydantic validation.

    - issues/obiter: a single object instead of a one-element list
    - decision_type: a full {value, quote, para_no} field object instead
      of the enum string

    Each coercion logs a WARN (recorded for the report) because the model
    was asked for an array and returned a scalar.
    """
    for key in _LIST_FIELDS:
        value = data.get(key)
        if isinstance(value, dict):
            data[key] = [value]
            COERCION_WARNINGS.append(
                f"model returned a single object for '{key}', coerced to a one-element list"
            )
    decision_type = data.get("decision_type")
    if isinstance(decision_type, dict):
        data["decision_type"] = decision_type.get("value", "unclear")
        COERCION_WARNINGS.append(
            "model returned an object for 'decision_type', coerced to its value"
        )
    return data


def _cache_path(key_str: str) -> Path:
    return CACHE_DIR / f"{key_str}.json"


def _cache_load(key_str: str) -> dict | None:
    path = _cache_path(key_str)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def _cache_store(key_str: str, data: dict) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    _cache_path(key_str).write_text(
        json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
    )


JSON_MODE_INSTRUCTION = """
IMPORTANT — output format: return a single JSON object with exactly these keys:
case_name, citation, court, decision_date, judges, facts, holding, ratio (each an
object with the three keys "value", "para_no", "quote"), issues, obiter (ARRAYS of
such objects — one item per distinct issue, up to 6; one per distinct obiter remark,
up to 4; use [] when there are none), decision_type (the string "unanimous",
"majority" or "unclear") and dissent_present (true/false). Every field object MUST
include "value" (your answer for that field), "para_no" (the cited paragraph
number) and "quote" (the verbatim quote). Do not omit "value"."""


def _messages(paragraphs: list[Paragraph], json_mode: bool = False) -> list[dict]:
    para_text = "\n".join(f"{p.para_no} | {p.text}" for p in paragraphs)
    user_content = USER_PROMPT.format(
        para_count=len(paragraphs), paragraphs=para_text
    )
    if json_mode:
        user_content += JSON_MODE_INSTRUCTION
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_content},
    ]


def _brief_json_schema() -> dict:
    field = {
        "type": "object",
        "properties": {
            "value": {"type": "string"},
            "para_no": {"type": "integer"},
            "quote": {"type": "string"},
        },
        "required": ["value", "para_no", "quote"],
        "additionalProperties": False,
    }
    fields_list = {"type": "array", "items": field}
    return {
        "type": "object",
        "properties": {
            "case_name": field,
            "citation": field,
            "court": field,
            "decision_date": field,
            "judges": field,
            "facts": field,
            "issues": fields_list,
            "holding": field,
            "ratio": field,
            "obiter": fields_list,
            "decision_type": {
                "type": "string",
                "enum": ["unanimous", "majority", "unclear"],
            },
            "dissent_present": {"type": "boolean"},
        },
        "required": [
            "case_name",
            "citation",
            "court",
            "decision_date",
            "judges",
            "facts",
            "issues",
            "holding",
            "ratio",
            "obiter",
            "decision_type",
            "dissent_present",
        ],
        "additionalProperties": False,
    }
