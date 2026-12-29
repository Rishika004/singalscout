"""Contacts (§9): buying group per account, find contacts (stage 4), CSV import,
contact settings, and facts (filled by research in M6)."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from adapters.contacts.csv import CsvError, read_contacts_csv
from apps.api.db import get_session
from apps.api.deps import current_org
from apps.api.models import tables as m
from apps.api.schemas.core import JobOut
from apps.api.services.queue import enqueue_contacts
from core.contacts_stage import coverage_report, load_personas, upsert_contact
from core.detect import InvalidDomain, validate_domain
from core.pipeline import manual_contacts_job

router = APIRouter(prefix="/api", tags=["contacts"])


class ContactOut(BaseModel):
    id: uuid.UUID
    company_id: uuid.UUID
    company_domain: str
    company_name: str | None
    first_name: str | None
    last_name: str | None
    title: str | None
    seniority: str | None
    email: str | None
    email_status: str | None
    email_verifier: str | None
    linkedin_url: str | None
    persona_id: uuid.UUID | None
    persona: str | None
    source: str
    provider: str | None
    crm_id: str | None
    crm_provider: str | None
    created_at: datetime


class CoverageOut(BaseModel):
    persona_id: str
    persona: str
    covered: bool
    contact_ids: list[str]


class BuyingGroupOut(BaseModel):
    contacts: list[ContactOut]
    coverage: list[CoverageOut]
    providers: list[str]


class ContactPage(BaseModel):
    items: list[ContactOut]
    total: int
    page: int
    page_size: int


class FindContactsIn(BaseModel):
    use_providers: bool = True


class ContactSettings(BaseModel):
    auto: bool = False
    min_score: int = Field(default=30, ge=-1000, le=10000)
    per_persona: int = Field(default=1, ge=1, le=5)
    max_credits: int = Field(default=10, ge=0, le=500)


class ImportContactsOut(BaseModel):
    added: int
    updated: int
    unmatched_domains: list[str]
    errors: list[str]


class FactOut(BaseModel):
    id: uuid.UUID
    text: str
    source_url: str
    snippet: str
    created_at: datetime


def get_enqueue_contacts() -> Callable[[uuid.UUID], None]:
    return enqueue_contacts


def _out(c: m.Contact, company: m.Company, personas: dict[uuid.UUID, str]) -> ContactOut:
    return ContactOut(
        id=c.id, company_id=company.id, company_domain=company.domain, company_name=company.name,
        first_name=c.first_name, last_name=c.last_name, title=c.title, seniority=c.seniority,
        email=c.email, email_status=c.email_status, email_verifier=c.email_verifier,
        linkedin_url=c.linkedin_url, persona_id=c.persona_id,
        persona=personas.get(c.persona_id) if c.persona_id else None, source=c.source,
        provider=c.provider, crm_id=c.crm_id, crm_provider=c.crm_provider, created_at=c.created_at)


def _persona_names(session: Session, org: m.Org) -> dict[uuid.UUID, str]:
    return {p.id: p.name for p in session.scalars(select(m.Persona)
                                                  .where(m.Persona.org_id == org.id))}


def _company(session: Session, org: m.Org, account_id: uuid.UUID) -> m.Company:
    c = session.get(m.Company, account_id)
    if c is None or c.org_id != org.id:
        raise HTTPException(404, "account not found")
    return c


@router.get("/accounts/{account_id}/contacts", response_model=BuyingGroupOut)
def buying_group(account_id: uuid.UUID, org: m.Org = Depends(current_org),
                 session: Session = Depends(get_session)) -> BuyingGroupOut:
    from apps.api.services.integrations import CONTACT_PROVIDERS, get_integration

    company = _company(session, org, account_id)
    names = _persona_names(session, org)
    rows = session.scalars(select(m.Contact).where(m.Contact.company_id == company.id)
                           .order_by(m.Contact.persona_id.is_(None), m.Contact.last_name))
    return BuyingGroupOut(
        contacts=[_out(c, company, names) for c in rows],
        coverage=[CoverageOut(**c) for c in coverage_report(session, company,
                                                            load_personas(session, org.id))],
        providers=[p for p in CONTACT_PROVIDERS
                   if get_integration(session, org.id, "contacts", p) is not None])


@router.post("/accounts/{account_id}/find-contacts", response_model=JobOut, status_code=202)
def find_contacts(account_id: uuid.UUID, body: FindContactsIn | None = None,
                  org: m.Org = Depends(current_org), session: Session = Depends(get_session),
                  enqueue=Depends(get_enqueue_contacts)) -> m.Job:
    """Stage 4 now. Providers spend credits, up to the workspace's per-run cap."""
    company = _company(session, org, account_id)
    if not load_personas(session, org.id):
        raise HTTPException(409, "add at least one persona first")
    job, _ = manual_contacts_job(session, company,
                                 use_providers=(body or FindContactsIn()).use_providers)
    enqueue(job.id)
    return job


@router.get("/contacts", response_model=ContactPage)
def list_contacts(q: str | None = None, persona_id: uuid.UUID | None = None,
                  email_status: str | None = None, source: str | None = None,
                  page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200),
                  org: m.Org = Depends(current_org),
                  session: Session = Depends(get_session)) -> ContactPage:
    stmt = (select(m.Contact, m.Company).join(m.Company, m.Company.id == m.Contact.company_id)
            .where(m.Contact.org_id == org.id))
    if q:
        like = f"%{q.strip().lower()}%"
        stmt = stmt.where(or_(func.lower(m.Contact.first_name + " " + m.Contact.last_name)
                              .like(like), m.Contact.email.like(like),
                              func.lower(m.Contact.title).like(like), m.Company.domain.like(like)))
    if persona_id:
        stmt = stmt.where(m.Contact.persona_id == persona_id)
    if email_status:
        stmt = stmt.where(m.Contact.email_status == email_status)
    if source:
        stmt = stmt.where(m.Contact.source == source)
    total = session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = session.execute(stmt.order_by(m.Contact.created_at.desc(), m.Contact.id)
                           .offset((page - 1) * page_size).limit(page_size)).all()
    names = _persona_names(session, org)
    return ContactPage(items=[_out(c, co, names) for c, co in rows], total=total, page=page,
                       page_size=page_size)


@router.post("/contacts/import", response_model=ImportContactsOut)
async def import_contacts(file: UploadFile, org: m.Org = Depends(current_org),
                          session: Session = Depends(get_session)) -> ImportContactsOut:
    """Add contacts from a CSV (free). Rows attach to existing accounts by domain."""
    raw = await file.read()
    if len(raw) > 5_000_000:
        raise HTTPException(413, "CSV is larger than 5 MB")
    personas = load_personas(session, org.id)
    added = updated = 0
    unmatched: set[str] = set()
    errors: list[str] = []
    companies = {c.domain: c for c in session.scalars(select(m.Company)
                                                      .where(m.Company.org_id == org.id))}
    try:
        for line, domain, cand in read_contacts_csv(raw.decode("utf-8", errors="replace")):
            try:
                d = validate_domain(domain)
            except InvalidDomain:
                errors.append(f"line {line}: '{domain}' is not a domain")
                continue
            company = companies.get(d)
            if company is None:
                unmatched.add(d)
                continue
            _, created = upsert_contact(session, company, cand, source="csv", personas=personas)
            added += int(created)
            updated += int(not created)
    except CsvError as exc:
        raise HTTPException(422, str(exc)) from None
    session.commit()
    return ImportContactsOut(added=added, updated=updated, unmatched_domains=sorted(unmatched),
                             errors=errors[:50])


@router.get("/contacts/{contact_id}/facts", response_model=list[FactOut])
def contact_facts(contact_id: uuid.UUID, org: m.Org = Depends(current_org),
                  session: Session = Depends(get_session)) -> list[m.Fact]:
    c = session.get(m.Contact, contact_id)
    if c is None or c.org_id != org.id:
        raise HTTPException(404, "contact not found")
    return list(session.scalars(select(m.Fact).where(m.Fact.contact_id == c.id)
                                .order_by(m.Fact.created_at)))


@router.get("/contact-settings", response_model=ContactSettings)
def get_contact_settings(org: m.Org = Depends(current_org),
                         session: Session = Depends(get_session)) -> ContactSettings:
    from core.contacts_stage import load_settings

    s = load_settings(session, org.id)
    return ContactSettings(auto=s.auto, min_score=s.min_score, per_persona=s.per_persona,
                           max_credits=s.max_credits)


@router.put("/contact-settings", response_model=ContactSettings)
def put_contact_settings(body: ContactSettings, org: m.Org = Depends(current_org),
                         session: Session = Depends(get_session)) -> ContactSettings:
    from core.contacts_stage import load_settings

    load_settings(session, org.id)
    row = session.get(m.IcpSettings, org.id)
    row.contacts_auto, row.contacts_min_score = body.auto, body.min_score
    row.contacts_per_persona, row.contacts_max_credits = body.per_persona, body.max_credits
    session.commit()
    return body
