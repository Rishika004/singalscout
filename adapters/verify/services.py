"""Paid verifiers. ZeroBounce: 1 credit per check, none for `unknown`.
NeverBounce: single check, key as a query parameter."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import httpx

from adapters.base import EmailVerifier
from adapters.http import request
from adapters.registry import register

ZB_MAP = {"valid": "valid", "invalid": "invalid", "catch-all": "catch_all", "unknown": "unknown",
          "spamtrap": "invalid", "abuse": "invalid", "do_not_mail": "invalid"}
NB_MAP = {"valid": "valid", "invalid": "invalid", "disposable": "invalid",
          "catchall": "catch_all", "unknown": "unknown"}


class _Http(EmailVerifier):
    def __init__(self, api_key: str, *, client: httpx.AsyncClient | None = None,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        if not api_key:
            raise ValueError(f"{self.name} API key is empty")
        self._key = api_key
        self._client = client or httpx.AsyncClient(timeout=70.0)
        self._sleep = sleep

    async def aclose(self) -> None:
        await self._client.aclose()


@register("verify", "zerobounce")
class ZeroBounceVerifier(_Http):
    name = "zerobounce"

    async def verify(self, email: str) -> str:
        resp = await request(self._client, "zerobounce", "GET",
                             "https://api.zerobounce.net/v2/validate",
                             params={"api_key": self._key, "email": email, "ip_address": ""},
                             sleep=self._sleep)
        body = resp.json()
        if "error" in body and "status" not in body:
            from adapters.http import ProviderError
            raise ProviderError("zerobounce", str(body["error"])[:200])
        return ZB_MAP.get(str(body.get("status", "")).lower(), "unknown")


@register("verify", "neverbounce")
class NeverBounceVerifier(_Http):
    name = "neverbounce"

    async def verify(self, email: str) -> str:
        resp = await request(self._client, "neverbounce", "GET",
                             "https://api.neverbounce.com/v4.2/single/check",
                             params={"key": self._key, "email": email}, sleep=self._sleep)
        body = resp.json()
        if body.get("status") != "success":
            from adapters.http import ProviderError
            raise ProviderError("neverbounce", str(body.get("message") or body.get("status"))[:200])
        return NB_MAP.get(str(body.get("result", "")).lower(), "unknown")
