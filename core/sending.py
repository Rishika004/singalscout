"""Stage 8: send approved sequences (§6).

Each mailbox has a daily cap (with a warm-up ramp), a sending window in its own time
zone and a random gap between messages. A step is sent at most once: it moves
scheduled -> queued -> sending -> sent under a row lock, and a send whose outcome is
unknown is never retried automatically. Every email carries an unsubscribe link and
the sender's postal address; every send re-checks suppression first.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import random
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from adapters.base import Mailer, MailError, OutboundEmail
from apps.api.models import tables as m
from core.config import get_settings
from core.outreach import suppressed, usable

# step states
SCHEDULED, QUEUED, SENDING, SENT = "scheduled", "queued", "sending", "sent"
FAILED, SKIPPED, DUE, DONE = "failed", "skipped", "due", "done"
EMAIL_OPEN = (SCHEDULED, QUEUED, SENDING, FAILED)  # an email step still to go
LIVE = (m.SequenceStatus.approved, m.SequenceStatus.active)

STUCK_AFTER = timedelta(minutes=15)
RETRY_AFTER = timedelta(minutes=10)
MAX_ATTEMPTS = 3
WARMUP_START, WARMUP_STEP = 10, 5  # per day: 10, 15, 20... up to the cap

STOP_LABELS = {"replied": "they replied", "bounced": "the address bounced",
               "unsubscribed": "they unsubscribed", "meeting": "a meeting was booked",
               "suppressed": "the address is on your do-not-contact list",
               "invalid_email": "the address is invalid", "manual": "you stopped it"}


def _now(now: datetime | None) -> datetime:
    return now or datetime.now(UTC)


def _channel(step: m.SequenceStep) -> str:
    return step.channel.value if isinstance(step.channel, m.StepChannel) else step.channel


def steps_of(session: Session, seq: m.Sequence) -> list[m.SequenceStep]:
    return list(session.scalars(select(m.SequenceStep).where(
        m.SequenceStep.sequence_id == seq.id).order_by(m.SequenceStep.step_no)))


# --- scheduling ----------------------------------------------------------------------------

def default_mailbox(session: Session, org_id: uuid.UUID) -> m.Mailbox | None:
    """A real mailbox if there is one, else the test outbox."""
    return session.scalars(select(m.Mailbox).where(
        m.Mailbox.org_id == org_id, m.Mailbox.status != "removed")
        .order_by((m.Mailbox.provider == "local").asc(), m.Mailbox.created_at)).first()


def schedule_sequence(session: Session, seq: m.Sequence, now: datetime | None = None) -> None:
    """On approval: day N of the plan is N days from now. The mailbox is picked now so the
    whole thread goes out from one address."""
    now = _now(now)
    seq.started_at = now
    seq.stop_reason = None
    if seq.mailbox_id is None:
        mb = default_mailbox(session, seq.org_id)
        seq.mailbox_id = mb.id if mb else None
    for step in steps_of(session, seq):
        step.status, step.error, step.attempts = SCHEDULED, None, 0
        step.due_at = now + timedelta(days=step.send_after_days)


def stop_sequence(session: Session, seq: m.Sequence, reason: str,
                  now: datetime | None = None) -> bool:
    """Stops a live sequence; steps not yet sent are skipped. Returns False if it wasn't
    live (already stopped, completed or never approved)."""
    if seq.status not in LIVE:
        return False
    seq.status, seq.stop_reason, seq.updated_at = m.SequenceStatus.stopped, reason, _now(now)
    for step in steps_of(session, seq):
        if step.status in (SCHEDULED, QUEUED, FAILED, DUE, "draft") and not step.bounced:
            step.status = SKIPPED
    return True


def stop_for_contact_email(session: Session, org_id: uuid.UUID, email: str, reason: str,
                           now: datetime | None = None) -> int:
    """Stop every live sequence to this address (unsubscribe, bounce, do-not-contact)."""
    ids = session.scalars(select(m.Contact.id).where(
        m.Contact.org_id == org_id, func.lower(m.Contact.email) == email.lower())).all()
    if not ids:
        return 0
    seqs = session.scalars(select(m.Sequence).where(m.Sequence.contact_id.in_(ids),
                                                    m.Sequence.status.in_(LIVE)))
    return sum(stop_sequence(session, s, reason, now) for s in seqs)


def suppress(session: Session, org_id: uuid.UUID, value: str, reason: str) -> bool:
    value = value.strip().lower()
    if session.get(m.Suppression, (org_id, value)) is not None:
        return False
    session.add(m.Suppression(org_id=org_id, email_or_domain=value, reason=reason))
    session.flush()
    return True


# --- mailbox limits -------------------------------------------------------------------------

def tz(mailbox: m.Mailbox) -> ZoneInfo:
    try:
        return ZoneInfo(mailbox.timezone or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def allowed_today(mailbox: m.Mailbox, now: datetime | None = None) -> int:
    cap = mailbox.daily_cap
    if mailbox.warmup and mailbox.provider != "local":
        days = (_now(now) - mailbox.first_sent_at).days if mailbox.first_sent_at else 0
        cap = min(cap, WARMUP_START + WARMUP_STEP * max(days, 0))
    return max(cap, 0)


def day_start(mailbox: m.Mailbox, now: datetime | None = None) -> datetime:
    local = _now(now).astimezone(tz(mailbox))
    return local.replace(hour=0, minute=0, second=0, microsecond=0)


def sent_today(session: Session, mailbox: m.Mailbox, now: datetime | None = None) -> int:
    return session.scalar(select(func.count()).select_from(m.SequenceStep).join(
        m.Sequence, m.Sequence.id == m.SequenceStep.sequence_id).where(
        m.Sequence.mailbox_id == mailbox.id, m.SequenceStep.channel == m.StepChannel.email,
        m.SequenceStep.status.in_((SENT, SENDING, QUEUED)),
        func.coalesce(m.SequenceStep.sent_at, m.SequenceStep.locked_at)
        >= day_start(mailbox, now))) or 0


def in_window(mailbox: m.Mailbox, now: datetime | None = None) -> bool:
    local = _now(now).astimezone(tz(mailbox))
    if mailbox.weekdays_only and local.weekday() >= 5:
        return False
    return mailbox.window_start <= local.hour < mailbox.window_end


def next_window(mailbox: m.Mailbox, now: datetime | None = None) -> datetime:
    """The next moment the window is open (now, if it is)."""
    t = _now(now)
    if in_window(mailbox, t):
        return t
    local = t.astimezone(tz(mailbox)).replace(minute=0, second=0, microsecond=0)
    for _ in range(24 * 8):
        local += timedelta(hours=1)
        if in_window(mailbox, local):
            return local.astimezone(UTC)
    return t


def blockers(mailbox: m.Mailbox | None, settings: m.OutreachSettings | None) -> list[str]:
    """Why this mailbox can't send right now, in plain words (empty = it can)."""
    if mailbox is None:
        return ["connect a mailbox in Integrations"]
    out: list[str] = []
    if mailbox.status == "removed":
        return ["this mailbox was removed"]
    if mailbox.status == "error":
        out.append(f"the mailbox needs attention: {mailbox.last_error or 'sign-in failed'}")
    if mailbox.paused:
        out.append(mailbox.pause_reason or "sending is paused")
    if mailbox.provider != "local":
        if settings is None or not settings.postal_address.strip():
            out.append("add your postal address in Settings; every email must include it")
        if settings is None or not (settings.sender_name.strip() or mailbox.display_name):
            out.append("add your name in Settings")
        if not get_settings().public_url.startswith("https://"):
            out.append("set PUBLIC_URL to your app's public https address so unsubscribe "
                       "links work")
    return out


# --- unsubscribe ------------------------------------------------------------------------------

def _secret() -> bytes:
    key = get_settings().secret_key
    return (key.get_secret_value() if key else "signalscout-dev").encode()


def unsubscribe_token(contact_id: uuid.UUID) -> str:
    sig = hmac.new(_secret(), b"unsubscribe:" + contact_id.bytes, hashlib.sha256).digest()
    return f"{contact_id.hex}.{base64.urlsafe_b64encode(sig[:12]).decode().rstrip('=')}"


def read_unsubscribe_token(token: str) -> uuid.UUID | None:
    try:
        hex_id, _ = token.split(".", 1)
        cid = uuid.UUID(hex=hex_id)
    except ValueError:
        return None
    return cid if hmac.compare_digest(unsubscribe_token(cid), token) else None


def unsubscribe_links(contact_id: uuid.UUID) -> tuple[str, str]:
    """(page a person opens, one-click URL mail apps POST to, RFC 8058)."""
    base = get_settings().public_url.rstrip("/")
    token = unsubscribe_token(contact_id)
    return f"{base}/u/{token}", f"{base}/backend/webhooks/unsubscribe/{token}"


def footer(settings: m.OutreachSettings | None, mailbox: m.Mailbox, page_url: str) -> str:
    who = ", ".join(x for x in ((settings.sender_name if settings else "") or
                                mailbox.display_name,
                                settings.sender_company if settings else "") if x)
    lines = ["--"]
    if who:
        lines.append(who)
    if settings and settings.postal_address.strip():
        lines.append(" ".join(settings.postal_address.split()))
    lines.append(f"Unsubscribe: {page_url}")
    return "\n".join(lines)


def compose(session: Session, step: m.SequenceStep, seq: m.Sequence, contact: m.Contact,
            mailbox: m.Mailbox, settings: m.OutreachSettings | None) -> OutboundEmail:
    emails = [s for s in steps_of(session, seq) if _channel(s) == "email"]
    first = emails[0] if emails else step
    threaded = first.id != step.id and bool(first.message_id)
    page, one_click = unsubscribe_links(contact.id)
    domain = mailbox.address.rsplit("@", 1)[-1]
    name = " ".join(x for x in (contact.first_name, contact.last_name) if x)
    return OutboundEmail(
        to=contact.email or "", to_name=name, from_mailbox=mailbox.address,
        from_name=mailbox.display_name or (settings.sender_name if settings else ""),
        subject=step.subject or "", message_id=f"<{step.id.hex}@{domain}>",
        body=f"{step.body.rstrip()}\n\n{footer(settings, mailbox, page)}\n",
        in_reply_to=first.message_id if threaded else None,
        references=[first.message_id] if threaded and first.message_id else [],
        thread_id=first.thread_id if threaded else None,
        headers={"List-Unsubscribe": f"<{one_click}>, <mailto:{mailbox.address}"
                                     "?subject=unsubscribe>",
                 "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"})


# --- the scheduler tick -------------------------------------------------------------------------

@dataclass
class TickResult:
    queued: list[uuid.UUID] = field(default_factory=list)
    linkedin_due: int = 0
    completed: int = 0
    recovered: int = 0
    waiting: dict[str, str] = field(default_factory=dict)  # mailbox -> why it didn't send

    def as_dict(self) -> dict[str, Any]:
        return {"queued": [str(i) for i in self.queued], "linkedin_due": self.linkedin_due,
                "completed": self.completed, "recovered": self.recovered,
                "waiting": self.waiting}


def _outreach_settings(session: Session, org_id: uuid.UUID) -> m.OutreachSettings | None:
    return session.get(m.OutreachSettings, org_id)


def _next_email(session: Session, mailbox: m.Mailbox, now: datetime) -> m.SequenceStep | None:
    rows = session.scalars(select(m.SequenceStep).join(
        m.Sequence, m.Sequence.id == m.SequenceStep.sequence_id).where(
        m.Sequence.mailbox_id == mailbox.id, m.Sequence.status.in_(LIVE),
        m.SequenceStep.channel == m.StepChannel.email, m.SequenceStep.status == SCHEDULED,
        m.SequenceStep.due_at <= now)
        .order_by(m.SequenceStep.due_at, m.SequenceStep.step_no).limit(50)
        .with_for_update(of=m.SequenceStep, skip_locked=True)).all()
    for step in rows:  # emails of one sequence go out in order
        earlier = session.scalar(select(func.count()).select_from(m.SequenceStep).where(
            m.SequenceStep.sequence_id == step.sequence_id,
            m.SequenceStep.channel == m.StepChannel.email,
            m.SequenceStep.step_no < step.step_no, m.SequenceStep.status.in_(EMAIL_OPEN)))
        if not earlier:
            return step
    return None


def _maybe_complete(session: Session, seq: m.Sequence, now: datetime) -> bool:
    if seq.status not in LIVE:
        return False
    open_steps = [s for s in steps_of(session, seq) if s.status in (*EMAIL_OPEN, "draft")]
    if open_steps:
        return False
    seq.status, seq.updated_at = m.SequenceStatus.completed, now
    return True


def tick(session: Session, *, enqueue: Callable[[uuid.UUID], None],
         now: datetime | None = None, rng: random.Random | None = None) -> TickResult:
    """Runs every minute (beat). Queues at most one email per mailbox per tick; the gap
    to the next one is random, inside the mailbox's limits."""
    now, rng, res = _now(now), rng or random.Random(), TickResult()

    # 1. a worker that died mid-send: queued = never started (safe to retry),
    #    sending = unknown outcome (a person decides)
    for step in session.scalars(select(m.SequenceStep).where(
            m.SequenceStep.status.in_((QUEUED, SENDING)),
            m.SequenceStep.locked_at < now - STUCK_AFTER)):
        if step.status == QUEUED:
            step.status = SCHEDULED
        else:
            step.status = FAILED
            step.error = ("the worker stopped while sending, so it may or may not have gone "
                          "out: check the mailbox's Sent folder before retrying")
        res.recovered += 1

    # 2. sequences approved before any mailbox existed
    for seq in session.scalars(select(m.Sequence).where(m.Sequence.status.in_(LIVE),
                                                        m.Sequence.mailbox_id.is_(None))):
        mb = default_mailbox(session, seq.org_id)
        if mb:
            seq.mailbox_id = mb.id

    # 3. LinkedIn steps become tasks for you (manual by default, §5.5)
    for step in session.scalars(select(m.SequenceStep).join(
            m.Sequence, m.Sequence.id == m.SequenceStep.sequence_id).where(
            m.Sequence.status.in_(LIVE), m.SequenceStep.channel != m.StepChannel.email,
            m.SequenceStep.status == SCHEDULED, m.SequenceStep.due_at <= now)):
        step.status = DUE
        res.linkedin_due += 1
    session.commit()

    # 4. one email per mailbox, if its limits allow
    for mb in session.scalars(select(m.Mailbox).where(m.Mailbox.status != "removed")).all():
        why = blockers(mb, _outreach_settings(session, mb.org_id))
        if not why and mb.next_send_at and now < mb.next_send_at:
            why = ["waiting for the gap between emails"]
        if not why and not in_window(mb, now):
            why = ["outside the sending window"]
        if not why and sent_today(session, mb, now) >= allowed_today(mb, now):
            why = ["reached today's limit"]
        if why:
            res.waiting[mb.address] = why[0]
            continue
        step = _next_email(session, mb, now)
        if step is None:
            continue
        step.status, step.locked_at = QUEUED, now
        mb.next_send_at = now + timedelta(seconds=rng.randint(
            min(mb.min_gap_s, mb.max_gap_s), max(mb.min_gap_s, mb.max_gap_s)))
        session.commit()
        enqueue(step.id)
        res.queued.append(step.id)

    # 5. finished sequences
    for seq in session.scalars(select(m.Sequence).where(m.Sequence.status.in_(LIVE))).all():
        res.completed += _maybe_complete(session, seq, now)
    session.commit()
    return res


# --- sending one step ----------------------------------------------------------------------------

def _guard(session: Session, seq: m.Sequence, contact: m.Contact) -> str | None:
    """Last check before anything leaves: returns why the sequence must stop."""
    if not usable(contact):
        return "invalid_email"
    if suppressed(session, contact):
        return "suppressed"
    if session.scalar(select(m.Meeting.id).where(
            m.Meeting.contact_id == contact.id,
            m.Meeting.created_at >= (seq.started_at or seq.created_at)).limit(1)):
        return "meeting"
    if session.scalar(select(m.Reply.id).where(
            m.Reply.sequence_id == seq.id,
            m.Reply.kind.notin_((m.ReplyKind.ooo, m.ReplyKind.bounce))).limit(1)):
        return "replied"
    return None


def _activity(session: Session, contact: m.Contact, type_: str, **payload: Any) -> m.Activity:
    act = m.Activity(org_id=contact.org_id, company_id=contact.company_id,
                     contact_id=contact.id, type=type_, crm_synced=False,
                     payload_json={k: v for k, v in payload.items() if v is not None})
    session.add(act)
    return act


async def _deliver(mailer: Mailer, msg: OutboundEmail) -> Any:
    try:
        return await mailer.send(msg)
    finally:
        await mailer.aclose()


def send_step(session: Session, step_id: uuid.UUID, *,
              mailer_for: Callable[[m.Mailbox], Mailer],
              on_mailer_done: Callable[[m.Mailbox, Mailer], None] | None = None,
              now: datetime | None = None) -> str:
    """Send one queued email step. Returns what happened: sent, skipped, stopped,
    blocked, retry, bounced or failed."""
    step = session.get(m.SequenceStep, step_id, with_for_update=True)
    if step is None or step.status != QUEUED:
        session.rollback()
        return "skipped"  # another worker got there first, or it was stopped
    seq = session.get(m.Sequence, step.sequence_id)
    contact = session.get(m.Contact, seq.contact_id)
    mb = session.get(m.Mailbox, seq.mailbox_id) if seq.mailbox_id else None
    settings = _outreach_settings(session, seq.org_id)
    if seq.status not in LIVE:
        step.status = SKIPPED
        session.commit()
        return "skipped"
    reason = _guard(session, seq, contact)
    if reason:
        stop_sequence(session, seq, reason, now)
        _activity(session, contact, "sequence_stopped", sequence_id=str(seq.id),
                  reason=reason)
        session.commit()
        return "stopped"
    if blockers(mb, settings):
        step.status, step.locked_at = SCHEDULED, None
        session.commit()
        return "blocked"

    msg = compose(session, step, seq, contact, mb, settings)
    step.status, step.message_id = SENDING, msg.message_id
    step.attempts, step.locked_at = step.attempts + 1, _now(now)
    session.commit()  # from here on a crash leaves "sending": never sent twice

    mailer = mailer_for(mb)
    try:
        sent = asyncio.run(_deliver(mailer, msg))
    except MailError as exc:
        step = session.get(m.SequenceStep, step_id)
        mb = session.get(m.Mailbox, mb.id)
        step.error = str(exc)[:2000]
        if exc.auth:
            mb.status, mb.last_error = "error", str(exc)[:2000]
        if exc.bounce:
            step.status, step.bounced = FAILED, True
            record_bounce(session, seq, contact, mb, now)
            outcome = "bounced"
        elif exc.retryable and step.attempts < MAX_ATTEMPTS:
            step.status, step.locked_at = SCHEDULED, None
            mb.next_send_at = _now(now) + RETRY_AFTER
            outcome = "retry"
        else:
            step.status = FAILED
            outcome = "failed"
        session.commit()
        return outcome
    except Exception as exc:  # noqa: BLE001  unknown outcome: a person checks
        step = session.get(m.SequenceStep, step_id)
        step.status = FAILED
        step.error = (f"{type(exc).__name__}: {exc}"[:1500] + "; it may or may not have "
                      "gone out: check the mailbox's Sent folder before retrying")
        session.commit()
        return "failed"
    finally:
        if on_mailer_done:
            on_mailer_done(mb, mailer)

    t = datetime.now(UTC) if now is None else now
    step = session.get(m.SequenceStep, step_id)
    mb = session.get(m.Mailbox, mb.id)
    step.status, step.sent_at, step.error = SENT, t, None
    step.message_id, step.thread_id, step.provider_id = (sent.message_id, sent.thread_id,
                                                         sent.provider_id)
    mb.first_sent_at = mb.first_sent_at or t
    if mb.status == "error":
        mb.status, mb.last_error = "connected", None
    seq.status, seq.updated_at = m.SequenceStatus.active, t
    for later in steps_of(session, seq):  # keep the planned spacing after a late send
        if later.step_no > step.step_no and later.status == SCHEDULED:
            spaced = t + timedelta(days=later.send_after_days - step.send_after_days)
            later.due_at = max(later.due_at or spaced, spaced)
    _activity(session, contact, "email_sent", sequence_id=str(seq.id), step_no=step.step_no,
              subject=step.subject, mailbox=mb.address, test=mb.provider == "local" or None)
    _maybe_complete(session, seq, t)
    session.commit()
    return "sent"


# --- bounces -----------------------------------------------------------------------------------

BOUNCE_LIMIT = 0.03  # §12: alert when bounces pass 3%
BOUNCE_WINDOW = 50


def record_bounce(session: Session, seq: m.Sequence, contact: m.Contact, mailbox: m.Mailbox,
                  now: datetime | None = None) -> None:
    """Hard bounce: never email the address again, stop its sequences, and pause the
    mailbox if bounces pass 3% of its recent sends."""
    if contact.email:
        suppress(session, contact.org_id, contact.email, "bounced")
        stop_for_contact_email(session, contact.org_id, contact.email, "bounced", now)
    contact.email_status = "invalid"
    _activity(session, contact, "email_bounced", sequence_id=str(seq.id))
    recent = session.execute(select(m.SequenceStep.bounced).join(
        m.Sequence, m.Sequence.id == m.SequenceStep.sequence_id).where(
        m.Sequence.mailbox_id == mailbox.id, m.SequenceStep.channel == m.StepChannel.email,
        m.SequenceStep.attempts > 0,
        (m.SequenceStep.status == SENT) | m.SequenceStep.bounced.is_(True))
        .order_by(m.SequenceStep.locked_at.desc().nulls_last()).limit(BOUNCE_WINDOW)).all()
    bounced = sum(1 for (b,) in recent if b)
    if recent and bounced >= 2 and bounced / len(recent) > BOUNCE_LIMIT and not mailbox.paused:
        mailbox.paused = True
        mailbox.pause_reason = (f"paused: {bounced} of the last {len(recent)} emails bounced "
                                f"(over {BOUNCE_LIMIT:.0%}). Check the list's addresses, "
                                "then resume")
