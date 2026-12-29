from __future__ import annotations

import asyncio

import pytest

from core.detect import InvalidDomain, detect, looks_like_spa_shell, validate_domain
from core.signatures import catalog, compile_signature
from tests.conftest import fake_resolver, fixture_html, mock_site

SIGS = [compile_signature(s) for s in catalog()]
ROBOTS = "User-agent: *\nDisallow: /careers\n"


def run(coro):
    return asyncio.run(coro)


def acme_routes(**extra):
    routes = {
        "https://acme.com/robots.txt": (200, ROBOTS, {"content-type": "text/plain"}),
        "https://acme.com/": (301, "", {"location": "https://www.acme.com/"}),
        "https://www.acme.com/robots.txt": (200, ROBOTS, {"content-type": "text/plain"}),
        "https://www.acme.com/": (200, fixture_html("acme_home.html"),
                                  {"set-cookie": "__hstc=1.2.3; Path=/"}),
        "https://www.acme.com/pricing": (200, fixture_html("acme_pricing.html")),
        "https://www.acme.com/about": (404, "<script src='https://js.stripe.com/v3'></script>"),
    }
    routes.update(extra)
    return routes


def test_detects_across_pages_and_dns_with_evidence():
    client = mock_site(acme_routes())
    dns = fake_resolver({("acme.com", "MX"): ["1 smtp.google.com."],
                         ("acme.com", "TXT"): ["v=spf1 include:_spf.google.com ~all"]})
    r = run(detect("https://ACME.com/some/path", SIGS, client=client, resolver=dns, delay=0))

    assert r.domain == "acme.com"
    by_tech = {s.technology: s for s in r.signals}
    assert set(by_tech) == {"HubSpot", "Google Tag Manager", "Intercom", "Stripe",
                            "Google Workspace"}
    # followed the redirect to www for the remaining paths
    assert by_tech["Stripe"].source == "https://www.acme.com/pricing"
    assert by_tech["HubSpot"].source == "https://www.acme.com/"
    assert by_tech["Google Workspace"].source == "dns:MX acme.com"
    # robots.txt honoured, and 404 pages are fetched but never used as evidence
    assert r.robots_blocked == ["https://www.acme.com/careers"]
    assert "https://www.acme.com/careers" not in client.calls
    about = next(p for p in r.pages if p.url.endswith("/about"))
    assert about.status_code == 404
    assert all(m.source != about.url for m in r.matches)
    assert r.site_name == "Acme Billing"


def test_site_name_ignores_careers_page():
    from core.detect import DetectionResult, Page

    tag = '<meta property="og:site_name" content="{}">'
    r = DetectionResult(domain="acme.com", pages=[
        Page("https://acme.com/in", 200, "<html></html>"),
        Page("https://acme.com/in/careers", 200, tag.format("Acme Careers")),
        Page("https://acme.com/in/about", 200, tag.format("Acme")),
    ])
    assert r.site_name == "Acme"


def test_every_match_is_evidenced():
    r = run(detect("acme.com", SIGS, client=mock_site(acme_routes()),
                   resolver=fake_resolver({}), delay=0))
    assert r.matches
    for m in r.matches:
        assert m.evidence and m.source and m.category


def test_cookie_from_set_cookie_header_is_evidence():
    r = run(detect("acme.com", SIGS, client=mock_site(acme_routes()),
                   resolver=fake_resolver({}), delay=0))
    assert any(m.technology == "HubSpot" and m.evidence == "cookie __hstc" for m in r.matches)


def test_robots_disallow_all_blocks_every_page():
    routes = {"https://acme.com/robots.txt": (200, "User-agent: *\nDisallow: /\n",
                                              {"content-type": "text/plain"})}
    client = mock_site(routes)
    r = run(detect("acme.com", SIGS, client=client, resolver=fake_resolver({}), delay=0))
    assert r.pages == []
    assert len(r.robots_blocked) == 5
    assert client.calls == ["https://acme.com/robots.txt"]


def test_robots_targeting_our_bot_is_honoured():
    robots = "User-agent: SignalScoutBot\nDisallow: /pricing\n\nUser-agent: *\nAllow: /\n"
    routes = {"https://acme.com/robots.txt": (200, robots, {"content-type": "text/plain"}),
              "https://acme.com/": (200, "<html>hello</html>")}
    r = run(detect("acme.com", SIGS, client=mock_site(routes), resolver=fake_resolver({}),
                   delay=0))
    assert r.robots_blocked == ["https://acme.com/pricing"]


def test_falls_back_to_http_when_https_is_down():
    routes = {"https://acme.com/robots.txt": (0, "RAISE"),
              "http://acme.com/robots.txt": (404, ""),
              "http://acme.com/": (200, fixture_html("acme_pricing.html"))}
    r = run(detect("acme.com", SIGS, client=mock_site(routes), resolver=fake_resolver({}),
                   delay=0))
    assert r.home_ok
    assert {s.technology for s in r.signals} == {"Stripe"}


def test_unreachable_site_reports_error_and_still_reads_dns():
    routes = {"https://acme.com/robots.txt": (0, "RAISE"),
              "http://acme.com/robots.txt": (0, "RAISE")}
    dns = fake_resolver({("acme.com", "MX"): ["0 acme-com.mail.protection.outlook.com."]})
    r = run(detect("acme.com", SIGS, client=mock_site(routes), resolver=dns, delay=0))
    assert not r.home_ok
    assert r.errors and "unreachable" in r.errors[0]
    assert {s.technology for s in r.signals} == {"Microsoft 365"}


def test_spa_shell_is_rendered_when_a_renderer_is_available():
    routes = {"https://app.io/robots.txt": (404, ""),
              "https://app.io/": (200, fixture_html("spa_shell.html"))}
    rendered = []

    async def renderer(url):
        rendered.append(url)
        return fixture_html("spa_rendered.html")

    r = run(detect("app.io", SIGS, client=mock_site(routes), resolver=fake_resolver({}),
                   delay=0, paths=("/",), renderer=renderer))
    assert rendered == ["https://app.io/"]
    assert r.pages[0].rendered
    assert {s.technology for s in r.signals} == {"Intercom"}


def test_spa_shell_heuristic():
    assert looks_like_spa_shell(fixture_html("spa_shell.html"))
    assert not looks_like_spa_shell(fixture_html("acme_home.html"))
    assert not looks_like_spa_shell("<html><body>static</body></html>")


@pytest.mark.parametrize("raw, ok", [
    ("Acme.COM", "acme.com"), ("https://www.acme.co.uk/x", "acme.co.uk"),
    ("münchen.de", "xn--mnchen-3ya.de"),
])
def test_validate_domain_ok(raw, ok):
    assert validate_domain(raw) == ok


@pytest.mark.parametrize("raw", ["", "localhost", "acme", "acme..com", "-acme.com",
                                 "127.0.0.1", "acme.c"])
def test_validate_domain_rejects(raw):
    with pytest.raises(InvalidDomain):
        validate_domain(raw)
