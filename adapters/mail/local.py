"""The test outbox: Mailpit catches every message on this machine and nothing is
delivered. Its inbox is read through Mailpit's API, so replies can be tried out too."""

from __future__ import annotations

from typing import Any

import httpx

from adapters.base import InboundEmail, MailError
from adapters.mail.smtp import SmtpMailer
from adapters.registry import register

SEEN_MAX = 1000


@register("mail", "local")
class LocalOutbox(SmtpMailer):
    def __init__(self, *, address: str, smtp_host: str, smtp_port: int, api_url: str,
                 client: httpx.AsyncClient | None = None) -> None:
        super().__init__(address=address, host=smtp_host, port=smtp_port, security="none")
        self.api_url = api_url.rstrip("/")
        self._client = client

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=15)
        return self._client

    async def check(self) -> str:
        try:
            r = await self.client.get(f"{self.api_url}/api/v1/info")
            r.raise_for_status()
        except httpx.HTTPError as exc:
            raise MailError(f"the test outbox (Mailpit) isn't running at {self.api_url}",
                            retryable=True) from exc
        return self.address

    async def fetch_inbound(self, cursor: dict[str, Any]
                            ) -> tuple[list[InboundEmail], dict[str, Any]]:
        seen = list(cursor.get("seen", []))
        known = set(seen)
        try:
            r = await self.client.get(f"{self.api_url}/api/v1/search",
                                      params={"query": f'to:"{self.address}"', "limit": 100})
            r.raise_for_status()
            out: list[InboundEmail] = []
            for msg in reversed(r.json().get("messages") or []):  # oldest first
                mid = msg["ID"]
                if mid in known:
                    continue
                raw = await self.client.get(f"{self.api_url}/api/v1/message/{mid}/raw")
                raw.raise_for_status()
                out.append(InboundEmail(provider_id=mid, raw=raw.content))
                seen.append(mid)
        except httpx.HTTPError as exc:
            raise MailError(f"reading the test outbox failed ({exc})", retryable=True) from exc
        return out, {"seen": seen[-SEEN_MAX:]}

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()

    def config(self) -> dict[str, Any]:
        return {}
