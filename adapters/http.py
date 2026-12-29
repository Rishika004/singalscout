"""Shared HTTP helper for paid-API adapters: retries 429/5xx with backoff, clear errors."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import httpx


class ProviderError(RuntimeError):
    def __init__(self, provider: str, message: str, status: int | None = None,
                 retryable: bool = False, out_of_credits: bool = False):
        super().__init__(f"{provider}: {message}")
        self.provider = provider
        self.status = status
        self.retryable = retryable
        self.out_of_credits = out_of_credits


async def request(client: httpx.AsyncClient, provider: str, method: str, url: str, *,
                  allow: tuple[int, ...] = (), max_retries: int = 3,
                  sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                  **kwargs: Any) -> httpx.Response:
    for attempt in range(max_retries + 1):
        try:
            resp = await client.request(method, url, **kwargs)
        except httpx.TransportError as exc:
            if attempt == max_retries:
                raise ProviderError(provider, f"network error ({type(exc).__name__})",
                                    retryable=True) from exc
            await sleep(min(2 ** attempt, 20))
            continue
        if resp.status_code in allow or resp.status_code < 400:
            return resp
        if resp.status_code == 429 or resp.status_code >= 500:
            if attempt == max_retries:
                raise ProviderError(provider, f"HTTP {resp.status_code} after retries",
                                    resp.status_code, retryable=True)
            ra = resp.headers.get("retry-after", "")
            await sleep(float(ra) if ra.isdigit() else min(2 ** attempt * 2, 30))
            continue
        try:
            body = resp.json()
            detail = body.get("error") or body.get("message") or body
            if isinstance(detail, dict):
                detail = detail.get("message") or detail.get("type") or str(detail)
        except ValueError:
            detail = resp.text[:200]
        hint = {401: " (check the API key)", 403: " (the key lacks access to this API)",
                402: " (out of credits)"}.get(resp.status_code, "")
        raise ProviderError(provider, f"HTTP {resp.status_code} {str(detail)[:200]}{hint}",
                            resp.status_code, out_of_credits=resp.status_code == 402)
    raise AssertionError("unreachable")
