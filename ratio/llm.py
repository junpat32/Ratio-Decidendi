"""One OpenAI-compatible chat client, configured only via env vars.

LLM_BASE_URL, LLM_API_KEY, LLM_MODEL. Tries JSON-schema structured output
first; on providers that reject the schema, falls back to JSON mode plus
Pydantic validation, with one retry.
"""

import json
import os
from collections.abc import Callable

from openai import OpenAI
from pydantic import ValidationError

from ratio.parse import Paragraph
from ratio.schema import Brief

PROMPT_VERSION = "spike-1"

SYSTEM_PROMPT = """You are a precise legal assistant. You draft a case brief from a court judgment.

Hard rules:
- Copy every quote WORD FOR WORD from the cited paragraph. Do not paraphrase, do not fix grammar.
- Each quote must be 5-30 words long and must appear in the paragraph with that para_no.
- Cite a real paragraph number from the judgment. Never invent one.
- For fields with no basis in the text, use an empty quote and para_no 0.
- decision_type is "unanimous", "majority" or "unclear".
- Write values in the language of the judgment (English or Bahasa Malaysia)."""

USER_PROMPT = """Draft the case brief for this judgment, as JSON matching the schema.

Paragraphs are given as "para_no | text". The judgment has {para_count} paragraphs.

{paragraphs}"""


def _paragraph_text(paragraphs: list[Paragraph]) -> str:
    return "\n".join(f"{p.para_no} | {p.text}" for p in paragraphs)


def _messages(paragraphs: list[Paragraph]) -> list[dict]:
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": USER_PROMPT.format(
                para_count=len(paragraphs),
                paragraphs=_paragraph_text(paragraphs),
            ),
        },
    ]


class LlmError(Exception):
    """Extraction could not be completed after retries."""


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

    def extract_brief(self, paragraphs: list[Paragraph]) -> Brief:
        """Extract a Brief. Structured output first, JSON mode fallback, one retry each."""
        try:
            return self._with_structured_output(paragraphs)
        except (_UnsupportedSchemaError, ValidationError, LlmError):
            pass
        return self._with_json_mode(paragraphs)

    def _with_structured_output(self, paragraphs: list[Paragraph]) -> Brief:
        try:
            response = self.client.chat.completions.create(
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
        return self._parse_content(response)

    def _with_json_mode(self, paragraphs: list[Paragraph]) -> Brief:
        last_error: Exception | None = None
        for attempt in (1, 2):  # one retry on failure
            try:
                response = self.client.chat.completions.create(
                    model=self.model,
                    temperature=self.temperature,
                    messages=_messages(paragraphs),
                    response_format={"type": "json_object"},
                )
                return self._parse_content(response)
            except (ValidationError, LlmError) as exc:
                last_error = exc
        raise LlmError(f"JSON-mode extraction failed twice: {last_error}")

    def _parse_content(self, response) -> Brief:
        content = response.choices[0].message.content
        if not content:
            raise LlmError("empty response from model")
        try:
            data = json.loads(content)
        except json.JSONDecodeError as exc:
            raise LlmError(f"invalid JSON from model: {exc}") from exc
        return Brief.model_validate(data)


class _UnsupportedSchemaError(Exception):
    """Provider does not support json_schema response_format."""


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


def extract_brief_from_paragraphs(
    paragraphs: list[Paragraph],
    client_factory: Callable[[], LLMClient] | None = None,
) -> tuple[Brief, str]:
    """Convenience wrapper: returns (brief, prompt_version)."""
    factory = client_factory or LLMClient.from_env
    brief = factory().extract_brief(paragraphs)
    return brief, PROMPT_VERSION
