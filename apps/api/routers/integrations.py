"""Integrations (§9): list / connect / delete. Secrets are never returned."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from adapters.crm.hubspot import HubSpotError
from apps.api.db import get_session
from apps.api.deps import current_org
from apps.api.models import tables as m
from apps.api.services import integrations as svc

router = APIRouter(prefix="/api/integrations", tags=["integrations"])


class IntegrationOut(BaseModel):
    id: uuid.UUID
    kind: str
    provider: str
    status: str
    created_at: datetime
    details: dict[str, Any]


class HubSpotConnectIn(BaseModel):
    token: str = Field(min_length=10, max_length=500, repr=False)


def _out(row: m.Integration) -> IntegrationOut:
    return IntegrationOut(id=row.id, kind=row.kind, provider=row.provider, status=row.status,
                          created_at=row.created_at, details=svc.public_config(row))


@router.get("", response_model=list[IntegrationOut])
def list_integrations(org: m.Org = Depends(current_org),
                      session: Session = Depends(get_session)) -> list[IntegrationOut]:
    rows = session.scalars(select(m.Integration).where(m.Integration.org_id == org.id)
                           .order_by(m.Integration.kind, m.Integration.provider))
    return [_out(r) for r in rows]


@router.get("/crm")
def crm_status(org: m.Org = Depends(current_org),
               session: Session = Depends(get_session)) -> dict[str, Any]:
    row = svc.get_integration(session, org.id, "crm")
    if row is None:
        return {"provider": "local", "details": {}}
    return {"provider": row.provider, "details": svc.public_config(row)}


@router.post("/hubspot", response_model=IntegrationOut, status_code=201)
def connect_hubspot(body: HubSpotConnectIn, org: m.Org = Depends(current_org),
                    session: Session = Depends(get_session)) -> IntegrationOut:
    """Validates the token, creates the technographic_* company properties in HubSpot,
    and stores the token encrypted. From then on, stage 3 syncs to HubSpot."""
    try:
        row = svc.connect_hubspot(session, org, body.token.strip())
    except HubSpotError as exc:
        raise HTTPException(400 if exc.status in (401, 403) else 502, str(exc)) from None
    return _out(row)


class ProviderKeyIn(BaseModel):
    api_key: str = Field(min_length=8, max_length=500, repr=False)


class ProviderOut(BaseModel):
    provider: str
    label: str
    kind: str
    connected: bool
    integration_id: uuid.UUID | None = None
    details: dict[str, Any] = Field(default_factory=dict)


@router.get("/providers", response_model=list[ProviderOut])
def list_providers(org: m.Org = Depends(current_org),
                   session: Session = Depends(get_session)) -> list[ProviderOut]:
    """Contact providers and email verifiers you can connect, and which are connected."""
    out = []
    for p in (*svc.CONTACT_PROVIDERS, *svc.VERIFIERS):
        row = svc.get_integration(session, org.id, svc.kind_of(p), p)
        out.append(ProviderOut(provider=p, label=svc.PROVIDER_LABELS[p], kind=svc.kind_of(p),
                               connected=row is not None, integration_id=row.id if row else None,
                               details=svc.public_config(row) if row else {}))
    return out


@router.post("/providers/{provider}", response_model=IntegrationOut, status_code=201)
def connect_provider(provider: str, body: ProviderKeyIn, org: m.Org = Depends(current_org),
                     session: Session = Depends(get_session)) -> IntegrationOut:
    """Store a contact-provider or verifier API key (encrypted). Apollo and PDL keys are
    checked with calls that spend no credits."""
    from adapters.http import ProviderError

    if provider not in (*svc.CONTACT_PROVIDERS, *svc.VERIFIERS):
        raise HTTPException(404, f"unknown provider {provider!r}")
    try:
        row = svc.connect_provider(session, org, provider, body.api_key.strip())
    except ProviderError as exc:
        raise HTTPException(400 if exc.status in (401, 403) else 502, str(exc)) from None
    return _out(row)


@router.delete("/{integration_id}", status_code=204)
def delete_integration(integration_id: uuid.UUID, org: m.Org = Depends(current_org),
                       session: Session = Depends(get_session)) -> Response:
    """Forget the credentials. Data already written to the CRM stays there."""
    row = session.get(m.Integration, integration_id)
    if row is None or row.org_id != org.id:
        raise HTTPException(404, "integration not found")
    session.delete(row)
    session.commit()
    return Response(status_code=204)
