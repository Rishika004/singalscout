"""Stage 3: CRM sync (§6).

Upsert the company by domain, write the technographic_* properties, and add a note
with every signal and its evidence, but only when the signals changed (so weekly
rescans don't flood the timeline). Idempotent by (crm, domain): the CRM id is
remembered on the company and reused.
"""

from __future__ import annotations

import asyncio
import html
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from adapters.base import CRM
from apps.api.models import tables as m
from core.pipeline import current_signals

PROPERTY_NAMES = ("technographic_signals", "technographic_score",
                  "technographic_last_scanned", "technographic_new_signal")


@dataclass
class SyncResult:
    status: str  # synced | skipped
    provider: str
    crm_id: str | None = None
    note_id: str | None = None
    properties: dict[str, Any] | None = None
    record_url: str | None = None
    reason: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if v is not None}


def _iso(dt: datetime | None) -> str:
    if dt is None:
        return ""
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def build_properties(company: m.Company, signals: list[m.Signal]) -> dict[str, str]:
    """CRM property values (strings, HubSpot formats: ';' multi-select, ISO datetime)."""
    techs = sorted({s.technology for s in signals})
    score = "" if company.score is None else f"{company.score:g}"
    return {
        "technographic_signals": ";".join(techs),
        "technographic_score": score,
        "technographic_last_scanned": _iso(company.last_scanned_at),
        "technographic_new_signal": "true" if any(s.is_new for s in signals) else "false",
    }


def _source_html(source: str) -> str:
    if source.startswith(("http://", "https://")):
        return f'<a href="{html.escape(source, quote=True)}">{html.escape(source)}</a>'
    return html.escape(source.replace("dns:", "DNS "))


def build_note(company: m.Company, signals: list[m.Signal]) -> str:
    """HTML note: each signal with its evidence and source, then the score breakdown."""
    e = html.escape
    parts = [f"<p><strong>SignalScout technographic scan</strong> of {e(company.domain)}"
             f" ({_iso(company.last_scanned_at)[:10]}): score "
             f"<strong>{'' if company.score is None else f'{company.score:g}'}</strong></p>",
             "<p><strong>Signals</strong> (each with the exact evidence found):</p><ul>"]
    for s in sorted(signals, key=lambda s: s.technology):
        new = " <strong>NEW</strong>" if s.is_new else ""
        parts.append(f"<li><strong>{e(s.technology)}</strong> ({e(s.category)}){new}: "
                     f"<code>{e(s.evidence)}</code> on {_source_html(s.source)}</li>")
    parts.append("</ul>")
    reasons = company.score_reasons_json or []
    if reasons:
        parts.append("<p><strong>Why this score</strong></p><ul>")
        parts += [f"<li>{r['points']:+d} {e(r['label'])}</li>" for r in reasons]
        parts.append("</ul>")
    return "".join(parts)


async def sync_company(session: Session, company_id: uuid.UUID, crm: CRM, provider: str, *,
                       create_without_signals: bool = False,
                       now: datetime | None = None) -> SyncResult:
    company = session.get(m.Company, company_id)
    if company is None:
        raise LookupError(f"company {company_id} not found")
    signals = current_signals(session, company)
    same_crm = company.crm_provider == provider
    crm_id = company.crm_id if same_crm else None
    if not signals and not crm_id and not create_without_signals:
        return SyncResult("skipped", provider,
                          reason="no signals; not creating an empty CRM record")

    props = build_properties(company, signals)
    await crm.ensure_properties(s.technology for s in signals)
    crm_id = await crm.upsert_company(company.domain, props, crm_id=crm_id, name=company.name)

    previous = (company.crm_properties_json or {}) if same_crm else {}
    changed = previous.get("technographic_signals") != props["technographic_signals"]
    note_id = None
    if signals and (changed or props["technographic_new_signal"] == "true"):
        note_id = await crm.log_activity(crm_id, build_note(company, signals),
                                         timestamp=_iso(now or datetime.now(UTC)))

    company.crm_id, company.crm_provider = crm_id, provider
    company.crm_properties_json = props
    company.crm_synced_at = now or datetime.now(UTC)
    result = SyncResult("synced", provider, crm_id, note_id, props, crm.record_url(crm_id))
    session.add(m.Activity(org_id=company.org_id, company_id=company.id, type="crm_sync",
                           payload_json=result.as_dict(), crm_synced=True))
    session.commit()
    return result


def sync_company_blocking(session: Session, company_id: uuid.UUID, crm: CRM, provider: str,
                          **kwargs: Any) -> SyncResult:
    async def run() -> SyncResult:
        try:
            return await sync_company(session, company_id, crm, provider, **kwargs)
        finally:
            close = getattr(crm, "aclose", None)
            if close:
                await close()

    return asyncio.run(run())
