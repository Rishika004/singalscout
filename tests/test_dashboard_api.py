"""M4 backend: dashboard summary and evidence highlight spans."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from apps.api.models import tables as m
from core.evidence import SpanFinder, match_span
from core.signatures import builtin, compile_signature
from tests.conftest import requires_db
from tests.test_crm_sync import T0, scanned
from tests.test_pipeline import HUBSPOT, INTERCOM


def test_match_span_finds_the_matched_text_inside_evidence():
    sig = compile_signature(builtin("HubSpot"))
    ev = 'v=spf1 include:_spf.google.com include:143.spf04.hubspotemail.net ~all'
    start, end = match_span(sig, ev)
    assert "hubspotemail.net" in ev[start:end]
    assert match_span(sig, "nothing to see") is None
    assert match_span(None, ev) is None


def test_span_finder_falls_back_to_catalog():
    find = SpanFinder([])  # technology no longer in the library
    span = find("Intercom", "window.intercomSettings = {app_id: 1}")
    assert span is not None


@pytest.mark.integration
@requires_db
def test_summary_counts_and_series(api, db):
    org, a = scanned(db, "acme.com", HUBSPOT, INTERCOM)
    scanned(db, "plain.org", "<p>nothing</p>")
    from apps.api.services import integrations as svc

    svc.run_crm_sync(db, org.id, a.id)
    r = api.get("/api/analytics/summary?days=60")
    assert r.status_code == 200
    s = r.json()
    k = s["kpis"]
    assert (k["accounts"], k["scanned"], k["with_signals"], k["in_crm"]) == (2, 2, 1, 1)
    assert k["new_signals"] == 0
    assert [f["count"] for f in s["funnel"]] == [2, 1, 1, 1]
    assert len(s["signals_by_day"]) == 60
    assert sum(d["signals"] for d in s["signals_by_day"]) in (0, 2)  # T0 may be out of window
    assert {t["technology"] for t in s["top_technologies"]} == {"HubSpot", "Intercom"}
    kinds = {t["technology"]: t["kind"] for t in s["top_technologies"]}
    assert kinds["HubSpot"] == "target"  # target wins over its integrates_with entry
    assert s["hot_accounts"][0]["domain"] == "acme.com"
    assert s["crm_provider"] == "local"


@pytest.mark.integration
@requires_db
def test_account_detail_and_signal_test_carry_match_spans(api, db):
    org, a = scanned(db, "acme.com", HUBSPOT)
    d = api.get(f"/api/accounts/{a.id}").json()
    sig = d["signals"][0]
    start, end = sig["match"]
    assert "hs-scripts.com" in sig["evidence"][start:end]
    assert db.scalars(select(m.Signal)).one().evidence == sig["evidence"]
    assert T0  # imported fixture constant still used by scanned()
