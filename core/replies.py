"""Stage 9: read replies, sort them into kinds, act on them (§6).

A message is matched to a sequence by its In-Reply-To/References headers (our own
Message-IDs), by the bounced message inside a delivery report, or by the sender being a
contact we emailed from this mailbox. Mail that matches nothing is ignored, not stored.
Any reply stops the sequence except an out-of-office; unsubscribes and bounces also
suppress the address for good.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email import message_from_bytes, policy
from email.message import EmailMessage, Message
from email.utils import getaddresses, parseaddr, parsedate_to_datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from adapters.base import InboundEmail, Mailer, MailError
from apps.api.models import tables as m
from core.sending import (
    LIVE,
    SENT,
    _activity,
    record_bounce,
    stop_for_contact_email,
    stop_sequence,
    suppress,
)

BODY_MAX = 8000
EMAIL = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")


@dataclass
class Parsed:
    from_email: str
    from_name: str | None
    subject: str
    message_id: str | None
    refs: list[str]  # In-Reply-To + References
    text: str  # what they wrote, quotes and signature removed
    received_at: datetime | None
    auto_reply: bool = False
    dsn: bool = False
    bounced_to: str | None = None
    hard_bounce: bool = True
    cc: list[str] = field(default_factory=list)


# --- parsing -----------------------------------------------------------------------------

def _ids(value: str | None) -> list[str]:
    return re.findall(r"<[^<>\s]+>", value or "")


def _text_of(msg: Message) -> str:
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain" and not part.get_filename() \
                    and part.get_content_disposition() != "attachment":
                return _payload(part)
        for part in msg.walk():
            if part.get_content_type() == "text/html":
                return _strip_html(_payload(part))
        return ""
    if msg.get_content_type() == "text/html":
        return _strip_html(_payload(msg))
    return _payload(msg)


def _payload(part: Message) -> str:
    try:
        return part.get_content() if isinstance(part, EmailMessage) else str(part.get_payload())
    except (LookupError, ValueError):
        raw = part.get_payload(decode=True) or b""
        return raw.decode("utf-8", errors="replace")


def _strip_html(html: str) -> str:
    html = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
    html = re.sub(r"(?i)<br\s*/?>|</p>|</div>", "\n", html)
    return re.sub(r"<[^>]+>", " ", html)


QUOTE_START = re.compile(
    r"^(On .{4,200} wrote:|-{2,} ?Original Message ?-{2,}|_{5,}|From: .+|Sent from my \w+"
    r"|Get Outlook for \w+)\s*$", re.I)


def visible_text(text: str) -> str:
    """Their words only: drop the quoted thread, our footer and their signature."""
    out: list[str] = []
    for line in text.replace("\r\n", "\n").split("\n"):
        s = line.strip()
        if QUOTE_START.match(s) or s in ("--", "-- "):
            break
        if s.startswith(">"):
            continue
        out.append(line.rstrip())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def parse(raw: bytes) -> Parsed:
    msg = message_from_bytes(raw, policy=policy.default)
    name, addr = parseaddr(str(msg.get("From", "")))
    refs = _ids(msg.get("In-Reply-To")) + _ids(msg.get("References"))
    try:
        received = parsedate_to_datetime(str(msg["Date"])) if msg["Date"] else None
    except (TypeError, ValueError):
        received = None
    subject = str(msg.get("Subject", "") or "")
    auto = (str(msg.get("Auto-Submitted", "no")).lower() not in ("", "no")
            or bool(msg.get("X-Autoreply")) or bool(msg.get("X-Autorespond"))
            or str(msg.get("Precedence", "")).lower() in ("auto_reply", "bulk", "junk"))
    p = Parsed(from_email=addr.lower(), from_name=name or None, subject=subject,
               message_id=(_ids(msg.get("Message-ID")) or [None])[0], refs=refs,
               text=visible_text(_text_of(msg))[:BODY_MAX], received_at=received,
               auto_reply=auto,
               cc=[a.lower() for _, a in getaddresses(msg.get_all("Cc", [])) if a])
    _read_dsn(msg, p)
    return p


def _read_dsn(msg: Message, p: Parsed) -> None:
    """Delivery reports (RFC 3464): who bounced, and which of our messages it was."""
    ctype = msg.get_content_type()
    sender = p.from_email.split("@")[0]
    is_report = ctype == "multipart/report" and \
        str(msg.get_param("report-type", "")).lower() == "delivery-status"
    if not is_report and sender not in ("mailer-daemon", "postmaster"):
        return
    p.dsn = True
    for part in msg.walk():
        t = part.get_content_type()
        if t == "message/delivery-status":
            body = part.as_string() if not part.is_multipart() else "\n".join(
                str(x) for x in part.get_payload())
            rcpt = re.search(r"(?im)^(?:Final|Original)-Recipient:\s*(?:rfc822;)?\s*(\S+)",
                             body)
            if rcpt:
                p.bounced_to = rcpt.group(1).strip("<>").lower()
            action = re.search(r"(?im)^Action:\s*(\w+)", body)
            status = re.search(r"(?im)^Status:\s*(\d)", body)
            if (action and action.group(1).lower() == "delayed") or \
                    (status and status.group(1) == "4"):
                p.hard_bounce = False
        elif t in ("message/rfc822", "text/rfc822-headers"):
            inner = part.get_payload()
            text = inner[0].as_string() if isinstance(inner, list) and inner else str(inner)
            mid = re.search(r"(?im)^Message-ID:\s*(<[^>]+>)", text)
            if mid:
                p.refs.insert(0, mid.group(1))
    if not p.bounced_to:  # plain-text bounce from an old server
        found = [e.lower() for e in EMAIL.findall(p.text)
                 if not e.lower().startswith(("mailer-daemon", "postmaster"))]
        p.bounced_to = found[0] if found else None


# --- classifying --------------------------------------------------------------------------

def _any(text: str, *patterns: str) -> bool:
    return any(re.search(p, text, re.I) for p in patterns)


OOO = (r"\bout of (the )?office\b", r"\bautomatic reply\b", r"\bauto[- ]?reply\b",
       r"\bon (annual |parental |maternity |paternity |sick )?leave\b",
       r"\b(away|travell?ing|on vacation|on holiday)\b.{0,40}\b(until|till|through|back)\b",
       r"\blimited access to (my )?e-?mail\b", r"\bi('m| am) (currently )?(away|out)\b",
       r"\breturn(ing)? (on|to the office)\b")
UNSUB = (r"\bunsubscribe\b", r"\bremove me\b", r"\btake me off\b", r"\bopt(ed)? out\b",
         r"\bstop (e-?mailing|contacting|sending)\b",
         r"\b(do not|don'?t) (e-?mail|contact|message|write to) me\b",
         r"\bremove (my|this) (e-?mail|address)\b", r"\bno more (e-?mails|messages)\b")
NOT_INTERESTED = (r"\bnot interested\b", r"\bno,? thanks?\b", r"\bno thank you\b",
                  r"\bwe('re| are) (all )?(set|good)\b", r"\bnot (a )?(good )?fit\b",
                  r"\bnot (something|a need)\b", r"\bwe (already )?(use|have|work with)\b",
                  r"\b(i'?ll|we'?ll|going to) pass\b(?! (this|it|your|along|on))",
                  r"\bnot for us\b")
REFERRAL = (r"\b(right|best|better) (person|contact|team)\b",
            r"\b(cc'?ing|cc'?d|looping in|copying in?)\b", r"\bhandles? (this|that|these)\b",
            r"\bin charge of\b", r"\bis responsible for\b", r"\bowns? (this|that)\b",
            r"\b(forward|pass)(ed|ing)? (this|your note|it|your email)( along| on)? to\b",
            r"\b(you should|please|better to) (reach out|talk|speak|write) to\b")
REFERRAL_WITH_ADDRESS = (r"\b(reach out|talk|speak|contact|write|email|e-mail|ask) "
                         r"(to |with )?\S+@", r"\bcc\b", r"\bcopied\b")
NOT_NOW = (r"\bnot (right )?now\b", r"\bnot (a |the )?(right |good )?time\b",
           r"\b(bad|wrong) timing\b", r"\bnot a priority\b", r"\bmaybe (later|next)\b",
           r"\bcircle back\b", r"\b(next|another) (quarter|year|month)\b",
           r"\bin (a few|a couple of|\d+) (weeks|months)\b",
           r"\b(follow|check) (up|back) (in|later|next)\b", r"\bno budget\b",
           r"\bbudget\b.{0,30}\b(next|later|frozen)\b", r"\breach out (again )?(in|later)\b")
INTERESTED = (r"\binterested\b", r"\bsounds (good|great|interesting)\b",
              r"\blet'?s (talk|chat|connect|set up|find|book)\b",
              r"\bhappy to (talk|chat|connect|hop on|take a look)\b",
              r"\b(tell|send|share) (me )?more\b", r"\bset up (a )?(call|time|meeting)\b",
              r"\bwhen are you (free|available)\b", r"\b(my|our) calendar\b",
              r"\b(book|grab|schedule) (a )?(time|call|slot)\b", r"\bworks for me\b",
              r"\bi'?d (like|love) to\b", r"\bkeen\b", r"^\s*(yes|sure|ok(ay)?)\b")


def classify(p: Parsed, *, sender_address: str = "") -> tuple[m.ReplyKind, str | None]:
    """Rules, in order: bounce, out-of-office, unsubscribe, not interested, referral,
    not now, interested; anything else a person wrote is "other". Free and predictable;
    you can relabel any reply."""
    text = f"{p.subject}\n{p.text}"
    if p.dsn:
        return m.ReplyKind.bounce, None
    if p.auto_reply and not _any(p.text, *UNSUB):
        return m.ReplyKind.ooo, None
    if _any(p.subject, r"\b(out of (the )?office|automatic reply|auto[- ]?reply|ooo)\b") \
            or _any(p.text, *OOO):
        return m.ReplyKind.ooo, None
    if _any(text, *UNSUB):
        return m.ReplyKind.unsubscribe, None
    later = (r"\bnot interested (right )?now\b", r"\bnot .{0,20}at (the|this) (moment|time)\b")
    if _any(p.text, *later):
        return m.ReplyKind.not_now, None
    if _any(p.text, *NOT_INTERESTED):
        return m.ReplyKind.not_interested, None
    others = [e.lower() for e in EMAIL.findall(p.text) + p.cc
              if e.lower() not in (p.from_email, sender_address.lower())]
    if _any(p.text, *REFERRAL) or (others and _any(p.text, *REFERRAL_WITH_ADDRESS)):
        return m.ReplyKind.referral, others[0] if others else None
    if _any(p.text, *NOT_NOW):
        return m.ReplyKind.not_now, None
    if _any(p.text, *INTERESTED):
        return m.ReplyKind.interested, None
    return m.ReplyKind.other, None


# --- matching and acting ------------------------------------------------------------------------

def _match(session: Session, mailbox: m.Mailbox, p: Parsed
           ) -> tuple[m.Sequence | None, m.SequenceStep | None, m.Contact | None]:
    if p.refs:
        step = session.scalars(select(m.SequenceStep).join(
            m.Sequence, m.Sequence.id == m.SequenceStep.sequence_id).where(
            m.Sequence.mailbox_id == mailbox.id, m.SequenceStep.message_id.in_(p.refs))
            .order_by(m.SequenceStep.step_no.desc())).first()
        if step:
            seq = session.get(m.Sequence, step.sequence_id)
            return seq, step, session.get(m.Contact, seq.contact_id)
    who = p.bounced_to if p.dsn else p.from_email
    if not who:
        return None, None, None
    seq = session.scalars(select(m.Sequence).join(
        m.Contact, m.Contact.id == m.Sequence.contact_id).where(
        m.Sequence.mailbox_id == mailbox.id, m.Sequence.started_at.is_not(None),
        func.lower(m.Contact.email) == who).order_by(m.Sequence.started_at.desc())).first()
    if seq is None:
        return None, None, None
    step = session.scalars(select(m.SequenceStep).where(
        m.SequenceStep.sequence_id == seq.id, m.SequenceStep.status == SENT)
        .order_by(m.SequenceStep.step_no.desc())).first()
    if step is None:  # nothing was sent yet: this isn't a reply to us
        return None, None, None
    return seq, step, session.get(m.Contact, seq.contact_id)


def unsubscribe_contact(session: Session, contact: m.Contact, *, source: str,
                        now: datetime | None = None) -> bool:
    """Never email this address again; stop everything going to it. Returns False if it
    was already suppressed."""
    if not contact.email:
        return False
    added = suppress(session, contact.org_id, contact.email, "unsubscribed")
    stopped = stop_for_contact_email(session, contact.org_id, contact.email, "unsubscribed",
                                     now)
    _activity(session, contact, "unsubscribed", source=source, stopped=stopped or None)
    session.add(m.AuditLog(org_id=contact.org_id, action="contact.unsubscribe",
                           target=f"contact:{contact.id}", payload_json={"source": source}))
    return added


def apply_kind(session: Session, reply: m.Reply, now: datetime | None = None) -> None:
    """What a reply of this kind does to the sequence and the address."""
    seq = session.get(m.Sequence, reply.sequence_id) if reply.sequence_id else None
    contact = session.get(m.Contact, reply.contact_id) if reply.contact_id else None
    kind = m.ReplyKind(reply.kind)
    if contact is None:
        return
    if kind == m.ReplyKind.bounce:
        mb = session.get(m.Mailbox, reply.mailbox_id)
        step = session.get(m.SequenceStep, reply.step_id) if reply.step_id else None
        if step:
            step.bounced = True
        if seq:
            record_bounce(session, seq, contact, mb, now)
    elif kind == m.ReplyKind.unsubscribe:
        unsubscribe_contact(session, contact, source="reply", now=now)
    elif kind != m.ReplyKind.ooo and seq is not None:
        stop_sequence(session, seq, "replied", now)


def process(session: Session, mailbox: m.Mailbox, item: InboundEmail,
            now: datetime | None = None) -> m.Reply | None:
    if session.scalar(select(m.Reply.id).where(m.Reply.mailbox_id == mailbox.id,
                                               m.Reply.provider_id == item.provider_id)):
        return None
    p = parse(item.raw)
    if p.from_email == mailbox.address.lower():
        return None  # our own message (a copy in the inbox)
    if p.dsn and not p.hard_bounce:
        return None  # "delayed": the server is still trying
    seq, step, contact = _match(session, mailbox, p)
    if seq is None or contact is None:
        return None
    kind, referral = classify(p, sender_address=mailbox.address)
    reply = m.Reply(
        org_id=mailbox.org_id, mailbox_id=mailbox.id, sequence_id=seq.id,
        step_id=step.id if step else None, contact_id=contact.id,
        provider_id=item.provider_id, message_id=p.message_id,
        from_email=p.from_email or (p.bounced_to or ""), from_name=p.from_name,
        subject=p.subject[:1000], body=p.text,
        received_at=item.received_at or p.received_at or now or datetime.now(UTC),
        kind=kind, referral_email=referral, handled=kind in (m.ReplyKind.ooo,
                                                             m.ReplyKind.bounce))
    session.add(reply)
    session.flush()
    apply_kind(session, reply, now)
    _activity(session, contact, "email_reply", sequence_id=str(seq.id),
              reply_id=str(reply.id), kind=kind.value, subject=p.subject[:200],
              test=mailbox.provider == "local" or None)
    return reply


@dataclass
class PollResult:
    fetched: int = 0
    replies: list[uuid.UUID] = field(default_factory=list)
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"fetched": self.fetched, "replies": [str(r) for r in self.replies],
                "error": self.error}


async def _fetch(mailer: Mailer, cursor: dict[str, Any]
                 ) -> tuple[list[InboundEmail], dict[str, Any]]:
    try:
        return await mailer.fetch_inbound(cursor)
    finally:
        await mailer.aclose()


def poll(session: Session, mailbox: m.Mailbox, *, mailer_for: Callable[[m.Mailbox], Mailer],
         on_mailer_done: Callable[[m.Mailbox, Mailer], None] | None = None,
         now: datetime | None = None) -> PollResult:
    res = PollResult()
    mailer = mailer_for(mailbox)
    try:
        items, cursor = asyncio.run(_fetch(mailer, dict(mailbox.inbox_cursor or {})))
    except MailError as exc:
        res.error = str(exc)
        if exc.auth:
            mailbox.status, mailbox.last_error = "error", str(exc)[:2000]
        mailbox.last_polled_at = now or datetime.now(UTC)
        session.commit()
        return res
    finally:
        if on_mailer_done:
            on_mailer_done(mailbox, mailer)
    res.fetched = len(items)
    for item in items:
        reply = process(session, mailbox, item, now)
        if reply is not None:
            res.replies.append(reply.id)
    mailbox.inbox_cursor = cursor
    mailbox.last_polled_at = now or datetime.now(UTC)
    session.commit()
    return res


def live_sequences_waiting_on(session: Session, mailbox: m.Mailbox) -> int:
    return session.scalar(select(func.count()).select_from(m.Sequence).where(
        m.Sequence.mailbox_id == mailbox.id, m.Sequence.status.in_(LIVE))) or 0
