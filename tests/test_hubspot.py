"""HubSpot adapter against the strict fake (no network, no database)."""

from __future__ import annotations

import asyncio

import pytest

from adapters.crm.hubspot import PROPERTIES, HubSpotCRM, HubSpotError
from tests.fake_hubspot import GOOD_TOKEN, FakeHubSpot


async def _nosleep(_):
    return None


def crm_for(fake: FakeHubSpot, token: str = GOOD_TOKEN, **kw) -> HubSpotCRM:
    return HubSpotCRM(token, client=fake.client(), sleep=_nosleep, **kw)


def run(coro):
    return asyncio.run(coro)


PROPS = {"technographic_signals": "HubSpot;Intercom", "technographic_score": "55",
         "technographic_last_scanned": "2026-12-29T09:00:00.000Z",
         "technographic_new_signal": "false"}


def test_ensure_properties_creates_group_and_all_four():
    fake = FakeHubSpot()
    crm = crm_for(fake)
    run(crm.ensure_properties(["Intercom", "HubSpot"]))
    assert "signalscout" in fake.groups
    for name, spec in PROPERTIES.items():
        assert fake.props[name]["type"] == spec["type"]
        assert fake.props[name]["groupName"] == "signalscout"
    assert fake.props["technographic_signals"]["fieldType"] == "checkbox"
    assert [o["value"] for o in fake.props["technographic_signals"]["options"]] == [
        "HubSpot", "Intercom"]
    assert crm.known_options == {"HubSpot", "Intercom"}


def test_ensure_properties_is_idempotent_and_adds_missing_options():
    fake = FakeHubSpot()
    run(crm_for(fake).ensure_properties(["HubSpot"]))
    # a fresh adapter (no cache) on an already-set-up portal
    crm = crm_for(fake)
    run(crm.ensure_properties(["HubSpot", "Stripe"]))
    values = [o["value"] for o in fake.props["technographic_signals"]["options"]]
    assert values == ["HubSpot", "Stripe"]  # old options kept, new one appended
    n = len(fake.requests)
    run(crm.ensure_properties(["Stripe"]))  # already known: no API calls
    assert len(fake.requests) == n


def test_upsert_creates_then_reuses_id_and_finds_www_domain():
    fake = FakeHubSpot()
    crm = crm_for(fake)
    run(crm.ensure_properties(["HubSpot", "Intercom"]))
    cid = run(crm.upsert_company("acme.com", PROPS, name="Acme"))
    assert fake.companies[cid]["technographic_signals"] == "HubSpot;Intercom"
    assert fake.companies[cid]["name"] == "Acme" and fake.companies[cid]["domain"] == "acme.com"
    assert run(crm.upsert_company("acme.com", {**PROPS, "technographic_score": "60"},
                                  crm_id=cid)) == cid
    assert fake.companies[cid]["technographic_score"] == "60"
    assert len(fake.companies) == 1

    existing = fake.add_company("www.beta.io", "Beta")  # created by a human in HubSpot
    assert run(crm.upsert_company("beta.io", PROPS)) == existing
    assert fake.companies[existing]["name"] == "Beta"  # we don't overwrite their name


def test_deleted_company_is_found_or_recreated():
    fake = FakeHubSpot()
    crm = crm_for(fake)
    run(crm.ensure_properties(["HubSpot", "Intercom"]))
    new_id = run(crm.upsert_company("acme.com", PROPS, crm_id="999999"))
    assert new_id != "999999" and fake.companies[new_id]["domain"] == "acme.com"


def test_note_is_attached_to_company():
    fake = FakeHubSpot()
    crm = crm_for(fake)
    run(crm.ensure_properties(["HubSpot", "Intercom"]))
    cid = run(crm.upsert_company("acme.com", PROPS))
    nid = run(crm.log_activity(cid, "<p>hello</p>", timestamp="2026-12-29T09:00:00.000Z"))
    assert fake.notes == [{"id": nid, "company_id": cid, "hs_timestamp": "2026-12-29T09:00:00.000Z",
                           "hs_note_body": "<p>hello</p>"}]


def test_rate_limit_is_retried():
    fake = FakeHubSpot(rate_limit_first=2)
    details = run(crm_for(fake).account_details())
    assert details["portalId"] == 4242
    assert fake.requests.count("GET /account-info/v3/details") == 3


def test_bad_token_is_a_clear_non_retryable_error():
    fake = FakeHubSpot()
    with pytest.raises(HubSpotError, match="HTTP 401.*check the token") as exc:
        run(crm_for(fake, token="pat-wrong-token-000").account_details())
    assert exc.value.status == 401 and not exc.value.retryable


def test_writing_unknown_option_fails_loudly():
    """Why ensure_properties runs before every upsert: HubSpot rejects unknown options."""
    fake = FakeHubSpot()
    crm = crm_for(fake)
    run(crm.ensure_properties(["HubSpot"]))
    with pytest.raises(HubSpotError, match="not valid options"):
        run(crm.upsert_company("acme.com", PROPS))  # Intercom is not an option yet


def test_record_url_uses_portal_and_ui_domain():
    fake = FakeHubSpot()
    crm = crm_for(fake)
    assert crm.record_url("1") is None
    run(crm.account_details())
    assert crm.record_url("1001") == "https://app-eu1.hubspot.com/contacts/4242/record/0-2/1001"


def test_empty_token_rejected():
    with pytest.raises(ValueError):
        HubSpotCRM("")
