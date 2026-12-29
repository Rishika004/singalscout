"""Build the exact message every mailer sends: one plain-text MIME message with our own
Message-ID, so retries are recognisable and replies can be matched to the step."""

from __future__ import annotations

import base64
from datetime import UTC, datetime
from email import policy
from email.message import EmailMessage
from email.utils import format_datetime, formataddr

from adapters.base import OutboundEmail

# RFC 5322 allows 998-character lines. Folding at 78 would RFC 2047-encode a long
# List-Unsubscribe URL, and mail apps then can't read it.
POLICY = policy.SMTP.clone(max_line_length=998)


def build(msg: OutboundEmail, *, now: datetime | None = None) -> EmailMessage:
    em = EmailMessage(policy=POLICY)
    em["From"] = formataddr((msg.from_name, msg.from_mailbox)) if msg.from_name \
        else msg.from_mailbox
    em["To"] = formataddr((msg.to_name, msg.to)) if msg.to_name else msg.to
    em["Subject"] = msg.subject
    em["Date"] = format_datetime(now or datetime.now(UTC))
    if msg.message_id:
        em["Message-ID"] = msg.message_id
    if msg.in_reply_to:
        em["In-Reply-To"] = msg.in_reply_to
        em["References"] = " ".join(msg.references or [msg.in_reply_to])
    for k, v in msg.headers.items():
        em[k] = v
    em.set_content(msg.body)
    return em


def to_bytes(msg: OutboundEmail) -> bytes:
    return build(msg).as_bytes(policy=POLICY)


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")
