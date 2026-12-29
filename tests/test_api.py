"""§9 endpoints for M2, on a real Postgres with a fake queue and a fake web."""

from __future__ import annotations

import io
from datetime import UTC, datetime

import pytest

from apps.api.routers import library as library_router
from core.detect import DetectionResult, Page, match_all
from core.pipeline import ensure_default_org, run_detect_job, run_score_job, score_job_for
from tests.conftest import requires_db

pytestmark = [pytest.mark.integration, requires_db]

HUBSPOT = '<script src="//js.hs-scripts.com/42.js"></script>'
INTERCOM = '<script>window.intercomSettings = {}</script>'


def fake_detector(pages: dict[str, str]):
    def detector(domain, signatures):
        r = DetectionResult(domain=domain, pages=[Page(f"https://{domain}/", 200,
                                                       pages.get(domain, "<html></html>"))])
        match_all(signatures, r)
        return r

    return detector


def run_queued(api, db, pages):
    """Play the worker: run each queued detect job, then its score job."""
    for job_id in list(api.queued):
        job = run_detect_job(db, job_id, detector=fake_detector(pages),
                             store_snapshot=lambda k, h: None, now=datetime.now(UTC))
        if job.status == "succeeded":
            run_score_job(db, score_job_for(db, job)[0].id)
    api.queued.clear()


def test_me_reports_single_workspace(api):
    body = api.get("/api/me").json()
    assert body["org"]["name"] == "Demo workspace"


def test_scan_queues_one_job_per_domain_per_day(api):
    r = api.post("/api/accounts/scan",
                 json={"domains": ["acme.com", "https://www.ACME.com/", "not a domain"]})
    assert r.status_code == 202
    items = r.json()
    assert [i["status"] for i in items] == ["invalid", "queued"] or \
        [i["status"] for i in items] == ["queued", "invalid"]
    assert len(api.queued) == 1
    again = api.post("/api/accounts/scan", json={"domains": ["acme.com"]}).json()
    assert again[0]["job_id"] == next(i for i in items if i["status"] == "queued")["job_id"]
    assert len(api.queued) == 1  # same day: not re-enqueued


def test_scan_then_browse_accounts(api, db):
    api.post("/api/accounts/scan", json={"domains": ["acme.com", "beta.io", "plain.org"]})
    run_queued(api, db, {"acme.com": HUBSPOT + INTERCOM, "beta.io": INTERCOM})

    page = api.get("/api/accounts").json()
    assert page["total"] == 3
    assert [a["domain"] for a in page["items"]] == ["acme.com", "beta.io", "plain.org"]
    acme = page["items"][0]
    assert acme["score"] == 55 and set(acme["technologies"]) == {"HubSpot", "Intercom"}

    assert [a["domain"] for a in api.get("/api/accounts?tech=hubspot").json()["items"]] == [
        "acme.com"]
    assert api.get("/api/accounts?min_score=20").json()["total"] == 1
    assert api.get("/api/accounts?q=beta").json()["items"][0]["domain"] == "beta.io"

    detail = api.get(f"/api/accounts/{acme['id']}").json()
    hub = next(s for s in detail["signals"] if s["technology"] == "HubSpot")
    assert hub["evidence"] == "js.hs-scripts.com/42.js" and hub["current"]
    assert {r["kind"] for r in detail["score_reasons"]} >= {"target", "integration"}
    assert {j["stage"] for j in detail["jobs"]} == {"detect", "score"}
    assert detail["snapshots"][0]["url"] == "https://acme.com/"

    jobs = api.get("/api/jobs?stage=detect").json()
    assert len(jobs) == 3 and all(j["status"] == "succeeded" for j in jobs)
    assert api.get(f"/api/jobs/{jobs[0]['id']}").json()["id"] == jobs[0]["id"]


def test_rescan_forces_a_new_job(api, db):
    api.post("/api/accounts/scan", json={"domains": ["acme.com"]})
    run_queued(api, db, {"acme.com": HUBSPOT})
    acc = api.get("/api/accounts").json()["items"][0]
    r = api.post(f"/api/accounts/{acc['id']}/rescan")
    assert r.status_code == 202 and r.json()["status"] == "queued"
    run_queued(api, db, {"acme.com": HUBSPOT + INTERCOM})
    acc = api.get(f"/api/accounts/{acc['id']}").json()
    assert acc["new_signals"] == ["Intercom"]
    assert api.get("/api/accounts?new_signal=true").json()["total"] == 1


def test_signal_definitions_crud_rescores(api, db):
    api.post("/api/accounts/scan", json={"domains": ["acme.com"]})
    run_queued(api, db, {"acme.com": HUBSPOT + INTERCOM})
    defs = api.get("/api/signals/definitions").json()
    assert {(d["technology"], d["kind"]) for d in defs} >= {("HubSpot", "target"),
                                                            ("Salesforce", "disqualify")}
    intercom = next(d for d in defs if d["technology"] == "Intercom")
    assert intercom["builtin"]

    r = api.put(f"/api/signals/definitions/{intercom['id']}",
                json={**intercom, "weight": 50})
    assert r.status_code == 200
    assert api.get("/api/accounts").json()["items"][0]["score"] == 30 + 50 + 10

    assert api.delete(f"/api/signals/definitions/{intercom['id']}").status_code == 204
    assert api.get("/api/accounts").json()["items"][0]["score"] == 30 + 10


def test_definition_validation(api):
    dup = api.post("/api/signals/definitions", json={"technology": "HubSpot", "kind": "target"})
    assert dup.status_code == 409
    unknown = api.post("/api/signals/definitions", json={"technology": "MyCRM"})
    assert unknown.status_code == 422 and "patterns_json" in unknown.text
    bad = api.post("/api/signals/definitions",
                   json={"technology": "MyCRM", "patterns_json": {"html": ["(a+)+"]}})
    assert bad.status_code == 422
    ok = api.post("/api/signals/definitions", json={
        "technology": "MyCRM", "kind": "target", "weight": 12,
        "patterns_json": {"html": [r"cdn\.mycrm\.io/track\.js"]}})
    assert ok.status_code == 201 and ok.json()["category"] == "Custom"
    stripe = api.post("/api/signals/definitions", json={"technology": "Stripe", "weight": 5})
    assert stripe.status_code == 201 and stripe.json()["category"] == "Payments"


def test_custom_signal_is_detected(api, db):
    api.post("/api/signals/definitions", json={
        "technology": "MyCRM", "weight": 12,
        "patterns_json": {"html": [r"cdn\.mycrm\.io/track\.js"]}})
    api.post("/api/accounts/scan", json={"domains": ["acme.com"]})
    run_queued(api, db, {"acme.com": '<script src="https://cdn.mycrm.io/track.js"></script>'})
    acc = api.get("/api/accounts").json()["items"][0]
    assert acc["technologies"] == ["MyCRM"] and acc["score"] == 12


def test_icp_get_put_and_formula(api, db):
    icp = api.get("/api/icp").json()
    assert icp["firmographics"]["employees"] == [20, 500]
    assert "30×[HubSpot]" in icp["formula"]
    api.post("/api/accounts/scan", json={"domains": ["acme.com"]})
    run_queued(api, db, {"acme.com": HUBSPOT})
    new = {**icp, "integration_bonus": 0, "firmographics": {"countries": ["in"]}}
    out = api.put("/api/icp", json=new).json()
    assert out["rescored_accounts"] == 1
    assert out["firmographics"]["countries"] == ["IN"]
    assert api.get("/api/accounts").json()["items"][0]["score"] == 30


def test_personas(api):
    assert {p["name"] for p in api.get("/api/personas").json()} == {"Marketing lead", "RevOps"}
    r = api.post("/api/personas", json={"name": "CFO", "title_keywords": ["finance"]})
    assert r.status_code == 201 and r.json()["title_keywords"] == ["finance"]


def test_csv_import_sets_firmographics_and_queues(api, db):
    csv_text = ("Domain,Name,Employees,Country,Industry\n"
                "acme.com,Acme Inc,120,in,Fintech\n"
                "bad domain,,,,\n"
                "beta.io,,lots,US,\n")
    r = api.post("/api/accounts/import",
                 files={"file": ("accounts.csv", io.BytesIO(csv_text.encode()), "text/csv")})
    body = r.json()
    assert r.status_code == 200, body
    assert body["imported"] == 2 and len(body["errors"]) == 2
    assert len(api.queued) == 2
    run_queued(api, db, {"acme.com": HUBSPOT})
    acme = next(a for a in api.get("/api/accounts").json()["items"] if a["domain"] == "acme.com")
    assert acme["name"] == "Acme Inc" and acme["employees"] == 120 and acme["country"] == "IN"
    # 30 HubSpot + 10 integration + 10 employees fit + 10 country fit
    assert acme["score"] == 60


def test_signal_test_box_stores_nothing(api, monkeypatch):
    async def fake_detect(domain, sigs, **kw):
        r = DetectionResult(domain="acme.com", pages=[Page("https://acme.com/", 200, HUBSPOT)])
        match_all(sigs, r)
        return r

    monkeypatch.setattr(library_router, "detect", fake_detect)
    body = api.post("/api/signals/test", json={"domain": "acme.com"}).json()
    assert body["signals"] == [{"technology": "HubSpot", "category": "CRM / Marketing automation",
                                "source": "https://acme.com/",
                                "evidence": "js.hs-scripts.com/42.js", "match": [0, 23]}]
    assert api.get("/api/accounts").json()["total"] == 0


def test_unknown_account_404(api):
    assert api.get("/api/accounts/00000000-0000-0000-0000-000000000000").status_code == 404


def test_catalog_marks_library_entries(api, db):
    ensure_default_org(db)
    cat = {c["technology"]: c for c in api.get("/api/signals/catalog").json()}
    assert cat["HubSpot"]["in_library"] and not cat["Stripe"]["in_library"]
    assert cat["Stripe"]["patterns"]["html"]
