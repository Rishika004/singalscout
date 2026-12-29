"""Celery tasks. Names `signalscout.<stage>.<name>` route to that stage's queue."""

from __future__ import annotations

import logging
import time
import uuid

import redis

from apps.api.services.health import HEARTBEAT_KEY
from core.config import get_settings
from workers.celery_app import app

log = logging.getLogger("signalscout.tasks")


@app.task(name="signalscout.system.heartbeat")
def heartbeat() -> float:
    """Scheduled by beat; proves broker + beat + worker are alive (read by /readyz)."""
    now = time.time()
    settings = get_settings()
    r = redis.Redis.from_url(settings.redis_url)
    r.set(HEARTBEAT_KEY, now, ex=int(settings.heartbeat_max_age_s * 2))
    return now


@app.task(name="signalscout.detect.scan_domain", bind=True, max_retries=2,
          default_retry_delay=60)
def scan_domain(self, job_id: str) -> dict:
    """Stage 1. On success, enqueue stage 2 (score) for the account."""
    from apps.api.db import session_scope
    from core.pipeline import ScanFailed, run_detect_job, score_job_for

    with session_scope() as session:
        try:
            job = run_detect_job(session, uuid.UUID(job_id))
        except ScanFailed as exc:
            if not exc.retryable:
                return {"job_id": job_id, "status": "failed", "error": str(exc)}
            raise self.retry(exc=exc) from exc
        if job.status == "succeeded":
            score_job, created = score_job_for(session, job)
            if created or score_job.status in ("queued", "failed"):
                score_company.apply_async(args=[str(score_job.id)])
        return {"job_id": job_id, "status": job.status}


@app.task(name="signalscout.score.score_company")
def score_company(job_id: str) -> dict:
    """Stage 2: transparent score + reasons."""
    from apps.api.db import session_scope
    from core.pipeline import run_score_job

    with session_scope() as session:
        job = run_score_job(session, uuid.UUID(job_id))
        if job.status == "succeeded":
            from core.pipeline import crm_sync_job_for

            sync_job, created = crm_sync_job_for(session, job)
            if created or sync_job.status in ("queued", "failed"):
                sync_company.apply_async(args=[str(sync_job.id)])
        return {"job_id": job_id, "status": job.status, "score": job.result_json.get("score")}


@app.task(name="signalscout.crm_sync.sync_company", bind=True, max_retries=4,
          default_retry_delay=30)
def sync_company(self, job_id: str) -> dict:
    """Stage 3: write signals to the CRM (HubSpot if connected, else local)."""
    from adapters.crm.hubspot import HubSpotError
    from apps.api.db import session_scope
    from core.pipeline import run_crm_sync_job

    with session_scope() as session:
        try:
            job = run_crm_sync_job(session, uuid.UUID(job_id))
        except HubSpotError as exc:
            if not exc.retryable:
                return {"job_id": job_id, "status": "failed", "error": str(exc)}
            raise self.retry(exc=exc) from exc
        if job.status == "succeeded":
            from core.pipeline import contacts_job_for

            nxt = contacts_job_for(session, job)
            if nxt and (nxt[1] or nxt[0].status in ("queued", "failed")):
                find_contacts.apply_async(args=[str(nxt[0].id)])
        return {"job_id": job_id, "status": job.status, "crm_id": job.result_json.get("crm_id")}


@app.task(name="signalscout.contacts.find_contacts", bind=True, max_retries=2,
          default_retry_delay=60)
def find_contacts(self, job_id: str) -> dict:
    """Stage 4: persona coverage, fill gaps from providers, verify, push to CRM."""
    from adapters.http import ProviderError
    from apps.api.db import session_scope
    from core.pipeline import run_contacts_job

    with session_scope() as session:
        try:
            job = run_contacts_job(session, uuid.UUID(job_id))
        except ProviderError as exc:
            if not exc.retryable:
                return {"job_id": job_id, "status": "failed", "error": str(exc)}
            raise self.retry(exc=exc) from exc
        if job.status == "succeeded":
            from core.pipeline import drafts_after_contacts

            for nxt in drafts_after_contacts(session, job):
                draft_outreach.apply_async(args=[str(nxt.id)])
        return {"job_id": job_id, "status": job.status,
                "added": job.result_json.get("added"),
                "credits_used": job.result_json.get("credits_used")}


@app.task(name="signalscout.research.research_company")
def research_company(job_id: str) -> dict:
    """Stage 5: facts with sources, from saved pages, signals and contact records."""
    from apps.api.db import session_scope
    from core.pipeline import run_research_job

    with session_scope() as session:
        job = run_research_job(session, uuid.UUID(job_id))
        return {"job_id": job_id, "status": job.status, "facts": job.result_json.get("facts")}


@app.task(name="signalscout.outreach_draft.draft_outreach", bind=True, max_retries=1,
          default_retry_delay=120)
def draft_outreach(self, job_id: str) -> dict:
    """Stage 6 + 7: grounded sequence for one contact, into the approval queue."""
    from apps.api.db import session_scope
    from core.pipeline import run_draft_job

    with session_scope() as session:
        job = run_draft_job(session, uuid.UUID(job_id))
        return {"job_id": job_id, "status": job.status,
                "sequence_id": job.result_json.get("sequence_id")}
