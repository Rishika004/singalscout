"""Outlook and Microsoft 365 through Microsoft Graph (OAuth)."""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
from typing import Any

from adapters.base import InboundEmail, Mailer, OutboundEmail, SentEmail
from adapters.mail import mime
from adapters.mail.oauth import OAuthApp, OAuthMailer, microsoft
from adapters.registry import register

API = "https://graph.microsoft.com/v1.0/me"
SEEN_MAX = 1000


@register("mail", "outlook")
class GraphMailer(OAuthMailer, Mailer):
    app: OAuthApp = microsoft()

    def __init__(self, *, tenant: str = "common", **kw: Any) -> None:
        super().__init__(**kw)
        self.app = microsoft(tenant)

    async def check(self) -> str:
        r = await self._call("GET", API, params={"$select": "mail,userPrincipalName"})
        me = r.json()
        return me.get("mail") or me["userPrincipalName"]

    async def send(self, message: OutboundEmail) -> SentEmail:
        # Graph accepts our MIME as-is, so threading headers and Message-ID are kept
        raw = base64.b64encode(mime.to_bytes(message))
        await self._call("POST", f"{API}/sendMail", content=raw,
                         headers={"Content-Type": "text/plain"}, sending=True)
        return SentEmail(message_id=message.message_id)

    async def fetch_inbound(self, cursor: dict[str, Any]
                            ) -> tuple[list[InboundEmail], dict[str, Any]]:
        since = cursor.get("since") or (datetime.now(UTC) - timedelta(days=2)).isoformat()
        seen = list(cursor.get("seen", []))
        known = set(seen)
        r = await self._call("GET", f"{API}/mailFolders/inbox/messages", params={
            "$filter": f"receivedDateTime ge {since.replace('+00:00', 'Z')}",
            "$orderby": "receivedDateTime asc", "$select": "id,receivedDateTime", "$top": 100})
        out: list[InboundEmail] = []
        newest = since
        for item in r.json().get("value", []):
            if item["id"] in known:
                continue
            raw = await self._call("GET", f"{API}/messages/{item['id']}/$value")
            received = datetime.fromisoformat(item["receivedDateTime"].replace("Z", "+00:00"))
            newest = max(newest, received.isoformat())
            out.append(InboundEmail(provider_id=item["id"], raw=raw.content,
                                    received_at=received))
            seen.append(item["id"])
        return out, {"since": newest, "seen": seen[-SEEN_MAX:]}
