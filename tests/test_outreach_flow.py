"""M6 on Postgres: research -> draft -> approval queue, through the API."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from apps.api.models import tables as m
from apps.api.services import integrations as svc
from core.outreach import NotDraftable, draft_sequence
from core.pipeline import draft_job, drafts_after_contacts, run_draft_job, scan_company
from core.research import research_company
from tests.conftest import requires_db
from tests.test_pipeline import HUBSPOT, Snaps, site

pytestmark = [pytest.mark.integration, requires_db]

META = '<head><meta name="description" content="Acme helps finance teams close the books ' \
       'faster."></head>'


def setup_account(db, *, email="asha@acme.com", status="unknown", title="Head of Growth"):
    from core.pipeline import ensure_default_org, score_company

    org = ensure_default_org(db)
    snaps = Snaps()
    scan_company(db, org.id, "acme.com", detector=site(META, HUBSPOT), store_snapshot=snaps)
    company = db.scalars(select(m.Company).where(m.Company.domain == "acme.com")).one()
    company.name = "Acme"
    score_company(db, company.id)
    persona = db.scalars(select(m.Persona).where(m.Persona.name == "Marketing lead")).one()
    contact = m.Contact(org_id=org.id, company_id=company.id, first_name="Asha",
                        last_name="Rao", title=title, email=email, email_status=status,
                        persona_id=persona.id, source="csv")
    db.add(contact)
    db.commit()
    research_company(db, company, load_snapshot=snaps.saved.get)
    return org, company, contact, snaps


def kinds(db, company):
    return sorted((f.kind.value, f.text) for f in db.scalars(
        select(m.Fact).where(m.Fact.company_id == company.id)))


def test_research_builds_sourced_facts(db):
    org, company, contact, _ = setup_account(db)
    assert kinds(db, company) == [
        ("person", "Asha Rao is Head of Growth at Acme"),
        ("signal", "Acme uses HubSpot"),
        ("site", "Acme describes itself as: Acme helps finance teams close the books faster."),
    ]
    for f in db.scalars(select(m.Fact)):
        assert f.source_url and f.snippet
    sig = db.scalars(select(m.Fact).where(m.Fact.kind == m.FactKind.signal)).one()
    assert sig.snippet == "js.hs-scripts.com/42.js" and sig.source_url == "https://acme.com/"
    db.refresh(company)
    assert company.researched_at is not None


def test_research_drops_stale_facts_unless_cited(db):
    org, company, contact, snaps = setup_account(db)
    seq = draft_sequence(db, contact)
    contact.title = "VP Marketing"
    db.commit()
    research_company(db, company, load_snapshot=snaps.saved.get)
    texts = [t for _, t in kinds(db, company)]
    assert "Asha Rao is VP Marketing at Acme" in texts
    cited = {c["fact_id"] for s in db.scalars(select(m.SequenceStep).where(
        m.SequenceStep.sequence_id == seq.id)) for c in s.claims_json}
    assert all(db.get(m.Fact, uuid.UUID(f)) for f in cited)  # cited facts survive
    old = db.scalars(select(m.Fact).where(
        m.Fact.text == "Asha Rao is Head of Growth at Acme")).one()
    assert old.is_current is False
    redraft = draft_sequence(db, contact)
    texts = {db.get(m.Fact, uuid.UUID(c["fact_id"])).text for s in db.scalars(
        select(m.SequenceStep).where(m.SequenceStep.sequence_id == redraft.id))
        for c in s.claims_json}
    assert "Asha Rao is VP Marketing at Acme" in texts
    assert "Asha Rao is Head of Growth at Acme" not in texts


def test_template_draft_goes_to_approval_queue(db):
    org, company, contact, _ = setup_account(db)
    seq = draft_sequence(db, contact)
    assert seq.status == m.SequenceStatus.pending_approval and seq.writer == "template"
    steps = list(db.scalars(select(m.SequenceStep).where(m.SequenceStep.sequence_id == seq.id)
                            .order_by(m.SequenceStep.step_no)))
    assert [(s.channel.value, s.send_after_days) for s in steps] == [
        ("email", 0), ("linkedin_connect", 1), ("email", 3), ("linkedin_message", 5),
        ("email", 7)]
    assert steps[0].subject == "HubSpot at Acme"
    fact_ids = {uuid.UUID(c["fact_id"]) for c in steps[0].claims_json}
    assert {db.get(m.Fact, i).text for i in fact_ids} == {"Acme uses HubSpot",
                                                        "Asha Rao is Head of Growth at Acme"}
    # redrafting replaces the steps of the same sequence
    again = draft_sequence(db, contact)
    assert again.id == seq.id and again.attempts == 2
    assert db.scalar(select(m.Activity).where(m.Activity.type == "outreach_draft").limit(1))


def test_not_draftable(db):
    org, company, contact, _ = setup_account(db, status="invalid")
    with pytest.raises(NotDraftable, match="usable email"):
        draft_sequence(db, contact)
    contact.email_status = "valid"
    db.add(m.Suppression(org_id=org.id, email_or_domain="acme.com", reason="unsubscribed"))
    db.commit()
    with pytest.raises(NotDraftable, match="suppression"):
        draft_sequence(db, contact)


def test_seller_facts_from_settings_are_cited(api, db):
    org, company, contact, _ = setup_account(db)
    bad = api.put("/api/outreach-settings", json={"value_prop": "We sync lists."})
    assert bad.status_code == 422  # a value proposition needs your website as its source
    r = api.put("/api/outreach-settings", json={
        "sender_name": "Riya", "sender_company": "Syncly", "website": "https://syncly.io",
        "value_prop": "We sync HubSpot lists to your ad audiences every hour.",
        "booking_link": "https://cal.com/riya/15min",
        "proof_points": [{"text": "Lumen cut its ad spend by 18% in two months with us.",
                          "source_url": "https://syncly.io/customers/lumen"}]})
    assert r.status_code == 200 and len(r.json()["proof_points"]) == 1
    seq = draft_sequence(db, contact)
    steps = {s.step_no: s for s in db.scalars(select(m.SequenceStep).where(
        m.SequenceStep.sequence_id == seq.id))}
    assert "every hour" in steps[1].body and "https://cal.com/riya/15min" in steps[1].body
    assert "18%" in steps[3].body
    seller = {f.text for f in db.scalars(select(m.Fact).where(m.Fact.kind == m.FactKind.seller))}
    assert len(seller) == 2


def test_approval_queue_api(api, db):
    org, company, contact, _ = setup_account(db)
    seq = draft_sequence(db, contact)
    page = api.get("/api/approvals").json()
    assert page["total"] == 1 and page["counts"] == {"pending_approval": 1}
    item = page["items"][0]
    assert item["contact"]["first_name"] == "Asha" and item["company"]["domain"] == "acme.com"
    assert {f["text"] for f in item["facts"]} >= {"Acme uses HubSpot"}
    first = item["steps"][0]
    assert first["claims"][0]["text"] == "Acme uses HubSpot"

    # a hand edit that adds an unsourced fact gets a warning, and approval asks to confirm
    edited = api.patch(f"/api/sequences/{seq.id}/steps/{first['id']}", json={
        "body": first["body"].replace("Hi Asha,", "Hi Asha,\n\nCongrats on raising $5M.")})
    w = edited.json()["steps"][0]["warnings"]
    assert edited.status_code == 200 and any("raising" in x or "$5M" in x or "5M" in x for x in w)
    assert edited.json()["steps"][0]["edited"]
    blocked = api.post(f"/api/sequences/{seq.id}/approve", json={})
    assert blocked.status_code == 409 and blocked.json()["detail"]["warnings"]
    ok = api.post(f"/api/sequences/{seq.id}/approve", json={"accept_warnings": True})
    assert ok.status_code == 200 and ok.json()["status"] == "approved"
    assert ok.json()["decision_note"] == "approved with warnings"
    assert db.scalar(select(m.AuditLog).where(m.AuditLog.action == "sequence.approve"))
    # approved: no more edits or redrafts until stopped
    assert api.patch(f"/api/sequences/{seq.id}/steps/{first['id']}",
                     json={"body": "x y z"}).status_code == 409
    assert api.post(f"/api/sequences/{seq.id}/regenerate").status_code == 409
    assert api.post(f"/api/sequences/{seq.id}/stop").json()["status"] == "stopped"


def test_reject_regenerate_and_bulk(api, db):
    org, company, contact, _ = setup_account(db)
    seq = draft_sequence(db, contact)
    r = api.post(f"/api/sequences/{seq.id}/reject", json={"note": "too generic"})
    assert r.json()["status"] == "rejected" and r.json()["decision_note"] == "too generic"
    job = api.post(f"/api/sequences/{seq.id}/regenerate")
    assert job.status_code == 202 and job.json()["stage"] == "outreach_draft"
    db.expire_all()
    run_draft_job(db, uuid.UUID(job.json()["id"]))
    db.expire_all()
    assert db.get(m.Sequence, seq.id).status == m.SequenceStatus.pending_approval
    out = api.post("/api/approvals/approve", json={"ids": [str(seq.id), str(uuid.uuid4())]})
    assert out.json()["approved"] == [str(seq.id)] and out.json()["skipped"][0]["reason"] \
        == "not found"


def test_draft_endpoints(api, db):
    org, company, contact, _ = setup_account(db)
    jobs = api.post(f"/api/accounts/{company.id}/draft", json={})
    assert jobs.status_code == 202 and len(jobs.json()) == 1
    db.expire_all()
    job = run_draft_job(db, uuid.UUID(jobs.json()[0]["id"]))
    assert job.status == "succeeded" and job.result_json["writer"] == "template"
    # contact now has a sequence waiting: the account has no one left to draft for
    assert api.post(f"/api/accounts/{company.id}/draft", json={}).status_code == 409
    assert api.post(f"/api/contacts/{contact.id}/draft").status_code == 202
    assert api.get(f"/api/accounts/{company.id}/facts").json()[0]["kind"] in (
        "person", "signal", "site")
    assert len(api.get(f"/api/accounts/{company.id}/sequences").json()) == 1
    assert api.post(f"/api/accounts/{company.id}/research").status_code == 202


def test_auto_approve_above_score(api, db):
    org, company, contact, _ = setup_account(db)
    api.put("/api/outreach-settings", json={"approval_mode": "auto_above_score",
                                            "auto_score": 10})
    seq = draft_sequence(db, contact)
    assert seq.status == m.SequenceStatus.approved and "auto-approved" in seq.decision_note
    api.put("/api/outreach-settings", json={"approval_mode": "auto_above_score",
                                            "auto_score": 500})
    api.post(f"/api/sequences/{seq.id}/stop")
    db.expire_all()
    seq2 = draft_sequence(db, db.get(m.Contact, contact.id))
    assert seq2.status == m.SequenceStatus.pending_approval


class BadLLM:
    model_name = "fake/bad"

    def __init__(self):
        self.calls = 0

    async def complete_json(self, messages, schema_hint=None):
        self.calls += 1
        return {"steps": [{"step_no": n, "subject": "Hi", "body": "Acme raised $40M!",
                           "claims": []} for n in range(1, 6)]}

    async def aclose(self):
        pass


def test_llm_that_keeps_inventing_falls_back_to_template(db, monkeypatch):
    org, company, contact, _ = setup_account(db)
    llm = BadLLM()
    seq = draft_sequence(db, contact, llm=llm)
    assert llm.calls == 3 and seq.writer == "template"
    assert any("template writer" in i for i in seq.issues_json)
    assert any("$40M" in i or "40" in i for i in seq.issues_json)


def test_auto_draft_after_contacts_only_when_enabled(api, db):
    org, company, contact, _ = setup_account(db)
    parent = m.Job(org_id=org.id, idempotency_key="contacts:x", stage="contacts",
                   status="succeeded", attempts=1, payload_json={"company_id": str(company.id)},
                   result_json={})
    db.add(parent)
    db.commit()
    assert drafts_after_contacts(db, parent) == []
    api.put("/api/outreach-settings", json={"auto_draft": True})
    db.expire_all()
    jobs = drafts_after_contacts(db, db.get(m.Job, parent.id))
    assert len(jobs) == 1 and jobs[0].payload_json["contact_id"] == str(contact.id)
    again, created = draft_job(db, contact, parent=str(parent.id))
    assert not created  # idempotent per contacts run


def test_llm_connect_api(api, db, monkeypatch):
    async def fake_check(base_url, api_key):
        if api_key != "gsk-good-key":
            raise ValueError("the key was refused (HTTP 401)")
        return ["llama-3.3-70b-versatile", "llama-3.1-8b-instant"]

    monkeypatch.setattr(svc, "check_llm", fake_check)
    assert api.get("/api/integrations/llm").json()["connected"] is False
    assert api.post("/api/integrations/llm", json={"provider": "groq"}).status_code == 422
    bad = api.post("/api/integrations/llm", json={"provider": "groq", "api_key": "nope-key"})
    assert bad.status_code == 400 and "refused" in bad.json()["detail"]
    wrong = api.post("/api/integrations/llm", json={"provider": "groq",
                                                    "api_key": "gsk-good-key", "model": "gpt-9"})
    assert wrong.status_code == 400
    ok = api.post("/api/integrations/llm", json={"provider": "groq", "api_key": "gsk-good-key"})
    body = ok.json()
    assert ok.status_code == 201 and body["connected"] and body["model"] == \
        "llama-3.3-70b-versatile"
    assert "gsk-good-key" not in ok.text
    llm = svc.make_llm(db, org_id=db.scalars(select(m.Org)).first().id)
    assert llm.model_name == "groq/llama-3.3-70b-versatile"
