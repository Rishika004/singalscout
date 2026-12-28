"""detect -> score against a real Postgres, with a fake web (no network)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from apps.api.models import tables as m
from core.detect import DetectionResult, Page, match_all
from core.pipeline import (
    ScanFailed,
    detect_job_key,
    ensure_default_org,
    get_or_create_job,
    run_detect_job,
    run_score_job,
    scan_company,
    score_company,
    score_job_for,
)
from tests.conftest import fixture_html, requires_db

pytestmark = [pytest.mark.integration, requires_db]

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def site(*snippets: str, mx=(), home_ok=True):
    """Fake detector: one home page made of the given HTML snippets."""
    calls = []

    def detector(domain, signatures):
        calls.append(domain)
        html = "<html>" + "".join(snippets) + "</html>"
        page = Page(f"https://{domain}/", 200 if home_ok else None, html,
                    error=None if home_ok else "ConnectError")
        r = DetectionResult(domain=domain, pages=[page], mx=list(mx))
        if not home_ok:
            r.errors.append("ConnectError")
        match_all(signatures, r)
        return r

    detector.calls = calls
    return detector


HUBSPOT = '<script src="//js.hs-scripts.com/42.js"></script>'
INTERCOM = '<script>window.intercomSettings = {}</script>'
SFDC = '<form action="https://webto.salesforce.com/servlet/servlet.WebToLead">'


class Snaps:
    def __init__(self):
        self.saved = {}

    def __call__(self, key, html):
        self.saved[key] = html


def test_default_org_is_seeded_from_section_15(db):
    org = ensure_default_org(db)
    assert ensure_default_org(db).id == org.id  # idempotent
    defs = db.scalars(select(m.SignalDefinition).where(m.SignalDefinition.org_id == org.id))
    got = {(d.technology, d.kind.value, d.weight) for d in defs}
    assert ("HubSpot", "target", 30) in got and ("Salesforce", "disqualify", 0) in got
    assert db.get(m.IcpSettings, org.id).rescan_days == 7
    assert db.scalar(select(func.count()).select_from(m.Persona)) == 2


def test_scan_stores_evidenced_signals_snapshots_and_score(db):
    org = ensure_default_org(db)
    snaps = Snaps()
    out = scan_company(db, org.id, "Acme.com", detector=site(HUBSPOT, INTERCOM),
                       store_snapshot=snaps, now=T0)
    assert out.status == "scanned"
    company = db.scalars(select(m.Company).where(m.Company.domain == "acme.com")).one()
    sigs = {s.technology: s for s in db.scalars(select(m.Signal))}
    assert set(sigs) == {"HubSpot", "Intercom"}  # only library technologies
    assert sigs["HubSpot"].evidence == "js.hs-scripts.com/42.js"
    assert sigs["HubSpot"].source == "https://acme.com/"
    assert not sigs["HubSpot"].is_new  # first scan has no baseline
    snap = db.scalars(select(m.ScanSnapshot)).one()
    assert snap.s3_key in snaps.saved and snap.status_code == 200
    assert company.last_scanned_at == T0

    result = score_company(db, company.id)
    assert result.score == 30 + 15 + 10  # targets + integration bonus (HubSpot)
    db.refresh(company)
    assert company.score == 55
    assert {r["kind"] for r in company.score_reasons_json} >= {"target", "integration"}


def test_rescan_within_rescan_days_is_skipped(db):
    org = ensure_default_org(db)
    det = site(HUBSPOT)
    scan_company(db, org.id, "acme.com", detector=det, store_snapshot=Snaps(), now=T0)
    out = scan_company(db, org.id, "acme.com", detector=det, store_snapshot=Snaps(),
                       now=T0 + timedelta(days=2))
    assert out.status == "skipped" and "rescan_days=7" in out.reason
    assert det.calls == ["acme.com"]  # no second fetch


def test_new_signal_detection_and_removed_signals(db):
    org = ensure_default_org(db)
    scan_company(db, org.id, "acme.com", detector=site(HUBSPOT), store_snapshot=Snaps(),
                 now=T0)
    out = scan_company(db, org.id, "acme.com", detector=site(INTERCOM), store_snapshot=Snaps(),
                       now=T0 + timedelta(days=8))
    assert out.new_signals == ["Intercom"]
    sigs = {s.technology: s for s in db.scalars(select(m.Signal))}
    assert sigs["Intercom"].is_new and sigs["Intercom"].first_seen_at == T0 + timedelta(days=8)
    # HubSpot vanished: history kept, but it is no longer current or new
    assert sigs["HubSpot"].last_seen_at == T0 and not sigs["HubSpot"].is_new

    company = db.scalars(select(m.Company)).one()
    result = score_company(db, company.id)
    assert result.score == 15 + 20  # Intercom + new-signal bonus; HubSpot not counted

    # forced rescan with the same tech: no longer new
    scan_company(db, org.id, "acme.com", detector=site(INTERCOM), store_snapshot=Snaps(),
                 now=T0 + timedelta(days=9), force=True)
    assert not db.scalars(select(m.Signal).where(m.Signal.technology == "Intercom")).one().is_new


def test_disqualified_account_scores_negative(db):
    org = ensure_default_org(db)
    scan_company(db, org.id, "big.com", detector=site(HUBSPOT, SFDC), store_snapshot=Snaps(),
                 now=T0)
    company = db.scalars(select(m.Company)).one()
    assert score_company(db, company.id).score == 30 + 10 - 100


def test_unreachable_site_raises_and_keeps_last_scan(db):
    org = ensure_default_org(db)
    with pytest.raises(ScanFailed):
        scan_company(db, org.id, "down.com", detector=site(home_ok=False),
                     store_snapshot=Snaps(), now=T0)
    company = db.scalars(select(m.Company).where(m.Company.domain == "down.com")).one()
    assert company.last_scanned_at is None


def test_blocked_site_fails_without_retry_and_says_why(db):
    org = ensure_default_org(db)

    def waf(domain, signatures):
        return DetectionResult(domain=domain, pages=[Page(f"https://www.{domain}/", 403, "no")])

    with pytest.raises(ScanFailed, match="HTTP 403") as exc:
        scan_company(db, org.id, "blocked.com", detector=waf, store_snapshot=Snaps(), now=T0)
    assert exc.value.retryable is False

    def overloaded(domain, signatures):
        return DetectionResult(domain=domain, pages=[Page(f"https://{domain}/", 503, "busy")])

    with pytest.raises(ScanFailed) as exc:
        scan_company(db, org.id, "busy.com", detector=overloaded, store_snapshot=Snaps(), now=T0)
    assert exc.value.retryable is True


def test_snapshot_failure_does_not_lose_signals(db):
    org = ensure_default_org(db)

    def broken_store(key, html):
        raise ConnectionError("minio down")

    out = scan_company(db, org.id, "acme.com", detector=site(HUBSPOT),
                       store_snapshot=broken_store, now=T0)
    assert any("snapshot" in e for e in out.errors)
    assert db.scalars(select(m.Signal)).one().technology == "HubSpot"
    assert db.scalars(select(m.ScanSnapshot)).one().s3_key is None


def test_jobs_are_idempotent(db):
    org = ensure_default_org(db)
    key = detect_job_key(org.id, "acme.com", day=T0)
    job, created = get_or_create_job(db, org.id, key, "detect", {"domain": "acme.com"})
    again, created_again = get_or_create_job(db, org.id, key, "detect", {"domain": "acme.com"})
    assert created and not created_again and again.id == job.id

    det = site(HUBSPOT)
    job = run_detect_job(db, job.id, detector=det, store_snapshot=Snaps(), now=T0)
    assert job.status == "succeeded" and job.attempts == 1 and job.latency_ms is not None
    assert job.result_json["signals"][0]["technology"] == "HubSpot"
    # duplicate delivery of the same job does nothing
    job = run_detect_job(db, job.id, detector=det, store_snapshot=Snaps(), now=T0)
    assert job.attempts == 1 and det.calls == ["acme.com"]

    sjob, _ = score_job_for(db, job)
    assert score_job_for(db, job)[0].id == sjob.id
    sjob = run_score_job(db, sjob.id)
    assert sjob.status == "succeeded" and sjob.result_json["score"] == 40
    assert job.company_id == sjob.company_id


def test_failed_job_records_error_and_can_retry(db):
    org = ensure_default_org(db)
    job, _ = get_or_create_job(db, org.id, detect_job_key(org.id, "down.com", day=T0),
                               "detect", {"domain": "down.com"})
    with pytest.raises(ScanFailed):
        run_detect_job(db, job.id, detector=site(home_ok=False), store_snapshot=Snaps(), now=T0)
    db.refresh(job)
    assert job.status == "failed" and "ConnectError" in job.error and job.attempts == 1
    assert job.result_json == {"retryable": True}
    job = run_detect_job(db, job.id, detector=site(HUBSPOT), store_snapshot=Snaps(), now=T0)
    assert job.status == "succeeded" and job.attempts == 2


def test_force_key_is_distinct_from_daily_key(db):
    org = ensure_default_org(db)
    daily = detect_job_key(org.id, "acme.com", day=T0)
    assert daily == detect_job_key(org.id, "acme.com", day=T0)
    assert detect_job_key(org.id, "acme.com", day=T0, force=True) != daily


def test_fixture_site_end_to_end(db):
    """The realistic fixture page yields exactly the library techs it contains."""
    org = ensure_default_org(db)
    html = fixture_html("acme_home.html")
    scan_company(db, org.id, "acme.com", detector=site(html), store_snapshot=Snaps(), now=T0)
    assert {s.technology for s in db.scalars(select(m.Signal))} == {
        "HubSpot", "Intercom", "Google Tag Manager"}
