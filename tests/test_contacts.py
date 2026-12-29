"""M5: personas, contact providers, verifiers, CSV, stage 4 and its API."""

from __future__ import annotations

import asyncio
import json
from urllib.parse import parse_qsl

import httpx
import pytest
from sqlalchemy import select

from adapters.base import ContactCandidate, ContactProvider, EmailVerifier
from adapters.contacts.apollo import ApolloContacts
from adapters.contacts.csv import CsvError, read_contacts_csv
from adapters.contacts.pdl import PdlContacts, build_query
from adapters.crm.hubspot import HubSpotCRM
from adapters.http import ProviderError
from adapters.verify.builtin import BuiltinVerifier
from adapters.verify.services import NeverBounceVerifier, ZeroBounceVerifier
from apps.api.models import tables as m
from apps.api.services import integrations as svc
from core.personas import PersonaSpec, best_persona, coverage, matches, seniority_of
from tests.conftest import requires_db
from tests.fake_hubspot import GOOD_TOKEN, FakeHubSpot


async def _nosleep(_):
    return None


def run(coro):
    return asyncio.run(coro)


MKT = PersonaSpec.of("p1", "Marketing lead", ["marketing", "growth", "demand gen"],
                     ["head", "director", "vp"])
REVOPS = PersonaSpec.of("p2", "RevOps", ["revops", "revenue operations", "sales ops", "crm"])


# --- personas --------------------------------------------------------------------------------

@pytest.mark.parametrize("title,expected", [
    ("VP of Marketing", "vp"), ("Vice President, Growth", "vp"), ("Head of Demand Gen", "head"),
    ("Director, Product Marketing", "director"), ("Chief Marketing Officer", "c_suite"),
    ("CMO", "c_suite"), ("Marketing Manager", "manager"), ("Senior Engineer", "senior"),
    ("Co-founder & CEO", "founder"), ("Growth hacker", None), (None, None),
])
def test_seniority_of(title, expected):
    assert seniority_of(title) == expected


def test_persona_matching_needs_keyword_and_seniority():
    assert matches("Head of Growth", MKT)
    assert matches("VP Marketing", MKT)
    assert not matches("Marketing Manager", MKT)  # wrong seniority
    assert not matches("Head of Engineering", MKT)  # no keyword
    assert not matches("Head of Ecommerce Growthworks", PersonaSpec.of("x", "x", ["crm"]))
    assert matches("RevOps Manager", REVOPS)  # persona without seniority rule
    assert not matches("Director of Sales", REVOPS)
    assert best_persona("Director of Marketing & Growth", [REVOPS, MKT]) is MKT
    assert best_persona("Software Engineer", [REVOPS, MKT]) is None


def test_coverage():
    cov = coverage([MKT, REVOPS], [("c1", "p1"), ("c2", None), ("c3", "p1")])
    assert [(c.persona.name, c.contact_ids) for c in cov] == [
        ("Marketing lead", ["c1", "c3"]), ("RevOps", [])]
    assert [c.covered for c in cov] == [True, False]


# --- Apollo --------------------------------------------------------------------------------

def apollo_fake(people: list[dict], reveals: dict[str, dict], calls: list):
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.headers["x-api-key"] == "ak-test-key-1"
        params = parse_qsl(req.url.query.decode())
        calls.append((req.url.path, params))
        if req.url.path.endswith("/mixed_people/api_search"):
            return httpx.Response(200, json={"people": people, "total_entries": len(people)})
        if req.url.path.endswith("/people/match"):
            pid = dict(params)["id"]
            return httpx.Response(200, json={"person": reveals.get(pid)})
        return httpx.Response(404)
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_apollo_search_is_filtered_and_reveal_spends_only_the_limit():
    people = [{"id": "a", "first_name": "Asha", "has_email": True},
              {"id": "b", "first_name": "Ben", "has_email": False},  # no email: skipped
              {"id": "c", "first_name": "Cy", "has_email": True},
              {"id": "d", "first_name": "Di", "has_email": True}]
    reveals = {
        "a": {"id": "a", "first_name": "Asha", "last_name": "Rao", "title": "Head of Growth",
              "email": "asha@acme.com", "email_status": "verified",
              "linkedin_url": "http://www.linkedin.com/in/asha",
              "organization": {"website_url": "http://www.acme.com"}},
        "c": {"id": "c", "first_name": "Cy", "last_name": "Other", "title": "VP Marketing",
              "email": "cy@other.com", "organization": {"website_url": "https://other.com"}},
        "d": {"id": "d", "first_name": "Di", "last_name": "Lee", "title": "VP Marketing",
              "email": "di@acme.com", "organization": {"website_url": "acme.com"}},
    }
    calls: list = []
    ap = ApolloContacts("ak-test-key-1", client=apollo_fake(people, reveals, calls),
                        sleep=_nosleep)
    out = run(ap.find_contacts("acme.com", ["marketing", "growth"], limit=2,
                               seniority=["head", "vp", "nonsense"]))
    assert [c.email for c in out] == ["asha@acme.com", "di@acme.com"]  # cy@other dropped
    assert out[0].last_name == "Rao" and out[0].provider == "apollo" and out[0].credits == 1
    search = dict.fromkeys(k for k, _ in calls[0][1])
    assert "q_organization_domains_list[]" in search
    sp = [v for k, v in calls[0][1] if k == "person_seniorities[]"]
    assert sp == ["head", "vp"]  # unknown values not sent
    reveal_ids = [dict(p)["id"] for path, p in calls if path.endswith("/people/match")]
    assert reveal_ids == ["a", "c", "d"]  # stopped once 2 usable people were found
    assert all(dict(p)["reveal_phone_number"] == "false" for path, p in calls
               if path.endswith("/people/match"))


def test_apollo_zero_limit_spends_nothing():
    calls: list = []
    ap = ApolloContacts("ak-test-key-1", client=apollo_fake([], {}, calls), sleep=_nosleep)
    assert run(ap.find_contacts("acme.com", ["x"], limit=0)) == [] and calls == []


def test_apollo_bad_key_is_clear():
    client = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: httpx.Response(401, json={"error": "API_KEY_INVALID"})))
    with pytest.raises(ProviderError, match="apollo: HTTP 401.*check the API key"):
        run(ApolloContacts("ak-bad-key-00", client=client, sleep=_nosleep)
            .find_contacts("acme.com", ["x"], limit=1))


# --- PDL ----------------------------------------------------------------------------------

def test_pdl_query_shape():
    q = build_query("acme.com", ["marketing", "demand gen"], ["head", "vp"])
    must = q["bool"]["must"]
    assert must[0] == {"term": {"job_company_website": "acme.com"}}
    assert {"match_phrase": {"job_title": "demand gen"}} in must[1]["bool"]["should"]
    assert must[2] == {"terms": {"job_title_levels": ["director", "vp"]}}


def test_pdl_maps_records_and_handles_free_plan_booleans_and_404():
    seen = []

    def handler(req):
        body = json.loads(req.content)
        seen.append(body)
        assert req.headers["x-api-key"] == "pdl-test-key"
        if body["query"]["bool"]["must"][0]["term"]["job_company_website"] == "none.com":
            return httpx.Response(404, json={"error": {"type": "not_found"}})
        return httpx.Response(200, json={"status": 200, "total": 2, "data": [
            {"id": "x1", "first_name": "Asha", "last_name": "Rao", "job_title": "Head of Growth",
             "work_email": "asha@acme.com", "linkedin_url": "linkedin.com/in/asha"},
            {"id": "x2", "first_name": "Ben", "last_name": "Ko", "job_title": "VP Marketing",
             "work_email": True},
        ]})

    pdl = PdlContacts("pdl-test-key", client=httpx.AsyncClient(
        transport=httpx.MockTransport(handler)), sleep=_nosleep)
    out = run(pdl.find_contacts("acme.com", ["growth"], limit=3))
    assert seen[0]["size"] == 3
    assert out[0].email == "asha@acme.com" and out[0].linkedin_url == "https://linkedin.com/in/asha"
    assert out[1].email is None and out[1].email_status == "hidden"
    assert sum(c.credits for c in out) == 2
    assert run(pdl.find_contacts("none.com", ["growth"], limit=3)) == []


def test_pdl_out_of_credits():
    client = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: httpx.Response(402, json={"error": {"message": "account maximum"}})))
    with pytest.raises(ProviderError) as exc:
        run(PdlContacts("pdl-test-key", client=client, sleep=_nosleep)
            .find_contacts("acme.com", ["x"], limit=1))
    assert exc.value.out_of_credits


# --- verifiers ------------------------------------------------------------------------------

@pytest.mark.parametrize("status,expected", [("valid", "valid"), ("catch-all", "catch_all"),
                                             ("spamtrap", "invalid"), ("do_not_mail", "invalid"),
                                             ("unknown", "unknown"), ("weird", "unknown")])
def test_zerobounce_mapping(status, expected):
    def handler(req):
        q = dict(parse_qsl(req.url.query.decode()))
        assert q["api_key"] == "zb-key-123" and q["email"] == "a@acme.com"
        return httpx.Response(200, json={"address": q["email"], "status": status})
    zb = ZeroBounceVerifier("zb-key-123", client=httpx.AsyncClient(
        transport=httpx.MockTransport(handler)), sleep=_nosleep)
    assert run(zb.verify("a@acme.com")) == expected


@pytest.mark.parametrize("result,expected", [("valid", "valid"), ("disposable", "invalid"),
                                             ("catchall", "catch_all"), ("unknown", "unknown")])
def test_neverbounce_mapping(result, expected):
    def handler(req):
        assert dict(parse_qsl(req.url.query.decode()))["key"] == "nb-key-123"
        return httpx.Response(200, json={"status": "success", "result": result})
    nb = NeverBounceVerifier("nb-key-123", client=httpx.AsyncClient(
        transport=httpx.MockTransport(handler)), sleep=_nosleep)
    assert run(nb.verify("a@acme.com")) == expected


def test_builtin_verifier_never_claims_valid():
    async def mx(domain):
        return {"acme.com": ["mx.acme.com"]}.get(domain, [])
    v = BuiltinVerifier(mx_lookup=mx)
    assert run(v.verify("asha@acme.com")) == "unknown"
    assert run(v.verify("asha@nomx.com")) == "invalid"
    assert run(v.verify("not-an-email")) == "invalid"
    assert run(v.verify("x@mailinator.com")) == "invalid"


def test_builtin_mx_lookup_falls_back_to_address_record(monkeypatch):
    import dns.asyncresolver
    import dns.resolver

    from adapters.verify.builtin import _mx

    zone = {("acme.com", "MX"): "mx.acme.com.", ("noemail.so", "A"): "1.2.3.4",
            ("nullmx.com", "MX"): "."}

    async def resolve(name, rtype, lifetime=5):
        if name == "gone.example":
            raise dns.resolver.NXDOMAIN
        val = zone.get((name, rtype))
        if val is None:
            raise dns.resolver.NoAnswer
        return [type("R", (), {"exchange": val})()] if rtype == "MX" else [val]

    monkeypatch.setattr(dns.asyncresolver, "resolve", resolve)
    assert run(_mx("acme.com")) == ["mx.acme.com"]
    assert run(_mx("noemail.so")) == ["noemail.so"]  # no MX, but an A record
    assert run(_mx("nullmx.com")) == []
    assert run(_mx("gone.example")) == []


# --- CSV -----------------------------------------------------------------------------------

def test_csv_reader_aliases_and_full_name():
    text = ("Company Domain,Name,Job Title,Email\n"
            "acme.com,Asha Rao,Head of Growth,ASHA@acme.com\n"
            "acme.com,,,\n"
            "beta.io,Ben,CTO,\n")
    rows = list(read_contacts_csv(text))
    assert [(ln, d, c.first_name, c.last_name, c.email) for ln, d, c in rows] == [
        (2, "acme.com", "Asha", "Rao", "asha@acme.com"), (4, "beta.io", "Ben", "", None)]
    with pytest.raises(CsvError):
        list(read_contacts_csv("name,email\nx,y\n"))


# --- stage 4 (database) ------------------------------------------------------------------------

class FakeProvider(ContactProvider):
    def __init__(self, name: str, people: dict[str, list[ContactCandidate]],
                 fail: Exception | None = None):
        self.name, self.people, self.fail, self.calls = name, people, fail, []

    async def find_contacts(self, domain, title_keywords, limit=10, seniority=None):
        self.calls.append((domain, tuple(title_keywords), limit))
        if self.fail:
            raise self.fail
        found = self.people.get(title_keywords[0], [])[:limit]
        for c in found:
            c.credits = 1
        return found


class FakeVerifier(EmailVerifier):
    name = "fakeverify"

    def __init__(self, results: dict[str, str]):
        self.results, self.checked = results, []

    async def verify(self, email):
        self.checked.append(email)
        return self.results.get(email, "valid")


def cand(first, last, title, email, provider="apollo"):
    return ContactCandidate(first_name=first, last_name=last, title=title, email=email,
                            provider=provider)


@pytest.fixture
def stage_env(db, monkeypatch):
    """Patch provider/verifier factories; returns a dict tests fill in."""
    env = {"providers": [], "verifier": FakeVerifier({})}
    monkeypatch.setattr(svc, "contact_providers", lambda s, o: env["providers"])
    monkeypatch.setattr(svc, "email_verifier", lambda s, o: env["verifier"])
    return env


def scanned_company(db, domain="acme.com", synced=True):
    from tests.test_crm_sync import scanned
    from tests.test_pipeline import HUBSPOT

    org, company = scanned(db, domain, HUBSPOT)
    if synced:
        svc.run_crm_sync(db, org.id, company.id)
    db.refresh(company)
    return org, company


pytestmark_db = [pytest.mark.integration, requires_db]


@pytest.mark.integration
@requires_db
def test_stage_fills_gaps_within_budget_and_verifies(db, stage_env):
    org, company = scanned_company(db)
    apollo = FakeProvider("apollo", {
        "marketing": [cand("Asha", "Rao", "Head of Growth", "asha@acme.com"),
                      cand("Mo", "Li", "VP Marketing", "mo@acme.com")],
        "revops": [cand("Ravi", "N", "RevOps Lead", "ravi@acme.com")]})
    pdl = FakeProvider("pdl", {})
    stage_env["providers"] = [apollo, pdl]
    stage_env["verifier"] = FakeVerifier({"ravi@acme.com": "invalid"})
    res = svc.run_contacts_for(db, org.id, company.id)
    assert res.added == 2 and res.credits_used == 2 and res.verified == 2
    assert apollo.calls[0] == ("acme.com", ("marketing", "growth", "demand gen"), 1)
    # RevOps: Apollo's only person is invalid, so PDL is asked next
    assert pdl.calls and pdl.calls[0][1][0] == "revops"
    rows = {c.email: c for c in db.scalars(select(m.Contact))}
    assert rows["asha@acme.com"].email_status == "valid"
    assert rows["ravi@acme.com"].email_status == "invalid"
    cov = {c["persona"]: c["covered"] for c in res.coverage}
    assert cov == {"Marketing lead": True, "RevOps": False}  # invalid email doesn't cover
    # local CRM: usable contacts get a CRM id, the invalid one doesn't
    assert rows["asha@acme.com"].crm_provider == "local" and rows["ravi@acme.com"].crm_id is None
    assert res.pushed_to_crm == 1


@pytest.mark.integration
@requires_db
def test_stage_respects_credit_budget(db, stage_env):
    org, company = scanned_company(db)
    row = db.get(m.IcpSettings, org.id)
    row.contacts_max_credits, row.contacts_per_persona = 1, 2
    db.commit()
    apollo = FakeProvider("apollo", {"marketing": [cand("A", "A", "Head of Growth", "a@acme.com"),
                                                   cand("B", "B", "VP Growth", "b@acme.com")]})
    stage_env["providers"] = [apollo]
    res = svc.run_contacts_for(db, org.id, company.id)
    assert res.credits_used == 1 and res.budget_exhausted
    assert len(apollo.calls) == 1 and apollo.calls[0][2] == 1


@pytest.mark.integration
@requires_db
def test_stage_rerun_is_idempotent_and_skips_covered_personas(db, stage_env):
    org, company = scanned_company(db)
    apollo = FakeProvider("apollo", {"marketing": [cand("A", "A", "Head of Growth", "a@acme.com")],
                                     "revops": [cand("R", "R", "RevOps Lead", "r@acme.com")]})
    stage_env["providers"] = [apollo]
    svc.run_contacts_for(db, org.id, company.id)
    again = svc.run_contacts_for(db, org.id, company.id)
    assert again.added == 0 and again.credits_used == 0 and again.verified == 0
    assert len(apollo.calls) == 2  # only the first run asked
    assert db.scalar(select(m.Contact).where(m.Contact.email == "a@acme.com").limit(1))


@pytest.mark.integration
@requires_db
def test_provider_error_is_reported_and_next_provider_used(db, stage_env):
    org, company = scanned_company(db)
    broken = FakeProvider("apollo", {}, fail=ProviderError("apollo", "HTTP 402", 402,
                                                           out_of_credits=True))
    pdl = FakeProvider("pdl", {"marketing": [cand("A", "A", "Head of Growth", "a@acme.com",
                                                  provider="pdl")]})
    stage_env["providers"] = [broken, pdl]
    res = svc.run_contacts_for(db, org.id, company.id)
    assert res.added == 1 and any("402" in e for e in res.errors)


@pytest.mark.integration
@requires_db
def test_no_providers_still_maps_and_verifies(db, stage_env):
    org, company = scanned_company(db)
    db.add(m.Contact(org_id=org.id, company_id=company.id, first_name="Asha", last_name="Rao",
                     title="Head of Growth", email="asha@acme.com", source="csv"))
    db.commit()
    res = svc.run_contacts_for(db, org.id, company.id, use_providers=False)
    assert res.credits_used == 0 and res.verified == 1 and res.coverage[0]["covered"]


@pytest.fixture
def fake_hs(monkeypatch):
    fake = FakeHubSpot()

    def factory(token, **kw):
        return HubSpotCRM(token, client=fake.client(), sleep=_nosleep, **kw)

    monkeypatch.setattr(svc, "make_hubspot", factory)
    return fake


@pytest.mark.integration
@requires_db
def test_hubspot_pulls_existing_contacts_and_pushes_tagged_new_ones(db, stage_env, fake_hs):
    from core.pipeline import ensure_default_org

    svc.connect_hubspot(db, ensure_default_org(db), GOOD_TOKEN)
    org, company = scanned_company(db)
    hs_company = company.crm_id
    existing = fake_hs.add_contact(hs_company, firstname="Ravi", lastname="N",
                                   jobtitle="Head of RevOps", email="ravi@acme.com")
    apollo = FakeProvider("apollo", {"marketing": [cand("Asha", "Rao", "Head of Growth",
                                                        "asha@acme.com")],
                                     "revops": [cand("X", "Y", "RevOps", "x@acme.com")]})
    stage_env["providers"] = [apollo]
    res = svc.run_contacts_for(db, org.id, company.id)
    assert res.from_crm == 1 and res.added == 1
    assert [c[1][0] for c in apollo.calls] == ["marketing"]  # RevOps already covered by CRM
    new = next(i for i, c in fake_hs.contacts.items() if c.get("email") == "asha@acme.com")
    assert fake_hs.contacts[new]["signalscout_source"] == "signalscout"
    assert (new, hs_company) in fake_hs.assoc
    assert "signalscout_source" not in fake_hs.contacts[existing]  # human's contact untouched
    ravi = db.scalars(select(m.Contact).where(m.Contact.email == "ravi@acme.com")).one()
    assert ravi.source == "crm" and ravi.crm_id == existing


@pytest.mark.integration
@requires_db
def test_hubspot_without_contact_schema_scope_pushes_untagged(db, stage_env, fake_hs):
    from core.pipeline import ensure_default_org

    svc.connect_hubspot(db, ensure_default_org(db), GOOD_TOKEN)
    org, company = scanned_company(db)
    fake_hs.deny_contact_schema = True
    stage_env["providers"] = [FakeProvider("apollo", {
        "marketing": [cand("Asha", "Rao", "Head of Growth", "asha@acme.com")]})]
    res = svc.run_contacts_for(db, org.id, company.id)
    assert res.pushed_to_crm == 1 and not res.errors
    [c] = fake_hs.contacts.values()
    assert "signalscout_source" not in c


# --- API -------------------------------------------------------------------------------------

@pytest.mark.integration
@requires_db
def test_buying_group_and_find_contacts_api(api, db, stage_env):
    org, company = scanned_company(db)
    r = api.get(f"/api/accounts/{company.id}/contacts").json()
    assert r["contacts"] == [] and [c["persona"] for c in r["coverage"]] == [
        "Marketing lead", "RevOps"]
    job = api.post(f"/api/accounts/{company.id}/find-contacts", json={"use_providers": False})
    assert job.status_code == 202 and job.json()["stage"] == "contacts"
    assert job.json()["payload_json"]["use_providers"] is False


@pytest.mark.integration
@requires_db
def test_find_contacts_needs_personas(api, db):
    org, company = scanned_company(db)
    for p in api.get("/api/personas").json():
        assert api.delete(f"/api/personas/{p['id']}").status_code == 204
    assert api.post(f"/api/accounts/{company.id}/find-contacts").status_code == 409


@pytest.mark.integration
@requires_db
def test_csv_import_and_contact_list_and_persona_remap(api, db):
    org, company = scanned_company(db)
    csv_text = ("domain,first_name,last_name,title,email\n"
                "acme.com,Asha,Rao,Head of Growth,asha@acme.com\n"
                "unknown.io,Bo,Ko,CTO,bo@unknown.io\n"
                "not a domain,X,Y,Z,\n")
    r = api.post("/api/contacts/import", files={"file": ("c.csv", csv_text, "text/csv")}).json()
    assert r["added"] == 1 and r["unmatched_domains"] == ["unknown.io"] and len(r["errors"]) == 1
    again = api.post("/api/contacts/import", files={"file": ("c.csv", csv_text, "text/csv")})
    assert again.json()["updated"] == 1 and again.json()["added"] == 0
    lst = api.get("/api/contacts?q=asha").json()
    assert lst["total"] == 1 and lst["items"][0]["persona"] == "Marketing lead"
    assert lst["items"][0]["company_domain"] == "acme.com" and lst["items"][0]["source"] == "csv"
    # editing a persona re-maps contacts
    mkt = next(p for p in api.get("/api/personas").json() if p["name"] == "Marketing lead")
    api.put(f"/api/personas/{mkt['id']}", json={**mkt, "seniority": ["vp"]})
    assert api.get("/api/contacts?q=asha").json()["items"][0]["persona"] is None
    cid = lst["items"][0]["id"]
    assert api.get(f"/api/contacts/{cid}/facts").json() == []


@pytest.mark.integration
@requires_db
def test_contact_settings_api(api, db):
    assert api.get("/api/contact-settings").json() == {
        "auto": False, "min_score": 30, "per_persona": 1, "max_credits": 10}
    r = api.put("/api/contact-settings", json={"auto": True, "min_score": 40, "per_persona": 2,
                                                "max_credits": 25})
    assert r.status_code == 200 and api.get("/api/contact-settings").json()["max_credits"] == 25
    assert api.put("/api/contact-settings", json={"per_persona": 9}).status_code == 422


@pytest.mark.integration
@requires_db
def test_provider_keys_api_validates_without_storing_bad_keys(api, db, monkeypatch):
    class Checker:
        def __init__(self, key):
            self.key = key

        async def search(self, *a, **k):
            if self.key != "good-key-123":
                raise ProviderError("apollo", "HTTP 401 (check the API key)", 401)
            return []

        async def aclose(self):
            pass

    monkeypatch.setattr(svc, "make_provider", lambda name, key: Checker(key))
    bad = api.post("/api/integrations/providers/apollo", json={"api_key": "bad-key-1234"})
    assert bad.status_code == 400
    assert not any(p["connected"] for p in api.get("/api/integrations/providers").json())
    ok = api.post("/api/integrations/providers/apollo", json={"api_key": "good-key-123"})
    assert ok.status_code == 201 and "good-key-123" not in ok.text
    provs = {p["provider"]: p for p in api.get("/api/integrations/providers").json()}
    assert provs["apollo"]["connected"] and provs["apollo"]["details"] == {"validated": True}
    assert "good-key-123" not in str(provs)
    zb = api.post("/api/integrations/providers/zerobounce", json={"api_key": "zb-key-12345"})
    assert zb.status_code == 201
    assert api.post("/api/integrations/providers/nope", json={"api_key": "x" * 10}).status_code \
        == 404


@pytest.mark.integration
@requires_db
def test_auto_contacts_job_only_when_enabled_and_hot(db, stage_env, monkeypatch):
    from core.pipeline import contacts_job_for, crm_sync_job_for, ensure_default_org

    org = ensure_default_org(db)
    _, company = scanned_company(db, synced=False)
    company.score = 45
    db.commit()
    parent = m.Job(org_id=org.id, idempotency_key="score:x", stage="score", status="succeeded",
                   attempts=1, payload_json={"company_id": str(company.id)}, result_json={})
    db.add(parent)
    db.commit()
    sync_job, _ = crm_sync_job_for(db, parent)
    assert contacts_job_for(db, sync_job) is None  # auto is off by default
    row = db.get(m.IcpSettings, org.id)
    row.contacts_auto = True
    db.commit()
    assert contacts_job_for(db, sync_job) is None  # no provider connected
    db.add(m.Integration(org_id=org.id, kind="contacts", provider="apollo", status="connected",
                         config_json_encrypted="x"))
    db.commit()
    job, created = contacts_job_for(db, sync_job)
    assert created and job.stage == "contacts"
    company.score = 10
    db.commit()
    assert contacts_job_for(db, sync_job) is None  # below min score
