"""Accounts and jobs (§9)."""

from __future__ import annotations

import csv
import io
import uuid
from collections.abc import Callable

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile
from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from apps.api.db import get_session
from apps.api.deps import current_org
from apps.api.models import tables as m
from apps.api.schemas.core import (
    AccountDetail,
    AccountPage,
    AccountSummary,
    ImportOut,
    JobOut,
    ScanIn,
    ScanItemOut,
    SignalOut,
    SnapshotOut,
)
from apps.api.services.integrations import record_url
from apps.api.services.queue import enqueue_crm_sync, enqueue_detect, request_scans
from core.detect import InvalidDomain, validate_domain
from core.evidence import SpanFinder
from core.library import build_signatures
from core.pipeline import get_or_create_company, load_library, manual_crm_sync_job

router = APIRouter(prefix="/api", tags=["accounts"])


def get_enqueue() -> Callable[[uuid.UUID], None]:
    return enqueue_detect


def get_enqueue_sync() -> Callable[[uuid.UUID], None]:
    return enqueue_crm_sync


def _current():
    """Correlated condition: a signal seen in the account's latest scan."""
    return (m.Signal.company_id == m.Company.id) & (
        m.Signal.last_seen_at >= m.Company.last_scanned_at
    )


@router.post("/accounts/scan", response_model=list[ScanItemOut], status_code=202)
def scan_accounts(body: ScanIn, org: m.Org = Depends(current_org),
                  session: Session = Depends(get_session),
                  enqueue=Depends(get_enqueue)) -> list[ScanItemOut]:
    """Queue a detect -> score pipeline per domain. Same domain, same day = same job."""
    return request_scans(session, org, body.domains, force=body.force, enqueue=enqueue)


@router.post("/accounts/import", response_model=ImportOut)
async def import_accounts(file: UploadFile, scan: bool = True,
                          org: m.Org = Depends(current_org),
                          session: Session = Depends(get_session),
                          enqueue=Depends(get_enqueue)) -> ImportOut:
    """CSV with a `domain` column; optional name, employees, industry, country."""
    raw = (await file.read(5_000_001))
    if len(raw) > 5_000_000:
        raise HTTPException(413, "CSV larger than 5 MB")
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig", "replace")))
    fields = {f.strip().lower() for f in (reader.fieldnames or [])}
    if "domain" not in fields:
        raise HTTPException(422, "CSV needs a 'domain' column")
    imported = updated = 0
    errors: list[str] = []
    domains: list[str] = []
    for n, row in enumerate(reader, start=2):
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
        try:
            domain = validate_domain(row.get("domain", ""))
        except InvalidDomain as exc:
            errors.append(f"line {n}: {exc}")
            continue
        existed = session.scalar(select(m.Company.id).where(
            m.Company.org_id == org.id, m.Company.domain == domain)) is not None
        company = get_or_create_company(session, org.id, domain)
        if row.get("name"):
            company.name = row["name"][:200]
        if row.get("employees"):
            try:
                company.employees = int(row["employees"].replace(",", ""))
            except ValueError:
                errors.append(f"line {n}: employees {row['employees']!r} is not a number")
        if row.get("industry"):
            company.industry = row["industry"][:120]
        if row.get("country"):
            company.country = row["country"].upper()[:2]
        updated += existed
        imported += not existed
        domains.append(domain)
    session.commit()
    scans = request_scans(session, org, domains, enqueue=enqueue) if scan else []
    return ImportOut(imported=imported, updated=updated, errors=errors, scans=scans)


@router.get("/accounts", response_model=AccountPage)
def list_accounts(min_score: float | None = None, tech: str | None = None,
                  new_signal: bool | None = None, q: str | None = None,
                  page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200),
                  org: m.Org = Depends(current_org),
                  session: Session = Depends(get_session)) -> AccountPage:
    stmt = select(m.Company).where(m.Company.org_id == org.id)
    if min_score is not None:
        stmt = stmt.where(m.Company.score >= min_score)
    if q:
        stmt = stmt.where(m.Company.domain.ilike(f"%{q.strip().lower()}%"))
    if tech:
        stmt = stmt.where(exists().where(_current(), func.lower(m.Signal.technology)
                                         == tech.strip().lower()))
    if new_signal is not None:
        has_new = exists().where(_current(), m.Signal.is_new.is_(True))
        stmt = stmt.where(has_new if new_signal else ~has_new)
    total = session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = list(session.scalars(
        stmt.order_by(m.Company.score.desc().nulls_last(), m.Company.domain)
        .offset((page - 1) * page_size).limit(page_size)))
    return AccountPage(items=[_summary(session, c) for c in rows], total=total, page=page,
                       page_size=page_size)


def _signals(session: Session, c: m.Company) -> list[tuple[m.Signal, bool]]:
    rows = session.scalars(select(m.Signal).where(m.Signal.company_id == c.id)
                           .order_by(m.Signal.technology))
    return [(s, bool(c.last_scanned_at and s.last_seen_at >= c.last_scanned_at)) for s in rows]


def _summary(session: Session, c: m.Company, sigs=None) -> AccountSummary:
    sigs = sigs if sigs is not None else _signals(session, c)
    out = AccountSummary.model_validate(c)
    out.technologies = [s.technology for s, cur in sigs if cur]
    out.new_signals = [s.technology for s, cur in sigs if cur and s.is_new]
    return out


def _company(session: Session, org: m.Org, account_id: uuid.UUID) -> m.Company:
    c = session.get(m.Company, account_id)
    if c is None or c.org_id != org.id:
        raise HTTPException(404, "account not found")
    return c


@router.get("/accounts/{account_id}", response_model=AccountDetail)
def get_account(account_id: uuid.UUID, org: m.Org = Depends(current_org),
                session: Session = Depends(get_session)) -> AccountDetail:
    c = _company(session, org, account_id)
    sigs = _signals(session, c)
    snaps = session.scalars(select(m.ScanSnapshot).where(m.ScanSnapshot.company_id == c.id)
                            .order_by(m.ScanSnapshot.fetched_at.desc()).limit(20))
    jobs = session.scalars(select(m.Job).where(m.Job.company_id == c.id)
                           .order_by(m.Job.created_at.desc()).limit(20))
    base = _summary(session, c, sigs)
    span = SpanFinder(build_signatures(load_library(session, org.id)))
    return AccountDetail(
        **base.model_dump(), crm_id=c.crm_id, crm_provider=c.crm_provider,
        crm_url=record_url(session, c), crm_synced_at=c.crm_synced_at,
        crm_properties=c.crm_properties_json or {}, score_reasons=c.score_reasons_json or [],
        signals=[SignalOut.model_validate(s).model_copy(
                     update={"current": cur, "match": span(s.technology, s.evidence)})
                 for s, cur in sigs],
        snapshots=[SnapshotOut.model_validate(s) for s in snaps],
        jobs=[JobOut.model_validate(j) for j in jobs],
    )


@router.post("/accounts/{account_id}/rescan", response_model=ScanItemOut, status_code=202)
def rescan_account(account_id: uuid.UUID, org: m.Org = Depends(current_org),
                   session: Session = Depends(get_session),
                   enqueue=Depends(get_enqueue)) -> ScanItemOut:
    c = _company(session, org, account_id)
    return request_scans(session, org, [c.domain], force=True, enqueue=enqueue)[0]


@router.post("/accounts/{account_id}/sync", response_model=JobOut, status_code=202)
def sync_account(account_id: uuid.UUID, org: m.Org = Depends(current_org),
                 session: Session = Depends(get_session),
                 enqueue=Depends(get_enqueue_sync)) -> m.Job:
    """Push this account's current signals to the CRM now (stage 3 only)."""
    c = _company(session, org, account_id)
    if c.last_scanned_at is None:
        raise HTTPException(409, "scan the account before syncing it")
    job, _ = manual_crm_sync_job(session, c)
    enqueue(job.id)
    return job


@router.post("/crm/sync-all", response_model=list[JobOut], status_code=202)
def sync_all(org: m.Org = Depends(current_org), session: Session = Depends(get_session),
             enqueue=Depends(get_enqueue_sync)) -> list[m.Job]:
    """Queue a CRM sync for every scanned account (e.g. right after connecting HubSpot)."""
    jobs = []
    for c in session.scalars(select(m.Company).where(m.Company.org_id == org.id,
                                                     m.Company.last_scanned_at.is_not(None))):
        job, _ = manual_crm_sync_job(session, c)
        enqueue(job.id)
        jobs.append(job)
    return jobs


@router.get("/jobs", response_model=list[JobOut])
def list_jobs(status: str | None = None, stage: str | None = None,
              limit: int = Query(100, ge=1, le=500), org: m.Org = Depends(current_org),
              session: Session = Depends(get_session)) -> list[m.Job]:
    stmt = select(m.Job).where(m.Job.org_id == org.id)
    if status:
        stmt = stmt.where(m.Job.status == status)
    if stage:
        stmt = stmt.where(m.Job.stage == stage)
    return list(session.scalars(stmt.order_by(m.Job.created_at.desc()).limit(limit)))


@router.get("/jobs/{job_id}", response_model=JobOut)
def get_job(job_id: uuid.UUID, org: m.Org = Depends(current_org),
            session: Session = Depends(get_session)) -> m.Job:
    job = session.get(m.Job, job_id)
    if job is None or job.org_id != org.id:
        raise HTTPException(404, "job not found")
    return job
