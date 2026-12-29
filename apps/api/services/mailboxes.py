"""Mailboxes: credentials (encrypted at rest), building the adapter for each provider,
OAuth sign-in for Google and Microsoft, and checks that send nothing."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import html
import json
import time
import uuid
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from adapters.base import Mailer
from adapters.mail import oauth
from adapters.mail.gmail import GmailMailer
from adapters.mail.graph import GraphMailer
from adapters.mail.local import LocalOutbox
from adapters.mail.smtp import PRESETS, SmtpMailer
from apps.api.models import tables as m
from core.config import get_settings
from core.crypto import decrypt_config, encrypt_config

PROVIDER_LABELS = {"local": "Test outbox", "smtp": "SMTP + IMAP", "gmail": "Google",
                   "outlook": "Microsoft"}
STATE_TTL = 15 * 60


def _key() -> str | None:
    key = get_settings().secret_key
    return key.get_secret_value() if key else None


def read_config(mb: m.Mailbox) -> dict[str, Any]:
    return decrypt_config(mb.config_encrypted, _key()) if mb.config_encrypted else {}


def store_config(mb: m.Mailbox, cfg: dict[str, Any]) -> None:
    mb.config_encrypted = encrypt_config(cfg, _key()) if cfg else ""


def oauth_client(provider: str) -> tuple[str, str] | None:
    s = get_settings()
    if provider == "gmail" and s.google_client_id and s.google_client_secret:
        return s.google_client_id, s.google_client_secret.get_secret_value()
    if provider == "outlook" and s.microsoft_client_id and s.microsoft_client_secret:
        return s.microsoft_client_id, s.microsoft_client_secret.get_secret_value()
    return None


def oauth_app(provider: str) -> oauth.OAuthApp:
    return oauth.google() if provider == "gmail" else oauth.microsoft(
        get_settings().microsoft_tenant)


def redirect_uri() -> str:
    return f"{get_settings().public_url.rstrip('/')}/backend/api/mailboxes/oauth/callback"


def build_mailer(provider: str, cfg: dict[str, Any], address: str) -> Mailer:
    """Factory (tests replace it with fakes)."""
    s = get_settings()
    if provider == "local":
        return LocalOutbox(address=address, smtp_host=s.mailpit_smtp_host,
                           smtp_port=s.mailpit_smtp_port, api_url=s.mailpit_api_url)
    if provider == "smtp":
        return SmtpMailer(**{**cfg, "address": address})
    client = oauth_client(provider)
    if client is None:
        raise RuntimeError(f"{PROVIDER_LABELS[provider]} sign-in isn't set up: add the OAuth "
                           "client id and secret to .env")
    kw = {"address": address, "refresh_token": cfg["refresh_token"],
          "client_id": client[0], "client_secret": client[1]}
    if provider == "gmail":
        return GmailMailer(**kw)
    return GraphMailer(tenant=s.microsoft_tenant, **kw)


def mailer_for(mb: m.Mailbox) -> Mailer:
    return build_mailer(mb.provider, read_config(mb), mb.address)


def after_use(session: Session, mb: m.Mailbox, mailer: Mailer) -> None:
    """Keep a rotated refresh token (Microsoft rotates them)."""
    if getattr(mailer, "config_changed", False):
        row = session.get(m.Mailbox, mb.id)
        store_config(row, {**read_config(row), **mailer.config()})
        session.commit()


# --- OAuth state: signed, short-lived, names the workspace -----------------------------------

def _sign(data: bytes) -> str:
    secret = (_key() or "signalscout-dev").encode()
    return base64.urlsafe_b64encode(hmac.new(secret, data, hashlib.sha256).digest()[:16]
                                    ).decode().rstrip("=")


def make_state(org_id: uuid.UUID, provider: str, timezone: str) -> str:
    body = base64.urlsafe_b64encode(json.dumps(
        {"o": str(org_id), "p": provider, "tz": timezone, "t": int(time.time()),
         "n": uuid.uuid4().hex[:8]}).encode()).decode().rstrip("=")
    return f"{body}.{_sign(body.encode())}"


def read_state(state: str) -> dict[str, Any] | None:
    try:
        body, sig = state.rsplit(".", 1)
    except ValueError:
        return None
    if not hmac.compare_digest(_sign(body.encode()), sig):
        return None
    data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    if time.time() - data["t"] > STATE_TTL:
        return None
    return data


async def finish_oauth(provider: str, code: str, *, http: httpx.AsyncClient | None = None
                       ) -> tuple[str, dict[str, Any]]:
    """Code -> refresh token -> the mailbox's address. Sends nothing."""
    client = oauth_client(provider)
    assert client is not None
    own = http is None
    http = http or httpx.AsyncClient(timeout=30)
    try:
        tok = await oauth.exchange_code(oauth_app(provider), client_id=client[0],
                                        client_secret=client[1], code=code,
                                        redirect_uri=redirect_uri(), http=http)
        if not tok.get("refresh_token"):
            raise ValueError("the provider didn't return a refresh token; remove SignalScout's "
                             "access in your account settings and connect again")
        mailer = build_mailer(provider, {"refresh_token": tok["refresh_token"]}, "")
        mailer._access = tok["access_token"]  # type: ignore[attr-defined]
        try:
            address = await mailer.check()
        finally:
            await mailer.aclose()
        return address.lower(), {"refresh_token": tok["refresh_token"]}
    finally:
        if own:
            await http.aclose()


def smtp_presets() -> list[dict[str, Any]]:
    labels = {"gmail": "Gmail / Google Workspace (app password)", "zoho": "Zoho Mail",
              "fastmail": "Fastmail", "yahoo": "Yahoo Mail"}
    return [{"id": k, "label": labels[k], "smtp_host": h, "smtp_port": p, "security": sec,
             "imap_host": ih, "imap_port": ip} for k, (h, p, sec, ih, ip) in PRESETS.items()]


LABELS = {"interested": "Interested", "not_now": "Not now", "not_interested": "Not interested",
          "referral": "Referral", "ooo": "Out of office", "unsubscribe": "Unsubscribed",
          "bounce": "Bounced", "other": "Replied"}


def log_reply_to_crm(session: Session, reply_id: uuid.UUID) -> str | None:
    """Stage 9: put the reply on the company's CRM timeline. Test-outbox replies never go
    to the CRM. Returns the CRM note id."""
    from apps.api.services.integrations import active_crm

    reply = session.get(m.Reply, reply_id)
    mb = session.get(m.Mailbox, reply.mailbox_id) if reply else None
    contact = session.get(m.Contact, reply.contact_id) if reply and reply.contact_id else None
    if reply is None or mb is None or mb.provider == "local" or contact is None:
        return None
    company = session.get(m.Company, contact.company_id)
    provider, crm, _ = active_crm(session, company.org_id)
    if not company.crm_id or company.crm_provider not in (None, provider):
        return None
    seq = session.get(m.Sequence, reply.sequence_id) if reply.sequence_id else None
    who = " ".join(x for x in (contact.first_name, contact.last_name) if x) or reply.from_email
    excerpt = reply.body[:600] + ("..." if len(reply.body) > 600 else "")
    note = (f"<p><strong>SignalScout: email reply ({LABELS[m.ReplyKind(reply.kind).value]})"
            f"</strong> from {html.escape(who)} &lt;{html.escape(reply.from_email)}&gt;</p>"
            f"<p>{html.escape(excerpt).replace(chr(10), '<br>')}</p>")
    if seq and seq.stop_reason:
        note += "<p>The sequence was stopped.</p>"
    note_id = asyncio.run(crm.log_activity(company.crm_id, note,
                                           timestamp=reply.received_at.isoformat()))
    for act in session.scalars(select(m.Activity).where(
            m.Activity.contact_id == contact.id, m.Activity.type == "email_reply")):
        if act.payload_json.get("reply_id") == str(reply.id):
            act.crm_synced = True
    session.commit()
    return note_id
