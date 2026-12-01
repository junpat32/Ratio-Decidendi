"""LLM client tests with a fake OpenAI-compatible backend (no network)."""

import json

import pytest
from pydantic import ValidationError

from ratio.parse import Paragraph
from ratio.schema import Brief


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


class _FakeUsage:
    def __init__(self, tokens_in=100, tokens_out=50):
        self.prompt_tokens = tokens_in
        self.completion_tokens = tokens_out

    def model_dump(self):
        return {"prompt_tokens": self.prompt_tokens, "completion_tokens": self.completion_tokens}


class _FakeMessage:
    def __init__(self, content):
        self.content = content


class _FakeChoice:
    def __init__(self, content):
        self.message = _FakeMessage(content)


class _FakeResponse:
    def __init__(self, content, usage=None):
        self.choices = [_FakeChoice(content)]
        self.usage = usage


class _FakeCompletions:
    def __init__(self, script):
        self.script = list(script)  # sequence of behaviors per create() call
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        if isinstance(step, _FakeResponse):
            return step
        return _FakeResponse(step)


class _FakeClient:
    def __init__(self, script):
        self.chat = type("Chat", (), {})()
        self.chat.completions = _FakeCompletions(script)


PARAS = [Paragraph(45, "I would allow the appeal on irrationality grounds.", "judgment")]


def _make_llm_client(script, usage=None):
    from ratio.llm import LLMClient
    client = LLMClient.__new__(LLMClient)
    client.client = _FakeClient(script)
    client.model = "test-model"
    client.temperature = 0.0
    client._fake_usage = usage
    return client


def _script_response(content, usage):
    return _FakeResponse(content, usage)


def test_structured_output_success_with_stats():
    from ratio.llm import LLMClient
    client = _make_llm_client([
        _script_response(json.dumps(GOOD_BRIEF), _FakeUsage(120, 60))
    ])
    brief, stats = client.extract_brief(PARAS)
    assert brief.case_name.value == "A v B"
    assert stats.tokens_in == 120
    assert stats.tokens_out == 60
    assert stats.latency_ms is not None and stats.latency_ms >= 0
    assert not stats.cached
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
    brief, stats = client.extract_brief(PARAS)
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
    brief, stats = client.extract_brief(PARAS)
    assert brief.decision_type == "unanimous"
    # second call went to JSON mode
    assert client.client.chat.completions.calls[1]["response_format"] == {"type": "json_object"}


def test_brief_schema_rejects_missing_field():
    bad = dict(GOOD_BRIEF)
    del bad["ratio"]
    with pytest.raises(ValidationError):
        Brief.model_validate(bad)


def test_field_allows_null():
    f = {"value": "x", "para_no": None, "quote": None}
    parsed = Brief.model_validate(GOOD_BRIEF | {"court": f})
    assert parsed.court.para_no is None


def test_cache_roundtrip(tmp_path, monkeypatch):
    from ratio import llm as llm_mod
    monkeypatch.setattr(llm_mod, "CACHE_DIR", tmp_path / "cache")
    client = _make_llm_client([json.dumps(GOOD_BRIEF)])

    key = "abc123"
    brief1, stats1 = client.extract_brief(PARAS, cache_key_str=key)
    assert not stats1.cached
    assert len(client.client.chat.completions.calls) == 1

    # second extraction with same key: cache hit, no additional call
    brief2, stats2 = client.extract_brief(PARAS, cache_key_str=key)
    assert stats2.cached
    assert stats2.tokens_in is None and stats2.latency_ms is None
    assert len(client.client.chat.completions.calls) == 1
    assert brief2 == brief1


def test_cache_key_distinguishes_inputs():
    from ratio.llm import PROMPT_VERSION, cache_key
    assert cache_key("sha1", PROMPT_VERSION, "model-a") != cache_key("sha2", PROMPT_VERSION, "model-a")
    assert cache_key("sha1", PROMPT_VERSION, "model-a") != cache_key("sha1", "other-version", "model-a")
    assert cache_key("sha1", PROMPT_VERSION, "model-a") != cache_key("sha1", PROMPT_VERSION, "model-b")


def test_file_sha256(tmp_path):
    from ratio.llm import file_sha256
    p = tmp_path / "f.bin"
    p.write_bytes(b"hello")
    import hashlib
    assert file_sha256(p) == hashlib.sha256(b"hello").hexdigest()
