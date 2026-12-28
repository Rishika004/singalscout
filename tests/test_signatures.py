from __future__ import annotations

import pytest

from core.detect import Page, match_dns, match_page
from core.signatures import (
    PatternError,
    Signature,
    builtin,
    catalog,
    compile_signature,
    validate_patterns,
)
from tests.conftest import fixture_html

REQUIRED = {"HubSpot", "Salesforce", "Pardot", "Marketo", "Zoho", "Google Tag Manager",
            "Google Analytics 4", "Segment", "Intercom", "Drift", "Zendesk", "Shopify",
            "Stripe", "Razorpay", "Google Workspace", "Microsoft 365"}


def _techs(page: Page) -> set[str]:
    return {e.technology for s in catalog() for e in match_page(compile_signature(s), page)}


def test_catalog_covers_design_doc_and_has_25_plus():
    names = {s.technology for s in catalog()}
    assert names >= REQUIRED
    assert len(names) >= 25
    assert len(names) == len(catalog())  # no duplicate technologies


@pytest.mark.parametrize("sig", catalog(), ids=lambda s: s.technology)
def test_every_builtin_is_valid_and_non_empty(sig: Signature):
    assert not sig.is_empty
    assert sig.category
    validate_patterns(sig.to_patterns())
    compile_signature(sig)


def test_real_snippets_match_with_exact_evidence():
    page = Page("https://acme.com/", 200, fixture_html("acme_home.html"))
    hits = {}
    for s in catalog():
        for e in match_page(compile_signature(s), page):
            hits.setdefault(e.technology, e)
    assert set(hits) == {"HubSpot", "Google Tag Manager", "Intercom"}
    assert hits["HubSpot"].evidence == "js-na1.hs-scripts.com/1234567.js"
    assert hits["HubSpot"].source == "https://acme.com/"
    assert hits["Google Tag Manager"].evidence == "googletagmanager.com/gtm.js"
    # evidence is literally present in the page
    for e in hits.values():
        assert e.evidence in page.html


def test_links_to_vendors_are_not_signals():
    """Goal 2: an integrations page that *links* to vendors does not mean the site runs them;
    and the Salesforce marketing link in acme_home must not count either."""
    assert _techs(Page("https://x.com/", 200, fixture_html("links_only.html"))) == set()
    assert "Salesforce" not in _techs(Page("https://x.com/", 200, fixture_html("acme_home.html")))


def test_header_and_cookie_evidence():
    page = Page("https://shop.example/", 200, "<html></html>",
                headers=[("Server", "cloudflare"), ("X-ShopId", "123")],
                cookies=["_shopify_y", "__hstc"])
    found = {e.technology: e.evidence
             for s in catalog() for e in match_page(compile_signature(s), page)}
    assert found["Cloudflare"] == "header Server: cloudflare"
    assert found["Shopify"] in {"header X-ShopId: 123", "cookie _shopify_y"}
    assert found["HubSpot"] == "cookie __hstc"


def test_dns_evidence_records_the_record():
    mx = ["1 smtp.google.com.", "10 alt1.aspmx.l.google.com."]
    txt = ["v=spf1 include:_spf.salesforce.com include:spf.protection.outlook.com ~all"]
    found = {}
    for s in catalog():
        for e in match_dns(compile_signature(s), "acme.com", mx, txt):
            found[e.technology] = e
    assert found["Google Workspace"].source == "dns:MX acme.com"
    assert found["Google Workspace"].evidence == "1 smtp.google.com."
    assert found["Salesforce"].source == "dns:TXT acme.com"
    assert "include:_spf.salesforce.com" in found["Salesforce"].evidence
    assert "Microsoft 365" in found


def test_builtin_lookup_is_case_insensitive():
    assert builtin("hubspot").technology == "HubSpot"
    assert builtin("nope") is None


def test_custom_patterns_merge_with_builtin():
    custom = Signature.from_patterns("HubSpot", "", {"html": [r"my-hubspot-proxy\.js"]})
    merged = builtin("HubSpot").merged(custom)
    assert r"my-hubspot-proxy\.js" in merged.html
    assert set(builtin("HubSpot").html) <= set(merged.html)


@pytest.mark.parametrize("bad", [
    {"html": ["(unclosed"]},
    {"html": [r"(a+)+$"]},
    {"html": ["x" * 301]},
    {"html": "not-a-list"},
    {"headers": {"server": 5}},
    {"scripts": ["x"]},
])
def test_validate_patterns_rejects_bad_input(bad):
    with pytest.raises(PatternError):
        validate_patterns(bad)


def _dns_hits(mx, txt):
    return {e.technology: e for s in catalog()
            for e in match_dns(compile_signature(s), "acme.com", mx, txt)}


def test_hubspot_developer_verification_is_not_hubspot_usage():
    """Regression (M2 live scan): this TXT proves a HubSpot developer account (companies
    that build integrations), not that the company runs HubSpot."""
    assert "HubSpot" not in _dns_hits([], ["hubspot-developer-verification=NDM5ODg2MGIt"])
    assert "HubSpot" in _dns_hits([], ["v=spf1 include:12345.spf03.hubspotemail.net ~all"])


def test_long_dns_record_evidence_contains_the_match():
    """Regression (M2 live scan): long SPF records were clipped before the matched include."""
    includes = " ".join(f"include:spf{i}.vendor{i}.example.com" for i in range(12))
    record = f"v=spf1 {includes} include:_spf.salesforce.com -all"
    assert len(record) > 300
    hit = _dns_hits([], [record])["Salesforce"]
    assert "include:_spf.salesforce.com" in hit.evidence
    assert len(hit.evidence) <= 202 and hit.evidence.startswith("…")
