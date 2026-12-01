"""LLM client tests with a fake OpenAI-compatible backend (no network)."""

import json

import pytest
from pydantic import ValidationError

from ratio.parse import Paragraph
from ratio.schema import Brief, Field


GOOD_BRIEF = {
    "case_name": {"value": "A v B", "para_no": 45, "quote": "I would allow the appeal"},
    "citation": {"value": "[2023] 1 MLJ 1", "para_no": 45, "quote": "I would allow the appeal"},
    "court": {"value": "High Court", "para_no": 45, "quote": "I would allow the appeal"},
    "decision_date": {"value": "1 March 2023", "para_no": 45, "quote": "I would allow the appeal"},
    "judges": {"value": "CJ", "para_no": 45, "quote": "I would allow the appeal"},
    "facts": {"value": "Licence refused", "para_no": 45, "quote": "I would allow the appeal"},
    "holding": {"value": "Allowed", "para_no": 45, "quote": "I would allow the appeal"},
    "ratio": {"value": "Irrationality", "para_no": 45, "quote": "I would allow the appeal"},
    "issues": [],
    "obiter": [],
    "decision_type": "unanimous",
    "dissent_present": False,
}


class _FakeMessage:
    def __init__(self, content):
        self.content = content


class _FakeChoice:
    def __init__(self, content):
        self.message = _FakeMessage(content)


class _FakeResponse:
    def __init__(self, content):
        self.choices = [_FakeChoice(content)]


class _FakeCompletions:
    def __init__(self, script):
        self.script = list(script)  # sequence of behaviors per create() call
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return _FakeResponse(step)


class _FakeClient:
    def __init__(self, script):
        self.chat = type("Chat", (), {})()
        self.chat.completions = _FakeCompletions(script)


PARAS = [Paragraph(45, "I would allow the appeal on irrationality grounds.", "judgment")]


def _make_llm_client(script):
    from ratio.llm import LLMClient
    client = LLMClient.__new__(LLMClient)
    client.client = _FakeClient(script)
    client.model = "test-model"
    client.temperature = 0.0
    return client


def test_structured_output_success():
    client = _make_llm_client([json.dumps(GOOD_BRIEF)])
    brief = client.extract_brief(PARAS)
    assert brief.case_name.value == "A v B"
    # structured output path used json_schema response_format
    call = client.client.chat.completions.calls[0]
    assert call["response_format"]["type"] == "json_schema"
    assert len(client.client.chat.completions.calls) == 1


def test_fallback_to_json_mode_with_retry():
    # First call: schema rejected. Then invalid JSON. Then valid JSON.
    client = _make_llm_client([
        RuntimeError("json_schema not supported"),
        "not json at all {",
        json.dumps(GOOD_BRIEF),
    ])
    brief = client.extract_brief(PARAS)
    assert brief.holding.value == "Allowed"
    calls = client.client.chat.completions.calls
    assert calls[1]["response_format"] == {"type": "json_object"}
    assert len(calls) == 3


def test_json_mode_two_failures_raise():
    client = _make_llm_client([
        RuntimeError("json_schema not supported"),
        "garbage",
        "still not json",
    ])
    from ratio.llm import LlmError
    with pytest.raises(LlmError):
        client.extract_brief(PARAS)


def test_structured_output_invalid_data_uses_fallback():
    bad = dict(GOOD_BRIEF)
    bad["decision_type"] = "split 3-2"  # not in the enum
    client = _make_llm_client([json.dumps(bad), json.dumps(GOOD_BRIEF)])
    brief = client.extract_brief(PARAS)
    assert brief.decision_type == "unanimous"
    # second call went to JSON mode
    assert client.client.chat.completions.calls[1]["response_format"] == {"type": "json_object"}


def test_brief_schema_rejects_missing_field():
    bad = dict(GOOD_BRIEF)
    del bad["ratio"]
    with pytest.raises(ValidationError):
        Brief.model_validate(bad)


def test_field_defaults():
    f = Field(value="x", para_no=1, quote="y z")
    assert f.value == "x"
