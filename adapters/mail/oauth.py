"""OAuth 2 authorization-code flow for "Connect Google" and "Connect Microsoft".

The workspace owner registers their own OAuth app; SignalScout stores only the refresh
token (encrypted) and asks for the narrowest mail scopes: send, and read the inbox."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx

from adapters.base import MailError


@dataclass(frozen=True)
class OAuthApp:
    provider: str  # gmail | outlook
    auth_url: str
    token_url: str
    scopes: tuple[str, ...]
    extra: tuple[tuple[str, str], ...] = ()


def google() -> OAuthApp:
    return OAuthApp(
        "gmail", "https://accounts.google.com/o/oauth2/v2/auth",
        "https://oauth2.googleapis.com/token",
        ("https://www.googleapis.com/auth/gmail.send",
         "https://www.googleapis.com/auth/gmail.readonly"),
        (("access_type", "offline"), ("prompt", "consent")))


def microsoft(tenant: str = "common") -> OAuthApp:
    base = f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0"
    return OAuthApp(
        "outlook", f"{base}/authorize", f"{base}/token",
        ("offline_access", "https://graph.microsoft.com/User.Read",
         "https://graph.microsoft.com/Mail.Send", "https://graph.microsoft.com/Mail.Read"))


def authorize_url(app: OAuthApp, client_id: str, redirect_uri: str, state: str) -> str:
    q = {"client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code",
         "scope": " ".join(app.scopes), "state": state, **dict(app.extra)}
    return f"{app.auth_url}?{urlencode(q)}"


async def _token(app: OAuthApp, data: dict[str, str], http: httpx.AsyncClient
                 ) -> dict[str, Any]:
    try:
        r = await http.post(app.token_url, data=data)
    except httpx.HTTPError as exc:
        raise MailError(f"can't reach {app.provider} sign-in ({exc})", retryable=True) from exc
    body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.status_code >= 400 or "access_token" not in body:
        reason = body.get("error_description") or body.get("error") or r.text[:200]
        raise MailError(f"{app.provider} sign-in failed: {reason}",
                        auth=r.status_code in (400, 401), retryable=r.status_code >= 500)
    return body


async def exchange_code(app: OAuthApp, *, client_id: str, client_secret: str, code: str,
                        redirect_uri: str, http: httpx.AsyncClient) -> dict[str, Any]:
    return await _token(app, {"client_id": client_id, "client_secret": client_secret,
                              "code": code, "redirect_uri": redirect_uri,
                              "grant_type": "authorization_code"}, http)


async def refresh(app: OAuthApp, *, client_id: str, client_secret: str, refresh_token: str,
                  http: httpx.AsyncClient) -> dict[str, Any]:
    return await _token(app, {"client_id": client_id, "client_secret": client_secret,
                              "refresh_token": refresh_token, "grant_type": "refresh_token"},
                        http)


class OAuthMailer:
    """Shared token handling for the Gmail and Graph adapters."""

    app: OAuthApp

    def __init__(self, *, address: str, refresh_token: str, client_id: str,
                 client_secret: str, client: httpx.AsyncClient | None = None) -> None:
        self.address, self.refresh_token = address, refresh_token
        self.client_id, self.client_secret = client_id, client_secret
        self._client = client
        self._access: str | None = None
        self.config_changed = False

    @property
    def http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=30)
        return self._client

    async def _headers(self) -> dict[str, str]:
        if self._access is None:
            tok = await refresh(self.app, client_id=self.client_id,
                                client_secret=self.client_secret,
                                refresh_token=self.refresh_token, http=self.http)
            self._access = tok["access_token"]
            if tok.get("refresh_token") and tok["refresh_token"] != self.refresh_token:
                self.refresh_token, self.config_changed = tok["refresh_token"], True
        return {"Authorization": f"Bearer {self._access}"}

    async def _call(self, method: str, url: str, *, sending: bool = False,
                    **kw: Any) -> httpx.Response:
        headers = {**(await self._headers()), **kw.pop("headers", {})}
        try:
            r = await self.http.request(method, url, headers=headers, **kw)
        except httpx.TimeoutException as exc:
            # a send that timed out may still have gone out: never retry it blindly
            raise MailError(f"{self.app.provider} timed out ({exc})",
                            retryable=not sending) from exc
        except httpx.HTTPError as exc:
            raise MailError(f"can't reach {self.app.provider} ({exc})",
                            retryable=True) from exc
        if r.status_code in (401, 403):
            raise MailError(f"{self.app.provider} refused access ({r.status_code}): connect "
                            "the mailbox again", auth=True)
        if r.status_code == 429 or r.status_code >= 500:
            raise MailError(f"{self.app.provider} is busy ({r.status_code})", retryable=True)
        if r.status_code >= 400:
            raise MailError(f"{self.app.provider} said {r.status_code}: {r.text[:300]}")
        return r

    def config(self) -> dict[str, Any]:
        return {"address": self.address, "refresh_token": self.refresh_token}

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
