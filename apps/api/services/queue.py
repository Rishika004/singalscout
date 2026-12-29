"""Enqueue pipeline work. Tests replace `enqueue_detect` to avoid a broker."""

from __future__ import annotations

import uuid
from collections.abc import Iterable

from sqlalchemy.orm import Session

from apps.api.models import tables as m
from apps.api.schemas.core import ScanItemOut
from core.detect import InvalidDomain, validate_domain
from core.pipeline import detect_job_key, get_or_create_job


def enqueue_detect(job_id: uuid.UUID) -> None:
    from workers.tasks import scan_domain

    scan_domain.apply_async(args=[str(job_id)])


def enqueue_crm_sync(job_id: uuid.UUID) -> None:
    from workers.tasks import sync_company

    sync_company.apply_async(args=[str(job_id)])


def enqueue_contacts(job_id: uuid.UUID) -> None:
    from workers.tasks import find_contacts

    find_contacts.apply_async(args=[str(job_id)])


def request_scans(session: Session, org: m.Org, domains: Iterable[str], *, force: bool = False,
                  enqueue=None) -> list[ScanItemOut]:
    enqueue = enqueue or enqueue_detect
    out: list[ScanItemOut] = []
    seen: set[str] = set()
    for raw in domains:
        try:
            domain = validate_domain(raw)
        except InvalidDomain as exc:
            out.append(ScanItemOut(domain=raw, status="invalid", error=str(exc)))
            continue
        if domain in seen:
            continue
        seen.add(domain)
        key = detect_job_key(org.id, domain, force=force)
        job, created = get_or_create_job(session, org.id, key, "detect",
                                         {"domain": domain, "force": force})
        if created or job.status == "failed":
            if not created:
                job.status, job.error = "queued", None
                session.commit()
            enqueue(job.id)
        out.append(ScanItemOut(domain=domain, job_id=job.id, status=job.status))
    return out


def enqueue_research(job_id: uuid.UUID) -> None:
    from workers.tasks import research_company

    research_company.apply_async(args=[str(job_id)])


def enqueue_draft(job_id: uuid.UUID) -> None:
    from workers.tasks import draft_outreach

    draft_outreach.apply_async(args=[str(job_id)])


def enqueue_poll(mailbox_id: uuid.UUID) -> None:
    from workers.tasks import poll_mailbox

    poll_mailbox.apply_async(args=[str(mailbox_id)])
