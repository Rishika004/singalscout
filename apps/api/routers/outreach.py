"""Research, grounded outreach and the approval queue (§6 stages 5-7, §9)."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from apps.api.db import get_session
from apps.api.deps import current_org
from apps.api.models import tables as m
from apps.api.routers.contacts import ContactOut, _out
from apps.api.schemas.core import JobOut
from apps.api.services import integrations as svc
from apps.api.services.queue import enqueue_draft, enqueue_research
from core.outreach import recheck_step, suppressed, usable
from core.pipeline import draft_job, draftable_contacts, manual_research_job
from core.research import ProofPoint, sync_seller_facts
from core.sending import schedule_sequence, stop_sequence

router = APIRouter(prefix="/api", tags=["outreach"])
EDITABLE = (m.SequenceStatus.draft, m.SequenceStatus.pending_approval, m.SequenceStatus.rejected)


def get_enqueue_research() -> Callable[[uuid.UUID], None]:
    return enqueue_research


def get_enqueue_draft() -> Callable[[uuid.UUID], None]:
    return enqueue_draft


# --- schemas -----------------------------------------------------------------------------------

class FactOut(BaseModel):
    id: uuid.UUID
    kind: str
    text: str
    source_url: str
    snippet: str
    contact_id: uuid.UUID | None
    created_at: datetime


class ClaimOut(BaseModel):
    text: str
    fact_id: uuid.UUID
    ref: str | None = None


class StepOut(BaseModel):
    id: uuid.UUID
    step_no: int
    channel: str
    send_after_days: int
    subject: str | None
    body: str
    claims: list[ClaimOut]
    warnings: list[str]
    edited: bool
    status: str = "draft"
    due_at: datetime | None = None
    sent_at: datetime | None = None
    error: str | None = None


class CompanyBrief(BaseModel):
    id: uuid.UUID
    domain: str
    name: str | None
    score: float | None


class SequenceOut(BaseModel):
    id: uuid.UUID
    status: str
    writer: str | None
    attempts: int
    issues: list[str]
    decided_at: datetime | None
    decision_note: str | None
    created_at: datetime
    updated_at: datetime
    contact: ContactOut
    company: CompanyBrief
    steps: list[StepOut]
    facts: list[FactOut]  # every fact the steps cite
    started_at: datetime | None = None
    stop_reason: str | None = None
    mailbox: str | None = None  # the address it sends from


class ApprovalPage(BaseModel):
    items: list[SequenceOut]
    total: int
    counts: dict[str, int]


class StepEdit(BaseModel):
    subject: str | None = Field(default=None, max_length=200)
    body: str | None = Field(default=None, min_length=1, max_length=5000)


class Decision(BaseModel):
    note: str | None = Field(default=None, max_length=1000)
    accept_warnings: bool = False


class BulkApprove(BaseModel):
    ids: list[uuid.UUID] = Field(min_length=1, max_length=200)


class BulkResult(BaseModel):
    approved: list[uuid.UUID]
    skipped: list[dict[str, str]]


class DraftIn(BaseModel):
    contact_ids: list[uuid.UUID] | None = None


class ProofPointIn(BaseModel):
    text: str = Field(min_length=3, max_length=300)
    source_url: str = Field(min_length=8, max_length=500)

    @field_validator("source_url")
    @classmethod
    def http(cls, v: str) -> str:
        if not v.startswith(("http://", "https://")):
            raise ValueError("source_url must be a web address (https://...)")
        return v.strip()


class OutreachSettingsIO(BaseModel):
    sender_name: str = Field(default="", max_length=120)
    sender_title: str = Field(default="", max_length=120)
    sender_company: str = Field(default="", max_length=120)
    website: str = Field(default="", max_length=500)
    value_prop: str = Field(default="", max_length=300)
    booking_link: str = Field(default="", max_length=500)
    proof_points: list[ProofPointIn] = Field(default_factory=list, max_length=10)
    approval_mode: Literal["manual", "auto_above_score"] = "manual"
    auto_score: float | None = Field(default=None, ge=0, le=1000)
    auto_draft: bool = False
    postal_address: str = Field(default="", max_length=400)

    @field_validator("website", "booking_link")
    @classmethod
    def url_or_blank(cls, v: str) -> str:
        v = v.strip()
        if v and not v.startswith(("http://", "https://")):
            raise ValueError("must be a web address (https://...)")
        return v


class LlmProviderOut(BaseModel):
    provider: str
    label: str
    default_model: str
    needs_key: bool
    needs_base_url: bool


class LlmStatus(BaseModel):
    connected: bool
    source: str | None  # "integration" | "env"
    integration_id: uuid.UUID | None
    provider: str | None
    model: str | None
    base_url: str | None
    providers: list[LlmProviderOut]


class LlmConnect(BaseModel):
    provider: str
    api_key: str | None = Field(default=None, max_length=400)
    model: str | None = Field(default=None, max_length=120)
    base_url: str | None = Field(default=None, max_length=500)


# --- helpers ---------------------------------------------------------------------------------

def _personas(session: Session, org_id: uuid.UUID) -> dict[uuid.UUID, str]:
    return dict(session.execute(select(m.Persona.id, m.Persona.name)
                                .where(m.Persona.org_id == org_id)).all())


def _fact_out(f: m.Fact) -> FactOut:
    return FactOut(id=f.id, kind=f.kind.value if isinstance(f.kind, m.FactKind) else f.kind,
                   text=f.text, source_url=f.source_url, snippet=f.snippet,
                   contact_id=f.contact_id, created_at=f.created_at)


def _seq_out(session: Session, seq: m.Sequence, personas: dict[uuid.UUID, str]) -> SequenceOut:
    contact = session.get(m.Contact, seq.contact_id)
    company = session.get(m.Company, seq.company_id or contact.company_id)
    steps = list(session.scalars(select(m.SequenceStep).where(
        m.SequenceStep.sequence_id == seq.id).order_by(m.SequenceStep.step_no)))
    ids = {uuid.UUID(str(c["fact_id"])) for s in steps for c in s.claims_json or []
           if c.get("fact_id")}
    facts = list(session.scalars(select(m.Fact).where(m.Fact.id.in_(ids)))) if ids else []
    return SequenceOut(
        id=seq.id, status=seq.status.value, writer=seq.writer, attempts=seq.attempts,
        issues=seq.issues_json or [], decided_at=seq.decided_at, decision_note=seq.decision_note,
        created_at=seq.created_at, updated_at=seq.updated_at,
        contact=_out(contact, company, personas),
        company=CompanyBrief(id=company.id, domain=company.domain, name=company.name,
                             score=company.score),
        steps=[StepOut(id=s.id, step_no=s.step_no, channel=s.channel.value
                       if isinstance(s.channel, m.StepChannel) else s.channel,
                       send_after_days=s.send_after_days, subject=s.subject, body=s.body,
                       claims=[ClaimOut(**c) for c in s.claims_json or []],
                       warnings=s.warnings_json or [], edited=s.edited, status=s.status,
                       due_at=s.due_at, sent_at=s.sent_at, error=s.error) for s in steps],
        facts=[_fact_out(f) for f in facts], started_at=seq.started_at,
        stop_reason=seq.stop_reason,
        mailbox=mb.address if (mb := seq.mailbox_id and session.get(m.Mailbox, seq.mailbox_id))
        else None)


def _sequence(session: Session, org: m.Org, seq_id: uuid.UUID) -> m.Sequence:
    seq = session.get(m.Sequence, seq_id)
    if seq is None or seq.org_id != org.id:
        raise HTTPException(404, "sequence not found")
    return seq


def _company(session: Session, org: m.Org, company_id: uuid.UUID) -> m.Company:
    c = session.get(m.Company, company_id)
    if c is None or c.org_id != org.id:
        raise HTTPException(404, "account not found")
    return c


def _audit(session: Session, org: m.Org, action: str, seq: m.Sequence, **payload: object) -> None:
    session.add(m.AuditLog(org_id=org.id, action=action, target=f"sequence:{seq.id}",
                           payload_json={k: v for k, v in payload.items() if v is not None}))


def _job(session: Session, job: m.Job, created: bool, enqueue: Callable) -> m.Job:
    if created or job.status == "failed":
        if not created:
            job.status, job.error = "queued", None
            session.commit()
        enqueue(job.id)
    return job


def _approve(session: Session, org: m.Org, seq: m.Sequence, body: Decision) -> None:
    if seq.status not in (m.SequenceStatus.draft, m.SequenceStatus.pending_approval):
        raise HTTPException(409, f"sequence is {seq.status.value}; only drafts waiting for "
                                 "approval can be approved")
    contact = session.get(m.Contact, seq.contact_id)
    if not usable(contact) or suppressed(session, contact):
        raise HTTPException(409, "this contact can't be emailed (invalid or suppressed address)")
    warnings = [w for s in session.scalars(select(m.SequenceStep).where(
        m.SequenceStep.sequence_id == seq.id)) for w in (s.warnings_json or [])]
    if warnings and not body.accept_warnings:
        raise HTTPException(409, {"message": "edited steps have warnings; review them or "
                                             "approve with accept_warnings", "warnings": warnings})
    now = datetime.now(UTC)
    seq.status, seq.decided_at, seq.updated_at = m.SequenceStatus.approved, now, now
    seq.decision_note = body.note or ("approved with warnings" if warnings else "approved")
    schedule_sequence(session, seq, now)
    _audit(session, org, "sequence.approve", seq, note=body.note,
           warnings=warnings or None)


# --- research --------------------------------------------------------------------------------

@router.post("/accounts/{company_id}/research", response_model=JobOut, status_code=202)
def research(company_id: uuid.UUID, org: m.Org = Depends(current_org),
             session: Session = Depends(get_session),
             enqueue: Callable = Depends(get_enqueue_research)) -> m.Job:
    company = _company(session, org, company_id)
    if company.last_scanned_at is None:
        raise HTTPException(409, "scan this account first")
    job, created = manual_research_job(session, company)
    return _job(session, job, created, enqueue)


@router.get("/accounts/{company_id}/facts", response_model=list[FactOut])
def account_facts(company_id: uuid.UUID, org: m.Org = Depends(current_org),
                  session: Session = Depends(get_session)) -> list[FactOut]:
    company = _company(session, org, company_id)
    rows = session.scalars(select(m.Fact).where(m.Fact.company_id == company.id,
                                                m.Fact.is_current.is_(True))
                           .order_by(m.Fact.kind, m.Fact.created_at))
    return [_fact_out(f) for f in rows]


# --- drafting -------------------------------------------------------------------------------------

@router.post("/accounts/{company_id}/draft", response_model=list[JobOut], status_code=202)
def draft_account(company_id: uuid.UUID, body: DraftIn | None = None,
                  org: m.Org = Depends(current_org), session: Session = Depends(get_session),
                  enqueue: Callable = Depends(get_enqueue_draft)) -> list[m.Job]:
    company = _company(session, org, company_id)
    contacts = draftable_contacts(session, company)
    if body and body.contact_ids:
        wanted = set(body.contact_ids)
        contacts = [c for c in contacts if c.id in wanted]
    if not contacts:
        raise HTTPException(409, "no one to draft for: the buying group needs a person with a "
                                 "usable email and no sequence waiting or approved")
    return [_job(session, *draft_job(session, c), enqueue) for c in contacts]


@router.post("/contacts/{contact_id}/draft", response_model=JobOut, status_code=202)
def draft_contact(contact_id: uuid.UUID, org: m.Org = Depends(current_org),
                  session: Session = Depends(get_session),
                  enqueue: Callable = Depends(get_enqueue_draft)) -> m.Job:
    c = session.get(m.Contact, contact_id)
    if c is None or c.org_id != org.id:
        raise HTTPException(404, "contact not found")
    if not usable(c):
        raise HTTPException(409, "this contact has no usable email")
    if suppressed(session, c):
        raise HTTPException(409, "this contact is on the suppression list")
    return _job(session, *draft_job(session, c), enqueue)


# --- approval queue -------------------------------------------------------------------------------

@router.get("/approvals", response_model=ApprovalPage)
def approvals(status: str = Query("pending_approval"), company_id: uuid.UUID | None = None,
              page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100),
              org: m.Org = Depends(current_org),
              session: Session = Depends(get_session)) -> ApprovalPage:
    try:
        st = m.SequenceStatus(status)
    except ValueError:
        raise HTTPException(422, f"unknown status {status!r}") from None
    base = select(m.Sequence).where(m.Sequence.org_id == org.id, m.Sequence.status == st)
    if company_id:
        base = base.where(m.Sequence.company_id == company_id)
    total = session.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = session.scalars(base.order_by(m.Sequence.updated_at.desc())
                           .offset((page - 1) * page_size).limit(page_size))
    counts = dict(session.execute(select(m.Sequence.status, func.count()).where(
        m.Sequence.org_id == org.id).group_by(m.Sequence.status)).all())
    personas = _personas(session, org.id)
    return ApprovalPage(items=[_seq_out(session, s, personas) for s in rows], total=total,
                        counts={(k.value if isinstance(k, m.SequenceStatus) else k): v
                                for k, v in counts.items()})


@router.get("/sequences/{seq_id}", response_model=SequenceOut)
def get_sequence(seq_id: uuid.UUID, org: m.Org = Depends(current_org),
                 session: Session = Depends(get_session)) -> SequenceOut:
    return _seq_out(session, _sequence(session, org, seq_id), _personas(session, org.id))


@router.get("/accounts/{company_id}/sequences", response_model=list[SequenceOut])
def account_sequences(company_id: uuid.UUID, org: m.Org = Depends(current_org),
                      session: Session = Depends(get_session)) -> list[SequenceOut]:
    company = _company(session, org, company_id)
    personas = _personas(session, org.id)
    rows = session.scalars(select(m.Sequence).where(m.Sequence.company_id == company.id)
                           .order_by(m.Sequence.updated_at.desc()))
    return [_seq_out(session, s, personas) for s in rows]


@router.patch("/sequences/{seq_id}/steps/{step_id}", response_model=SequenceOut)
def edit_step(seq_id: uuid.UUID, step_id: uuid.UUID, body: StepEdit,
              org: m.Org = Depends(current_org),
              session: Session = Depends(get_session)) -> SequenceOut:
    seq = _sequence(session, org, seq_id)
    if seq.status not in EDITABLE:
        raise HTTPException(409, f"sequence is {seq.status.value}; it can no longer be edited")
    step = session.get(m.SequenceStep, step_id)
    if step is None or step.sequence_id != seq.id:
        raise HTTPException(404, "step not found")
    changed = False
    if body.subject is not None and body.subject != step.subject:
        step.subject, changed = body.subject.strip() or None, True
    if body.body is not None and body.body != step.body:
        step.body, changed = body.body.strip(), True
    if changed:
        step.edited = True
        step.warnings_json = recheck_step(session, step)
        seq.updated_at = datetime.now(UTC)
        if seq.status == m.SequenceStatus.rejected:
            seq.status = m.SequenceStatus.pending_approval
        _audit(session, org, "sequence.edit", seq, step=step.step_no,
               warnings=step.warnings_json or None)
        session.commit()
    return _seq_out(session, seq, _personas(session, org.id))


@router.post("/sequences/{seq_id}/approve", response_model=SequenceOut)
def approve(seq_id: uuid.UUID, body: Decision | None = None, org: m.Org = Depends(current_org),
            session: Session = Depends(get_session)) -> SequenceOut:
    seq = _sequence(session, org, seq_id)
    _approve(session, org, seq, body or Decision())
    session.commit()
    return _seq_out(session, seq, _personas(session, org.id))


@router.post("/approvals/approve", response_model=BulkResult)
def bulk_approve(body: BulkApprove, org: m.Org = Depends(current_org),
                 session: Session = Depends(get_session)) -> BulkResult:
    """Approves each sequence that has no warnings; the rest are reported, not approved."""
    out = BulkResult(approved=[], skipped=[])
    for sid in dict.fromkeys(body.ids):
        seq = session.get(m.Sequence, sid)
        if seq is None or seq.org_id != org.id:
            out.skipped.append({"id": str(sid), "reason": "not found"})
            continue
        try:
            _approve(session, org, seq, Decision(note="bulk approved"))
            out.approved.append(sid)
        except HTTPException as exc:
            d = exc.detail
            out.skipped.append({"id": str(sid),
                                "reason": d["message"] if isinstance(d, dict) else str(d)})
    session.commit()
    return out


@router.post("/sequences/{seq_id}/reject", response_model=SequenceOut)
def reject(seq_id: uuid.UUID, body: Decision | None = None, org: m.Org = Depends(current_org),
           session: Session = Depends(get_session)) -> SequenceOut:
    seq = _sequence(session, org, seq_id)
    if seq.status not in (m.SequenceStatus.draft, m.SequenceStatus.pending_approval):
        raise HTTPException(409, f"sequence is {seq.status.value}")
    now = datetime.now(UTC)
    seq.status, seq.decided_at, seq.updated_at = m.SequenceStatus.rejected, now, now
    seq.decision_note = (body.note if body else None) or "rejected"
    _audit(session, org, "sequence.reject", seq, note=body.note if body else None)
    session.commit()
    return _seq_out(session, seq, _personas(session, org.id))


@router.post("/sequences/{seq_id}/regenerate", response_model=JobOut, status_code=202)
def regenerate(seq_id: uuid.UUID, org: m.Org = Depends(current_org),
               session: Session = Depends(get_session),
               enqueue: Callable = Depends(get_enqueue_draft)) -> m.Job:
    seq = _sequence(session, org, seq_id)
    if seq.status not in EDITABLE:
        raise HTTPException(409, f"sequence is {seq.status.value}; stop it before redrafting")
    contact = session.get(m.Contact, seq.contact_id)
    _audit(session, org, "sequence.regenerate", seq)
    session.commit()
    return _job(session, *draft_job(session, contact), enqueue)


@router.post("/sequences/{seq_id}/stop", response_model=SequenceOut)
def stop(seq_id: uuid.UUID, org: m.Org = Depends(current_org),
         session: Session = Depends(get_session)) -> SequenceOut:
    seq = _sequence(session, org, seq_id)
    if seq.status in (m.SequenceStatus.stopped, m.SequenceStatus.completed):
        raise HTTPException(409, f"sequence is already {seq.status.value}")
    if not stop_sequence(session, seq, "manual"):
        seq.status, seq.stop_reason = m.SequenceStatus.stopped, "manual"
        seq.updated_at = datetime.now(UTC)
    _audit(session, org, "sequence.stop", seq)
    session.commit()
    return _seq_out(session, seq, _personas(session, org.id))


# --- settings ---------------------------------------------------------------------------------

def _settings_out(session: Session, org: m.Org) -> OutreachSettingsIO:
    from core.outreach import load_sender

    _, row = load_sender(session, org.id)
    session.commit()
    seller = session.scalars(select(m.Fact).where(
        m.Fact.org_id == org.id, m.Fact.company_id.is_(None), m.Fact.is_current.is_(True))
        .order_by(m.Fact.created_at))
    proofs = [ProofPointIn(text=f.text, source_url=f.source_url) for f in seller
              if f.text != row.value_prop.strip() and f.source_url.startswith("http")]
    return OutreachSettingsIO(
        sender_name=row.sender_name, sender_title=row.sender_title,
        sender_company=row.sender_company, website=row.website, value_prop=row.value_prop,
        booking_link=row.booking_link, proof_points=proofs,
        approval_mode=row.approval_mode.value, auto_score=row.auto_score,
        auto_draft=row.auto_draft, postal_address=row.postal_address)


@router.get("/outreach-settings", response_model=OutreachSettingsIO)
def get_outreach_settings(org: m.Org = Depends(current_org),
                          session: Session = Depends(get_session)) -> OutreachSettingsIO:
    return _settings_out(session, org)


@router.put("/outreach-settings", response_model=OutreachSettingsIO)
def put_outreach_settings(body: OutreachSettingsIO, org: m.Org = Depends(current_org),
                          session: Session = Depends(get_session)) -> OutreachSettingsIO:
    from core.outreach import load_sender

    if body.approval_mode == "auto_above_score" and body.auto_score is None:
        raise HTTPException(422, "auto-approval needs a minimum score")
    if body.value_prop and not body.website:
        raise HTTPException(422, "add your website: it is the source for your value proposition")
    _, row = load_sender(session, org.id)
    for k in ("sender_name", "sender_title", "sender_company", "website", "value_prop",
              "booking_link", "auto_score", "auto_draft", "postal_address"):
        setattr(row, k, getattr(body, k))
    row.approval_mode = m.ApprovalMode(body.approval_mode)
    row.updated_at = datetime.now(UTC)
    sync_seller_facts(session, org.id, sender_company=body.sender_company, website=body.website,
                      value_prop=body.value_prop,
                      proof_points=[ProofPoint(p.text, p.source_url) for p in body.proof_points])
    session.commit()
    return _settings_out(session, org)


# --- LLM ------------------------------------------------------------------------------------

def _llm_status(session: Session, org: m.Org) -> LlmStatus:
    providers = [LlmProviderOut(provider=p, label=svc.LLM_LABELS[p], default_model=model,
                                needs_key=p != "ollama", needs_base_url=p == "custom")
                 for p, (_, model) in svc.LLM_PROVIDERS.items()]
    row = svc.get_integration(session, org.id, "llm")
    cfg = svc.llm_config(session, org.id)
    if cfg is None:
        return LlmStatus(connected=False, source=None, integration_id=None, provider=None,
                         model=None, base_url=None, providers=providers)
    return LlmStatus(connected=True, source="integration" if row else "env",
                     integration_id=row.id if row else None, provider=cfg.get("provider"),
                     model=cfg.get("model"), base_url=cfg.get("base_url"), providers=providers)


@router.get("/integrations/llm", response_model=LlmStatus)
def llm_status(org: m.Org = Depends(current_org),
               session: Session = Depends(get_session)) -> LlmStatus:
    return _llm_status(session, org)


@router.post("/integrations/llm", response_model=LlmStatus, status_code=201)
def connect_llm(body: LlmConnect, org: m.Org = Depends(current_org),
                session: Session = Depends(get_session)) -> LlmStatus:
    if body.provider not in svc.LLM_PROVIDERS:
        raise HTTPException(404, f"unknown provider {body.provider!r}")
    if body.provider != "ollama" and not (body.api_key or "").strip():
        raise HTTPException(422, "an API key is required for this provider")
    try:
        svc.connect_llm(session, org, body.provider, api_key=(body.api_key or "").strip() or None,
                        model=body.model, base_url=body.base_url)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # network errors etc.
        raise HTTPException(400, f"could not reach the provider: {type(exc).__name__}") from exc
    return _llm_status(session, org)
