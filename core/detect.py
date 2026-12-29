"""Built-in technographic detector (§6 stage 1).

Fetches a few pages per domain (respecting robots.txt, identified UA, polite delay,
size caps), reads DNS MX/TXT, and matches them against a signal library. Every signal
returned carries the exact matched text and where it was found.
"""

from __future__ import annotations

import asyncio
import html as html_lib
import logging
import re
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from adapters.base import EvidencedSignal
from core.idempotency import normalise_domain
from core.signatures import CompiledSignature

log = logging.getLogger("signalscout.detect")

USER_AGENT = "SignalScoutBot/0.1 (+self-hosted technographic scanner; respects robots.txt)"
ROBOTS_TOKEN = "SignalScoutBot"
DEFAULT_PATHS = ("/", "/pricing", "/contact", "/about", "/careers")
MAX_BYTES = 2_000_000
EVIDENCE_MAX = 200
_DOMAIN_RE = re.compile(r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")

Resolver = Callable[[str, str], Awaitable[list[str]]]
Renderer = Callable[[str], Awaitable[str]]


LOCALE = re.compile(r"^[a-z]{2}(?:[-_][a-z]{2,4})?$", re.I)


def page_role(url: str) -> str:
    """home / about / careers / other, ignoring a locale prefix such as /in/ or /en-gb/."""
    host = re.match(r"^(?:https?://)?([^/?#]*)", url).group(1).lower()
    if host.split(".")[0] in ("careers", "jobs", "career", "work", "boards", "apply"):
        return "careers"  # e.g. /careers redirecting to careers.example.com/en/
    parts = [p for p in re.sub(r"^https?://[^/]+", "", url).split("?")[0].split("/") if p]
    if parts and LOCALE.match(parts[0]):
        parts = parts[1:]
    if not parts:
        return "home"
    last = parts[-1].lower()
    if last in ("about", "about-us", "company", "who-we-are"):
        return "about"
    if any(w in "/".join(parts).lower() for w in ("career", "jobs")):
        return "careers"
    return "other"


class InvalidDomain(ValueError):
    pass


@dataclass
class Page:
    url: str
    status_code: int | None
    html: str = ""
    headers: list[tuple[str, str]] = field(default_factory=list)
    cookies: list[str] = field(default_factory=list)  # cookie names from Set-Cookie
    error: str | None = None
    rendered: bool = False

    @property
    def ok(self) -> bool:
        return self.status_code is not None and 200 <= self.status_code < 400 and not self.error


@dataclass
class DetectionResult:
    domain: str
    pages: list[Page] = field(default_factory=list)
    robots_blocked: list[str] = field(default_factory=list)
    mx: list[str] = field(default_factory=list)
    txt: list[str] = field(default_factory=list)
    matches: list[EvidencedSignal] = field(default_factory=list)  # every hit
    errors: list[str] = field(default_factory=list)

    @property
    def signals(self) -> list[EvidencedSignal]:
        """One signal per technology: the first piece of evidence found (pages, then DNS)."""
        seen: dict[str, EvidencedSignal] = {}
        for m in self.matches:
            seen.setdefault(m.technology, m)
        return list(seen.values())

    @property
    def home_ok(self) -> bool:
        return bool(self.pages) and self.pages[0].ok

    @property
    def site_name(self) -> str | None:
        """og:site_name of the home or about page (a careers page often says "X Careers")."""
        for p in self.pages:
            if page_role(p.url) not in ("home", "about"):
                continue
            m = re.search(
                r"<meta[^>]+property=['\"]og:site_name['\"][^>]+content=['\"]([^'\"]{1,120})",
                p.html, re.I,
            )
            if m:
                return html_lib.unescape(m.group(1)).strip() or None
        return None


def validate_domain(domain: str) -> str:
    d = normalise_domain(domain)
    try:
        d = d.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise InvalidDomain(f"invalid domain {domain!r}") from exc
    if not _DOMAIN_RE.match(d):
        raise InvalidDomain(f"invalid domain {domain!r}")
    return d


# --- matching (pure) ----------------------------------------------------------------------

def _clip(s: str) -> str:
    s = " ".join(s.split())
    return s if len(s) <= EVIDENCE_MAX else s[: EVIDENCE_MAX - 1] + "…"


def _window(text: str, m: re.Match[str]) -> str:
    """The whole record if short; otherwise a window centred on the exact match, so the
    matched text is always inside the stored evidence."""
    if len(text) <= EVIDENCE_MAX:
        return text
    hit = m.group(0)[:EVIDENCE_MAX - 2]
    room = (EVIDENCE_MAX - 2 - len(hit)) // 2
    start = max(0, m.start() - room)
    end = min(len(text), m.start() + len(hit) + room)
    return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")


def match_page(sig: CompiledSignature, page: Page) -> list[EvidencedSignal]:
    out: list[EvidencedSignal] = []
    for rx in sig.html:
        m = rx.search(page.html)
        if m:
            out.append(EvidencedSignal(sig.technology, sig.category, page.url, _clip(m.group(0))))
    for name, rx in sig.headers:
        for hname, value in page.headers:
            hm = rx.search(value) if hname.lower() == name else None
            if hm:
                out.append(EvidencedSignal(sig.technology, sig.category, page.url,
                                           f"header {hname}: {_window(value, hm)}"))
                break
    for rx in sig.cookies:
        for cname in page.cookies:
            if rx.search(cname):
                out.append(EvidencedSignal(sig.technology, sig.category, page.url,
                                           _clip(f"cookie {cname}")))
                break
    return out


def match_dns(sig: CompiledSignature, domain: str, mx: Iterable[str],
              txt: Iterable[str]) -> list[EvidencedSignal]:
    out: list[EvidencedSignal] = []
    for kind, records, patterns in (("MX", mx, sig.dns_mx), ("TXT", txt, sig.dns_txt)):
        for rx in patterns:
            for rec in records:
                dm = rx.search(rec)
                if dm:
                    out.append(EvidencedSignal(sig.technology, sig.category,
                                               f"dns:{kind} {domain}", _window(rec, dm)))
                    break
    return out


def match_all(signatures: Iterable[CompiledSignature], result: DetectionResult) -> None:
    sigs = list(signatures)
    for page in result.pages:
        if not page.ok:
            continue
        for sig in sigs:
            result.matches.extend(match_page(sig, page))
    for sig in sigs:
        result.matches.extend(match_dns(sig, result.domain, result.mx, result.txt))


_TAGS = re.compile(r"<script\b.*?</script>|<style\b.*?</style>|<[^>]+>", re.S | re.I)


def looks_like_spa_shell(html: str) -> bool:
    """A JS app shell with almost no server-rendered text: worth a headless render."""
    if "<script" not in html.lower():
        return False
    text = " ".join(_TAGS.sub(" ", html).split())
    return len(text) < 150


# --- I/O ---------------------------------------------------------------------------------

async def default_resolver(domain: str, rtype: str) -> list[str]:
    import dns.asyncresolver
    import dns.exception
    import dns.resolver

    resolver = dns.asyncresolver.Resolver()
    resolver.lifetime = 4.0
    try:
        answer = await resolver.resolve(domain, rtype)
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer, dns.resolver.NoNameservers,
            dns.exception.Timeout):
        return []
    if rtype == "MX":
        return [f"{r.preference} {r.exchange.to_text()}" for r in answer]
    if rtype == "TXT":
        return [b"".join(r.strings).decode("utf-8", "replace") for r in answer]
    return [r.to_text() for r in answer]


def playwright_renderer() -> Renderer | None:
    """Headless Chromium for JS-rendered sites, if Playwright is installed."""
    try:
        from playwright.async_api import async_playwright  # type: ignore[import-not-found]
    except ImportError:
        return None

    async def render(url: str) -> str:
        async with async_playwright() as p:
            browser = await p.chromium.launch()
            try:
                page = await browser.new_page(user_agent=USER_AGENT)
                await page.goto(url, wait_until="networkidle", timeout=20_000)
                return await page.content()
            finally:
                await browser.close()

    return render


async def _fetch(client: httpx.AsyncClient, url: str) -> Page:
    try:
        async with client.stream("GET", url) as resp:
            chunks, size = [], 0
            ctype = resp.headers.get("content-type", "")
            if "html" in ctype or not ctype:
                async for chunk in resp.aiter_bytes():
                    chunks.append(chunk)
                    size += len(chunk)
                    if size >= MAX_BYTES:
                        break
            body = b"".join(chunks)[:MAX_BYTES].decode(resp.encoding or "utf-8", "replace")
            cookies = [c.split("=", 1)[0].strip() for c in resp.headers.get_list("set-cookie")]
            for r in resp.history:  # cookies set on redirects count too
                cookies += [c.split("=", 1)[0].strip() for c in r.headers.get_list("set-cookie")]
            return Page(url=str(resp.url), status_code=resp.status_code, html=body,
                        headers=list(resp.headers.multi_items()), cookies=cookies)
    except httpx.HTTPError as exc:
        return Page(url=url, status_code=None, error=f"{type(exc).__name__}: {exc}"[:300])


async def _robots(client: httpx.AsyncClient, base: str) -> tuple[RobotFileParser | None, bool]:
    """(parser, reachable). Parser None = allow all (robots.txt 4xx).
    Unreachable or 5xx -> disallow all (RFC 9309 §2.3.1.4)."""
    rp = RobotFileParser()
    try:
        resp = await client.get(f"{base}/robots.txt")
    except httpx.HTTPError:
        rp.disallow_all = True
        return rp, False
    if resp.status_code >= 500:
        rp.disallow_all = True
        return rp, True
    if resp.status_code >= 400:
        return None, True
    rp.parse(resp.text[:500_000].splitlines())
    return rp, True


def _allowed(rp: RobotFileParser | None, url: str) -> bool:
    return rp is None or rp.can_fetch(ROBOTS_TOKEN, url)


def make_client(timeout: float = 10.0) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"},
        follow_redirects=True,
        max_redirects=5,
        timeout=httpx.Timeout(timeout, connect=5.0),
    )


async def fetch_site(domain: str, *, client: httpx.AsyncClient,
                     paths: Iterable[str] = DEFAULT_PATHS, delay: float = 0.5,
                     renderer: Renderer | None = None) -> DetectionResult:
    result = DetectionResult(domain=domain)
    base = f"https://{domain}"
    rp, reachable = await _robots(client, base)
    if not reachable:  # no https at all: try plain http once
        rp_http, reachable_http = await _robots(client, f"http://{domain}")
        if reachable_http:
            base, rp = f"http://{domain}", rp_http
        else:
            result.errors.append(f"{domain} unreachable over https and http")
            return result

    fetched: set[str] = set()
    for i, path in enumerate(paths):
        url = f"{base}{path}"
        if not _allowed(rp, url):
            result.robots_blocked.append(url)
            continue
        if i and delay:
            await asyncio.sleep(delay)
        page = await _fetch(client, url)
        if i == 0 and page.ok:
            # follow the site to its canonical host (e.g. www.) for the remaining paths
            final = urlsplit(page.url)
            new_base = f"{final.scheme}://{final.netloc}"
            if new_base != base:
                base = new_base
                rp, _ = await _robots(client, base)
        if page.url in fetched:  # e.g. /about redirected to a page we already have
            continue
        fetched.add(page.url)
        if page.ok and renderer and looks_like_spa_shell(page.html):
            try:
                page.html, page.rendered = await renderer(page.url), True
            except Exception as exc:  # keep the raw HTML
                result.errors.append(f"render {page.url}: {exc}"[:300])
        if page.error:
            result.errors.append(f"{url}: {page.error}")
        result.pages.append(page)
    return result


async def detect(domain: str, signatures: Iterable[CompiledSignature], *,
                 client: httpx.AsyncClient | None = None, resolver: Resolver | None = None,
                 paths: Iterable[str] = DEFAULT_PATHS, delay: float = 0.5,
                 renderer: Renderer | None = None) -> DetectionResult:
    """Fetch pages + DNS for one domain and return evidenced signals."""
    domain = validate_domain(domain)
    resolver = resolver or default_resolver
    own_client = client is None
    client = client or make_client()
    try:
        site_task = fetch_site(domain, client=client, paths=paths, delay=delay, renderer=renderer)
        result, mx, txt = await asyncio.gather(
            site_task, _safe_dns(resolver, domain, "MX"), _safe_dns(resolver, domain, "TXT")
        )
    finally:
        if own_client:
            await client.aclose()
    result.mx, result.txt = mx, txt
    match_all(signatures, result)
    return result


async def _safe_dns(resolver: Resolver, domain: str, rtype: str) -> list[str]:
    try:
        return await resolver(domain, rtype)
    except Exception as exc:
        log.warning("dns %s %s failed: %s", rtype, domain, exc)
        return []
