"""Pipeline stages that touch the database (§6): detect -> score.

Celery tasks (workers/tasks.py), the CLI and tests all call these functions, so the
behaviour is identical whichever way a scan is started.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from apps.api.models import tables as m
from core.detect import DetectionResult, detect, playwright_renderer, validate_domain
from core.idempotency import job_key
from core.library import (
    DEFAULT_ICP,
    DEFAULT_LIBRARY,
    DEFAULT_PERSONAS,
    LibraryEntry,
    build_signatures,
    definitions,
)
from core.score import Firmographics, FoundSignal, Icp, ScoreResult, score_account
from core.signatures import CompiledSignature

log = logging.getLogger("signalscout.pipeline")

Detector = Callable[[str, list[CompiledSignature]], DetectionResult]
SnapshotStore = Callable[[str, str], None]

DEFAULT_ORG_NAME = "Demo workspace"


class ScanFailed(RuntimeError):
    """The site could not be read. `retryable` is False when the site answered and refused
    (e.g. HTTP 403 from a WAF): retrying would only hammer it."""

    def __init__(self, message: str, retryable: bool = True):
        super().__init__(message)
        self.retryable = retryable


# --- workspace bootstrap -------------------------------------------------------------------

def ensure_default_org(session: Session) -> m.Org:
    """Single-workspace dev mode until auth lands: create and seed one org (§15)."""
    org = session.scalars(select(m.Org).order_by(m.Org.created_at).limit(1)).first()
    if org:
        return org
    org = m.Org(name=DEFAULT_ORG_NAME)
    session.add(org)
    session.flush()
    session.add(m.IcpSettings(
        org_id=org.id,
        firmographics_json=DEFAULT_ICP["firmographics"],
        integration_bonus=DEFAULT_ICP["integration_bonus"],
        disqualify_penalty=DEFAULT_ICP["disqualify_penalty"],
        new_signal_bonus=DEFAULT_ICP["new_signal_bonus"],
        rescan_days=DEFAULT_ICP["rescan_days"],
    ))
    for e in DEFAULT_LIBRARY:
        session.add(m.SignalDefinition(org_id=org.id, technology=e.technology,
                                       category=e.category, kind=m.SignalKind(e.kind),
                                       weight=e.weight, patterns_json=e.patterns))
    for p in DEFAULT_PERSONAS:
        session.add(m.Persona(org_id=org.id, **p))
    session.commit()
    return org


def load_library(session: Session, org_id: uuid.UUID) -> list[LibraryEntry]:
    rows = session.scalars(
        select(m.SignalDefinition).where(m.SignalDefinition.org_id == org_id)
        .order_by(m.SignalDefinition.technology)
    )
    return [LibraryEntry(r.technology, r.category, r.kind.value, r.weight, r.patterns_json or {})
            for r in rows]


def load_icp(session: Session, org_id: uuid.UUID) -> tuple[Icp, int]:
    row = session.get(m.IcpSettings, org_id)
    if row is None:
        row = m.IcpSettings(org_id=org_id, firmographics_json={}, integration_bonus=10,
                            disqualify_penalty=100, new_signal_bonus=20, rescan_days=7)
        session.add(row)
        session.flush()
    icp = Icp(row.integration_bonus, row.disqualify_penalty, row.new_signal_bonus,
              row.firmographics_json or {})
    return icp, row.rescan_days


# --- jobs ----------------------------------------------------------------------------------

def get_or_create_job(session: Session, org_id: uuid.UUID, key: str, stage: str,
                      payload: dict[str, Any], company_id: uuid.UUID | None = None
                      ) -> tuple[m.Job, bool]:
    """Insert a job unless one with this idempotency key exists. Returns (job, created)."""
    new_id = uuid.uuid4()
    stmt = insert(m.Job).values(
        id=new_id, org_id=org_id, idempotency_key=key, stage=stage, status="queued",
        attempts=0, payload_json=payload, result_json={}, company_id=company_id,
    ).on_conflict_do_nothing(index_elements=["idempotency_key"])
    session.execute(stmt)
    session.commit()
    job = session.scalars(select(m.Job).where(m.Job.idempotency_key == key)).one()
    return job, job.id == new_id


def detect_job_key(org_id: uuid.UUID, domain: str, *, force: bool = False,
                   day: datetime | None = None) -> str:
    day = (day or datetime.now(UTC)).date()
    parts: list[object] = [domain]
    if force:  # an explicit rescan is a new logical job
        parts += ["force", uuid.uuid4().hex[:12]]
    return job_key("detect", org_id, *parts, day=day)


def _run(session: Session, job: m.Job, fn: Callable[[], dict[str, Any]]) -> m.Job:
    if job.status in ("succeeded", "skipped"):
        return job  # idempotent: a retry or duplicate delivery does nothing
    job.status, job.attempts, job.error = "running", job.attempts + 1, None
    session.commit()
    start = time.perf_counter()
    try:
        result = fn()
    except Exception as exc:
        session.rollback()
        job = session.get(m.Job, job.id)
        job.status, job.error = "failed", f"{type(exc).__name__}: {exc}"[:2000]
        job.result_json = {"retryable": getattr(exc, "retryable", True)}
        job.latency_ms = int((time.perf_counter() - start) * 1000)
        session.commit()
        raise
    job = session.get(m.Job, job.id)
    job.status = result.pop("job_status", "succeeded")
    job.result_json = result
    job.company_id = result.get("company_id") and uuid.UUID(result["company_id"])
    job.latency_ms = int((time.perf_counter() - start) * 1000)
    session.commit()
    return job


# --- stage 1: detect -----------------------------------------------------------------------

def default_detector(domain: str, signatures: list[CompiledSignature]) -> DetectionResult:
    from core.config import get_settings

    renderer = playwright_renderer() if get_settings().playwright_enabled else None
    return asyncio.run(detect(domain, signatures, renderer=renderer))


def s3_snapshot_store(key: str, html: str) -> None:
    from apps.api.services.storage import get_s3
    from core.config import get_settings

    get_s3().put_object(Bucket=get_settings().s3_bucket, Key=key, Body=html.encode("utf-8"),
                        ContentType="text/html; charset=utf-8")


@dataclass
class ScanOutcome:
    company_id: str
    domain: str
    status: str  # scanned | skipped
    signals: list[dict[str, Any]] = field(default_factory=list)
    new_signals: list[str] = field(default_factory=list)
    pages: list[dict[str, Any]] = field(default_factory=list)
    robots_blocked: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    reason: str | None = None


def get_or_create_company(session: Session, org_id: uuid.UUID, domain: str) -> m.Company:
    stmt = insert(m.Company).values(id=uuid.uuid4(), org_id=org_id, domain=domain,
                                    score_reasons_json=[])
    session.execute(stmt.on_conflict_do_nothing(index_elements=["org_id", "domain"]))
    return session.scalars(
        select(m.Company).where(m.Company.org_id == org_id, m.Company.domain == domain)
    ).one()


def _slug(url: str) -> str:
    path = re.sub(r"^https?://[^/]+", "", url).strip("/") or "home"
    return re.sub(r"[^a-z0-9]+", "-", path.lower())[:60]


def scan_company(session: Session, org_id: uuid.UUID, domain: str, *, force: bool = False,
                 detector: Detector | None = None, store_snapshot: SnapshotStore | None = None,
                 now: datetime | None = None) -> ScanOutcome:
    domain = validate_domain(domain)
    now = now or datetime.now(UTC)
    company = get_or_create_company(session, org_id, domain)
    _, rescan_days = load_icp(session, org_id)
    prev_scan = company.last_scanned_at
    if not force and prev_scan and now - prev_scan < timedelta(days=rescan_days):
        session.commit()
        return ScanOutcome(str(company.id), domain, "skipped",
                           reason=f"scanned {prev_scan:%Y-%m-%d %H:%M} UTC, within "
                                  f"rescan_days={rescan_days}")

    signatures = build_signatures(load_library(session, org_id))
    result = (detector or default_detector)(domain, signatures)
    if not result.home_ok and not result.robots_blocked:
        session.commit()
        home = result.pages[0] if result.pages else None
        if home and home.status_code:
            retry = home.status_code >= 500 or home.status_code == 429
            raise ScanFailed(f"{home.url} answered HTTP {home.status_code}", retryable=retry)
        raise ScanFailed("; ".join(result.errors) or f"could not fetch https://{domain}/")

    existing = {s.technology: s for s in session.scalars(
        select(m.Signal).where(m.Signal.company_id == company.id))}
    prev_current = {t for t, s in existing.items() if prev_scan and s.last_seen_at >= prev_scan}
    outcome = ScanOutcome(str(company.id), domain, "scanned",
                          robots_blocked=result.robots_blocked, errors=result.errors)
    found = set()
    for ev in result.signals:
        found.add(ev.technology)
        is_new = prev_scan is not None and ev.technology not in prev_current
        row = existing.get(ev.technology)
        if row is None:
            row = m.Signal(company_id=company.id, technology=ev.technology, first_seen_at=now)
            session.add(row)
        row.category, row.source, row.evidence = ev.category, ev.source, ev.evidence
        row.is_new, row.last_seen_at = is_new, now
        outcome.signals.append({**asdict(ev), "is_new": is_new})
        if is_new:
            outcome.new_signals.append(ev.technology)
    for tech, row in existing.items():  # gone since last scan: keep history, not new
        if tech not in found:
            row.is_new = False

    store = store_snapshot or s3_snapshot_store
    for i, page in enumerate(result.pages):
        key = None
        if page.html:
            key = f"{org_id}/{domain}/{now:%Y%m%dT%H%M%SZ}/{i}-{_slug(page.url)}.html"
            try:
                store(key, page.html)
            except Exception as exc:  # evidence is in Postgres; snapshot is best effort
                log.warning("snapshot upload failed for %s: %s", page.url, exc)
                outcome.errors.append(f"snapshot {page.url}: {type(exc).__name__}")
                key = None
        session.add(m.ScanSnapshot(company_id=company.id, url=page.url, s3_key=key,
                                   fetched_at=now, status_code=page.status_code))
        outcome.pages.append({"url": page.url, "status_code": page.status_code,
                              "rendered": page.rendered, "s3_key": key})

    company.last_scanned_at = now
    if not company.name and result.site_name:
        company.name = result.site_name[:200]
    session.commit()
    return outcome


# --- stage 2: score ------------------------------------------------------------------------

def current_signals(session: Session, company: m.Company) -> list[m.Signal]:
    if company.last_scanned_at is None:
        return []
    return list(session.scalars(
        select(m.Signal).where(m.Signal.company_id == company.id,
                               m.Signal.last_seen_at >= company.last_scanned_at)
        .order_by(m.Signal.technology)
    ))


def score_company(session: Session, company_id: uuid.UUID) -> ScoreResult:
    company = session.get(m.Company, company_id)
    if company is None:
        raise LookupError(f"company {company_id} not found")
    icp, _ = load_icp(session, company.org_id)
    defs = definitions(load_library(session, company.org_id))
    found = [FoundSignal(s.technology, s.evidence, s.source, s.is_new)
             for s in current_signals(session, company)]
    firmo = Firmographics(company.employees, company.country, company.industry)
    result = score_account(defs, found, icp, firmo)
    company.score, company.score_reasons_json = result.score, result.reasons_json()
    session.commit()
    return result


def rescore_org(session: Session, org_id: uuid.UUID) -> int:
    """Recompute every scanned account after the ICP or library changes (no network)."""
    ids = session.scalars(select(m.Company.id).where(
        m.Company.org_id == org_id, m.Company.last_scanned_at.is_not(None)))
    n = 0
    for cid in list(ids):
        score_company(session, cid)
        n += 1
    return n


# --- job runners (used by Celery tasks and the CLI) ----------------------------------------

def run_detect_job(session: Session, job_id: uuid.UUID, **scan_kwargs: Any) -> m.Job:
    job = session.get(m.Job, job_id)
    if job is None:
        raise LookupError(f"job {job_id} not found")
    payload = dict(job.payload_json or {})

    def work() -> dict[str, Any]:
        out = scan_company(session, job.org_id, payload["domain"],
                           force=bool(payload.get("force")), **scan_kwargs)
        data = asdict(out)
        data["job_status"] = "skipped" if out.status == "skipped" else "succeeded"
        return data

    return _run(session, job, work)


def run_score_job(session: Session, job_id: uuid.UUID) -> m.Job:
    job = session.get(m.Job, job_id)
    company_id = uuid.UUID(job.payload_json["company_id"])

    def work() -> dict[str, Any]:
        res = score_company(session, company_id)
        return {"company_id": str(company_id), "score": res.score,
                "reasons": res.reasons_json()}

    return _run(session, job, work)


def crm_sync_job_for(session: Session, score_job: m.Job) -> tuple[m.Job, bool]:
    """One CRM sync per score (so per scan); retries reuse it."""
    company_id = score_job.payload_json["company_id"]
    key = job_key("crm_sync", score_job.org_id, company_id, score_job.id)
    return get_or_create_job(session, score_job.org_id, key, "crm_sync",
                             {"company_id": company_id, "parent_job_id": str(score_job.id)},
                             company_id=uuid.UUID(company_id))


def manual_crm_sync_job(session: Session, company: m.Company) -> tuple[m.Job, bool]:
    key = job_key("crm_sync", company.org_id, company.id, "manual", uuid.uuid4().hex[:12])
    return get_or_create_job(session, company.org_id, key, "crm_sync",
                             {"company_id": str(company.id)}, company_id=company.id)


def run_crm_sync_job(session: Session, job_id: uuid.UUID) -> m.Job:
    from apps.api.services.integrations import run_crm_sync

    job = session.get(m.Job, job_id)
    company_id = uuid.UUID(job.payload_json["company_id"])

    def work() -> dict[str, Any]:
        res = run_crm_sync(session, job.org_id, company_id)
        return {"company_id": str(company_id), **res.as_dict(),
                "job_status": "skipped" if res.status == "skipped" else "succeeded"}

    return _run(session, job, work)


def contacts_job_for(session: Session, sync_job: m.Job) -> tuple[m.Job, bool] | None:
    """Stage 4 after a CRM sync, only when the workspace turned auto-finding on, the account
    scores high enough, and a provider is connected (providers spend paid credits)."""
    from apps.api.services.integrations import get_integration
    from core.contacts_stage import load_settings

    company_id = uuid.UUID(sync_job.payload_json["company_id"])
    company = session.get(m.Company, company_id)
    settings = load_settings(session, sync_job.org_id)
    if (not settings.auto or company is None or company.score is None
            or company.score < settings.min_score
            or get_integration(session, sync_job.org_id, "contacts") is None):
        return None
    key = job_key("contacts", sync_job.org_id, company_id, sync_job.id)
    return get_or_create_job(session, sync_job.org_id, key, "contacts",
                             {"company_id": str(company_id),
                              "parent_job_id": str(sync_job.id)}, company_id=company_id)


def manual_contacts_job(session: Session, company: m.Company,
                        use_providers: bool = True) -> tuple[m.Job, bool]:
    key = job_key("contacts", company.org_id, company.id, "manual", uuid.uuid4().hex[:12])
    return get_or_create_job(session, company.org_id, key, "contacts",
                             {"company_id": str(company.id), "use_providers": use_providers},
                             company_id=company.id)


def run_contacts_job(session: Session, job_id: uuid.UUID) -> m.Job:
    from apps.api.services.integrations import run_contacts_for

    job = session.get(m.Job, job_id)
    company_id = uuid.UUID(job.payload_json["company_id"])

    def work() -> dict[str, Any]:
        res = run_contacts_for(session, job.org_id, company_id,
                               use_providers=job.payload_json.get("use_providers", True))
        return {"company_id": str(company_id), **res.as_dict()}

    return _run(session, job, work)


def score_job_for(session: Session, detect_job: m.Job) -> tuple[m.Job, bool]:
    company_id = detect_job.result_json["company_id"]
    key = job_key("score", detect_job.org_id, company_id, detect_job.id)
    return get_or_create_job(session, detect_job.org_id, key, "score",
                             {"company_id": company_id, "parent_job_id": str(detect_job.id)},
                             company_id=uuid.UUID(company_id))


# --- stage 5: research, stage 6: outreach draft ------------------------------------------------

def manual_research_job(session: Session, company: m.Company) -> tuple[m.Job, bool]:
    key = job_key("research", company.org_id, company.id, "manual", uuid.uuid4().hex[:12])
    return get_or_create_job(session, company.org_id, key, "research",
                             {"company_id": str(company.id)}, company_id=company.id)


def research_for(session: Session, company: m.Company) -> dict[str, Any]:
    from apps.api.services.integrations import contact_record_url
    from core.research import research_company

    return research_company(session, company,
                            crm_url=lambda c: contact_record_url(session, c)).as_dict()


def run_research_job(session: Session, job_id: uuid.UUID) -> m.Job:
    job = session.get(m.Job, job_id)
    company_id = uuid.UUID(job.payload_json["company_id"])

    def work() -> dict[str, Any]:
        company = session.get(m.Company, company_id)
        if company is None:
            raise ScanFailed(f"company {company_id} not found", retryable=False)
        return research_for(session, company)

    return _run(session, job, work)


def needs_research(company: m.Company) -> bool:
    return (company.researched_at is None
            or (company.last_scanned_at is not None
                and company.researched_at < company.last_scanned_at))


def draft_job(session: Session, contact: m.Contact, *, parent: str | None = None
              ) -> tuple[m.Job, bool]:
    key = job_key("outreach_draft", contact.org_id, contact.id, parent or uuid.uuid4().hex[:12])
    return get_or_create_job(session, contact.org_id, key, "outreach_draft",
                             {"contact_id": str(contact.id), "company_id": str(contact.company_id)},
                             company_id=contact.company_id)


def run_draft_job(session: Session, job_id: uuid.UUID) -> m.Job:
    from core.outreach import NotDraftable, draft_sequence, llm_for

    job = session.get(m.Job, job_id)
    contact_id = uuid.UUID(job.payload_json["contact_id"])

    def work() -> dict[str, Any]:
        contact = session.get(m.Contact, contact_id)
        if contact is None:
            raise ScanFailed(f"contact {contact_id} not found", retryable=False)
        company = session.get(m.Company, contact.company_id)
        researched = None
        if needs_research(company) or not session.scalar(
                select(m.Fact.id).where(m.Fact.company_id == company.id).limit(1)):
            researched = research_for(session, company)
        out: dict[str, Any] = {"company_id": str(company.id), "contact_id": str(contact.id),
                               "research": researched}
        try:
            seq = draft_sequence(session, contact, llm=llm_for(session, contact.org_id))
        except NotDraftable as exc:
            return {**out, "job_status": "skipped", "reason": str(exc)}
        return {**out, "sequence_id": str(seq.id), "status": seq.status.value,
                "writer": seq.writer, "attempts": seq.attempts, "issues": seq.issues_json}

    return _run(session, job, work)


def draftable_contacts(session: Session, company: m.Company) -> list[m.Contact]:
    """Buying-group contacts (persona matched, usable email) without a live sequence."""
    from core.outreach import suppressed, usable

    busy = set(session.scalars(select(m.Sequence.contact_id).where(
        m.Sequence.company_id == company.id,
        m.Sequence.status.in_([m.SequenceStatus.pending_approval, m.SequenceStatus.approved,
                               m.SequenceStatus.active]))))
    out = []
    for c in session.scalars(select(m.Contact).where(m.Contact.company_id == company.id,
                                                     m.Contact.persona_id.is_not(None))
                             .order_by(m.Contact.created_at)):
        if c.id not in busy and usable(c) and not suppressed(session, c):
            out.append(c)
    return out


def drafts_after_contacts(session: Session, contacts_job: m.Job) -> list[m.Job]:
    """Auto-draft after stage 4 only when the workspace turned it on (LLM calls cost money)."""
    from core.outreach import load_sender

    _, settings = load_sender(session, contacts_job.org_id)
    session.commit()
    if not settings.auto_draft:
        return []
    company = session.get(m.Company, uuid.UUID(contacts_job.payload_json["company_id"]))
    jobs = []
    for c in draftable_contacts(session, company):
        job, created = draft_job(session, c, parent=str(contacts_job.id))
        if created or job.status in ("queued", "failed"):
            jobs.append(job)
    return jobs
