"""Mailboxes, the outbox, replies, do-not-contact and unsubscribe (§6 stages 8-9, §9, §11)."""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import urlencode
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from adapters.base import MailError
from apps.api.db import get_session
from apps.api.deps import current_org
from apps.api.models import tables as m
from apps.api.services import mailboxes as mbx
from core import sending as snd
from core.config import get_settings
from core.deliverability import check_domain
from core.replies import apply_kind, unsubscribe_contact

router = APIRouter(tags=["sending"])
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
DOMAIN_RE = re.compile(r"^(?:[a-z0-9-]+\.)+[a-z]{2,}$")


def get_enqueue_poll() -> Callable[[uuid.UUID], None]:
    from apps.api.services.queue import enqueue_poll

    return enqueue_poll


# --- schemas ---------------------------------------------------------------------------------

class MailboxOut(BaseModel):
    id: uuid.UUID
    provider: str
    provider_label: str
    address: str
    display_name: str
    status: str
    last_error: str | None
    paused: bool
    pause_reason: str | None
    daily_cap: int
    warmup: bool
    allowed_today: int
    sent_today: int
    window_start: int
    window_end: int
    timezone: str
    weekdays_only: bool
    min_gap_s: int
    max_gap_s: int
    next_send_at: datetime | None  # earliest the next email can go
    blockers: list[str]
    reads_replies: bool
    last_polled_at: datetime | None
    dns: dict
    checked_at: datetime | None
    live_sequences: int
    created_at: datetime


def _tz(v: str) -> str:
    try:
        ZoneInfo(v)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"unknown time zone {v!r}") from exc
    return v


class MailboxCreate(BaseModel):
    provider: Literal["local", "smtp"]
    address: str = Field(min_length=3, max_length=320)
    display_name: str = Field(default="", max_length=120)
    timezone: str = "UTC"
    smtp_host: str | None = Field(default=None, max_length=255)
    smtp_port: int = Field(default=465, ge=1, le=65535)
    security: Literal["ssl", "starttls", "none"] = "ssl"
    username: str | None = Field(default=None, max_length=320)
    password: str | None = Field(default=None, max_length=500)
    imap_host: str | None = Field(default=None, max_length=255)
    imap_port: int = Field(default=993, ge=1, le=65535)

    @field_validator("timezone")
    @classmethod
    def tz(cls, v: str) -> str:
        return _tz(v)

    @field_validator("address")
    @classmethod
    def email(cls, v: str) -> str:
        v = v.strip().lower()
        if not EMAIL_RE.match(v):
            raise ValueError("enter an email address")
        return v

    @model_validator(mode="after")
    def smtp_fields(self) -> MailboxCreate:
        if self.provider == "smtp" and not (self.smtp_host and self.password):
            raise ValueError("SMTP needs a server and a password (an app password for Gmail)")
        return self


class MailboxPatch(BaseModel):
    display_name: str | None = Field(default=None, max_length=120)
    daily_cap: int | None = Field(default=None, ge=1, le=500)
    warmup: bool | None = None
    window_start: int | None = Field(default=None, ge=0, le=23)
    window_end: int | None = Field(default=None, ge=1, le=24)
    timezone: str | None = None
    weekdays_only: bool | None = None
    min_gap_s: int | None = Field(default=None, ge=5, le=3600)
    max_gap_s: int | None = Field(default=None, ge=5, le=7200)
    paused: bool | None = None

    @field_validator("timezone")
    @classmethod
    def tz(cls, v: str | None) -> str | None:
        return _tz(v) if v else v


class OAuthStart(BaseModel):
    timezone: str = "UTC"

    @field_validator("timezone")
    @classmethod
    def tz(cls, v: str) -> str:
        return _tz(v)


class MailboxOptions(BaseModel):
    test_outbox_url: str
    google: bool  # OAuth client configured
    microsoft: bool
    redirect_uri: str
    public_url: str
    public_url_ok: bool
    smtp_presets: list[dict]


class PersonBrief(BaseModel):
    id: uuid.UUID
    name: str
    email: str | None
    title: str | None
    linkedin_url: str | None


class CompanyRef(BaseModel):
    id: uuid.UUID
    domain: str
    name: str | None


class OutboxItem(BaseModel):
    step_id: uuid.UUID
    sequence_id: uuid.UUID
    step_no: int
    channel: str
    subject: str | None
    body: str
    status: str
    due_at: datetime | None
    expected_at: datetime | None  # due time moved into the sending window
    sent_at: datetime | None
    error: str | None
    contact: PersonBrief
    company: CompanyRef
    mailbox: str | None
    test: bool  # went to (or goes to) the test outbox


class OutboxPage(BaseModel):
    view: str
    items: list[OutboxItem]
    counts: dict[str, int]
    mailboxes: list[MailboxOut]


class ReplyOut(BaseModel):
    id: uuid.UUID
    kind: str
    kind_source: str
    from_email: str
    from_name: str | None
    subject: str | None
    body: str
    received_at: datetime
    handled: bool
    referral_email: str | None
    sequence_id: uuid.UUID | None
    stop_reason: str | None
    contact: PersonBrief | None
    company: CompanyRef | None
    mailbox: str
    test: bool


class RepliesPage(BaseModel):
    items: list[ReplyOut]
    counts: dict[str, int]


class ReplyPatch(BaseModel):
    kind: m.ReplyKind | None = None
    handled: bool | None = None


class SuppressionOut(BaseModel):
    value: str
    reason: str
    created_at: datetime


class SuppressionIn(BaseModel):
    value: str = Field(min_length=3, max_length=320)

    @field_validator("value")
    @classmethod
    def email_or_domain(cls, v: str) -> str:
        v = v.strip().lower().removeprefix("@")
        if not (EMAIL_RE.match(v) or DOMAIN_RE.match(v)):
            raise ValueError("enter an email address or a domain such as example.com")
        return v


class UnsubscribeInfo(BaseModel):
    email: str  # masked
    sender: str
    unsubscribed: bool


# --- helpers ---------------------------------------------------------------------------------

def _mailbox(session: Session, org: m.Org, mailbox_id: uuid.UUID) -> m.Mailbox:
    mb = session.get(m.Mailbox, mailbox_id)
    if mb is None or mb.org_id != org.id or mb.status == "removed":
        raise HTTPException(404, "mailbox not found")
    return mb


def _mailbox_out(session: Session, mb: m.Mailbox) -> MailboxOut:
    now = datetime.now(UTC)
    settings = session.get(m.OutreachSettings, mb.org_id)
    nxt = None
    if mb.status != "removed" and not snd.blockers(mb, settings):
        nxt = snd.next_window(mb, max(now, mb.next_send_at or now))
    reads = mb.provider in ("local", "gmail", "outlook") or bool(
        mb.provider == "smtp" and mbx.read_config(mb).get("imap_host"))
    live = session.scalar(select(func.count()).select_from(m.Sequence).where(
        m.Sequence.mailbox_id == mb.id, m.Sequence.status.in_(snd.LIVE))) or 0
    return MailboxOut(
        id=mb.id, provider=mb.provider, provider_label=mbx.PROVIDER_LABELS[mb.provider],
        address=mb.address, display_name=mb.display_name, status=mb.status,
        last_error=mb.last_error, paused=mb.paused, pause_reason=mb.pause_reason,
        daily_cap=mb.daily_cap, warmup=mb.warmup, allowed_today=snd.allowed_today(mb, now),
        sent_today=snd.sent_today(session, mb, now), window_start=mb.window_start,
        window_end=mb.window_end, timezone=mb.timezone, weekdays_only=mb.weekdays_only,
        min_gap_s=mb.min_gap_s, max_gap_s=mb.max_gap_s, next_send_at=nxt,
        blockers=snd.blockers(mb, settings), reads_replies=reads,
        last_polled_at=mb.last_polled_at, dns=mb.dns_json or {}, checked_at=mb.checked_at,
        live_sequences=live, created_at=mb.created_at)


def _name(c: m.Contact) -> str:
    return " ".join(x for x in (c.first_name, c.last_name) if x) or (c.email or "")


def _person(c: m.Contact) -> PersonBrief:
    return PersonBrief(id=c.id, name=_name(c), email=c.email, title=c.title,
                       linkedin_url=c.linkedin_url)


def _company_ref(session: Session, c: m.Contact) -> CompanyRef:
    co = session.get(m.Company, c.company_id)
    return CompanyRef(id=co.id, domain=co.domain, name=co.name)


async def _check(mb: m.Mailbox) -> tuple[str | None, dict]:
    """Sign in (no email is sent) and read the domain's DNS."""
    mailer = mbx.mailer_for(mb)
    error = None
    try:
        await mailer.check()
    except MailError as exc:
        error = str(exc)
    except Exception as exc:  # noqa: BLE001
        error = f"{type(exc).__name__}: {exc}"
    finally:
        await mailer.aclose()
    dns = await check_domain(mb.address, mb.provider)
    return error, dns


def _apply_check(session: Session, mb: m.Mailbox) -> None:
    error, dns = asyncio.run(_check(mb))
    mb.dns_json, mb.checked_at = dns, datetime.now(UTC)
    mb.status, mb.last_error = ("error", error) if error else ("connected", None)


def _new_mailbox(session: Session, org: m.Org, *, provider: str, address: str,
                 display_name: str, timezone: str, config: dict) -> m.Mailbox:
    existing = session.scalars(select(m.Mailbox).where(
        m.Mailbox.org_id == org.id, m.Mailbox.address == address)).first()
    mb = existing or m.Mailbox(org_id=org.id, address=address)
    if existing is None:
        session.add(mb)
    mb.provider, mb.status, mb.display_name, mb.timezone = (provider, "connected",
                                                            display_name, timezone)
    mbx.store_config(mb, config)
    if provider == "local":  # nothing is delivered: no warm-up, quick gaps, any hour
        mb.daily_cap, mb.warmup, mb.window_start, mb.window_end = 200, False, 0, 24
        mb.weekdays_only, mb.min_gap_s, mb.max_gap_s = False, 5, 20
        mb.paused, mb.pause_reason = False, None
    elif existing is None:  # a real mailbox starts paused: you press Start sending
        mb.paused = True
        mb.pause_reason = "not started yet: check the limits, then press Start sending"
    return mb


# --- mailboxes -------------------------------------------------------------------------------

@router.get("/api/mailboxes", response_model=list[MailboxOut])
def list_mailboxes(org: m.Org = Depends(current_org),
                   session: Session = Depends(get_session)) -> list[MailboxOut]:
    rows = session.scalars(select(m.Mailbox).where(
        m.Mailbox.org_id == org.id, m.Mailbox.status != "removed")
        .order_by(m.Mailbox.created_at))
    return [_mailbox_out(session, mb) for mb in rows]


@router.get("/api/mailboxes/options", response_model=MailboxOptions)
def mailbox_options() -> MailboxOptions:
    s = get_settings()
    return MailboxOptions(test_outbox_url=s.mailpit_ui_url,
                          google=mbx.oauth_client("gmail") is not None,
                          microsoft=mbx.oauth_client("outlook") is not None,
                          redirect_uri=mbx.redirect_uri(), public_url=s.public_url,
                          public_url_ok=s.public_url.startswith("https://"),
                          smtp_presets=mbx.smtp_presets())


@router.post("/api/mailboxes", response_model=MailboxOut, status_code=201)
def create_mailbox(body: MailboxCreate, org: m.Org = Depends(current_org),
                   session: Session = Depends(get_session)) -> MailboxOut:
    config: dict = {}
    if body.provider == "smtp":
        config = {"host": body.smtp_host, "port": body.smtp_port, "security": body.security,
                  "username": body.username or body.address, "password": body.password,
                  "imap_host": body.imap_host, "imap_port": body.imap_port,
                  "imap_security": "ssl"}
    mb = _new_mailbox(session, org, provider=body.provider, address=body.address,
                      display_name=body.display_name.strip(), timezone=body.timezone,
                      config=config)
    session.flush()
    _apply_check(session, mb)
    if mb.status == "error":
        session.rollback()
        raise HTTPException(422, f"couldn't sign in: {mb.last_error}")
    session.add(m.AuditLog(org_id=org.id, action="mailbox.connect", target=f"mailbox:{mb.id}",
                           payload_json={"provider": mb.provider, "address": mb.address}))
    session.commit()
    return _mailbox_out(session, mb)


@router.post("/api/mailboxes/oauth/{provider}/start")
def oauth_start(provider: Literal["gmail", "outlook"], body: OAuthStart | None = None,
                org: m.Org = Depends(current_org)) -> dict[str, str]:
    client = mbx.oauth_client(provider)
    if client is None:
        env = "GOOGLE" if provider == "gmail" else "MICROSOFT"
        raise HTTPException(409, f"set {env}_CLIENT_ID and {env}_CLIENT_SECRET in .env first")
    state = mbx.make_state(org.id, provider, (body or OAuthStart()).timezone)
    from adapters.mail.oauth import authorize_url

    return {"url": authorize_url(mbx.oauth_app(provider), client[0], mbx.redirect_uri(),
                                 state)}


@router.get("/api/mailboxes/oauth/callback")
def oauth_callback(state: str = "", code: str | None = None, error: str | None = None,
                   session: Session = Depends(get_session)) -> RedirectResponse:
    def back(**q: str) -> RedirectResponse:
        url = f"{get_settings().public_url.rstrip('/')}/integrations?{urlencode(q)}#mail"
        return RedirectResponse(url, 303)

    data = mbx.read_state(state)
    if data is None:
        return back(mailbox_error="the sign-in link expired; try again")
    if error or not code:
        return back(mailbox_error=error or "cancelled")
    org = session.get(m.Org, uuid.UUID(data["o"]))
    try:
        address, cfg = asyncio.run(mbx.finish_oauth(data["p"], code))
    except (MailError, ValueError) as exc:
        return back(mailbox_error=str(exc)[:300])
    mb = _new_mailbox(session, org, provider=data["p"], address=address, display_name="",
                      timezone=data.get("tz", "UTC"), config=cfg)
    session.flush()
    _apply_check(session, mb)
    session.add(m.AuditLog(org_id=org.id, action="mailbox.connect", target=f"mailbox:{mb.id}",
                           payload_json={"provider": mb.provider, "address": mb.address}))
    session.commit()
    return back(mailbox=address)


@router.patch("/api/mailboxes/{mailbox_id}", response_model=MailboxOut)
def patch_mailbox(mailbox_id: uuid.UUID, body: MailboxPatch,
                  org: m.Org = Depends(current_org),
                  session: Session = Depends(get_session)) -> MailboxOut:
    mb = _mailbox(session, org, mailbox_id)
    changes = body.model_dump(exclude_none=True)
    for k, v in changes.items():
        if k != "paused":
            setattr(mb, k, v)
    if mb.window_end <= mb.window_start:
        raise HTTPException(422, "the sending window must end after it starts")
    if mb.max_gap_s < mb.min_gap_s:
        raise HTTPException(422, "the longest gap can't be shorter than the shortest")
    if "paused" in changes:
        mb.paused = body.paused
        mb.pause_reason = "paused by you" if body.paused else None
    session.add(m.AuditLog(org_id=org.id, action="mailbox.update", target=f"mailbox:{mb.id}",
                           payload_json=changes))
    session.commit()
    return _mailbox_out(session, mb)


@router.post("/api/mailboxes/{mailbox_id}/check", response_model=MailboxOut)
def check_mailbox(mailbox_id: uuid.UUID, org: m.Org = Depends(current_org),
                  session: Session = Depends(get_session)) -> MailboxOut:
    mb = _mailbox(session, org, mailbox_id)
    _apply_check(session, mb)
    session.commit()
    return _mailbox_out(session, mb)


@router.post("/api/mailboxes/{mailbox_id}/poll", status_code=202)
def poll_mailbox(mailbox_id: uuid.UUID, org: m.Org = Depends(current_org),
                 session: Session = Depends(get_session),
                 enqueue: Callable = Depends(get_enqueue_poll)) -> dict[str, bool]:
    mb = _mailbox(session, org, mailbox_id)
    enqueue(mb.id)
    return {"queued": True}


@router.delete("/api/mailboxes/{mailbox_id}", status_code=204)
def remove_mailbox(mailbox_id: uuid.UUID, org: m.Org = Depends(current_org),
                   session: Session = Depends(get_session)) -> Response:
    mb = _mailbox(session, org, mailbox_id)
    mb.status, mb.config_encrypted, mb.paused = "removed", "", True
    for seq in session.scalars(select(m.Sequence).where(
            m.Sequence.mailbox_id == mb.id, m.Sequence.status.in_(snd.LIVE))).all():
        if mb.provider == "local":
            # sequences approved for a test never move to a real mailbox
            snd.stop_sequence(session, seq, "manual")
        elif seq.status == m.SequenceStatus.approved:
            seq.mailbox_id = None  # nothing sent yet: the next mailbox takes it
    session.add(m.AuditLog(org_id=org.id, action="mailbox.remove", target=f"mailbox:{mb.id}",
                           payload_json={"address": mb.address}))
    session.commit()
    return Response(status_code=204)


# --- outbox ----------------------------------------------------------------------------------

VIEWS = {
    "upcoming": (m.StepChannel.email, (snd.SCHEDULED, snd.QUEUED, snd.SENDING)),
    "linkedin": (None, (snd.DUE,)),
    "sent": (None, (snd.SENT, snd.DONE)),
    "failed": (m.StepChannel.email, (snd.FAILED,)),
}


def _view_query(org: m.Org, view: str):  # noqa: ANN202
    channel, states = VIEWS[view]
    q = select(m.SequenceStep, m.Sequence).join(
        m.Sequence, m.Sequence.id == m.SequenceStep.sequence_id).where(
        m.Sequence.org_id == org.id, m.SequenceStep.status.in_(states))
    if channel is not None:
        q = q.where(m.SequenceStep.channel == channel)
    if view in ("upcoming", "failed"):
        q = q.where(m.Sequence.status.in_(snd.LIVE))
    if view == "linkedin":
        q = q.where(m.SequenceStep.channel != m.StepChannel.email,
                    m.Sequence.status != m.SequenceStatus.stopped)
    return q


@router.get("/api/outbox", response_model=OutboxPage)
def outbox(view: Literal["upcoming", "linkedin", "sent", "failed"] = "upcoming",
           page: int = Query(1, ge=1), org: m.Org = Depends(current_org),
           session: Session = Depends(get_session)) -> OutboxPage:
    counts = {v: session.scalar(select(func.count()).select_from(
        _view_query(org, v).subquery())) or 0 for v in VIEWS}
    q = _view_query(org, view)
    order = (m.SequenceStep.sent_at.desc(),) if view == "sent" else \
        (m.SequenceStep.due_at, m.SequenceStep.step_no)
    rows = session.execute(q.order_by(*order).offset((page - 1) * 100).limit(100)).all()
    boxes = {mb.id: mb for mb in session.scalars(select(m.Mailbox).where(
        m.Mailbox.org_id == org.id))}
    settings = session.get(m.OutreachSettings, org.id)
    now = datetime.now(UTC)
    items = []
    for step, seq in rows:
        contact = session.get(m.Contact, seq.contact_id)
        mb = boxes.get(seq.mailbox_id) if seq.mailbox_id else None
        expected = None
        if view == "upcoming" and step.due_at and mb and not snd.blockers(mb, settings):
            expected = snd.next_window(mb, max(step.due_at, now))
        items.append(OutboxItem(
            step_id=step.id, sequence_id=seq.id, step_no=step.step_no,
            channel=step.channel.value, subject=step.subject, body=step.body,
            status=step.status, due_at=step.due_at, expected_at=expected,
            sent_at=step.sent_at, error=step.error, contact=_person(contact),
            company=_company_ref(session, contact), mailbox=mb.address if mb else None,
            test=bool(mb and mb.provider == "local")))
    mailboxes = [_mailbox_out(session, mb) for mb in boxes.values() if mb.status != "removed"]
    return OutboxPage(view=view, items=items, counts=counts, mailboxes=mailboxes)


def _step(session: Session, org: m.Org, seq_id: uuid.UUID, step_id: uuid.UUID
          ) -> tuple[m.Sequence, m.SequenceStep]:
    seq = session.get(m.Sequence, seq_id)
    step = session.get(m.SequenceStep, step_id)
    if seq is None or seq.org_id != org.id or step is None or step.sequence_id != seq.id:
        raise HTTPException(404, "step not found")
    return seq, step


@router.post("/api/sequences/{seq_id}/steps/{step_id}/retry", response_model=OutboxItem)
def retry_step(seq_id: uuid.UUID, step_id: uuid.UUID, org: m.Org = Depends(current_org),
               session: Session = Depends(get_session)) -> OutboxItem:
    """A failed email goes back in the queue. You confirm you checked it didn't go out."""
    seq, step = _step(session, org, seq_id, step_id)
    if step.status != snd.FAILED or seq.status not in snd.LIVE:
        raise HTTPException(409, "only a failed email in a running sequence can be retried")
    step.status, step.error, step.locked_at = snd.SCHEDULED, None, None
    step.due_at = datetime.now(UTC)
    session.add(m.AuditLog(org_id=org.id, action="step.retry", target=f"step:{step.id}"))
    session.commit()
    return _item(session, seq, step)


@router.post("/api/sequences/{seq_id}/steps/{step_id}/skip", response_model=OutboxItem)
def skip_step(seq_id: uuid.UUID, step_id: uuid.UUID, org: m.Org = Depends(current_org),
              session: Session = Depends(get_session)) -> OutboxItem:
    seq, step = _step(session, org, seq_id, step_id)
    if step.status not in (snd.SCHEDULED, snd.FAILED, snd.DUE):
        raise HTTPException(409, f"this step is {step.status}")
    step.status = snd.SKIPPED
    session.add(m.AuditLog(org_id=org.id, action="step.skip", target=f"step:{step.id}"))
    session.commit()
    return _item(session, seq, step)


@router.post("/api/sequences/{seq_id}/steps/{step_id}/done", response_model=OutboxItem)
def linkedin_done(seq_id: uuid.UUID, step_id: uuid.UUID, org: m.Org = Depends(current_org),
                  session: Session = Depends(get_session)) -> OutboxItem:
    """You sent the LinkedIn note yourself (manual by default, §5.5)."""
    seq, step = _step(session, org, seq_id, step_id)
    if step.channel == m.StepChannel.email or step.status != snd.DUE:
        raise HTTPException(409, "only a LinkedIn task that is due can be marked sent")
    step.status, step.sent_at = snd.DONE, datetime.now(UTC)
    contact = session.get(m.Contact, seq.contact_id)
    snd._activity(session, contact, "linkedin_sent", sequence_id=str(seq.id),
                  step_no=step.step_no, channel=step.channel.value)
    session.commit()
    return _item(session, seq, step)


def _item(session: Session, seq: m.Sequence, step: m.SequenceStep) -> OutboxItem:
    contact = session.get(m.Contact, seq.contact_id)
    mb = session.get(m.Mailbox, seq.mailbox_id) if seq.mailbox_id else None
    return OutboxItem(step_id=step.id, sequence_id=seq.id, step_no=step.step_no,
                      channel=step.channel.value, subject=step.subject, body=step.body,
                      status=step.status, due_at=step.due_at, expected_at=None,
                      sent_at=step.sent_at, error=step.error, contact=_person(contact),
                      company=_company_ref(session, contact),
                      mailbox=mb.address if mb else None,
                      test=bool(mb and mb.provider == "local"))


# --- replies ---------------------------------------------------------------------------------

def _reply_out(session: Session, r: m.Reply) -> ReplyOut:
    contact = session.get(m.Contact, r.contact_id) if r.contact_id else None
    seq = session.get(m.Sequence, r.sequence_id) if r.sequence_id else None
    mb = session.get(m.Mailbox, r.mailbox_id)
    return ReplyOut(id=r.id, kind=m.ReplyKind(r.kind).value, kind_source=r.kind_source,
                    from_email=r.from_email, from_name=r.from_name, subject=r.subject,
                    body=r.body, received_at=r.received_at, handled=r.handled,
                    referral_email=r.referral_email, sequence_id=r.sequence_id,
                    stop_reason=seq.stop_reason if seq else None,
                    contact=_person(contact) if contact else None,
                    company=_company_ref(session, contact) if contact else None,
                    mailbox=mb.address, test=mb.provider == "local")


@router.get("/api/replies", response_model=RepliesPage)
def replies(view: Literal["open", "all"] = "open", kind: m.ReplyKind | None = None,
            org: m.Org = Depends(current_org),
            session: Session = Depends(get_session)) -> RepliesPage:
    base = select(m.Reply).where(m.Reply.org_id == org.id)
    q = base.where(m.Reply.handled.is_(False)) if view == "open" else base
    if kind:
        q = q.where(m.Reply.kind == kind)
    rows = session.scalars(q.order_by(m.Reply.received_at.desc()).limit(200))
    counts = {"open": session.scalar(select(func.count()).select_from(
        base.where(m.Reply.handled.is_(False)).subquery())) or 0,
              "all": session.scalar(select(func.count()).select_from(base.subquery())) or 0}
    for k, n in session.execute(select(m.Reply.kind, func.count()).where(
            m.Reply.org_id == org.id).group_by(m.Reply.kind)):
        counts[m.ReplyKind(k).value] = n
    return RepliesPage(items=[_reply_out(session, r) for r in rows], counts=counts)


@router.patch("/api/replies/{reply_id}", response_model=ReplyOut)
def patch_reply(reply_id: uuid.UUID, body: ReplyPatch, org: m.Org = Depends(current_org),
                session: Session = Depends(get_session)) -> ReplyOut:
    r = session.get(m.Reply, reply_id)
    if r is None or r.org_id != org.id:
        raise HTTPException(404, "reply not found")
    if body.kind is not None and body.kind != m.ReplyKind(r.kind):
        if m.ReplyKind(r.kind) in (m.ReplyKind.unsubscribe, m.ReplyKind.bounce):
            raise HTTPException(409, "this address is already on your do-not-contact list")
        old = r.kind
        r.kind, r.kind_source = body.kind, "person"
        apply_kind(session, r)  # e.g. relabelled to unsubscribe: suppress now
        session.add(m.AuditLog(org_id=org.id, action="reply.relabel", target=f"reply:{r.id}",
                               payload_json={"from": m.ReplyKind(old).value,
                                             "to": body.kind.value}))
    if body.handled is not None:
        r.handled = body.handled
    session.commit()
    return _reply_out(session, r)


# --- do-not-contact --------------------------------------------------------------------------

@router.get("/api/suppressions", response_model=list[SuppressionOut])
def list_suppressions(org: m.Org = Depends(current_org),
                      session: Session = Depends(get_session)) -> list[SuppressionOut]:
    rows = session.scalars(select(m.Suppression).where(m.Suppression.org_id == org.id)
                           .order_by(m.Suppression.created_at.desc()))
    return [SuppressionOut(value=s.email_or_domain, reason=s.reason, created_at=s.created_at)
            for s in rows]


@router.post("/api/suppressions", response_model=SuppressionOut, status_code=201)
def add_suppression(body: SuppressionIn, org: m.Org = Depends(current_org),
                    session: Session = Depends(get_session)) -> SuppressionOut:
    snd.suppress(session, org.id, body.value, "manual")
    stopped = 0
    if "@" in body.value:
        stopped = snd.stop_for_contact_email(session, org.id, body.value, "suppressed")
    else:
        for c in session.scalars(select(m.Contact).where(
                m.Contact.org_id == org.id,
                func.lower(m.Contact.email).like(f"%@{body.value}"))):
            stopped += snd.stop_for_contact_email(session, org.id, c.email, "suppressed")
    session.add(m.AuditLog(org_id=org.id, action="suppression.add", target=body.value,
                           payload_json={"stopped": stopped}))
    session.commit()
    row = session.get(m.Suppression, (org.id, body.value))
    return SuppressionOut(value=row.email_or_domain, reason=row.reason,
                          created_at=row.created_at)


@router.delete("/api/suppressions/{value}", status_code=204)
def remove_suppression(value: str, org: m.Org = Depends(current_org),
                       session: Session = Depends(get_session)) -> Response:
    row = session.get(m.Suppression, (org.id, value.strip().lower()))
    if row is None:
        raise HTTPException(404, "not on the list")
    if row.reason != "manual":
        why = {"unsubscribed": "they unsubscribed", "bounced": "it bounced"}.get(
            row.reason, row.reason)
        raise HTTPException(409, f"this address is here because {why}; it can't be removed")
    session.delete(row)
    session.add(m.AuditLog(org_id=org.id, action="suppression.remove",
                           target=row.email_or_domain))
    session.commit()
    return Response(status_code=204)


# --- unsubscribe (public: the link in every email) -------------------------------------------

def _unsub_contact(session: Session, token: str) -> m.Contact:
    cid = snd.read_unsubscribe_token(token)
    contact = session.get(m.Contact, cid) if cid else None
    if contact is None:
        raise HTTPException(404, "this unsubscribe link isn't valid")
    return contact


def _mask(email: str | None) -> str:
    if not email or "@" not in email:
        return "your address"
    local, domain = email.split("@", 1)
    return f"{local[0]}{'*' * max(len(local) - 1, 2)}@{domain}"


@router.get("/webhooks/unsubscribe/{token}", response_model=UnsubscribeInfo)
def unsubscribe_info(token: str, session: Session = Depends(get_session)) -> UnsubscribeInfo:
    contact = _unsub_contact(session, token)
    settings = session.get(m.OutreachSettings, contact.org_id)
    done = bool(contact.email) and session.get(
        m.Suppression, (contact.org_id, contact.email.lower())) is not None
    return UnsubscribeInfo(email=_mask(contact.email), unsubscribed=done,
                           sender=(settings.sender_company or settings.sender_name)
                           if settings else "")


@router.post("/webhooks/unsubscribe/{token}", response_model=UnsubscribeInfo)
def unsubscribe(token: str, session: Session = Depends(get_session)) -> UnsubscribeInfo:
    """One click (RFC 8058: mail apps POST "List-Unsubscribe=One-Click") or the page's
    button. Works without signing in; the signed token is the proof."""
    contact = _unsub_contact(session, token)
    unsubscribe_contact(session, contact, source="link")
    session.commit()
    return unsubscribe_info(token, session)
