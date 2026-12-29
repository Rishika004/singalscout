"""PostgreSQL data model (§8)."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    ARRAY,
    Boolean,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    MetaData,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

EMBEDDING_DIM = 1536

NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)
    type_annotation_map = {dict[str, Any]: JSONB, list[Any]: JSONB}


def _enum(cls: type[enum.Enum], name: str) -> Enum:
    # VARCHAR + CHECK instead of native PG enums: adding a value needs no type migration.
    return Enum(
        cls,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=32,
        values_callable=lambda e: [m.value for m in e],
    )


def _pk() -> Mapped[uuid.UUID]:
    return mapped_column(primary_key=True, default=uuid.uuid4)


def _created() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


def _org_fk() -> Mapped[uuid.UUID]:
    return mapped_column(ForeignKey("orgs.id", ondelete="CASCADE"), index=True, nullable=False)


# --- enums ----------------------------------------------------------------------------

class UserRole(enum.StrEnum):
    owner = "owner"
    admin = "admin"
    member = "member"


class SignalKind(enum.StrEnum):
    target = "target"
    integrates_with = "integrates_with"
    disqualify = "disqualify"


class WorkflowMode(enum.StrEnum):
    on_demand = "on_demand"
    scheduled = "scheduled"
    triggered = "triggered"


class ApprovalMode(enum.StrEnum):
    manual = "manual"
    auto_above_score = "auto_above_score"


class SequenceStatus(enum.StrEnum):
    draft = "draft"
    pending_approval = "pending_approval"
    approved = "approved"
    active = "active"
    stopped = "stopped"
    completed = "completed"
    rejected = "rejected"


class StepChannel(enum.StrEnum):
    email = "email"
    linkedin_connect = "linkedin_connect"
    linkedin_message = "linkedin_message"


class ReplyKind(enum.StrEnum):
    interested = "interested"
    not_now = "not_now"
    not_interested = "not_interested"
    referral = "referral"
    ooo = "ooo"  # out of office: the sequence keeps going
    unsubscribe = "unsubscribe"
    bounce = "bounce"
    other = "other"


# --- tables ---------------------------------------------------------------------------

class Org(Base):
    __tablename__ = "orgs"
    id: Mapped[uuid.UUID] = _pk()
    name: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = _created()


class User(Base):
    __tablename__ = "users"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org_fk()
    email: Mapped[str] = mapped_column(String(320), unique=True)
    name: Mapped[str | None] = mapped_column(String(200))
    role: Mapped[UserRole] = mapped_column(_enum(UserRole, "user_role"), default=UserRole.member)
    created_at: Mapped[datetime] = _created()


class Integration(Base):
    __tablename__ = "integrations"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org_fk()
    kind: Mapped[str] = mapped_column(String(32))  # techdata, contacts, crm, mail, ...
    provider: Mapped[str] = mapped_column(String(64))
    config_json_encrypted: Mapped[str] = mapped_column(Text)  # Fernet token (core.crypto)
    status: Mapped[str] = mapped_column(String(32), default="connected")
    created_at: Mapped[datetime] = _created()
    __table_args__ = (UniqueConstraint("org_id", "kind", "provider"),)


class SignalDefinition(Base):
    __tablename__ = "signal_definitions"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org_fk()
    technology: Mapped[str] = mapped_column(String(120))
    category: Mapped[str] = mapped_column(String(64))
    patterns_json: Mapped[dict[str, Any]] = mapped_column(default=dict)
    weight: Mapped[int] = mapped_column(Integer, default=0)
    kind: Mapped[SignalKind] = mapped_column(_enum(SignalKind, "signal_kind"))
    __table_args__ = (UniqueConstraint("org_id", "technology", "kind"),)


class IcpSettings(Base):
    __tablename__ = "icp_settings"
    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orgs.id", ondelete="CASCADE"), primary_key=True
    )
    firmographics_json: Mapped[dict[str, Any]] = mapped_column(default=dict)
    integration_bonus: Mapped[int] = mapped_column(Integer, default=10)
    disqualify_penalty: Mapped[int] = mapped_column(Integer, default=100)
    new_signal_bonus: Mapped[int] = mapped_column(Integer, default=20)
    rescan_days: Mapped[int] = mapped_column(Integer, default=7)
    # stage 4 (contacts): off by default because providers spend paid credits
    contacts_auto: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    contacts_min_score: Mapped[int] = mapped_column(Integer, default=30, server_default="30")
    contacts_per_persona: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    contacts_max_credits: Mapped[int] = mapped_column(Integer, default=10, server_default="10")


class Persona(Base):
    __tablename__ = "personas"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org_fk()
    name: Mapped[str] = mapped_column(String(120))
    title_keywords: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    seniority: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    departments: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)


class Company(Base):
    __tablename__ = "companies"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org_fk()
    domain: Mapped[str] = mapped_column(String(253))
    name: Mapped[str | None] = mapped_column(String(200))
    crm_id: Mapped[str | None] = mapped_column(String(128))
    crm_provider: Mapped[str | None] = mapped_column(String(32))  # which CRM crm_id belongs to
    crm_properties_json: Mapped[dict[str, Any]] = mapped_column(default=dict,
                                                                server_default="{}")
    crm_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    employees: Mapped[int | None] = mapped_column(Integer)
    industry: Mapped[str | None] = mapped_column(String(120))
    country: Mapped[str | None] = mapped_column(String(2))
    score: Mapped[float | None] = mapped_column(Float, index=True)
    score_reasons_json: Mapped[list[Any]] = mapped_column(default=list)
    last_scanned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    researched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()
    __table_args__ = (UniqueConstraint("org_id", "domain"),)


class Signal(Base):
    __tablename__ = "signals"
    id: Mapped[uuid.UUID] = _pk()
    company_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("companies.id", ondelete="CASCADE"), index=True
    )
    technology: Mapped[str] = mapped_column(String(120), index=True)
    category: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(Text)  # URL or DNS record
    evidence: Mapped[str] = mapped_column(Text)  # exact matched text
    is_new: Mapped[bool] = mapped_column(Boolean, default=False)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # one row per technology per account; first_seen/last_seen track history
    __table_args__ = (UniqueConstraint("company_id", "technology"),)


class ScanSnapshot(Base):
    __tablename__ = "scan_snapshots"
    id: Mapped[uuid.UUID] = _pk()
    company_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("companies.id", ondelete="CASCADE"), index=True
    )
    url: Mapped[str] = mapped_column(Text)
    s3_key: Mapped[str | None] = mapped_column(Text)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    status_code: Mapped[int | None] = mapped_column(Integer)


class Contact(Base):
    __tablename__ = "contacts"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org_fk()
    company_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("companies.id", ondelete="CASCADE"), index=True
    )
    crm_id: Mapped[str | None] = mapped_column(String(128))
    first_name: Mapped[str | None] = mapped_column(String(120))
    last_name: Mapped[str | None] = mapped_column(String(120))
    title: Mapped[str | None] = mapped_column(String(200))
    email: Mapped[str | None] = mapped_column(String(320), index=True)
    email_status: Mapped[str | None] = mapped_column(String(32))
    linkedin_url: Mapped[str | None] = mapped_column(Text)
    persona_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("personas.id", ondelete="SET NULL")
    )
    provider: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = _created()
    crm_provider: Mapped[str | None] = mapped_column(String(32))
    source: Mapped[str] = mapped_column(String(32), default="signalscout",
                                        server_default="signalscout")  # signalscout | crm | csv
    seniority: Mapped[str | None] = mapped_column(String(32))
    email_verifier: Mapped[str | None] = mapped_column(String(32))
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    provider_ref: Mapped[str | None] = mapped_column(String(128))  # id at the data provider


class FactKind(enum.StrEnum):
    signal = "signal"  # a detected technology (from signals)
    site = "site"  # the company's own words on its website
    hiring = "hiring"  # open roles on its careers page
    person = "person"  # a contact's role, from the provider / CRM / CSV record
    seller = "seller"  # your own offer and proof points (Settings)


class Fact(Base):
    """Everything outreach may state. A fact without a source is not allowed."""

    __tablename__ = "facts"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("orgs.id", ondelete="CASCADE"), index=True
    )
    company_id: Mapped[uuid.UUID | None] = mapped_column(  # NULL for seller facts
        ForeignKey("companies.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[FactKind] = mapped_column(_enum(FactKind, "fact_kind"),
                                           default=FactKind.site, server_default="site")
    # False once research no longer finds it; kept only because a draft cites it
    is_current: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    contact_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("contacts.id", ondelete="CASCADE"), index=True
    )
    text: Mapped[str] = mapped_column(Text)
    source_url: Mapped[str] = mapped_column(Text)  # required: no fact without a source
    snippet: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIM))
    created_at: Mapped[datetime] = _created()


class Workflow(Base):
    __tablename__ = "workflows"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org_fk()
    name: Mapped[str] = mapped_column(String(200))
    mode: Mapped[WorkflowMode] = mapped_column(_enum(WorkflowMode, "workflow_mode"))
    cron: Mapped[str | None] = mapped_column(String(120))
    crm_list_id: Mapped[str | None] = mapped_column(String(128))
    trigger_json: Mapped[dict[str, Any]] = mapped_column(default=dict)
    approval_mode: Mapped[ApprovalMode] = mapped_column(
        _enum(ApprovalMode, "approval_mode"), default=ApprovalMode.manual
    )
    auto_score: Mapped[float | None] = mapped_column(Float)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class OutreachSettings(Base):
    """Who is writing, what they offer, and how drafts get approved (§6 stages 6-7)."""

    __tablename__ = "outreach_settings"
    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orgs.id", ondelete="CASCADE"), primary_key=True
    )
    sender_name: Mapped[str] = mapped_column(String(120), default="", server_default="")
    sender_title: Mapped[str] = mapped_column(String(120), default="", server_default="")
    sender_company: Mapped[str] = mapped_column(String(120), default="", server_default="")
    website: Mapped[str] = mapped_column(Text, default="", server_default="")
    value_prop: Mapped[str] = mapped_column(Text, default="", server_default="")
    booking_link: Mapped[str] = mapped_column(Text, default="", server_default="")
    approval_mode: Mapped[ApprovalMode] = mapped_column(
        _enum(ApprovalMode, "approval_mode"), default=ApprovalMode.manual,
        server_default="manual")
    auto_score: Mapped[float | None] = mapped_column(Float)
    auto_draft: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    updated_at: Mapped[datetime] = _created()
    # CAN-SPAM and similar laws: every commercial email carries a postal address
    postal_address: Mapped[str] = mapped_column(Text, default="", server_default="")


class Mailbox(Base):
    """A sending mailbox with its own limits and schedule (§6 stage 8, §11)."""

    __tablename__ = "mailboxes"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org_fk()
    provider: Mapped[str] = mapped_column(String(32))  # local | smtp | gmail | outlook
    address: Mapped[str] = mapped_column(String(320))
    display_name: Mapped[str] = mapped_column(String(120), default="", server_default="")
    config_encrypted: Mapped[str] = mapped_column(Text, default="", server_default="")
    status: Mapped[str] = mapped_column(String(32), default="connected",
                                        server_default="connected")  # connected|error|removed
    last_error: Mapped[str | None] = mapped_column(Text)
    paused: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    pause_reason: Mapped[str | None] = mapped_column(Text)
    daily_cap: Mapped[int] = mapped_column(Integer, default=30, server_default="30")
    warmup: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    window_start: Mapped[int] = mapped_column(Integer, default=9, server_default="9")
    window_end: Mapped[int] = mapped_column(Integer, default=17, server_default="17")
    timezone: Mapped[str] = mapped_column(String(64), default="UTC", server_default="UTC")
    weekdays_only: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    min_gap_s: Mapped[int] = mapped_column(Integer, default=90, server_default="90")
    max_gap_s: Mapped[int] = mapped_column(Integer, default=300, server_default="300")
    next_send_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    inbox_cursor: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default="{}")
    last_polled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dns_json: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default="{}")
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()
    __table_args__ = (UniqueConstraint("org_id", "address"),)


class Sequence(Base):
    __tablename__ = "sequences"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("orgs.id", ondelete="CASCADE"), index=True
    )
    contact_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("contacts.id", ondelete="CASCADE"), index=True
    )
    company_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("companies.id", ondelete="CASCADE"), index=True
    )
    writer: Mapped[str | None] = mapped_column(String(120))  # "template" or the LLM model
    attempts: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    issues_json: Mapped[list[Any]] = mapped_column(default=list, server_default="[]")
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _created()
    workflow_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workflows.id", ondelete="SET NULL"), index=True
    )
    status: Mapped[SequenceStatus] = mapped_column(
        _enum(SequenceStatus, "sequence_status"), default=SequenceStatus.draft, index=True
    )
    mailbox_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("mailboxes.id", ondelete="SET NULL"), index=True
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # replied | bounced | unsubscribed | meeting | suppressed | invalid_email | manual
    stop_reason: Mapped[str | None] = mapped_column(String(64))


class SequenceStep(Base):
    __tablename__ = "sequence_steps"
    id: Mapped[uuid.UUID] = _pk()
    sequence_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("sequences.id", ondelete="CASCADE"), index=True
    )
    channel: Mapped[StepChannel] = mapped_column(_enum(StepChannel, "step_channel"))
    step_no: Mapped[int] = mapped_column(Integer)
    send_after_days: Mapped[int] = mapped_column(Integer, default=0)
    subject: Mapped[str | None] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    claims_json: Mapped[list[Any]] = mapped_column(default=list)  # each claim -> fact_id
    warnings_json: Mapped[list[Any]] = mapped_column(default=list, server_default="[]")
    edited: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    status: Mapped[str] = mapped_column(String(32), default="draft")
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    message_id: Mapped[str | None] = mapped_column(String(255), index=True)
    # stage 8: draft -> scheduled -> queued -> sending -> sent | failed | skipped;
    # LinkedIn steps: scheduled -> due (a task for you) -> done | skipped
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    error: Mapped[str | None] = mapped_column(Text)
    thread_id: Mapped[str | None] = mapped_column(String(255))
    provider_id: Mapped[str | None] = mapped_column(String(255))
    bounced: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    __table_args__ = (UniqueConstraint("sequence_id", "step_no"),)


class Reply(Base):
    """An inbox message that answers one of our emails (§6 stage 9). Mail that doesn't
    belong to a sequence is never stored."""

    __tablename__ = "replies"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org_fk()
    mailbox_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("mailboxes.id", ondelete="CASCADE"), index=True
    )
    sequence_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("sequences.id", ondelete="SET NULL"), index=True
    )
    step_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("sequence_steps.id", ondelete="SET NULL")
    )
    contact_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("contacts.id", ondelete="CASCADE"), index=True
    )
    provider_id: Mapped[str] = mapped_column(String(255))
    message_id: Mapped[str | None] = mapped_column(String(255))
    from_email: Mapped[str] = mapped_column(String(320))
    from_name: Mapped[str | None] = mapped_column(String(200))
    subject: Mapped[str | None] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text, default="")
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    kind: Mapped[ReplyKind] = mapped_column(_enum(ReplyKind, "reply_kind"), index=True)
    kind_source: Mapped[str] = mapped_column(String(16), default="rules",
                                             server_default="rules")  # rules | person
    referral_email: Mapped[str | None] = mapped_column(String(320))
    handled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = _created()
    __table_args__ = (UniqueConstraint("mailbox_id", "provider_id"),)


class Activity(Base):
    __tablename__ = "activities"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org_fk()
    company_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("companies.id", ondelete="CASCADE"), index=True
    )
    contact_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("contacts.id", ondelete="CASCADE"), index=True
    )
    type: Mapped[str] = mapped_column(String(64))
    payload_json: Mapped[dict[str, Any]] = mapped_column(default=dict)
    crm_synced: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = _created()


class Meeting(Base):
    __tablename__ = "meetings"
    id: Mapped[uuid.UUID] = _pk()
    contact_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("contacts.id", ondelete="CASCADE"), index=True
    )
    provider: Mapped[str] = mapped_column(String(64))
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    event_id: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = _created()
    __table_args__ = (UniqueConstraint("provider", "event_id"),)


class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org_fk()
    idempotency_key: Mapped[str] = mapped_column(String(512), unique=True)
    stage: Mapped[str] = mapped_column(String(32), index=True)
    status: Mapped[str] = mapped_column(String(32), default="queued", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), default=Decimal("0"))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    company_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("companies.id", ondelete="SET NULL"), index=True
    )
    payload_json: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default="{}")
    result_json: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default="{}")
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Suppression(Base):
    __tablename__ = "suppression_list"
    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orgs.id", ondelete="CASCADE"), primary_key=True
    )
    email_or_domain: Mapped[str] = mapped_column(String(320), primary_key=True)
    reason: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = _created()


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org_fk()
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    action: Mapped[str] = mapped_column(String(120))
    target: Mapped[str | None] = mapped_column(Text)
    payload_json: Mapped[dict[str, Any]] = mapped_column(default=dict)
    created_at: Mapped[datetime] = _created()
