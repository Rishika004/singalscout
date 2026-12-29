"""Gmail and Google Workspace through the Gmail API (OAuth)."""

from __future__ import annotations

import base64
from datetime import UTC, datetime
from typing import Any

from adapters.base import InboundEmail, Mailer, OutboundEmail, SentEmail
from adapters.mail import mime
from adapters.mail.oauth import OAuthApp, OAuthMailer, google
from adapters.registry import register

API = "https://gmail.googleapis.com/gmail/v1/users/me"
SEEN_MAX = 1000


@register("mail", "gmail")
class GmailMailer(OAuthMailer, Mailer):
    app: OAuthApp = google()

    async def check(self) -> str:
        r = await self._call("GET", f"{API}/profile")
        return r.json()["emailAddress"]

    async def send(self, message: OutboundEmail) -> SentEmail:
        body: dict[str, Any] = {"raw": mime.b64url(mime.to_bytes(message))}
        if message.thread_id:
            body["threadId"] = message.thread_id
        r = await self._call("POST", f"{API}/messages/send", json=body, sending=True)
        sent = r.json()
        mid = message.message_id
        try:  # Gmail may replace our Message-ID; store the one the recipient sees
            meta = await self._call("GET", f"{API}/messages/{sent['id']}",
                                    params={"format": "metadata",
                                            "metadataHeaders": "Message-ID"})
            for h in meta.json().get("payload", {}).get("headers", []):
                if h.get("name", "").lower() == "message-id":
                    mid = h["value"]
        except Exception:  # noqa: BLE001  the send itself succeeded
            pass
        return SentEmail(message_id=mid, provider_id=sent.get("id"),
                         thread_id=sent.get("threadId"))

    async def fetch_inbound(self, cursor: dict[str, Any]
                            ) -> tuple[list[InboundEmail], dict[str, Any]]:
        after = int(cursor.get("after") or datetime.now(UTC).timestamp() - 2 * 86400)
        seen = list(cursor.get("seen", []))
        known = set(seen)
        r = await self._call("GET", f"{API}/messages",
                             params={"q": f"in:inbox after:{after}", "maxResults": 100})
        out: list[InboundEmail] = []
        newest = after
        for ref in reversed(r.json().get("messages") or []):
            if ref["id"] in known:
                continue
            full = (await self._call("GET", f"{API}/messages/{ref['id']}",
                                     params={"format": "raw"})).json()
            raw = base64.urlsafe_b64decode(full["raw"] + "=" * (-len(full["raw"]) % 4))
            ts = int(full.get("internalDate", 0)) / 1000
            newest = max(newest, int(ts))
            out.append(InboundEmail(provider_id=ref["id"], raw=raw,
                                    received_at=datetime.fromtimestamp(ts, UTC) if ts else None))
            seen.append(ref["id"])
        # "after:" has one-second granularity: overlap a minute, de-duplicate by id
        return out, {"after": max(after, newest - 60), "seen": seen[-SEEN_MAX:]}
