"""Stage 4: contacts (§6).

Pull the account's CRM contacts; map everyone to the persona map; for each persona with
too few people, ask providers in priority order (never spending more than the credit
budget); verify every new email; push new contacts to the CRM, associated with the
company and tagged as found by SignalScout.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from adapters.base import CRM, ContactCandidate, ContactProvider, EmailVerifier
from adapters.http import ProviderError
from apps.api.models import tables as m
from core.personas import PersonaSpec, best_persona, coverage, seniority_of

log = logging.getLogger("signalscout.contacts")

SENDABLE = {"valid", "catch_all", "unknown"}  # anything but invalid counts toward coverage


@dataclass
class ContactsSettings:
    per_persona: int = 1
    max_credits: int = 10
    auto: bool = False
    min_score: int = 30


@dataclass
class ContactsResult:
    from_crm: int = 0
    added: int = 0
    credits_used: int = 0
    verified: int = 0
    pushed_to_crm: int = 0
    coverage: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    providers_tried: list[str] = field(default_factory=list)
    budget_exhausted: bool = False

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def load_settings(session: Session, org_id: uuid.UUID) -> ContactsSettings:
    from core.pipeline import load_icp

    load_icp(session, org_id)  # creates the row with defaults if missing
    row = session.get(m.IcpSettings, org_id)
    return ContactsSettings(per_persona=row.contacts_per_persona,
                            max_credits=row.contacts_max_credits, auto=row.contacts_auto,
                            min_score=row.contacts_min_score)


def load_personas(session: Session, org_id: uuid.UUID) -> list[PersonaSpec]:
    rows = session.scalars(select(m.Persona).where(m.Persona.org_id == org_id)
                           .order_by(m.Persona.name))
    return [PersonaSpec.of(str(p.id), p.name, p.title_keywords or [], p.seniority or [])
            for p in rows]


def _norm_linkedin(url: str | None) -> str | None:
    if not url:
        return None
    u = url.lower().split("?")[0].rstrip("/")
    return u.replace("http://", "https://").replace("https://linkedin", "https://www.linkedin")


def find_existing(session: Session, company: m.Company, c: ContactCandidate) -> m.Contact | None:
    q = select(m.Contact).where(m.Contact.company_id == company.id)
    if c.email:
        row = session.scalars(q.where(m.Contact.email == c.email.lower())).first()
        if row:
            return row
    li = _norm_linkedin(c.linkedin_url)
    for row in session.scalars(q):
        if li and _norm_linkedin(row.linkedin_url) == li:
            return row
        if (c.full_name and not c.email and not row.email and
                f"{row.first_name or ''} {row.last_name or ''}".strip().lower()
                == c.full_name.lower()):
            return row
    return None


def upsert_contact(session: Session, company: m.Company, c: ContactCandidate, *,
                   source: str, personas: list[PersonaSpec]) -> tuple[m.Contact, bool]:
    row = find_existing(session, company, c)
    created = row is None
    if created:
        row = m.Contact(org_id=company.org_id, company_id=company.id, source=source,
                        provider=c.provider)
        session.add(row)
    # fill blanks; never overwrite what a human or the CRM already has
    row.first_name = row.first_name or c.first_name or None
    row.last_name = row.last_name or c.last_name or None
    row.title = row.title or c.title
    if c.email and not row.email:
        row.email, row.email_status, row.email_verified_at = c.email.lower(), None, None
    row.linkedin_url = row.linkedin_url or c.linkedin_url
    row.provider_ref = row.provider_ref or c.provider_ref
    row.seniority = seniority_of(row.title)
    p = best_persona(row.title, personas)
    row.persona_id = uuid.UUID(p.id) if p else None
    session.flush()
    return row, created


def coverage_report(session: Session, company: m.Company,
                    personas: list[PersonaSpec]) -> list[dict[str, Any]]:
    rows = list(session.scalars(select(m.Contact).where(m.Contact.company_id == company.id)))
    usable = [(str(r.id), str(r.persona_id) if r.persona_id else None) for r in rows
              if r.email_status != "invalid"]
    return [{"persona_id": c.persona.id, "persona": c.persona.name, "covered": c.covered,
             "contact_ids": c.contact_ids} for c in coverage(personas, usable)]


async def _verify(row: m.Contact, verifier: EmailVerifier, res: ContactsResult,
                  now: datetime) -> bool:
    """Verify one email. Returns False when the verifier is failing (stop calling it)."""
    try:
        row.email_status = await verifier.verify(row.email)
        row.email_verifier, row.email_verified_at = verifier.name, now
        res.verified += 1
        return True
    except ProviderError as exc:
        row.email_status = row.email_status or "unverified"
        res.errors.append(str(exc))
        return False


async def run_contacts(session: Session, company: m.Company, *, crm: CRM, crm_provider: str,
                       providers: list[ContactProvider], verifier: EmailVerifier,
                       settings: ContactsSettings, personas: list[PersonaSpec],
                       now: datetime | None = None) -> ContactsResult:
    now = now or datetime.now(UTC)
    res = ContactsResult()
    in_crm = bool(company.crm_id) and company.crm_provider == crm_provider

    # 1. what the CRM already knows (local CRM: the contacts table already is the CRM)
    if in_crm and crm_provider != "local":
        try:
            for c in await crm.list_contacts(company.crm_id):
                row, created = upsert_contact(session, company, c, source="crm",
                                              personas=personas)
                row.crm_id = row.crm_id or str(c.raw.get("id") or "") or None
                row.crm_provider = crm_provider
                res.from_crm += int(created)
        except Exception as exc:  # CRM read failure must not block filling gaps
            res.errors.append(f"reading CRM contacts: {exc}")
    for row in session.scalars(select(m.Contact).where(m.Contact.company_id == company.id)):
        p = best_persona(row.title, personas)
        row.persona_id = uuid.UUID(p.id) if p else None
        row.seniority = seniority_of(row.title)
    session.flush()

    # 2. fill persona gaps from providers, in priority order, within the credit budget.
    #    New emails are verified straight away: an invalid one doesn't fill the gap.
    budget = settings.max_credits
    verifier_ok = True
    for cov in coverage_report(session, company, personas):
        persona = next(p for p in personas if p.id == cov["persona_id"])
        need = settings.per_persona - len(cov["contact_ids"])
        for provider in providers:
            if need <= 0:
                break
            if budget <= 0:
                res.budget_exhausted = True
                break
            if provider.name not in res.providers_tried:
                res.providers_tried.append(provider.name)
            try:
                found = await provider.find_contacts(
                    company.domain, list(persona.title_keywords), limit=min(need, budget),
                    seniority=list(persona.seniority))
            except ProviderError as exc:
                res.errors.append(str(exc))
                continue
            spent = sum(c.credits for c in found)
            budget -= spent
            res.credits_used += spent
            for c in found:
                row, created = upsert_contact(session, company, c, source="signalscout",
                                              personas=personas)
                res.added += int(created)
                if created and row.email and verifier_ok:
                    verifier_ok = await _verify(row, verifier, res, now)
                if (created and row.email and row.email_status != "invalid"
                        and row.persona_id and str(row.persona_id) == persona.id):
                    need -= 1

    # 3. verify every other email that hasn't been checked (CRM / CSV contacts)
    for row in list(session.scalars(select(m.Contact).where(
            m.Contact.company_id == company.id, m.Contact.email.is_not(None),
            m.Contact.email_verified_at.is_(None)))):
        if not verifier_ok or not await _verify(row, verifier, res, now):
            break  # the verifier is failing; the rest are tried next run

    # 4. push new, usable contacts to the CRM
    if in_crm:
        for row in session.scalars(select(m.Contact).where(
                m.Contact.company_id == company.id, m.Contact.crm_id.is_(None),
                m.Contact.source != "crm")):
            if row.email_status == "invalid":
                continue
            if crm_provider == "local":
                row.crm_id, row.crm_provider = str(row.id), "local"
                res.pushed_to_crm += 1
                continue
            cand = ContactCandidate(first_name=row.first_name or "", last_name=row.last_name or "",
                                    title=row.title, email=row.email,
                                    linkedin_url=row.linkedin_url, provider=row.provider or "")
            try:
                row.crm_id = await crm.upsert_contact(company.crm_id, cand)
                row.crm_provider = crm_provider
                res.pushed_to_crm += 1
            except Exception as exc:
                res.errors.append(f"CRM upsert {row.email or row.last_name}: {exc}")

    res.coverage = coverage_report(session, company, personas)
    session.add(m.Activity(org_id=company.org_id, company_id=company.id, type="contacts",
                           payload_json=res.as_dict(), crm_synced=in_crm))
    session.commit()
    return res


def run_contacts_blocking(session: Session, company: m.Company, **kwargs: Any) -> ContactsResult:
    async def go() -> ContactsResult:
        try:
            return await run_contacts(session, company, **kwargs)
        finally:
            for obj in [kwargs.get("crm"), kwargs.get("verifier"), *kwargs.get("providers", [])]:
                close = getattr(obj, "aclose", None)
                if close:
                    await close()

    return asyncio.run(go())
