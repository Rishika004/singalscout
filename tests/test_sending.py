"""M7 without a database: building messages, the adapters, reading and sorting replies."""

from __future__ import annotations

import asyncio
import base64
import json
import smtplib
import uuid
from datetime import UTC, datetime
from email import message_from_bytes, policy

import httpx
import pytest

from adapters.base import MailError, OutboundEmail
from adapters.mail import mime, oauth
from adapters.mail.gmail import GmailMailer
from adapters.mail.graph import GraphMailer
from adapters.mail.local import LocalOutbox
from adapters.mail.smtp import SmtpMailer
from apps.api.models import tables as m
from apps.api.services import mailboxes as mbx
from core import sending as snd
from core.deliverability import check_domain
from core.replies import classify, parse, visible_text

K = m.ReplyKind


def out(**kw) -> OutboundEmail:
    base = dict(to="asha@acme.com", to_name="Asha Rao", subject="HubSpot at Acme",
                body="Hi Asha,\n\nShort note.\n\n--\nUnsubscribe: https://x/u/t\n",
                from_mailbox="riya@scout.io", from_name="Riya", message_id="<s1@scout.io>",
                headers={"List-Unsubscribe": "<https://x/one>",
                         "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"})
    return OutboundEmail(**{**base, **kw})


def run(coro):
    return asyncio.run(coro)


# --- the message itself ----------------------------------------------------------------------

def test_mime_is_plain_text_with_our_ids_and_unsubscribe_headers():
    em = message_from_bytes(mime.to_bytes(out(in_reply_to="<s0@scout.io>",
                                              references=["<s0@scout.io>"])),
                            policy=policy.default)
    assert em["From"] == "Riya <riya@scout.io>" and em["To"] == "Asha Rao <asha@acme.com>"
    assert em["Message-ID"] == "<s1@scout.io>" and em["In-Reply-To"] == "<s0@scout.io>"
    assert em["References"] == "<s0@scout.io>"
    assert em["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert em.get_content_type() == "text/plain"
    long_url = "<https://app.example.com/backend/webhooks/unsubscribe/" + "a" * 60 + ">"
    raw = mime.to_bytes(out(headers={"List-Unsubscribe": f"{long_url}, <mailto:r@scout.io>"}))
    assert f"List-Unsubscribe: {long_url}, <mailto:r@scout.io>".encode() in raw
    assert "Unsubscribe: https://x/u/t" in em.get_content()


def test_unsubscribe_token_round_trip_and_tampering():
    cid = uuid.uuid4()
    tok = snd.unsubscribe_token(cid)
    assert snd.read_unsubscribe_token(tok) == cid
    assert snd.read_unsubscribe_token(tok[:-2] + "xx") is None
    assert snd.read_unsubscribe_token(uuid.uuid4().hex + tok[32:]) is None
    assert snd.read_unsubscribe_token("garbage") is None


def test_footer_names_sender_address_and_link():
    settings = m.OutreachSettings(sender_name="Riya Sen", sender_company="Scout",
                                  postal_address="12 MG Road,\n Bengaluru 560001")
    mb = m.Mailbox(address="riya@scout.io", display_name="")
    text = snd.footer(settings, mb, "https://app/u/t")
    assert text.splitlines() == ["--", "Riya Sen, Scout", "12 MG Road, Bengaluru 560001",
                                 "Unsubscribe: https://app/u/t"]


# --- limits ----------------------------------------------------------------------------------

def box(**kw) -> m.Mailbox:
    base = dict(provider="smtp", address="riya@scout.io", daily_cap=40, warmup=True,
                window_start=9, window_end=17, timezone="Asia/Kolkata", weekdays_only=True,
                first_sent_at=None, status="connected", paused=False)
    return m.Mailbox(**{**base, **kw})


def test_warmup_ramps_from_ten_a_day_to_the_cap():
    t = datetime(2027, 1, 4, 6, tzinfo=UTC)
    assert snd.allowed_today(box(), t) == 10
    assert snd.allowed_today(box(first_sent_at=datetime(2027, 1, 1, tzinfo=UTC)), t) == 25
    assert snd.allowed_today(box(first_sent_at=datetime(2026, 12, 1, tzinfo=UTC)), t) == 40
    assert snd.allowed_today(box(warmup=False), t) == 40
    assert snd.allowed_today(box(provider="local"), t) == 40


def test_window_uses_the_mailbox_time_zone_and_skips_weekends():
    mb = box()  # 9:00-17:00 in India (UTC+5:30)
    assert snd.in_window(mb, datetime(2027, 1, 4, 4, 0, tzinfo=UTC))  # Mon 9:30 IST
    assert not snd.in_window(mb, datetime(2027, 1, 4, 12, 0, tzinfo=UTC))  # Mon 17:30 IST
    assert not snd.in_window(mb, datetime(2027, 1, 9, 5, 0, tzinfo=UTC))  # Saturday
    nxt = snd.next_window(mb, datetime(2027, 1, 8, 12, 0, tzinfo=UTC))  # Fri evening
    assert nxt.astimezone(snd.tz(mb)).strftime("%a %H:%M") == "Mon 09:00"


def test_real_mailboxes_need_an_address_name_and_public_url():
    settings = m.OutreachSettings(sender_name="", postal_address="")
    why = snd.blockers(box(), settings)
    assert any("postal address" in w for w in why) and any("name" in w for w in why)
    assert any("PUBLIC_URL" in w for w in why)
    assert snd.blockers(box(provider="local"), settings) == []
    assert snd.blockers(None, settings) == ["connect a mailbox in Integrations"]
    assert "paused" in snd.blockers(box(provider="local", paused=True), settings)[0]


# --- reading replies -------------------------------------------------------------------------

def raw_reply(body: str, *, subject="Re: HubSpot at Acme", headers="", sender="asha@acme.com"):
    return (f"From: Asha Rao <{sender}>\r\nTo: riya@scout.io\r\nSubject: {subject}\r\n"
            f"Message-ID: <r1@acme.com>\r\nIn-Reply-To: <s1@scout.io>\r\n"
            f"References: <s0@scout.io> <s1@scout.io>\r\nDate: Mon, 04 Jan 2027 10:00:00 +0000"
            f"\r\n{headers}Content-Type: text/plain; charset=utf-8\r\n\r\n{body}").encode()


def test_parse_keeps_only_what_they_wrote():
    p = parse(raw_reply("Sounds good, Thursday works.\r\n\r\nOn Mon, Jan 4, 2027 Riya "
                        "<riya@scout.io> wrote:\r\n> Hi Asha,\r\n> Short note.\r\n"))
    assert p.text == "Sounds good, Thursday works."
    assert p.refs == ["<s1@scout.io>", "<s0@scout.io>", "<s1@scout.io>"]
    assert p.from_email == "asha@acme.com" and p.message_id == "<r1@acme.com>"
    assert visible_text("Thanks\n-- \nAsha Rao\nHead of Growth") == "Thanks"


@pytest.mark.parametrize(("body", "kind"), [
    ("Sounds good. Can you send me more?", K.interested),
    ("Happy to talk to you next week, what times work?", K.interested),
    ("Yes, let's set up a call.", K.interested),
    ("Not right now, maybe next quarter.", K.not_now),
    ("Not interested right now, try me in a few months.", K.not_now),
    ("Not interested, thanks.", K.not_interested),
    ("We already use something for this.", K.not_interested),
    ("I'm not the right person; try priya@acme.com.", K.referral),
    ("I'll pass this along to priya@acme.com who owns this.", K.referral),
    ("Please remove me from your list.", K.unsubscribe),
    ("Stop emailing me.", K.unsubscribe),
    ("I'm out of the office until Jan 10 with limited access to email.", K.ooo),
    ("Who is this?", K.other),
])
def test_classify(body, kind):
    got, ref = classify(parse(raw_reply(body)), sender_address="riya@scout.io")
    assert got == kind
    if kind == K.referral:
        assert ref == "priya@acme.com"


def test_auto_replies_are_out_of_office():
    p = parse(raw_reply("Thanks for your message.", subject="Automatic reply: HubSpot",
                        headers="Auto-Submitted: auto-replied\r\n"))
    assert classify(p)[0] == K.ooo


DSN = """From: Mail Delivery Subsystem <mailer-daemon@googlemail.com>\r
To: riya@scout.io\r
Subject: Delivery Status Notification (Failure)\r
MIME-Version: 1.0\r
Content-Type: multipart/report; report-type=delivery-status; boundary="b1"\r
\r
--b1\r
Content-Type: text/plain\r
\r
Address not found.\r
--b1\r
Content-Type: message/delivery-status\r
\r
Reporting-MTA: dns; googlemail.com\r
\r
Final-Recipient: rfc822; asha@acme.com\r
Action: {action}\r
Status: {status}\r
\r
--b1\r
Content-Type: text/rfc822-headers\r
\r
Message-ID: <s1@scout.io>\r
Subject: HubSpot at Acme\r
\r
--b1--\r
"""


def test_delivery_reports_name_the_bounced_address_and_our_message():
    p = parse(DSN.format(action="failed", status="5.1.1").encode())
    assert p.dsn and p.hard_bounce and p.bounced_to == "asha@acme.com"
    assert p.refs[0] == "<s1@scout.io>"
    assert classify(p)[0] == K.bounce
    delayed = parse(DSN.format(action="delayed", status="4.4.7").encode())
    assert delayed.dsn and not delayed.hard_bounce


# --- deliverability --------------------------------------------------------------------------

def test_dns_checks():
    records = {("scout.io", "TXT"): ["v=spf1 include:_spf.google.com ~all"],
               ("_dmarc.scout.io", "TXT"): ["v=DMARC1; p=quarantine"],
               ("google._domainkey.scout.io", "TXT"): ["v=DKIM1; k=rsa; p=MIIB"]}

    async def resolve(name, rtype):
        return records.get((name, rtype), [])

    ok = run(check_domain("riya@scout.io", "gmail", resolve))
    assert ok["spf"]["ok"] and ok["dkim"]["ok"]
    assert ok["dmarc"]["text"] == "DMARC policy: quarantine"
    bad = run(check_domain("riya@bare.io", "smtp", resolve))
    assert bad["spf"]["ok"] is False and bad["dmarc"]["ok"] is False and bad["dkim"]["ok"] is None
    wrong = run(check_domain("riya@scout.io", "outlook", resolve))
    assert wrong["spf"]["ok"] is None
    assert run(check_domain("me@gmail.com", "smtp", resolve))["free_mail"]
    assert "skipped" in run(check_domain("me@x.test", "local", resolve))


# --- adapters --------------------------------------------------------------------------------

class FakeSMTP:
    instances: list = []
    refuse: tuple | None = None
    bad_login = False

    def __init__(self, host, port, timeout=None, context=None):
        self.sent, self.logged_in = [], None
        FakeSMTP.instances.append(self)

    def login(self, user, password):
        if FakeSMTP.bad_login:
            raise smtplib.SMTPAuthenticationError(535, b"bad credentials")
        self.logged_in = user

    def sendmail(self, from_addr, to_addrs, raw):
        if FakeSMTP.refuse:
            raise smtplib.SMTPRecipientsRefused({to_addrs[0]: FakeSMTP.refuse})
        self.sent.append((from_addr, to_addrs, raw))

    def quit(self):
        pass

    def close(self):
        pass


@pytest.fixture
def fake_smtp(monkeypatch):
    FakeSMTP.instances, FakeSMTP.refuse, FakeSMTP.bad_login = [], None, False
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTP)
    return FakeSMTP


def smtp() -> SmtpMailer:
    return SmtpMailer(address="riya@scout.io", host="smtp.x", username="riya@scout.io",
                      password="pw")


def test_smtp_sends_our_message(fake_smtp):
    sent = run(smtp().send(out()))
    assert sent.message_id == "<s1@scout.io>"
    s = fake_smtp.instances[0]
    assert s.logged_in == "riya@scout.io" and s.sent[0][1] == ["asha@acme.com"]


def test_smtp_errors_say_whether_anything_went_out(fake_smtp):
    fake_smtp.refuse = (550, b"5.1.1 no such user")
    with pytest.raises(MailError) as e:
        run(smtp().send(out()))
    assert e.value.bounce and not e.value.retryable
    fake_smtp.refuse = (451, b"try later")
    with pytest.raises(MailError) as e:
        run(smtp().send(out()))
    assert e.value.retryable and not e.value.bounce
    fake_smtp.refuse, fake_smtp.bad_login = None, True
    with pytest.raises(MailError) as e:
        run(smtp().send(out()))
    assert e.value.auth


def mock(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def oauth_kw(client):
    return dict(address="riya@scout.io", refresh_token="r1", client_id="cid",
                client_secret="sec", client=client)


def test_gmail_send_refreshes_token_and_reads_back_the_message_id():
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append((req.method, req.url.path))
        if req.url.host == "oauth2.googleapis.com":
            assert b"grant_type=refresh_token" in req.content
            return httpx.Response(200, json={"access_token": "a1", "expires_in": 3600})
        assert req.headers["authorization"] == "Bearer a1"
        if req.url.path.endswith("/messages/send"):
            body = json.loads(req.content)
            raw = base64.urlsafe_b64decode(body["raw"] + "==")
            assert b"Message-ID: <s1@scout.io>" in raw and body["threadId"] == "t9"
            return httpx.Response(200, json={"id": "g1", "threadId": "t9"})
        return httpx.Response(200, json={"payload": {"headers": [
            {"name": "Message-Id", "value": "<CAgmail@mail.gmail.com>"}]}})

    sent = run(GmailMailer(**oauth_kw(mock(handler))).send(out(thread_id="t9")))
    assert (sent.message_id, sent.provider_id, sent.thread_id) == (
        "<CAgmail@mail.gmail.com>", "g1", "t9")
    assert calls[0] == ("POST", "/token")


def test_gmail_inbox_and_expired_access():
    raw = raw_reply("Sounds good")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "a1"})
        if req.url.path.endswith("/messages"):
            assert "in:inbox after:" in req.url.params["q"]
            return httpx.Response(200, json={"messages": [{"id": "m2"}, {"id": "m1"}]})
        return httpx.Response(200, json={"raw": mime.b64url(raw), "internalDate": "1798970400000"})

    items, cursor = run(GmailMailer(**oauth_kw(mock(handler))).fetch_inbound({"after": 1}))
    assert [i.provider_id for i in items] == ["m1", "m2"] and items[0].raw == raw
    assert cursor["seen"] == ["m1", "m2"]
    again, _ = run(GmailMailer(**oauth_kw(mock(handler))).fetch_inbound(cursor))
    assert again == []

    def denied(req):
        if req.url.host == "oauth2.googleapis.com":
            return httpx.Response(400, json={"error": "invalid_grant",
                                             "error_description": "Token has been revoked."})
        return httpx.Response(200)

    with pytest.raises(MailError) as e:
        run(GmailMailer(**oauth_kw(mock(denied))).check())
    assert e.value.auth and "revoked" in str(e.value)


def test_graph_sends_our_mime_and_keeps_a_rotated_refresh_token():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "login.microsoftonline.com":
            return httpx.Response(200, json={"access_token": "a1", "refresh_token": "r2"})
        assert req.url.path == "/v1.0/me/sendMail"
        assert req.headers["content-type"] == "text/plain"
        assert b"In-Reply-To: <s0@scout.io>" in base64.b64decode(req.content)
        return httpx.Response(202)

    g = GraphMailer(**oauth_kw(mock(handler)))
    sent = run(g.send(out(in_reply_to="<s0@scout.io>")))
    assert sent.message_id == "<s1@scout.io>"
    assert g.config_changed and g.config()["refresh_token"] == "r2"


def test_test_outbox_reads_mailpit():
    raw = raw_reply("Sounds good")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/v1/search":
            assert req.url.params["query"] == 'to:"riya@scout.test"'
            return httpx.Response(200, json={"messages": [{"ID": "b"}, {"ID": "a"}]})
        return httpx.Response(200, content=raw)

    box_ = LocalOutbox(address="riya@scout.test", smtp_host="x", smtp_port=1025,
                       api_url="http://mp:8025", client=mock(handler))
    items, cursor = run(box_.fetch_inbound({"seen": ["a"]}))
    assert [i.provider_id for i in items] == ["b"] and cursor["seen"] == ["a", "b"]


def test_oauth_links_and_state():
    url = oauth.authorize_url(oauth.google(), "cid", "http://localhost:3000/cb", "st")
    assert "access_type=offline" in url and "gmail.send" in url and "state=st" in url
    org = uuid.uuid4()
    state = mbx.make_state(org, "gmail", "Asia/Kolkata")
    assert mbx.read_state(state)["o"] == str(org)
    assert mbx.read_state(state[:-3] + "abc") is None

