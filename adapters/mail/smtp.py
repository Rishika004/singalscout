"""Any mailbox that speaks SMTP (to send) and IMAP (to read replies): Gmail or Google
Workspace with an app password, Zoho, Fastmail, Yahoo, your own server..."""

from __future__ import annotations

import asyncio
import contextlib
import email.utils
import imaplib
import re
import smtplib
import ssl
from datetime import UTC, datetime, timedelta
from typing import Any

from adapters.base import InboundEmail, Mailer, MailError, OutboundEmail, SentEmail
from adapters.mail import mime
from adapters.registry import register

PRESETS = {  # provider -> (smtp host, port, security, imap host, imap port)
    "gmail": ("smtp.gmail.com", 465, "ssl", "imap.gmail.com", 993),
    "zoho": ("smtp.zoho.com", 465, "ssl", "imap.zoho.com", 993),
    "fastmail": ("smtp.fastmail.com", 465, "ssl", "imap.fastmail.com", 993),
    "yahoo": ("smtp.mail.yahoo.com", 465, "ssl", "imap.mail.yahoo.com", 993),
}
MAX_FETCH = 200


@register("mail", "smtp")
class SmtpMailer(Mailer):
    def __init__(self, *, address: str, host: str, port: int = 465, security: str = "ssl",
                 username: str | None = None, password: str | None = None,
                 imap_host: str | None = None, imap_port: int = 993,
                 imap_security: str = "ssl", timeout: float = 20.0) -> None:
        self.address, self.host, self.port, self.security = address, host, port, security
        self.username, self.password = username, password
        self.imap_host, self.imap_port, self.imap_security = imap_host, imap_port, imap_security
        self.timeout = timeout

    # --- SMTP ----------------------------------------------------------------------------

    def _smtp(self) -> smtplib.SMTP:
        try:
            if self.security == "ssl":
                s: smtplib.SMTP = smtplib.SMTP_SSL(self.host, self.port, timeout=self.timeout,
                                                   context=ssl.create_default_context())
            else:
                s = smtplib.SMTP(self.host, self.port, timeout=self.timeout)
                s.ehlo()
                if self.security == "starttls":
                    s.starttls(context=ssl.create_default_context())
                    s.ehlo()
        except (OSError, smtplib.SMTPException) as exc:  # nothing was sent yet
            raise MailError(f"can't reach {self.host}:{self.port} ({exc})",
                            retryable=True) from exc
        if self.username:
            try:
                s.login(self.username, self.password or "")
            except smtplib.SMTPAuthenticationError as exc:
                s.close()
                raise MailError("the mail server rejected the username or password",
                                auth=True) from exc
            except (OSError, smtplib.SMTPException) as exc:
                s.close()
                raise MailError(f"sign-in failed ({exc})", retryable=True) from exc
        return s

    def _check(self) -> str:
        self._smtp().quit()
        if self.imap_host:
            self._imap().logout()
        return self.address

    async def check(self) -> str:
        return await asyncio.to_thread(self._check)

    def _send(self, msg: OutboundEmail) -> SentEmail:
        raw = mime.to_bytes(msg)
        s = self._smtp()
        try:
            s.sendmail(self.address, [msg.to], raw)
        except smtplib.SMTPRecipientsRefused as exc:
            code, text = next(iter(exc.recipients.values()))
            reason = text.decode(errors="replace") if isinstance(text, bytes) else str(text)
            raise MailError(f"{msg.to} was refused ({code} {reason})", bounce=code >= 500,
                            retryable=code < 500) from exc
        except (smtplib.SMTPSenderRefused, smtplib.SMTPDataError) as exc:
            reason = exc.smtp_error.decode(errors="replace") if isinstance(
                exc.smtp_error, bytes) else str(exc.smtp_error)
            # refused before the message was accepted: nothing went out
            raise MailError(f"the server refused the message ({exc.smtp_code} {reason})",
                            retryable=exc.smtp_code < 500) from exc
        except (TimeoutError, smtplib.SMTPServerDisconnected, OSError) as exc:
            raise MailError(f"the connection dropped while sending ({exc}); it may or may "
                            "not have been delivered") from exc
        finally:
            try:
                s.quit()
            except (OSError, smtplib.SMTPException):
                s.close()
        return SentEmail(message_id=msg.message_id)

    async def send(self, message: OutboundEmail) -> SentEmail:
        return await asyncio.to_thread(self._send, message)

    # --- IMAP ----------------------------------------------------------------------------

    def _imap(self) -> imaplib.IMAP4:
        try:
            if self.imap_security == "ssl":
                imap: imaplib.IMAP4 = imaplib.IMAP4_SSL(
                    self.imap_host, self.imap_port, ssl_context=ssl.create_default_context(),
                    timeout=self.timeout)
            else:
                imap = imaplib.IMAP4(self.imap_host, self.imap_port, timeout=self.timeout)
                if self.imap_security == "starttls":
                    imap.starttls(ssl_context=ssl.create_default_context())
        except (OSError, imaplib.IMAP4.error) as exc:
            raise MailError(f"can't reach {self.imap_host}:{self.imap_port} ({exc})",
                            retryable=True) from exc
        try:
            imap.login(self.username or self.address, self.password or "")
        except imaplib.IMAP4.error as exc:
            imap.shutdown()
            raise MailError("the inbox (IMAP) rejected the username or password",
                            auth=True) from exc
        return imap

    def _fetch(self, cursor: dict[str, Any]) -> tuple[list[InboundEmail], dict[str, Any]]:
        if not self.imap_host:
            return [], cursor
        imap = self._imap()
        try:
            typ, _ = imap.select("INBOX", readonly=True)  # never marks anything as read
            validity = (imap.response("UIDVALIDITY")[1] or [b"0"])[0]
            validity = int(validity) if validity else 0
            last = int(cursor.get("last_uid", 0)) if cursor.get("uidvalidity") == validity else 0
            if last:
                typ, data = imap.uid("SEARCH", None, f"UID {last + 1}:*")
            else:  # first read: only recent mail, never the whole mailbox
                since = (datetime.now(UTC) - timedelta(days=2)).strftime("%d-%b-%Y")
                typ, data = imap.uid("SEARCH", None, f"SINCE {since}")
            uids = sorted(int(u) for u in (data[0] or b"").split() if int(u) > last)
            uids = uids[-MAX_FETCH:]
            out: list[InboundEmail] = []
            for uid in uids:
                typ, parts = imap.uid("FETCH", str(uid), "(INTERNALDATE BODY.PEEK[])")
                raw = next((p[1] for p in parts if isinstance(p, tuple)), None)
                if not raw:
                    continue
                head = next((p[0] for p in parts if isinstance(p, tuple)), b"")
                out.append(InboundEmail(provider_id=f"{validity}:{uid}", raw=raw,
                                        received_at=_internaldate(head)))
            new = {"uidvalidity": validity, "last_uid": max([last, *uids])}
            return out, new
        except imaplib.IMAP4.error as exc:
            raise MailError(f"reading the inbox failed ({exc})", retryable=True) from exc
        finally:
            with contextlib.suppress(OSError, imaplib.IMAP4.error):
                imap.logout()

    async def fetch_inbound(self, cursor: dict[str, Any]
                            ) -> tuple[list[InboundEmail], dict[str, Any]]:
        return await asyncio.to_thread(self._fetch, cursor)

    def config(self) -> dict[str, Any]:
        return {"address": self.address, "host": self.host, "port": self.port,
                "security": self.security, "username": self.username,
                "password": self.password, "imap_host": self.imap_host,
                "imap_port": self.imap_port, "imap_security": self.imap_security}


def _internaldate(head: bytes) -> datetime | None:
    m = re.search(rb'INTERNALDATE "([^"]+)"', head or b"")
    if not m:
        return None
    try:
        return email.utils.parsedate_to_datetime(m.group(1).decode())
    except (TypeError, ValueError):
        t = imaplib.Internaldate2tuple(head)
        return datetime(*t[:6], tzinfo=UTC) if t else None
