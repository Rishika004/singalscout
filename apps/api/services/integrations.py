"""Workspace integrations: credentials encrypted at rest (§5, §11), and picking the CRM
that stage 3 syncs to (HubSpot when connected, otherwise the built-in local CRM)."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from adapters.base import CRM
from adapters.crm.hubspot import HubSpotCRM
from adapters.crm.local import LocalCRM
from apps.api.models import tables as m
from core.config import get_settings
from core.crm_sync import SyncResult, sync_company_blocking
from core.crypto import decrypt_config, encrypt_config
from core.pipeline import load_library
from core.signatures import catalog

SECRET_FIELDS = {"token", "api_key"}


def _key() -> str | None:
    key = get_settings().secret_key
    return key.get_secret_value() if key else None


def make_hubspot(token: str, **kwargs: Any) -> HubSpotCRM:
    """Factory (tests replace it with one backed by a fake HubSpot)."""
    return HubSpotCRM(token, **kwargs)


def get_integration(session: Session, org_id: uuid.UUID, kind: str,
                    provider: str | None = None) -> m.Integration | None:
    stmt = select(m.Integration).where(m.Integration.org_id == org_id,
                                       m.Integration.kind == kind,
                                       m.Integration.status == "connected")
    if provider:
        stmt = stmt.where(m.Integration.provider == provider)
    return session.scalars(stmt.order_by(m.Integration.created_at.desc())).first()


def read_config(row: m.Integration) -> dict[str, Any]:
    return decrypt_config(row.config_json_encrypted, _key())


def public_config(row: m.Integration) -> dict[str, Any]:
    """Config without secrets, safe to return from the API."""
    try:
        cfg = read_config(row)
    except Exception:
        return {"error": "cannot decrypt (SECRET_KEY changed?)"}
    return {k: v for k, v in cfg.items() if k not in SECRET_FIELDS and k != "known_options"}


def save_integration(session: Session, org_id: uuid.UUID, kind: str, provider: str,
                     config: dict[str, Any]) -> m.Integration:
    row = session.scalars(select(m.Integration).where(
        m.Integration.org_id == org_id, m.Integration.kind == kind,
        m.Integration.provider == provider)).first()
    if row is None:
        row = m.Integration(org_id=org_id, kind=kind, provider=provider)
        session.add(row)
    row.config_json_encrypted = encrypt_config(config, _key())
    row.status = "connected"
    session.commit()
    return row


def _hubspot_from(row: m.Integration) -> HubSpotCRM:
    cfg = read_config(row)
    return make_hubspot(cfg["token"], portal_id=cfg.get("portal_id"),
                        ui_domain=cfg.get("ui_domain"),
                        known_options=cfg.get("known_options", []))


def active_crm(session: Session, org_id: uuid.UUID) -> tuple[str, CRM, m.Integration | None]:
    row = get_integration(session, org_id, "crm")
    if row is not None and row.provider == "hubspot":
        return "hubspot", _hubspot_from(row), row
    return "local", LocalCRM(session, org_id), None


def connect_hubspot(session: Session, org: m.Org, token: str) -> m.Integration:
    """Validate the token, create the SignalScout properties (with every built-in and
    library technology as an option), then store the token encrypted."""
    technologies = sorted({s.technology for s in catalog()}
                          | {e.technology for e in load_library(session, org.id)})

    async def run() -> dict[str, Any]:
        crm = make_hubspot(token)
        try:
            details = await crm.account_details()
            await crm.ensure_properties(technologies)
            return {"token": token, "portal_id": details.get("portalId"),
                    "ui_domain": details.get("uiDomain"),
                    "time_zone": details.get("timeZone"),
                    "known_options": sorted(crm.known_options)}
        finally:
            await crm.aclose()

    return save_integration(session, org.id, "crm", "hubspot", asyncio.run(run()))


def _remember_options(session: Session, row: m.Integration | None, crm: CRM) -> None:
    if row is None or not isinstance(crm, HubSpotCRM):
        return
    cfg = read_config(row)
    if set(cfg.get("known_options", [])) != crm.known_options:
        cfg["known_options"] = sorted(crm.known_options)
        row.config_json_encrypted = encrypt_config(cfg, _key())
        session.commit()


def run_crm_sync(session: Session, org_id: uuid.UUID, company_id: uuid.UUID) -> SyncResult:
    provider, crm, row = active_crm(session, org_id)
    result = sync_company_blocking(session, company_id, crm, provider)
    _remember_options(session, row, crm)
    return result


def record_url(session: Session, company: m.Company) -> str | None:
    if not company.crm_id:
        return None
    if company.crm_provider == "local":
        return f"/accounts/{company.id}"
    if company.crm_provider == "hubspot":
        row = get_integration(session, company.org_id, "crm", "hubspot")
        if row is not None:
            cfg = public_config(row)
            if cfg.get("portal_id"):
                return (f"https://{cfg.get('ui_domain') or 'app.hubspot.com'}/contacts/"
                        f"{cfg['portal_id']}/record/0-2/{company.crm_id}")
    return None


# --- contact providers and email verifiers (stage 4) ---------------------------------------

CONTACT_PROVIDERS = ("apollo", "pdl")  # priority order when several are connected
VERIFIERS = ("zerobounce", "neverbounce")
PROVIDER_LABELS = {"apollo": "Apollo", "pdl": "People Data Labs", "zerobounce": "ZeroBounce",
                   "neverbounce": "NeverBounce"}
KEY_ENV = {"apollo": "APOLLO_API_KEY", "pdl": "PDL_API_KEY",
           "zerobounce": "ZEROBOUNCE_API_KEY", "neverbounce": "NEVERBOUNCE_API_KEY"}


def make_provider(name: str, api_key: str) -> Any:
    """Factory (tests replace it with fakes)."""
    from adapters.contacts.apollo import ApolloContacts
    from adapters.contacts.pdl import PdlContacts
    from adapters.verify.services import NeverBounceVerifier, ZeroBounceVerifier

    cls = {"apollo": ApolloContacts, "pdl": PdlContacts, "zerobounce": ZeroBounceVerifier,
           "neverbounce": NeverBounceVerifier}[name]
    return cls(api_key)


def make_builtin_verifier() -> Any:
    from adapters.verify.builtin import BuiltinVerifier

    return BuiltinVerifier()


def kind_of(provider: str) -> str:
    if provider in CONTACT_PROVIDERS:
        return "contacts"
    if provider in VERIFIERS:
        return "verify"
    raise ValueError(f"unknown provider {provider!r}")


def contact_providers(session: Session, org_id: uuid.UUID) -> list[Any]:
    rows = {r.provider: r for r in session.scalars(select(m.Integration).where(
        m.Integration.org_id == org_id, m.Integration.kind == "contacts",
        m.Integration.status == "connected"))}
    return [make_provider(p, read_config(rows[p])["api_key"])
            for p in CONTACT_PROVIDERS if p in rows]


def email_verifier(session: Session, org_id: uuid.UUID) -> Any:
    for p in VERIFIERS:
        row = get_integration(session, org_id, "verify", p)
        if row is not None:
            return make_provider(p, read_config(row)["api_key"])
    return make_builtin_verifier()


async def _validate_key(provider: str, api_key: str) -> dict[str, Any]:
    """Checks a key without spending credits where the API allows it."""
    client = make_provider(provider, api_key)
    try:
        if provider == "apollo":  # people search is free
            await client.search("apollo.io", ["marketing"], per_page=1)
            return {"validated": True}
        if provider == "pdl":  # a search with no matches is a free 404
            from adapters.contacts.pdl import build_query

            await client.search(build_query("signalscout-key-check.invalid", []), size=1)
            return {"validated": True}
        return {"validated": False}  # verifiers: every check spends a credit; test on use
    finally:
        await client.aclose()


def connect_provider(session: Session, org: m.Org, provider: str,
                     api_key: str) -> m.Integration:
    kind = kind_of(provider)
    info = asyncio.run(_validate_key(provider, api_key))
    return save_integration(session, org.id, kind, provider, {"api_key": api_key, **info})


def run_contacts_for(session: Session, org_id: uuid.UUID, company_id: uuid.UUID,
                     use_providers: bool = True) -> Any:
    from core.contacts_stage import load_personas, load_settings, run_contacts_blocking

    company = session.get(m.Company, company_id)
    if company is None:
        raise LookupError(f"company {company_id} not found")
    provider, crm, _ = active_crm(session, org_id)
    return run_contacts_blocking(
        session, company, crm=crm, crm_provider=provider,
        providers=contact_providers(session, org_id) if use_providers else [],
        verifier=email_verifier(session, org_id), settings=load_settings(session, org_id),
        personas=load_personas(session, org_id))
