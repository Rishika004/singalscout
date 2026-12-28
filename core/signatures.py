"""Built-in technology fingerprints (§5.1, §16).

Each signature lists regexes per source:
  html     - matched against raw page HTML (script src, inline snippets, meta tags)
  headers  - {header-name: value regex} on HTTP responses
  cookies  - cookie-name regexes from Set-Cookie headers
  dns_mx   - regexes on MX records ("10 aspmx.l.google.com.")
  dns_txt  - regexes on TXT records (SPF includes, verification tokens)

Patterns are deliberately specific (vendor CDN hosts, snippet globals, SPF includes) so a
page that merely *links* to a vendor does not count as running it. Custom signals in
`signal_definitions.patterns_json` use the same shape.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

SOURCES = ("html", "headers", "cookies", "dns_mx", "dns_txt")
MAX_PATTERN_LEN = 300
# crude guard against catastrophic backtracking in user patterns: a quantified group
# that itself ends in a quantifier, e.g. (a+)+ or (\w*)*
_NESTED_QUANTIFIER = re.compile(r"\((?:[^()\\]|\\.)*[+*}]\)\s*[+*{]")


class PatternError(ValueError):
    pass


@dataclass(frozen=True)
class Signature:
    technology: str
    category: str
    html: tuple[str, ...] = ()
    headers: tuple[tuple[str, str], ...] = ()
    cookies: tuple[str, ...] = ()
    dns_mx: tuple[str, ...] = ()
    dns_txt: tuple[str, ...] = ()

    def to_patterns(self) -> dict[str, Any]:
        return {
            "html": list(self.html),
            "headers": dict(self.headers),
            "cookies": list(self.cookies),
            "dns_mx": list(self.dns_mx),
            "dns_txt": list(self.dns_txt),
        }

    @classmethod
    def from_patterns(cls, technology: str, category: str, patterns: dict[str, Any]) -> Signature:
        validate_patterns(patterns)
        return cls(
            technology=technology,
            category=category,
            html=tuple(patterns.get("html") or ()),
            headers=tuple((k.lower(), v) for k, v in (patterns.get("headers") or {}).items()),
            cookies=tuple(patterns.get("cookies") or ()),
            dns_mx=tuple(patterns.get("dns_mx") or ()),
            dns_txt=tuple(patterns.get("dns_txt") or ()),
        )

    def merged(self, other: Signature) -> Signature:
        """Built-in patterns plus a workspace's custom ones for the same technology."""
        return Signature(
            technology=self.technology,
            category=self.category or other.category,
            html=self.html + tuple(p for p in other.html if p not in self.html),
            headers=self.headers + tuple(h for h in other.headers if h not in self.headers),
            cookies=self.cookies + tuple(p for p in other.cookies if p not in self.cookies),
            dns_mx=self.dns_mx + tuple(p for p in other.dns_mx if p not in self.dns_mx),
            dns_txt=self.dns_txt + tuple(p for p in other.dns_txt if p not in self.dns_txt),
        )

    @property
    def is_empty(self) -> bool:
        return not (self.html or self.headers or self.cookies or self.dns_mx or self.dns_txt)


@dataclass(frozen=True)
class CompiledSignature:
    signature: Signature
    html: tuple[re.Pattern[str], ...] = field(default=())
    headers: tuple[tuple[str, re.Pattern[str]], ...] = field(default=())
    cookies: tuple[re.Pattern[str], ...] = field(default=())
    dns_mx: tuple[re.Pattern[str], ...] = field(default=())
    dns_txt: tuple[re.Pattern[str], ...] = field(default=())

    @property
    def technology(self) -> str:
        return self.signature.technology

    @property
    def category(self) -> str:
        return self.signature.category


def _compile(p: str) -> re.Pattern[str]:
    return re.compile(p, re.IGNORECASE)


def compile_signature(sig: Signature) -> CompiledSignature:
    return CompiledSignature(
        signature=sig,
        html=tuple(_compile(p) for p in sig.html),
        headers=tuple((name.lower(), _compile(v)) for name, v in sig.headers),
        cookies=tuple(_compile(p) for p in sig.cookies),
        dns_mx=tuple(_compile(p) for p in sig.dns_mx),
        dns_txt=tuple(_compile(p) for p in sig.dns_txt),
    )


def validate_patterns(patterns: dict[str, Any]) -> None:
    """Reject unknown keys, non-compiling or risky regexes (user-supplied signals)."""
    if not isinstance(patterns, dict):
        raise PatternError("patterns must be an object")
    unknown = set(patterns) - set(SOURCES)
    if unknown:
        raise PatternError(f"unknown pattern sources: {sorted(unknown)}; allowed: {SOURCES}")
    regexes: list[str] = []
    for key in ("html", "cookies", "dns_mx", "dns_txt"):
        value = patterns.get(key) or []
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise PatternError(f"{key} must be a list of regex strings")
        regexes += value
    headers = patterns.get("headers") or {}
    if not isinstance(headers, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in headers.items()
    ):
        raise PatternError("headers must map header names to regex strings")
    regexes += list(headers.values())
    for p in regexes:
        if not p or len(p) > MAX_PATTERN_LEN:
            raise PatternError(f"pattern must be 1..{MAX_PATTERN_LEN} chars: {p[:40]!r}")
        if _NESTED_QUANTIFIER.search(p):
            raise PatternError(f"nested quantifiers are not allowed: {p!r}")
        try:
            re.compile(p)
        except re.error as exc:
            raise PatternError(f"invalid regex {p!r}: {exc}") from exc


def _sig(technology: str, category: str, **patterns: Any) -> Signature:
    headers = patterns.pop("headers", {})
    return Signature(
        technology=technology,
        category=category,
        headers=tuple((k.lower(), v) for k, v in headers.items()),
        **{k: tuple(v) for k, v in patterns.items()},
    )


BUILTIN_SIGNATURES: tuple[Signature, ...] = (
    # --- CRM / marketing automation ---------------------------------------------------
    _sig("HubSpot", "CRM / Marketing automation",
         html=[r"js(?:-[a-z0-9]+)?\.hs-scripts\.com/\d+\.js", r"js(?:-[a-z0-9]+)?\.hsforms\.net",
               r"js(?:-[a-z0-9]+)?\.hs-analytics\.net", r"js\.hs-banner\.com",
               r"js\.hubspot\.com/", r"_hsq\.push\(", r"hbspt\.forms\.create"],
         cookies=[r"^__hstc$", r"^hubspotutk$", r"^__hssc$"],
         # not "hubspot-developer-verification": that TXT proves a HubSpot *developer*
         # account (companies building integrations), not that they run HubSpot.
         dns_txt=[r"include:\S*hubspotemail\.net"]),
    _sig("Salesforce", "CRM",
         html=[r"webto\.salesforce\.com", r"[a-z0-9-]+\.my\.salesforce\.com",
               r"service\.force\.com/embeddedservice", r"embeddedservice_bootstrap",
               r"salesforceliveagent\.com"],
         dns_txt=[r"include:_spf\.salesforce\.com"]),
    _sig("Pardot", "Marketing automation",
         html=[r"pi\.pardot\.com", r"cdn\.pardot\.com", r"go\.pardot\.com", r"\bpiAId\s*="],
         dns_txt=[r"include:aspmx\.pardot\.com"]),
    _sig("Marketo", "Marketing automation",
         html=[r"munchkin\.marketo\.net", r"Munchkin\.init\(", r"\.mktoweb\.com",
               r"mktoForms2", r"\.marketo\.com/js/forms2"],
         cookies=[r"^_mkto_trk$"],
         dns_txt=[r"include:mktomail\.com"]),
    _sig("Zoho", "CRM / Live chat",
         html=[r"salesiq\.zoho(?:public)?\.(?:com|in|eu|com\.au)", r"\$zoho\.salesiq",
               r"crm\.zoho\.(?:com|in|eu)", r"zohopublic\.(?:com|in|eu)/crm"],
         dns_txt=[r"include:zcsend\.net", r"zoho-verification"]),
    _sig("Zoho Mail", "Email hosting",
         dns_mx=[r"mx\d*\.zoho(?:mail)?\.(?:com|in|eu|com\.au)"],
         dns_txt=[r"include:zoho(?:mail)?\.(?:com|in|eu)"]),
    _sig("Mailchimp", "Email marketing",
         html=[r"chimpstatic\.com/mcjs-connected", r"[a-z0-9]+\.list-manage\.com/subscribe"],
         dns_txt=[r"include:servers\.mcsv\.net"]),
    _sig("Klaviyo", "Email marketing",
         html=[r"static\.klaviyo\.com/onsite/js", r"klaviyo\.com/media/js/public"]),
    # --- tag managers, analytics, CDP --------------------------------------------------
    _sig("Google Tag Manager", "Tag manager",
         html=[r"googletagmanager\.com/gtm\.js", r"googletagmanager\.com/ns\.html\?id=GTM-"]),
    _sig("Google Analytics 4", "Analytics",
         html=[r"googletagmanager\.com/gtag/js\?id=G-[A-Z0-9]+",
               r"gtag\(\s*['\"]config['\"]\s*,\s*['\"]G-[A-Z0-9]+"]),
    _sig("Segment", "CDP",
         html=[r"cdn\.segment\.(?:com|io)/analytics\.js", r"cdn\.segment\.com/v1/projects"]),
    _sig("Mixpanel", "Product analytics",
         html=[r"cdn4?\.mxpnl\.com", r"mixpanel\.init\("]),
    _sig("Amplitude", "Product analytics",
         html=[r"cdn\.amplitude\.com", r"amplitude\.getInstance\(\)"]),
    _sig("Hotjar", "Analytics",
         html=[r"static\.hotjar\.com", r"_hjSettings"]),
    _sig("Meta Pixel", "Advertising",
         html=[r"connect\.facebook\.net/[a-z_A-Z]+/fbevents\.js", r"fbq\(\s*['\"]init['\"]"]),
    _sig("LinkedIn Insight Tag", "Advertising",
         html=[r"snap\.licdn\.com/li\.lms-analytics", r"_linkedin_partner_id"]),
    # --- chat / support ----------------------------------------------------------------
    _sig("Intercom", "Live chat",
         html=[r"widget\.intercom\.io", r"js\.intercomcdn\.com", r"window\.intercomSettings",
               r"api-iam\.intercom\.io"],
         cookies=[r"^intercom-(?:id|session|device-id)-"]),
    _sig("Drift", "Live chat",
         html=[r"js\.driftt\.com", r"drift\.load\(", r"js\.drift\.com"],
         cookies=[r"^driftt_aid$"]),
    _sig("Zendesk", "Helpdesk",
         html=[r"static\.zdassets\.com/ekr/snippet\.js", r"id=['\"]ze-snippet['\"]",
               r"[a-z0-9-]+\.zendesk\.com/embeddable"],
         dns_txt=[r"include:mail\.zendesk\.com", r"zendeskverification"]),
    _sig("Freshworks", "Helpdesk / CRM",
         html=[r"wchat\.freshchat\.com", r"widget\.freshworks\.com", r"fw-cdn\.com",
               r"[a-z0-9-]+\.freshdesk\.com/widget"],
         dns_txt=[r"include:email\.freshdesk\.com"]),
    _sig("Crisp", "Live chat",
         html=[r"client\.crisp\.chat", r"CRISP_WEBSITE_ID"]),
    # --- commerce / payments / billing ---------------------------------------------------
    _sig("Shopify", "Ecommerce",
         html=[r"cdn\.shopify\.com/s/files", r"Shopify\.theme\s*="],
         headers={"x-shopid": r".+", "x-shopify-stage": r".+", "powered-by": r"shopify"},
         cookies=[r"^_shopify_y$"]),
    _sig("Stripe", "Payments",
         html=[r"js\.stripe\.com/v\d", r"checkout\.stripe\.com", r"buy\.stripe\.com/"],
         cookies=[r"^__stripe_mid$"],
         dns_txt=[r"stripe-verification="]),
    _sig("Razorpay", "Payments",
         html=[r"checkout\.razorpay\.com/v1/checkout\.js", r"cdn\.razorpay\.com",
               r"pages\.razorpay\.com", r"rzp\.io/"]),
    _sig("Chargebee", "Subscription billing",
         html=[r"js\.chargebee\.com"]),
    _sig("Paddle", "Subscription billing",
         html=[r"cdn\.paddle\.com/paddle"]),
    # --- email hosting / delivery (DNS) ----------------------------------------------------
    _sig("Google Workspace", "Email hosting",
         dns_mx=[r"aspmx\.l\.google\.com", r"alt\d\.aspmx\.l\.google\.com", r"smtp\.google\.com"],
         dns_txt=[r"include:_spf\.google\.com"]),
    _sig("Microsoft 365", "Email hosting",
         dns_mx=[r"\.mail\.protection\.outlook\.com"],
         dns_txt=[r"include:spf\.protection\.outlook\.com", r"^MS=ms\d+"]),
    _sig("SendGrid", "Email delivery", dns_txt=[r"include:sendgrid\.net"]),
    _sig("Amazon SES", "Email delivery", dns_txt=[r"include:amazonses\.com"]),
    # --- web stack -------------------------------------------------------------------------
    _sig("Cloudflare", "CDN",
         headers={"server": r"^cloudflare$", "cf-ray": r".+"}),
    _sig("WordPress", "CMS",
         html=[r"/wp-content/(?:themes|plugins|uploads)/", r"/wp-includes/",
               r"<meta[^>]+name=['\"]generator['\"][^>]+content=['\"]WordPress"]),
    _sig("Webflow", "CMS",
         html=[r"data-wf-site=['\"]", r"assets(?:-global)?\.website-files\.com"]),
    _sig("Next.js", "Web framework",
         html=[r"/_next/static/", r"id=['\"]__NEXT_DATA__['\"]"],
         headers={"x-powered-by": r"next\.js"}),
    # --- scheduling / hiring ---------------------------------------------------------------
    _sig("Calendly", "Scheduling",
         html=[r"assets\.calendly\.com", r"calendly\.com/assets/external/widget",
               r"Calendly\.init(?:Popup|Inline|Badge)Widget"]),
    _sig("Greenhouse", "ATS",
         html=[r"boards\.greenhouse\.io/", r"job-boards\.greenhouse\.io/",
               r"boards-api\.greenhouse\.io"]),
    _sig("Lever", "ATS", html=[r"jobs\.lever\.co/"]),
    _sig("Ashby", "ATS", html=[r"jobs\.ashbyhq\.com/"]),
)

_BY_NAME = {s.technology.lower(): s for s in BUILTIN_SIGNATURES}


def builtin(technology: str) -> Signature | None:
    return _BY_NAME.get(technology.strip().lower())


def catalog() -> list[Signature]:
    return list(BUILTIN_SIGNATURES)
