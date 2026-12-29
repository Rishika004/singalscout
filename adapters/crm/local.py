"""Built-in local CRM (§5.3): Postgres is the system of record when no external CRM
is connected. Companies carry their technographic properties in
`companies.crm_properties_json`; notes are `activities` rows of type `crm_note`."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from adapters.base import CRM, ContactCandidate
from adapters.registry import register
from apps.api.models import tables as m


@register("crm", "local")
class LocalCRM(CRM):
    def __init__(self, session: Session, org_id: uuid.UUID):
        self.session = session
        self.org_id = org_id

    async def ensure_properties(self, technologies: Iterable[str] = ()) -> None:
        return None  # properties are a JSON column; nothing to create

    def _company(self, crm_id: str) -> m.Company:
        company = self.session.get(m.Company, uuid.UUID(crm_id))
        if company is None or company.org_id != self.org_id:
            raise LookupError(f"local company {crm_id} not found")
        return company

    async def upsert_company(self, domain: str, properties: dict[str, Any], *,
                             crm_id: str | None = None, name: str | None = None) -> str:
        from core.pipeline import get_or_create_company

        company = get_or_create_company(self.session, self.org_id, domain)
        company.crm_properties_json = dict(properties)
        if name and not company.name:
            company.name = name
        self.session.flush()
        return str(company.id)

    async def log_activity(self, company_crm_id: str, note: str, *,
                           timestamp: str | None = None) -> str:
        company = self._company(company_crm_id)
        act = m.Activity(org_id=self.org_id, company_id=company.id, type="crm_note",
                         payload_json={"html": note, "timestamp": timestamp}, crm_synced=True)
        self.session.add(act)
        self.session.flush()
        return str(act.id)

    async def list_contacts(self, company_crm_id: str) -> list[ContactCandidate]:
        company = self._company(company_crm_id)
        rows = self.session.scalars(select(m.Contact).where(m.Contact.company_id == company.id))
        return [ContactCandidate(first_name=c.first_name or "", last_name=c.last_name or "",
                                 title=c.title, email=c.email, linkedin_url=c.linkedin_url,
                                 provider=c.provider or "local", raw={"id": str(c.id)})
                for c in rows]

    async def upsert_contact(self, company_crm_id: str, contact: ContactCandidate) -> str:
        company = self._company(company_crm_id)
        row = None
        if contact.email:
            row = self.session.scalars(select(m.Contact).where(
                m.Contact.org_id == self.org_id,
                m.Contact.email == contact.email.lower())).first()
        if row is None:
            row = m.Contact(org_id=self.org_id, company_id=company.id)
            self.session.add(row)
        row.first_name, row.last_name = contact.first_name, contact.last_name
        row.title, row.linkedin_url = contact.title, contact.linkedin_url
        row.email = contact.email.lower() if contact.email else None
        row.provider = contact.provider or row.provider
        self.session.flush()
        row.crm_id = str(row.id)
        return row.crm_id

    def record_url(self, crm_id: str) -> str | None:
        return f"/accounts/{crm_id}"
