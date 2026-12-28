"""OpenAI-compatible JSON chat client with automatic failover (§5.8, §16).

Works with any /chat/completions endpoint: Gemini (OpenAI-compat), OpenAI, Groq, Mistral,
Ollama/vLLM. Model specs look like "groq/llama-3.3-70b-versatile" or a bare model name
used with an explicit base_url.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from adapters.base import LLM
from adapters.registry import register

PROVIDER_BASE_URLS = {
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/",
    "openai": "https://api.openai.com/v1/",
    "groq": "https://api.groq.com/openai/v1/",
    "mistral": "https://api.mistral.ai/v1/",
    "ollama": "http://localhost:11434/v1/",
}
PROVIDER_KEY_ENV = {
    "gemini": "GEMINI_API_KEY",
    "openai": "OPENAI_API_KEY",
    "groq": "GROQ_API_KEY",
    "mistral": "MISTRAL_API_KEY",
}
RETRYABLE = {408, 409, 429, 500, 502, 503, 504}


class LLMError(RuntimeError):
    pass


@dataclass
class ModelSpec:
    model: str
    base_url: str
    api_key: str | None = None

    @classmethod
    def parse(cls, spec: str, base_url: str | None = None, api_key: str | None = None) -> ModelSpec:
        provider, _, model = spec.partition("/")
        if model and provider in PROVIDER_BASE_URLS:
            return cls(model=model, base_url=base_url or PROVIDER_BASE_URLS[provider],
                       api_key=api_key or os.environ.get(PROVIDER_KEY_ENV.get(provider, ""), None))
        if not base_url:
            raise ValueError(f"model {spec!r} needs a provider prefix or a base_url")
        return cls(model=spec, base_url=base_url, api_key=api_key)


@dataclass
class Usage:
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: int = 0
    attempts: list[str] = field(default_factory=list)


def parse_json_content(content: str) -> dict[str, Any]:
    """Accept raw JSON or JSON wrapped in ```json fences / surrounding prose."""
    text = content.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise LLMError("model did not return JSON") from None
        value = json.loads(text[start : end + 1])
    if not isinstance(value, dict):
        raise LLMError("model returned JSON that is not an object")
    return value


@register("llm", "openai_compat")
class OpenAICompatLLM(LLM):
    def __init__(self, primary: ModelSpec, fallbacks: list[ModelSpec] | None = None, *,
                 temperature: float = 0.2, timeout: float = 60.0, retries: int = 2,
                 client: httpx.AsyncClient | None = None):
        self.models = [primary, *(fallbacks or [])]
        self.temperature = temperature
        self.retries = retries
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self.last_usage: Usage | None = None

    async def aclose(self) -> None:
        await self._client.aclose()

    async def complete_json(self, messages: list[dict[str, str]],
                            schema_hint: dict[str, Any] | None = None) -> dict[str, Any]:
        msgs = list(messages)
        if schema_hint:
            msgs.insert(0, {"role": "system", "content":
                            "Reply with a single JSON object matching this schema:\n"
                            + json.dumps(schema_hint)})
        errors: list[str] = []
        start = time.perf_counter()
        for spec in self.models:
            for attempt in range(self.retries + 1):
                try:
                    data = await self._call(spec, msgs)
                    usage = data.get("usage") or {}
                    self.last_usage = Usage(
                        model=spec.model,
                        prompt_tokens=usage.get("prompt_tokens", 0),
                        completion_tokens=usage.get("completion_tokens", 0),
                        latency_ms=int((time.perf_counter() - start) * 1000),
                        attempts=errors + [f"{spec.model}: ok"],
                    )
                    return parse_json_content(data["choices"][0]["message"]["content"] or "")
                except _Retryable as exc:
                    errors.append(f"{spec.model} try {attempt + 1}: {exc}")
                    if attempt < self.retries:
                        await _sleep(0.5 * 2**attempt)
                except (LLMError, KeyError, IndexError, json.JSONDecodeError) as exc:
                    errors.append(f"{spec.model}: {exc}")
                    break  # bad output or non-retryable error: fail over to the next model
        raise LLMError("all models failed: " + "; ".join(errors))

    async def _call(self, spec: ModelSpec, messages: list[dict[str, str]]) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {spec.api_key}"} if spec.api_key else {}
        body = {"model": spec.model, "messages": messages, "temperature": self.temperature,
                "response_format": {"type": "json_object"}}
        try:
            resp = await self._client.post(spec.base_url.rstrip("/") + "/chat/completions",
                                           json=body, headers=headers)
        except httpx.TransportError as exc:
            raise _Retryable(type(exc).__name__) from exc
        if resp.status_code in RETRYABLE:
            raise _Retryable(f"HTTP {resp.status_code}")
        if resp.status_code >= 400:
            raise LLMError(f"HTTP {resp.status_code}: {resp.text[:200]}")
        return resp.json()


class _Retryable(Exception):
    pass


async def _sleep(seconds: float) -> None:
    import asyncio

    await asyncio.sleep(seconds)
