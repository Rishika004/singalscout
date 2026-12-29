from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from core.signatures import PatternError, validate_patterns

Kind = Literal["target", "integrates_with", "disqualify"]


class OrmModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --- me ---------------------------------------------------------------------------------

class OrgOut(OrmModel):
    id: uuid.UUID
    name: str


class MeOut(BaseModel):
    org: OrgOut
    user: None = None
    auth_mode: str = "single-workspace dev mode (auth arrives with the multi-user milestone)"


# --- signal library ----------------------------------------------------------------------

class DefinitionIn(BaseModel):
    technology: str = Field(min_length=1, max_length=120)
    category: str = Field(default="", max_length=64)
    kind: Kind = "target"
    weight: int = Field(default=0, ge=-1000, le=1000)
    patterns_json: dict[str, Any] = Field(default_factory=dict)

    @field_validator("patterns_json")
    @classmethod
    def _patterns(cls, v: dict[str, Any]) -> dict[str, Any]:
        try:
            validate_patterns(v)
        except PatternError as exc:
            raise ValueError(str(exc)) from exc
        return v


class DefinitionOut(OrmModel):
    id: uuid.UUID
    technology: str
    category: str
    kind: Kind
    weight: int
    patterns_json: dict[str, Any]
    builtin: bool = False


class CatalogEntry(BaseModel):
    technology: str
    category: str
    patterns: dict[str, Any]
    in_library: bool


class SignalTestIn(BaseModel):
    domain: str
    all_signatures: bool = False  # test against the whole built-in catalog, not the library


class EvidenceOut(BaseModel):
    technology: str
    category: str
    source: str
    evidence: str
    match: tuple[int, int] | None = None  # span of the matched text inside `evidence`


class PageOut(BaseModel):
    url: str
    status_code: int | None
    error: str | None = None
    rendered: bool = False


class SignalTestOut(BaseModel):
    domain: str
    signals: list[EvidenceOut]
    matches: list[EvidenceOut]
    pages: list[PageOut]
    robots_blocked: list[str]
    mx: list[str]
    txt: list[str]
    errors: list[str]


# --- ICP & personas ---------------------------------------------------------------------

class Firmographics(BaseModel):
    employees: tuple[int, int] | None = None
    countries: list[str] = Field(default_factory=list)
    industries: list[str] = Field(default_factory=list)
    fit_points: int = Field(default=10, ge=0, le=1000)

    @field_validator("countries")
    @classmethod
    def _upper(cls, v: list[str]) -> list[str]:
        return [c.strip().upper() for c in v if c.strip()]


class IcpIn(BaseModel):
    firmographics: Firmographics = Field(default_factory=Firmographics)
    integration_bonus: int = Field(default=10, ge=0, le=1000)
    disqualify_penalty: int = Field(default=100, ge=0, le=10000)
    new_signal_bonus: int = Field(default=20, ge=0, le=1000)
    rescan_days: int = Field(default=7, ge=0, le=365)


class IcpOut(IcpIn):
    formula: str
    rescored_accounts: int | None = None


class PersonaIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    title_keywords: list[str] = Field(default_factory=list)
    seniority: list[str] = Field(default_factory=list)
    departments: list[str] = Field(default_factory=list)


class PersonaOut(PersonaIn, OrmModel):
    id: uuid.UUID


# --- accounts & jobs ---------------------------------------------------------------------

class ScanIn(BaseModel):
    domains: list[str] = Field(min_length=1, max_length=1000)
    force: bool = False


class ScanItemOut(BaseModel):
    domain: str
    job_id: uuid.UUID | None = None
    status: str
    error: str | None = None


class SignalOut(OrmModel):
    technology: str
    category: str
    source: str
    evidence: str
    is_new: bool
    first_seen_at: datetime
    last_seen_at: datetime
    current: bool = True
    match: tuple[int, int] | None = None  # span of the matched text inside `evidence`


class SnapshotOut(OrmModel):
    url: str
    s3_key: str | None
    status_code: int | None
    fetched_at: datetime


class AccountSummary(OrmModel):
    id: uuid.UUID
    domain: str
    name: str | None
    score: float | None
    employees: int | None
    industry: str | None
    country: str | None
    last_scanned_at: datetime | None
    technologies: list[str] = Field(default_factory=list)
    new_signals: list[str] = Field(default_factory=list)


class AccountPage(BaseModel):
    items: list[AccountSummary]
    total: int
    page: int
    page_size: int


class Kpis(BaseModel):
    accounts: int
    scanned: int
    with_signals: int
    new_signals: int
    in_crm: int
    avg_score: float | None
    jobs_running: int
    jobs_failed: int


class DayCount(BaseModel):
    day: str
    signals: int
    new: int


class TechCount(BaseModel):
    technology: str
    kind: str | None
    accounts: int


class FunnelStep(BaseModel):
    stage: str
    count: int


class SummaryOut(BaseModel):
    kpis: Kpis
    signals_by_day: list[DayCount]
    top_technologies: list[TechCount]
    funnel: list[FunnelStep]
    hot_accounts: list[AccountSummary]
    crm_provider: str
    hot_threshold: int


class JobOut(OrmModel):
    id: uuid.UUID
    idempotency_key: str
    stage: str
    status: str
    attempts: int
    error: str | None
    latency_ms: int | None
    company_id: uuid.UUID | None
    payload_json: dict[str, Any]
    result_json: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class AccountDetail(AccountSummary):
    crm_id: str | None
    crm_provider: str | None = None
    crm_url: str | None = None
    crm_synced_at: datetime | None = None
    crm_properties: dict[str, Any] = Field(default_factory=dict)
    score_reasons: list[dict[str, Any]]
    signals: list[SignalOut]
    snapshots: list[SnapshotOut]
    jobs: list[JobOut]


class ImportOut(BaseModel):
    imported: int
    updated: int
    errors: list[str]
    scans: list[ScanItemOut]
