"""Stage 3 (CRM sync) end to end on Postgres: local CRM and HubSpot (fake)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text

from adapters.crm.hubspot import HubSpotCRM
from apps.api.models import tables as m
from apps.api.services import integrations as svc
from core.pipeline import (
    crm_sync_job_for,
    detect_job_key,
    ensure_default_org,
    get_or_create_job,
    run_crm_sync_job,
    run_detect_job,
    run_score_job,
    scan_company,
    score_company,
    score_job_for,
)
from tests.conftest import requires_db
from tests.fake_hubspot import GOOD_TOKEN, FakeHubSpot
from tests.test_pipeline import HUBSPOT, INTERCOM, Snaps, site

pytestmark = [pytest.mark.integration, requires_db]

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


@pytest.fixture
def fake_hs(monkeypatch):
    fake = FakeHubSpot()

    async def _nosleep(_):
        return None

    def factory(token, **kw):
        return HubSpotCRM(token, client=fake.client(), sleep=_nosleep, **kw)

    monkeypatch.setattr(svc, "make_hubspot", factory)
    return fake


def scanned(db, domain="acme.com", *snippets, now=T0, force=False):
    org = ensure_default_org(db)
    scan_company(db, org.id, domain, detector=site(*snippets), store_snapshot=Snaps(), now=now,
                 force=force)
    company = db.scalars(select(m.Company).where(m.Company.domain == domain)).one()
    score_company(db, company.id)
    return org, company


def notes(db):
    return list(db.scalars(select(m.Activity).where(m.Activity.type == "crm_note")))


# --- local CRM -----------------------------------------------------------------------------

def test_local_crm_sync_writes_properties_and_note(db):
    org, company = scanned(db, "acme.com", HUBSPOT, INTERCOM)
    res = svc.run_crm_sync(db, org.id, company.id)
    assert res.status == "synced" and res.provider == "local"
    db.refresh(company)
    assert company.crm_provider == "local" and company.crm_id == str(company.id)
    assert company.crm_properties_json == {
        "technographic_signals": "HubSpot;Intercom", "technographic_score": "55",
        "technographic_last_scanned": "2026-12-01T09:00:00.000Z",
        "technographic_new_signal": "false"}
    [note] = notes(db)
    body = note.payload_json["html"]
    assert "js.hs-scripts.com/42.js" in body and "+30 Uses HubSpot" in body


def test_resync_without_changes_adds_no_note(db):
    org, company = scanned(db, "acme.com", HUBSPOT)
    svc.run_crm_sync(db, org.id, company.id)
    second = svc.run_crm_sync(db, org.id, company.id)
    assert second.status == "synced" and second.note_id is None
    assert len(notes(db)) == 1


def test_changed_signals_add_a_note(db):
    org, company = scanned(db, "acme.com", HUBSPOT)
    svc.run_crm_sync(db, org.id, company.id)
    scanned(db, "acme.com", HUBSPOT, INTERCOM, now=T0 + timedelta(days=8))
    res = svc.run_crm_sync(db, org.id, company.id)
    assert res.note_id and res.properties["technographic_new_signal"] == "true"
    assert "NEW" in notes(db)[-1].payload_json["html"]


def test_account_without_signals_is_not_pushed(db):
    org, company = scanned(db, "plain.org", "<p>nothing here</p>")
    res = svc.run_crm_sync(db, org.id, company.id)
    assert res.status == "skipped" and "no signals" in res.reason
    db.refresh(company)
    assert company.crm_id is None


def test_note_escapes_html_from_websites(db):
    org, company = scanned(db, "evil.com", '<script>window.intercomSettings = {}</script>')
    sig = db.scalars(select(m.Signal)).one()
    sig.evidence = '<img src=x onerror=alert(1)>'
    db.commit()
    svc.run_crm_sync(db, org.id, company.id)
    body = notes(db)[0].payload_json["html"]
    assert "<img" not in body and "&lt;img" in body


# --- HubSpot -------------------------------------------------------------------------------

def test_connect_hubspot_stores_token_encrypted_and_creates_properties(db, fake_hs):
    org = ensure_default_org(db)
    row = svc.connect_hubspot(db, org, GOOD_TOKEN)
    assert row.provider == "hubspot" and row.status == "connected"
    assert GOOD_TOKEN not in row.config_json_encrypted
    raw = db.execute(text("SELECT config_json_encrypted FROM integrations")).scalar()
    assert GOOD_TOKEN not in raw
    assert svc.public_config(row) == {"portal_id": 4242, "ui_domain": "app-eu1.hubspot.com",
                                      "time_zone": "Asia/Kolkata"}
    options = {o["value"] for o in fake_hs.props["technographic_signals"]["options"]}
    assert {"HubSpot", "Stripe", "Google Workspace"} <= options  # whole catalog up front


def test_hubspot_sync_writes_company_properties_and_evidence_note(db, fake_hs):
    org, company = scanned(db, "acme.com", HUBSPOT, INTERCOM)
    svc.connect_hubspot(db, org, GOOD_TOKEN)
    res = svc.run_crm_sync(db, org.id, company.id)
    assert res.provider == "hubspot"
    hs = fake_hs.companies[res.crm_id]
    assert hs["domain"] == "acme.com"
    assert hs["technographic_signals"] == "HubSpot;Intercom"
    assert hs["technographic_score"] == "55"
    assert hs["technographic_last_scanned"] == "2026-12-01T09:00:00.000Z"
    [note] = fake_hs.notes
    assert note["company_id"] == res.crm_id and "js.hs-scripts.com/42.js" in note["hs_note_body"]
    assert res.record_url == f"https://app-eu1.hubspot.com/contacts/4242/record/0-2/{res.crm_id}"

    # idempotent: syncing again reuses the record and adds no note
    again = svc.run_crm_sync(db, org.id, company.id)
    assert again.crm_id == res.crm_id and again.note_id is None
    assert len(fake_hs.companies) == 1 and len(fake_hs.notes) == 1


def test_switching_from_local_to_hubspot_creates_the_hubspot_record(db, fake_hs):
    org, company = scanned(db, "acme.com", HUBSPOT)
    local = svc.run_crm_sync(db, org.id, company.id)
    svc.connect_hubspot(db, org, GOOD_TOKEN)
    hub = svc.run_crm_sync(db, org.id, company.id)
    assert hub.provider == "hubspot" and hub.crm_id != local.crm_id
    assert hub.note_id  # first sync to this CRM gets the evidence note


def test_custom_technology_gets_a_new_option(db, fake_hs, api):
    org = ensure_default_org(db)
    svc.connect_hubspot(db, org, GOOD_TOKEN)
    api.post("/api/signals/definitions", json={
        "technology": "MyCRM", "weight": 12,
        "patterns_json": {"html": [r"cdn\.mycrm\.io/track\.js"]}})
    org, company = scanned(db, "acme.com", '<script src="https://cdn.mycrm.io/track.js">')
    res = svc.run_crm_sync(db, org.id, company.id)
    assert fake_hs.companies[res.crm_id]["technographic_signals"] == "MyCRM"
    row = svc.get_integration(db, org.id, "crm")
    assert "MyCRM" in svc.read_config(row)["known_options"]  # remembered: no re-check


def test_full_job_chain_detect_score_crm_sync(db, fake_hs):
    org = ensure_default_org(db)
    svc.connect_hubspot(db, org, GOOD_TOKEN)
    job, _ = get_or_create_job(db, org.id, detect_job_key(org.id, "acme.com", day=T0), "detect",
                               {"domain": "acme.com"})
    job = run_detect_job(db, job.id, detector=site(HUBSPOT), store_snapshot=Snaps(), now=T0)
    sjob = run_score_job(db, score_job_for(db, job)[0].id)
    cjob, created = crm_sync_job_for(db, sjob)
    assert created and crm_sync_job_for(db, sjob)[0].id == cjob.id  # idempotent key
    cjob = run_crm_sync_job(db, cjob.id)
    assert cjob.status == "succeeded" and cjob.result_json["provider"] == "hubspot"
    assert cjob.stage == "crm_sync"
    assert fake_hs.companies[cjob.result_json["crm_id"]]["technographic_score"] == "40"


def test_bad_token_never_stored(db, fake_hs):
    from adapters.crm.hubspot import HubSpotError

    org = ensure_default_org(db)
    with pytest.raises(HubSpotError):
        svc.connect_hubspot(db, org, "pat-wrong-token-000")
    assert db.scalars(select(m.Integration)).first() is None


# --- API -----------------------------------------------------------------------------------

def test_integrations_api(api, db, fake_hs):
    assert api.get("/api/integrations/crm").json()["provider"] == "local"
    bad = api.post("/api/integrations/hubspot", json={"token": "pat-wrong-token-000"})
    assert bad.status_code == 400 and "401" in bad.json()["detail"]
    ok = api.post("/api/integrations/hubspot", json={"token": GOOD_TOKEN})
    assert ok.status_code == 201
    assert GOOD_TOKEN not in ok.text and ok.json()["details"]["portal_id"] == 4242
    listed = api.get("/api/integrations").json()
    assert len(listed) == 1 and GOOD_TOKEN not in str(listed)
    assert api.get("/api/integrations/crm").json()["provider"] == "hubspot"
    assert api.delete(f"/api/integrations/{listed[0]['id']}").status_code == 204
    assert api.get("/api/integrations/crm").json()["provider"] == "local"


def test_account_sync_endpoint_and_detail(api, db, fake_hs):
    org, company = scanned(db, "acme.com", HUBSPOT)
    api.post("/api/integrations/hubspot", json={"token": GOOD_TOKEN})
    r = api.post(f"/api/accounts/{company.id}/sync")
    assert r.status_code == 202 and r.json()["stage"] == "crm_sync"
    run_crm_sync_job(db, r.json()["id"])
    detail = api.get(f"/api/accounts/{company.id}").json()
    assert detail["crm_provider"] == "hubspot"
    assert detail["crm_url"].startswith("https://app-eu1.hubspot.com/contacts/4242/record/0-2/")
    assert detail["crm_properties"]["technographic_signals"] == "HubSpot"
    jobs = api.post("/api/crm/sync-all").json()
    assert len(jobs) == 1


def test_unscanned_account_cannot_sync(api, db):
    org = ensure_default_org(db)
    from core.pipeline import get_or_create_company

    c = get_or_create_company(db, org.id, "new.com")
    db.commit()
    assert api.post(f"/api/accounts/{c.id}/sync").status_code == 409
