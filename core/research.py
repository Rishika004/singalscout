"""Stage 5: research. Builds the `facts` an outreach draft is allowed to use (§6).

Every fact has a `source_url` and the exact `snippet` it came from. Research only reads what
the scanner already saved (page snapshots, signals) and the contact records, so it costs
nothing and never fetches anything new:

* signal  - each detected technology, with the scanner's evidence
* site    - the company's own description of itself (meta / og description, first heading)
* hiring  - open roles listed on its careers page
* person  - a contact's job title, from the record it came from (provider, CRM, CSV)
* seller  - your own offer and proof points, written in Settings (see `sync_seller_facts`)

Facts that are no longer found are removed unless a draft already cites them.
Embeddings (pgvector) are left empty until an embedding provider is added.
"""

from __future__ import annotations

import html as html_lib
import logging
import re
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from apps.api.models import tables as m
from core.detect import page_role

log = logging.getLogger("signalscout.research")

SnapshotLoader = Callable[[str], str | None]
MAX_ROLES = 6
ROLE_WORDS = re.compile(
    r"\b(engineer|developer|designer|manager|director|head of|lead|vp|vice president|"
    r"marketing|sales|account executive|sdr|bdr|revops|operations|customer success|support|"
    r"analyst|scientist|product|recruiter|architect|specialist|counsel|accountant|"
    r"intern|consultant|administrator|coordinator)\b", re.I)
NOT_ROLES = re.compile(
    r"\b(our|we|you|your|why|how|what|meet|life at|story|stories|benefits|perks|culture|"
    r"values|team|teams|"
    r"apply|join|see all|view all|open roles|careers|jobs|learn more|read more|blog|"
    r"cookie|privacy|terms|sign in|log in|contact)\b", re.I)


@dataclass
class FactDraft:
    kind: m.FactKind
    text: str
    source_url: str
    snippet: str
    contact_id: uuid.UUID | None = None

    @property
    def key(self) -> tuple[Any, ...]:
        return (self.kind.value, self.contact_id, self.text.lower())


@dataclass
class ResearchResult:
    company_id: str
    facts: int = 0
    added: int = 0
    removed: int = 0
    kinds: dict[str, int] = field(default_factory=dict)
    pages_read: int = 0
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


# --- HTML -> facts ---------------------------------------------------------------------------

def _clean(text: str) -> str:
    text = re.sub(r"\s+", " ", html_lib.unescape(text or "")).strip()
    return re.sub(r"\s+([.,!?;:])", r"\1", text)  # text split across inline tags


def _meta(html: str, *names: str) -> str | None:
    for name in names:
        for pat in (
            rf"<meta[^>]+(?:name|property)=['\"]{re.escape(name)}['\"][^>]*content=['\"]([^'\"]+)",
            rf"<meta[^>]+content=['\"]([^'\"]+)['\"][^>]*(?:name|property)=['\"]{re.escape(name)}['\"]",
        ):
            hit = re.search(pat, html, re.I)
            if hit and _clean(hit.group(1)):
                return _clean(hit.group(1))
    return None


class _Texts(HTMLParser):
    """Collects visible text of headings, links and list items (skips script/style/nav)."""

    BLOCKS = {"h1", "h2", "h3", "h4", "a", "li", "td", "span", "div", "p"}
    SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header", "template"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.items: list[tuple[str, str]] = []  # (tag, text)
        self._stack: list[tuple[str, list[str]]] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in self.SKIP:
            self._skip += 1
        elif tag in self.BLOCKS:
            self._stack.append((tag, []))

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP:
            self._skip = max(0, self._skip - 1)
            return
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i][0] == tag:
                t, parts = self._stack.pop(i)
                text = _clean(" ".join(parts))
                if text:
                    self.items.append((t, text))
                break

    def handle_data(self, data: str) -> None:
        if self._skip or not self._stack:
            return
        for _, parts in self._stack:
            parts.append(data)


def _texts(html: str) -> list[tuple[str, str]]:
    p = _Texts()
    try:
        p.feed(html)
        p.close()
    except Exception:  # malformed HTML: keep what was parsed
        pass
    return p.items


def site_facts(company_name: str, url: str, html: str) -> list[FactDraft]:
    out: list[FactDraft] = []
    desc = _meta(html, "description", "og:description", "twitter:description")
    if desc and 25 <= len(desc) <= 400:
        out.append(FactDraft(m.FactKind.site, f"{company_name} describes itself as: {desc}",
                             url, desc))
    h1 = next((t for tag, t in _texts(html) if tag == "h1" and 12 <= len(t) <= 160), None)
    if h1 and (not desc or h1.lower() not in desc.lower()):
        out.append(FactDraft(m.FactKind.site, f"{company_name}'s website headline: {h1}", url, h1))
    return out


def hiring_facts(company_name: str, url: str, html: str) -> list[FactDraft]:
    roles: list[str] = []
    seen: set[str] = set()
    for tag, text in _texts(html):
        if tag not in {"a", "h2", "h3", "h4", "li", "td"} or not 6 <= len(text) <= 70:
            continue
        if not ROLE_WORDS.search(text) or NOT_ROLES.search(text) or text.endswith((".", "?")) \
                or ": " in text:  # "Meet Ana: Support Specialist" is a story, not an opening
            continue
        if len(text.split()) > 9 or text.lower() in seen:
            continue
        seen.add(text.lower())
        roles.append(text)
        if len(roles) >= MAX_ROLES:
            break
    return [FactDraft(m.FactKind.hiring, f"{company_name} is hiring: {r}", url, r) for r in roles]


def signal_facts(company_name: str, signals: Iterable[m.Signal]) -> list[FactDraft]:
    out = []
    for s in signals:
        source = s.source if "://" in s.source else f"dns:{s.source}"
        out.append(FactDraft(m.FactKind.signal, f"{company_name} uses {s.technology}", source,
                             s.evidence or s.technology))
    return out


def person_source(c: m.Contact, crm_url: str | None) -> str:
    if c.linkedin_url:
        return c.linkedin_url
    if crm_url:
        return crm_url
    extra = f":{c.provider}" if c.provider and c.provider != c.source else ""
    return f"record:{c.source}{extra}"


def person_facts(company_name: str, contacts: Iterable[m.Contact],
                 crm_url: Callable[[m.Contact], str | None]) -> list[FactDraft]:
    out = []
    for c in contacts:
        name = f"{c.first_name or ''} {c.last_name or ''}".strip()
        if not name or not c.title:
            continue
        out.append(FactDraft(m.FactKind.person, f"{name} is {c.title} at {company_name}",
                             person_source(c, crm_url(c)), c.title, contact_id=c.id))
    return out


# --- stage 5 ------------------------------------------------------------------------------

def cited_fact_ids(session: Session, org_id: uuid.UUID) -> set[str]:
    ids: set[str] = set()
    for claims in session.scalars(
            select(m.SequenceStep.claims_json).join(m.Sequence)
            .where(m.Sequence.org_id == org_id)):
        for c in claims or []:
            if c.get("fact_id"):
                ids.add(str(c["fact_id"]))
    return ids


def _replace_facts(session: Session, owner: dict[str, Any], current: list[m.Fact],
                   drafts: list[FactDraft], keep: set[str]) -> tuple[int, int]:
    by_key = {(f.kind.value if isinstance(f.kind, m.FactKind) else f.kind, f.contact_id,
               f.text.lower()): f for f in current}
    added = removed = 0
    wanted: set[tuple[Any, ...]] = set()
    for d in drafts:
        if d.key in wanted:
            continue
        wanted.add(d.key)
        row = by_key.get(d.key)
        if row is None:
            session.add(m.Fact(id=uuid.uuid4(), kind=d.kind, text=d.text[:2000],
                               source_url=d.source_url, snippet=d.snippet[:2000],
                               contact_id=d.contact_id, is_current=True, **owner))
            added += 1
        else:
            row.source_url, row.snippet = d.source_url, d.snippet[:2000]
            row.is_current = True
    for k, row in by_key.items():
        if k in wanted:
            continue
        if str(row.id) in keep:
            row.is_current = False  # no longer found, but a draft cites it: keep its source
        else:
            session.delete(row)
            removed += 1
    return added, removed


def research_company(session: Session, company: m.Company, *,
                     load_snapshot: SnapshotLoader | None = None,
                     crm_url: Callable[[m.Contact], str | None] | None = None,
                     now: datetime | None = None) -> ResearchResult:
    from core.pipeline import current_signals

    now = now or datetime.now(UTC)
    load = load_snapshot or s3_snapshot_loader
    name = company.name or company.domain
    res = ResearchResult(company_id=str(company.id))
    drafts: list[FactDraft] = signal_facts(name, current_signals(session, company))

    # newest snapshot per URL, from the latest scan only
    snaps = list(session.scalars(
        select(m.ScanSnapshot).where(m.ScanSnapshot.company_id == company.id,
                                     m.ScanSnapshot.s3_key.is_not(None))
        .order_by(m.ScanSnapshot.fetched_at.desc())))
    latest = snaps[0].fetched_at if snaps else None
    for snap in (s for s in snaps if s.fetched_at == latest):
        if snap.status_code is None or not 200 <= snap.status_code < 400:
            continue
        try:
            html = load(snap.s3_key)
        except Exception as exc:  # snapshots are best effort
            res.errors.append(f"snapshot {snap.url}: {type(exc).__name__}")
            continue
        if not html:
            continue
        res.pages_read += 1
        role = page_role(snap.url)
        if role in ("home", "about"):
            drafts += site_facts(name, snap.url, html)
        elif role == "careers":
            drafts += hiring_facts(name, snap.url, html)

    contacts = list(session.scalars(select(m.Contact).where(m.Contact.company_id == company.id)))
    drafts += person_facts(name, contacts, crm_url or (lambda c: None))

    current = list(session.scalars(select(m.Fact).where(m.Fact.company_id == company.id)))
    res.added, res.removed = _replace_facts(
        session, {"company_id": company.id, "org_id": company.org_id}, current, drafts,
        cited_fact_ids(session, company.org_id))
    session.flush()
    facts = list(session.scalars(select(m.Fact).where(m.Fact.company_id == company.id,
                                                      m.Fact.is_current.is_(True))))
    res.facts = len(facts)
    for f in facts:
        k = f.kind.value if isinstance(f.kind, m.FactKind) else str(f.kind)
        res.kinds[k] = res.kinds.get(k, 0) + 1
    company.researched_at = now
    session.add(m.Activity(org_id=company.org_id, company_id=company.id, type="research",
                           payload_json=res.as_dict(), crm_synced=False))
    session.commit()
    return res


def s3_snapshot_loader(key: str) -> str | None:
    from apps.api.services.storage import get_s3
    from core.config import get_settings

    obj = get_s3().get_object(Bucket=get_settings().s3_bucket, Key=key)
    return obj["Body"].read().decode("utf-8", "replace")


# --- seller facts (your offer) ------------------------------------------------------------------

@dataclass
class ProofPoint:
    text: str
    source_url: str


def sync_seller_facts(session: Session, org_id: uuid.UUID, *, sender_company: str,
                      website: str, value_prop: str, proof_points: list[ProofPoint]) -> None:
    """Your value proposition and proof points become facts the writer may cite."""
    drafts: list[FactDraft] = []
    if value_prop.strip() and website.strip():
        drafts.append(FactDraft(m.FactKind.seller, value_prop.strip(), website.strip(),
                                value_prop.strip()))
    for p in proof_points:
        if p.text.strip() and p.source_url.strip():
            drafts.append(FactDraft(m.FactKind.seller, p.text.strip(), p.source_url.strip(),
                                    p.text.strip()))
    current = list(session.scalars(select(m.Fact).where(
        m.Fact.org_id == org_id, m.Fact.company_id.is_(None))))
    _replace_facts(session, {"org_id": org_id, "company_id": None}, current, drafts,
                   cited_fact_ids(session, org_id))
    session.flush()
