from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from adapters.llm import openai_compat as oc
from adapters.llm.openai_compat import LLMError, ModelSpec, OpenAICompatLLM, parse_json_content


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    async def _instant(_):
        return None

    monkeypatch.setattr(oc, "_sleep", _instant)


def completion(content: str) -> dict:
    return {"choices": [{"message": {"content": content}}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 7}}


def llm_with(responder) -> tuple[OpenAICompatLLM, list]:
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append((str(request.url), body["model"], request.headers.get("authorization")))
        return responder(body)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    llm = OpenAICompatLLM(ModelSpec("primary-model", "https://primary.test/v1/", "k1"),
                          [ModelSpec("backup-model", "https://backup.test/v1", None)],
                          client=client, retries=1)
    return llm, seen


def test_returns_parsed_json_and_usage():
    llm, seen = llm_with(lambda b: httpx.Response(200, json=completion('{"ok": true}')))
    out = asyncio.run(llm.complete_json([{"role": "user", "content": "hi"}]))
    assert out == {"ok": True}
    assert seen == [("https://primary.test/v1/chat/completions", "primary-model", "Bearer k1")]
    assert llm.last_usage.prompt_tokens == 11 and llm.last_usage.model == "primary-model"


def test_retries_then_fails_over_to_backup():
    def responder(body):
        if body["model"] == "primary-model":
            return httpx.Response(503, text="overloaded")
        return httpx.Response(200, json=completion('{"model": "backup"}'))

    llm, seen = llm_with(responder)
    assert asyncio.run(llm.complete_json([{"role": "user", "content": "x"}])) == {
        "model": "backup"}
    assert [m for _, m, _ in seen] == ["primary-model", "primary-model", "backup-model"]
    assert seen[-1][2] is None  # no key sent to a keyless (local) model


def test_non_json_output_fails_over_without_retrying():
    def responder(body):
        content = "sorry, no" if body["model"] == "primary-model" else '{"a": 1}'
        return httpx.Response(200, json=completion(content))

    llm, seen = llm_with(responder)
    assert asyncio.run(llm.complete_json([{"role": "user", "content": "x"}])) == {"a": 1}
    assert [m for _, m, _ in seen] == ["primary-model", "backup-model"]


def test_all_models_failing_raises_with_details():
    llm, _ = llm_with(lambda b: httpx.Response(401, text="bad key"))
    with pytest.raises(LLMError, match="all models failed.*HTTP 401"):
        asyncio.run(llm.complete_json([{"role": "user", "content": "x"}]))


def test_schema_hint_becomes_system_message():
    captured = {}

    def responder(body):
        captured.update(body)
        return httpx.Response(200, json=completion("{}"))

    llm, _ = llm_with(responder)
    asyncio.run(llm.complete_json([{"role": "user", "content": "x"}], {"type": "object"}))
    assert captured["messages"][0]["role"] == "system"
    assert captured["response_format"] == {"type": "json_object"}


@pytest.mark.parametrize("content, expected", [
    ('{"a": 1}', {"a": 1}),
    ('```json\n{"a": 2}\n```', {"a": 2}),
    ('Here you go: {"a": 3} hope it helps', {"a": 3}),
])
def test_parse_json_content(content, expected):
    assert parse_json_content(content) == expected


def test_model_spec_from_provider_prefix(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gk")
    spec = ModelSpec.parse("groq/llama-3.3-70b-versatile")
    assert spec.base_url == "https://api.groq.com/openai/v1/"
    assert spec.model == "llama-3.3-70b-versatile" and spec.api_key == "gk"
    with pytest.raises(ValueError):
        ModelSpec.parse("some-model")
