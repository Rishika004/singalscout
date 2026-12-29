"""M7 on Postgres: approve -> schedule -> send -> replies, with a fake mailbox."""

from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email import message_from_bytes, policy

import pytest
from sqlalchemy import select

from adapters.base import InboundEmail, Mailer, MailError, OutboundEmail, SentEmail
from adapters.mail import mime
from apps.api.models import tables as m
from apps.api.routers.sending import _new_mailbox
from apps.api.services import mailboxes as mbx
from core import sending as snd
from core.outreach import draft_sequence
from core.replies import poll
from tests.conftest import requires_db
from tests.test_outreach_flow import setup_account
from tests.test_sending import DSN, raw_reply

pytestmark = [pytest.mark.integration, requires_db]

T0 = datetime(2027, 1, 4, 10, 0, tzinfo=UTC)  # a Monday


@dataclass
class Box:
    sent: list[OutboundEmail] = field(default_factory=list)
    inbox: list[InboundEmail] = field(default_factory=list)
    fail: MailError | Exception | None = None
    check_error: MailError | None = None


class FakeMailer(Mailer):
    name = "fake"

    def __init__(self, box: Box) -> None:
        self.box = box

    async def check(self) -> str:
        if self.box.check_error:
            raise self.box.check_error
        return "ok"

    async def send(self, message: OutboundEmail) -> SentEmail:
        if self.box.fail:
            raise self.box.fail
        self.box.sent.append(message)
        return SentEmail(message_id=message.message_id, thread_id="thread-1")

    async def fetch_inbound(self, cursor):
        n = cursor.get("n", 0)
        return self.box.inbox[n:], {"n": len(self.box.inbox)}


@pytest.fixture
def box(monkeypatch) -> Box:
    b = Box()
    monkeypatch.setattr(mbx, "build_mailer", lambda provider, cfg, address: FakeMailer(b))
    return b


def setup(db, *, provider="local", postal="12 MG Road, Bengaluru"):
    org, company, contact, _ = setup_account(db)
    seq = draft_sequence(db, contact)
    settings = db.get(m.OutreachSettings, org.id)
    settings.sender_name, settings.sender_company = "Riya Sen", "Scout"
    settings.postal_address = postal
    mb = _new_mailbox(db, org, provider=provider, address="riya@scout.test",
                      display_name="Riya Sen", timezone="UTC", config={})
    db.commit()
    return org, contact, seq, mb


def approve(db, seq, now=T0):
    seq.status = m.SequenceStatus.approved
    snd.schedule_sequence(db, seq, now)
    db.commit()


def steps(db, seq):
    return {s.step_no: s for s in snd.steps_of(db, seq)}


def tick(db, now):
    queued = []
    res = snd.tick(db, enqueue=queued.append, now=now, rng=random.Random(1))
    return res, queued


def send(db, step_id, now):
    return snd.send_step(db, step_id, mailer_for=mbx.mailer_for, now=now)


def deliver_all(db, now):
    """Run ticks until nothing more is queued at this moment."""
    out = []
    for _ in range(10):
        _, queued = tick(db, now)
        if not queued:
            break
        out += [send(db, q, now) for q in queued]
        now += timedelta(minutes=1)
    return out


# --- scheduling and sending ------------------------------------------------------------------

def test_approval_schedules_every_step_from_one_mailbox(db, box):
    org, contact, seq, mb = setup(db)
    approve(db, seq)
    s = steps(db, seq)
    assert {n: (st.status, st.due_at - T0) for n, st in s.items()} == {
        1: ("scheduled", timedelta(0)), 2: ("scheduled", timedelta(days=1)),
        3: ("scheduled", timedelta(days=3)), 4: ("scheduled", timedelta(days=5)),
        5: ("scheduled", timedelta(days=7))}
    assert seq.mailbox_id == mb.id and seq.started_at == T0


def test_first_email_goes_out_with_footer_unsubscribe_and_our_message_id(db, box):
    org, contact, seq, mb = setup(db)
    approve(db, seq)
    assert deliver_all(db, T0) == ["sent"]
    msg = box.sent[0]
    s1 = steps(db, seq)[1]
    assert msg.to == "asha@acme.com" and msg.from_mailbox == "riya@scout.test"
    assert msg.message_id == f"<{s1.id.hex}@scout.test>" == s1.message_id
    assert msg.body.startswith(s1.body.rstrip())
    tail = msg.body.rstrip().splitlines()[-4:]
    assert tail[:3] == ["--", "Riya Sen, Scout", "12 MG Road, Bengaluru"]
    assert tail[3].startswith("Unsubscribe: http://localhost:3000/u/")
    assert msg.headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert "/backend/webhooks/unsubscribe/" in msg.headers["List-Unsubscribe"]
    db.refresh(seq)
    assert seq.status == m.SequenceStatus.active and s1.status == "sent"
    acts = db.scalars(select(m.Activity.type).where(m.Activity.contact_id == contact.id)).all()
    assert "email_sent" in acts


def test_the_whole_sequence_in_order_threaded_and_spaced(db, box):
    org, contact, seq, mb = setup(db)
    approve(db, seq)
    deliver_all(db, T0)
    assert len(box.sent) == 1
    res, _ = tick(db, T0 + timedelta(days=1, minutes=5))
    assert res.linkedin_due == 1 and steps(db, seq)[2].status == "due"
    deliver_all(db, T0 + timedelta(days=3, minutes=5))
    deliver_all(db, T0 + timedelta(days=7, minutes=5))
    assert [mm.subject for mm in box.sent] == [steps(db, seq)[n].subject for n in (1, 3, 5)]
    first = box.sent[0].message_id
    assert box.sent[1].in_reply_to == first and box.sent[1].references == [first]
    assert box.sent[1].thread_id == "thread-1"
    # LinkedIn steps are yours to send; once they're done the sequence completes
    for n in (2, 4):
        st = steps(db, seq)[n]
        st.status = "done"
    db.commit()
    tick(db, T0 + timedelta(days=8))
    db.refresh(seq)
    assert seq.status == m.SequenceStatus.completed


def test_a_late_first_email_pushes_the_rest_back(db, box):
    org, contact, seq, mb = setup(db)
    approve(db, seq)
    late = T0 + timedelta(days=2)
    deliver_all(db, late)
    assert steps(db, seq)[3].due_at == late + timedelta(days=3)


def test_one_email_per_tick_with_a_random_gap_and_a_daily_cap(db, box):
    org, contact, seq, mb = setup(db)
    approve(db, seq)
    # a second person at the same company
    other = m.Contact(org_id=org.id, company_id=contact.company_id, first_name="Ben",
                      last_name="Ng", title="RevOps", email="ben@acme.com",
                      email_status="valid", persona_id=contact.persona_id, source="csv")
    db.add(other)
    db.commit()
    seq2 = draft_sequence(db, other)
    approve(db, seq2)
    res, queued = tick(db, T0)
    assert len(queued) == 1
    send(db, queued[0], T0)
    res, queued = tick(db, T0 + timedelta(seconds=2))
    assert queued == [] and res.waiting["riya@scout.test"] == "waiting for the gap between emails"
    db.refresh(mb)
    assert 5 <= (mb.next_send_at - T0).total_seconds() <= 20
    mb.daily_cap = 1
    mb.next_send_at = None
    db.commit()
    res, queued = tick(db, T0 + timedelta(minutes=5))
    assert queued == [] and res.waiting["riya@scout.test"] == "reached today's limit"
    _, queued = tick(db, T0 + timedelta(days=1))  # a new day
    assert len(queued) == 1


def test_sending_twice_sends_once(db, box):
    org, contact, seq, mb = setup(db)
    approve(db, seq)
    _, queued = tick(db, T0)
    assert send(db, queued[0], T0) == "sent"
    assert send(db, queued[0], T0) == "skipped"
    assert len(box.sent) == 1


def test_real_mailboxes_start_paused_and_need_your_postal_address(db, box):
    org, contact, seq, mb = setup(db, provider="smtp", postal="")
    approve(db, seq)
    assert mb.paused
    res, queued = tick(db, T0)
    assert queued == [] and "not started yet" in res.waiting["riya@scout.test"]
    mb.paused = False
    db.commit()
    res, queued = tick(db, T0)
    assert queued == [] and "postal address" in res.waiting["riya@scout.test"]
    assert box.sent == []


def test_suppression_is_checked_right_before_sending(db, box):
    org, contact, seq, mb = setup(db)
    approve(db, seq)
    _, queued = tick(db, T0)
    db.add(m.Suppression(org_id=org.id, email_or_domain="acme.com", reason="manual"))
    db.commit()
    assert send(db, queued[0], T0) == "stopped"
    db.refresh(seq)
    assert (seq.status, seq.stop_reason) == (m.SequenceStatus.stopped, "suppressed")
    assert box.sent == [] and {s.status for s in steps(db, seq).values()} == {"skipped"}


def test_a_refused_address_is_a_hard_bounce(db, box):
    org, contact, seq, mb = setup(db)
    approve(db, seq)
    box.fail = MailError("asha@acme.com was refused (550 no such user)", bounce=True)
    deliver_all(db, T0)
    db.refresh(seq)
    db.refresh(contact)
    assert seq.stop_reason == "bounced" and contact.email_status == "invalid"
    assert db.get(m.Suppression, (org.id, "asha@acme.com")).reason == "bounced"


def test_two_bounces_over_three_percent_pause_the_mailbox(db, box):
    org, contact, seq, mb = setup(db)
    approve(db, seq)
    other = m.Contact(org_id=org.id, company_id=contact.company_id, first_name="Ben",
                      last_name="Ng", title="RevOps", email="ben@acme.com",
                      email_status="valid", persona_id=contact.persona_id, source="csv")
    db.add(other)
    db.commit()
    approve(db, draft_sequence(db, other))
    box.fail = MailError("refused", bounce=True)
    deliver_all(db, T0)
    db.refresh(mb)
    assert mb.paused and "bounced" in mb.pause_reason


def test_temporary_errors_retry_unknown_outcomes_wait_for_you(db, box):
    org, contact, seq, mb = setup(db)
    approve(db, seq)
    box.fail = MailError("can't reach smtp", retryable=True)
    _, queued = tick(db, T0)
    assert send(db, queued[0], T0) == "retry"
    s1 = steps(db, seq)[1]
    assert s1.status == "scheduled" and s1.attempts == 1
    box.fail = RuntimeError("connection reset")
    db.refresh(mb)
    _, queued = tick(db, mb.next_send_at + timedelta(seconds=1))
    assert send(db, queued[0], T0) == "failed"
    s1 = steps(db, seq)[1]
    assert s1.status == "failed" and "Sent folder" in s1.error
    later = T0 + timedelta(days=4)
    _, queued = tick(db, later)  # step 3 waits: step 1 isn't resolved
    assert queued == []


def test_a_worker_that_died_mid_send_is_never_resent_automatically(db, box):
    org, contact, seq, mb = setup(db)
    approve(db, seq)
    s1 = steps(db, seq)[1]
    s1.status, s1.locked_at = "sending", T0
    db.commit()
    res, queued = tick(db, T0 + timedelta(minutes=20))
    assert res.recovered == 1 and queued == []
    assert steps(db, seq)[1].status == "failed"


# --- replies ---------------------------------------------------------------------------------

def reply_to(step, body, **kw):
    raw = raw_reply(body, **kw).replace(b"<s1@scout.io>", step.message_id.encode())
    return raw.replace(b"riya@scout.io", b"riya@scout.test")


def run_poll(db, mb):
    return poll(db, mb, mailer_for=mbx.mailer_for, now=T0 + timedelta(hours=2))


def test_a_reply_stops_the_sequence_and_lands_in_replies(db, box):
    org, contact, seq, mb = setup(db)
    approve(db, seq)
    deliver_all(db, T0)
    s1 = steps(db, seq)[1]
    box.inbox.append(InboundEmail("i1", reply_to(s1, "Sounds good, send me more.")))
    box.inbox.append(InboundEmail("i2", b"From: news@other.com\r\nSubject: Sale\r\n\r\n50% off"))
    res = run_poll(db, mb)
    assert res.fetched == 2 and len(res.replies) == 1  # unrelated mail isn't stored
    r = db.get(m.Reply, res.replies[0])
    assert r.kind == m.ReplyKind.interested and r.step_id == s1.id and not r.handled
    db.refresh(seq)
    assert (seq.status, seq.stop_reason) == (m.SequenceStatus.stopped, "replied")
    assert steps(db, seq)[3].status == "skipped"
    assert run_poll(db, mb).fetched == 0  # cursor moved on


def test_out_of_office_keeps_the_sequence_going(db, box):
    org, contact, seq, mb = setup(db)
    approve(db, seq)
    deliver_all(db, T0)
    s1 = steps(db, seq)[1]
    box.inbox.append(InboundEmail("i1", reply_to(s1, "I'm out of the office until Monday.")))
    run_poll(db, mb)
    db.refresh(seq)
    assert seq.status == m.SequenceStatus.active
    r = db.scalars(select(m.Reply)).one()
    assert r.kind == m.ReplyKind.ooo and r.handled


def test_unsubscribe_reply_suppresses_the_address(db, box):
    org, contact, seq, mb = setup(db)
    approve(db, seq)
    deliver_all(db, T0)
    s1 = steps(db, seq)[1]
    box.inbox.append(InboundEmail("i1", reply_to(s1, "Please remove me from your list.")))
    run_poll(db, mb)
    db.refresh(seq)
    assert seq.stop_reason == "unsubscribed"
    assert db.get(m.Suppression, (org.id, "asha@acme.com")).reason == "unsubscribed"


def test_a_reply_without_threading_headers_matches_by_sender(db, box):
    org, contact, seq, mb = setup(db)
    approve(db, seq)
    deliver_all(db, T0)
    raw = (b"From: asha@acme.com\r\nTo: riya@scout.test\r\nSubject: hi\r\n\r\n"
           b"Not right now, maybe next quarter.")
    box.inbox.append(InboundEmail("i1", raw))
    run_poll(db, mb)
    assert db.scalars(select(m.Reply.kind)).one() == m.ReplyKind.not_now


def test_a_delivery_report_bounces_the_address(db, box):
    org, contact, seq, mb = setup(db)
    approve(db, seq)
    deliver_all(db, T0)
    s1 = steps(db, seq)[1]
    dsn = DSN.format(action="failed", status="5.1.1").replace("<s1@scout.io>", s1.message_id)
    box.inbox.append(InboundEmail("d1", dsn.encode()))
    run_poll(db, mb)
    db.refresh(seq)
    db.refresh(contact)
    assert seq.stop_reason == "bounced" and contact.email_status == "invalid"
    assert steps(db, seq)[1].bounced


def test_mail_before_anything_was_sent_is_not_a_reply(db, box):
    org, contact, seq, mb = setup(db)
    approve(db, seq)
    box.inbox.append(InboundEmail("i1", b"From: asha@acme.com\r\nSubject: hi\r\n\r\nhello"))
    assert run_poll(db, mb).replies == []


# --- the API ---------------------------------------------------------------------------------

def test_unsubscribe_link_works_without_signing_in(api, db, box):
    org, contact, seq, mb = setup(db)
    approve(db, seq)
    token = snd.unsubscribe_token(contact.id)
    info = api.get(f"/webhooks/unsubscribe/{token}").json()
    assert info == {"email": "a***@acme.com", "sender": "Scout", "unsubscribed": False}
    r = api.post(f"/webhooks/unsubscribe/{token}", content="List-Unsubscribe=One-Click",
                 headers={"content-type": "application/x-www-form-urlencoded"})
    assert r.status_code == 200 and r.json()["unsubscribed"] is True
    db.expire_all()
    assert db.get(m.Sequence, seq.id).stop_reason == "unsubscribed"
    assert api.get("/webhooks/unsubscribe/" + token[:-3] + "abc").status_code == 404


def test_approving_through_the_api_schedules(api, db, box):
    org, contact, seq, mb = setup(db)
    r = api.post(f"/api/sequences/{seq.id}/approve")
    assert r.status_code == 200
    body = r.json()
    assert body["mailbox"] == "riya@scout.test" and body["started_at"]
    assert {s["status"] for s in body["steps"]} == {"scheduled"}


def test_outbox_views_and_step_actions(api, db, box):
    org, contact, seq, mb = setup(db)
    approve(db, seq, now=datetime.now(UTC) - timedelta(days=2))
    page = api.get("/api/outbox").json()
    assert page["counts"]["upcoming"] == 3 and page["items"][0]["step_no"] == 1
    assert page["items"][0]["test"] is True and page["mailboxes"][0]["address"] == mb.address
    snd.tick(db, enqueue=lambda _: None)
    li = api.get("/api/outbox?view=linkedin").json()["items"]
    assert [i["step_no"] for i in li] == [2]
    done = api.post(f"/api/sequences/{seq.id}/steps/{li[0]['step_id']}/done").json()
    assert done["status"] == "done"
    s1 = steps(db, seq)[1]
    s1.status, s1.error = "failed", "boom"
    db.commit()
    assert api.get("/api/outbox?view=failed").json()["counts"]["failed"] == 1
    r = api.post(f"/api/sequences/{seq.id}/steps/{s1.id}/retry").json()
    assert r["status"] == "scheduled" and r["error"] is None
    assert api.post(f"/api/sequences/{seq.id}/steps/{s1.id}/done").status_code == 409


def test_replies_api_and_relabelling(api, db, box):
    org, contact, seq, mb = setup(db)
    approve(db, seq)
    deliver_all(db, T0)
    box.inbox.append(InboundEmail("i1", reply_to(steps(db, seq)[1], "Who is this?")))
    run_poll(db, mb)
    page = api.get("/api/replies").json()
    assert page["counts"]["open"] == 1 and page["items"][0]["kind"] == "other"
    rid = page["items"][0]["id"]
    r = api.patch(f"/api/replies/{rid}", json={"kind": "unsubscribe"}).json()
    assert r["kind"] == "unsubscribe" and r["kind_source"] == "person"
    db.expire_all()
    assert db.get(m.Suppression, (org.id, "asha@acme.com")).reason == "unsubscribed"
    assert api.patch(f"/api/replies/{rid}", json={"kind": "interested"}).status_code == 409
    assert api.patch(f"/api/replies/{rid}", json={"handled": True}).json()["handled"]
    assert api.get("/api/replies").json()["counts"]["open"] == 0


def test_do_not_contact_list(api, db, box):
    org, contact, seq, mb = setup(db)
    approve(db, seq)
    r = api.post("/api/suppressions", json={"value": "@Acme.com"})
    assert r.status_code == 201 and r.json()["value"] == "acme.com"
    db.expire_all()
    assert db.get(m.Sequence, seq.id).stop_reason == "suppressed"
    assert api.post("/api/suppressions", json={"value": "not a domain"}).status_code == 422
    db.add(m.Suppression(org_id=org.id, email_or_domain="x@y.com", reason="unsubscribed"))
    db.commit()
    assert api.delete("/api/suppressions/x@y.com").status_code == 409
    assert api.delete("/api/suppressions/acme.com").status_code == 204


def test_mailbox_api(api, db, box):
    # browsers in India still report the legacy name Asia/Calcutta
    r = api.post("/api/mailboxes", json={"provider": "local", "address": "Me@Scout.test",
                                         "display_name": "Riya", "timezone": "Asia/Calcutta"})
    assert r.status_code == 201
    mb = r.json()
    assert mb["address"] == "me@scout.test" and not mb["paused"] and mb["blockers"] == []
    assert mb["dns"]["skipped"]
    box.check_error = MailError("the mail server rejected the username or password",
                                auth=True)
    bad = api.post("/api/mailboxes", json={"provider": "smtp", "address": "riya@scout.io",
                                           "smtp_host": "smtp.x", "password": "pw"})
    assert bad.status_code == 422 and "rejected" in bad.json()["detail"]
    assert api.post("/api/mailboxes", json={"provider": "smtp", "address": "a@b.io",
                                            "smtp_host": "s"}).status_code == 422
    p = api.patch(f"/api/mailboxes/{mb['id']}", json={"window_start": 18, "window_end": 9})
    assert p.status_code == 422
    p = api.patch(f"/api/mailboxes/{mb['id']}", json={"paused": True, "daily_cap": 20}).json()
    assert p["paused"] and p["pause_reason"] == "paused by you" and p["daily_cap"] == 20
    assert api.delete(f"/api/mailboxes/{mb['id']}").status_code == 204
    assert api.get("/api/mailboxes").json() == []
    opts = api.get("/api/mailboxes/options").json()
    assert opts["google"] is False and opts["public_url_ok"] is False
    assert api.post("/api/mailboxes/oauth/gmail/start").status_code == 409


def test_sent_message_parses_back(db, box):
    org, contact, seq, mb = setup(db)
    approve(db, seq)
    deliver_all(db, T0)
    em = message_from_bytes(mime.to_bytes(box.sent[0]), policy=policy.default)
    assert em["To"] == "Asha Rao <asha@acme.com>"
    assert asyncio.run(FakeMailer(box).check()) == "ok"


def test_replies_from_real_mailboxes_go_on_the_crm_timeline(db, box):
    org, contact, seq, mb = setup(db)
    approve(db, seq)
    deliver_all(db, T0)
    company = db.get(m.Company, contact.company_id)
    company.crm_id, company.crm_provider = str(company.id), "local"
    db.commit()
    box.inbox.append(InboundEmail("i1", reply_to(steps(db, seq)[1], "Sounds good <b>!</b>")))
    rid = run_poll(db, mb).replies[0]
    assert mbx.log_reply_to_crm(db, rid) is None  # the test outbox stays out of the CRM
    mb.provider = "smtp"
    db.commit()
    assert mbx.log_reply_to_crm(db, rid)
    note = db.scalars(select(m.Activity).where(m.Activity.type == "crm_note")).one()
    assert "email reply (Interested)" in note.payload_json["html"]
    assert "&lt;b&gt;" in note.payload_json["html"]


def test_test_sequences_never_move_to_a_real_mailbox(api, db, box):
    org, contact, seq, mb = setup(db)
    approve(db, seq)
    real = _new_mailbox(db, org, provider="smtp", address="riya@scout.io",
                        display_name="Riya", timezone="UTC", config={})
    db.commit()
    assert api.delete(f"/api/mailboxes/{mb.id}").status_code == 204
    db.expire_all()
    stopped = db.get(m.Sequence, seq.id)
    assert stopped.status == m.SequenceStatus.stopped and stopped.mailbox_id == mb.id
    assert snd.default_mailbox(db, org.id).id == real.id
