"""Signal library, ICP and personas (§9)."""

from __future__ import annotations

import asyncio
import uuid

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from apps.api.db import get_session
from apps.api.deps import current_org
from apps.api.models import tables as m
from apps.api.schemas.core import (
    CatalogEntry,
    DefinitionIn,
    DefinitionOut,
    EvidenceOut,
    IcpIn,
    IcpOut,
    MeOut,
    OrgOut,
    PageOut,
    PersonaIn,
    PersonaOut,
    SignalTestIn,
    SignalTestOut,
)
from core.detect import InvalidDomain, detect
from core.evidence import SpanFinder
from core.library import build_signatures, definitions
from core.pipeline import load_icp, load_library, rescore_org
from core.score import formula_text
from core.signatures import builtin, catalog, compile_signature

router = APIRouter(prefix="/api", tags=["library"])


@router.get("/me", response_model=MeOut)
def me(org: m.Org = Depends(current_org)) -> MeOut:
    return MeOut(org=OrgOut.model_validate(org))


# --- signal definitions -------------------------------------------------------------------

def _def_out(d: m.SignalDefinition) -> DefinitionOut:
    out = DefinitionOut.model_validate(d)
    out.kind = d.kind.value
    out.builtin = builtin(d.technology) is not None
    return out


@router.get("/signals/definitions", response_model=list[DefinitionOut])
def list_definitions(org: m.Org = Depends(current_org),
                     session: Session = Depends(get_session)) -> list[DefinitionOut]:
    rows = session.scalars(select(m.SignalDefinition).where(m.SignalDefinition.org_id == org.id)
                           .order_by(m.SignalDefinition.kind, m.SignalDefinition.technology))
    return [_def_out(r) for r in rows]


def _check_detectable(body: DefinitionIn) -> str:
    sig = builtin(body.technology)
    if sig is None and not any(body.patterns_json.values()):
        raise HTTPException(422, f"{body.technology!r} is not in the built-in catalog; "
                                 "add patterns_json so it can be detected")
    return body.category or (sig.category if sig else "Custom")


@router.post("/signals/definitions", response_model=DefinitionOut, status_code=201)
def create_definition(body: DefinitionIn, org: m.Org = Depends(current_org),
                      session: Session = Depends(get_session)) -> DefinitionOut:
    category = _check_detectable(body)
    row = m.SignalDefinition(org_id=org.id, technology=body.technology.strip(),
                             category=category, kind=m.SignalKind(body.kind),
                             weight=body.weight, patterns_json=body.patterns_json)
    session.add(row)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(409, f"{body.technology} is already in the library as "
                                 f"{body.kind}") from None
    rescore_org(session, org.id)
    return _def_out(row)


def _get_def(session: Session, org: m.Org, def_id: uuid.UUID) -> m.SignalDefinition:
    row = session.get(m.SignalDefinition, def_id)
    if row is None or row.org_id != org.id:
        raise HTTPException(404, "signal definition not found")
    return row


@router.put("/signals/definitions/{def_id}", response_model=DefinitionOut)
def update_definition(def_id: uuid.UUID, body: DefinitionIn, org: m.Org = Depends(current_org),
                      session: Session = Depends(get_session)) -> DefinitionOut:
    row = _get_def(session, org, def_id)
    row.category = _check_detectable(body)
    row.technology, row.kind = body.technology.strip(), m.SignalKind(body.kind)
    row.weight, row.patterns_json = body.weight, body.patterns_json
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(409, "duplicate technology/kind in library") from None
    rescore_org(session, org.id)
    return _def_out(row)


@router.delete("/signals/definitions/{def_id}", status_code=204)
def delete_definition(def_id: uuid.UUID, org: m.Org = Depends(current_org),
                      session: Session = Depends(get_session)) -> Response:
    session.delete(_get_def(session, org, def_id))
    session.commit()
    rescore_org(session, org.id)
    return Response(status_code=204)


@router.get("/signals/catalog", response_model=list[CatalogEntry])
def signal_catalog(org: m.Org = Depends(current_org),
                   session: Session = Depends(get_session)) -> list[CatalogEntry]:
    in_lib = {e.technology.lower() for e in load_library(session, org.id)}
    return [CatalogEntry(technology=s.technology, category=s.category, patterns=s.to_patterns(),
                         in_library=s.technology.lower() in in_lib) for s in catalog()]


@router.post("/signals/test", response_model=SignalTestOut)
def test_signals(body: SignalTestIn, org: m.Org = Depends(current_org),
                 session: Session = Depends(get_session)) -> SignalTestOut:
    """Signal Library test box: scan one domain live, show matches + evidence, store nothing."""
    if body.all_signatures:
        sigs = [compile_signature(s) for s in catalog()]
    else:
        sigs = build_signatures(load_library(session, org.id))
    try:
        result = asyncio.run(detect(body.domain, sigs))
    except InvalidDomain as exc:
        raise HTTPException(422, str(exc)) from None

    span = SpanFinder(sigs)

    def ev(e) -> EvidenceOut:
        return EvidenceOut(technology=e.technology, category=e.category, source=e.source,
                           evidence=e.evidence, match=span(e.technology, e.evidence))

    return SignalTestOut(
        domain=result.domain, signals=[ev(e) for e in result.signals],
        matches=[ev(e) for e in result.matches],
        pages=[PageOut(url=p.url, status_code=p.status_code, error=p.error, rendered=p.rendered)
               for p in result.pages],
        robots_blocked=result.robots_blocked, mx=result.mx, txt=result.txt,
        errors=result.errors,
    )


# --- ICP ------------------------------------------------------------------------------------

def _icp_out(session: Session, org: m.Org, rescored: int | None = None) -> IcpOut:
    icp, rescan_days = load_icp(session, org.id)
    defs = definitions(load_library(session, org.id))
    return IcpOut(firmographics=icp.firmographics, integration_bonus=icp.integration_bonus,
                  disqualify_penalty=icp.disqualify_penalty,
                  new_signal_bonus=icp.new_signal_bonus, rescan_days=rescan_days,
                  formula=formula_text(defs, icp), rescored_accounts=rescored)


@router.get("/icp", response_model=IcpOut)
def get_icp(org: m.Org = Depends(current_org),
            session: Session = Depends(get_session)) -> IcpOut:
    return _icp_out(session, org)


@router.put("/icp", response_model=IcpOut)
def put_icp(body: IcpIn, org: m.Org = Depends(current_org),
            session: Session = Depends(get_session)) -> IcpOut:
    load_icp(session, org.id)  # creates the row if missing
    row = session.get(m.IcpSettings, org.id)
    row.firmographics_json = body.firmographics.model_dump(exclude_none=True)
    row.integration_bonus = body.integration_bonus
    row.disqualify_penalty = body.disqualify_penalty
    row.new_signal_bonus = body.new_signal_bonus
    row.rescan_days = body.rescan_days
    session.commit()
    return _icp_out(session, org, rescore_org(session, org.id))


# --- personas -------------------------------------------------------------------------------

@router.get("/personas", response_model=list[PersonaOut])
def list_personas(org: m.Org = Depends(current_org),
                  session: Session = Depends(get_session)) -> list[m.Persona]:
    return list(session.scalars(select(m.Persona).where(m.Persona.org_id == org.id)
                                .order_by(m.Persona.name)))


@router.post("/personas", response_model=PersonaOut, status_code=201)
def create_persona(body: PersonaIn, org: m.Org = Depends(current_org),
                   session: Session = Depends(get_session)) -> m.Persona:
    row = m.Persona(org_id=org.id, **body.model_dump())
    session.add(row)
    session.commit()
    _remap_contacts(session, org)
    return row


def _persona(session: Session, org: m.Org, persona_id: uuid.UUID) -> m.Persona:
    row = session.get(m.Persona, persona_id)
    if row is None or row.org_id != org.id:
        raise HTTPException(404, "persona not found")
    return row


def _remap_contacts(session: Session, org: m.Org) -> None:
    """Persona definitions changed: re-assign every contact."""
    from core.contacts_stage import load_personas
    from core.personas import best_persona

    personas = load_personas(session, org.id)
    for c in session.scalars(select(m.Contact).where(m.Contact.org_id == org.id)):
        p = best_persona(c.title, personas)
        c.persona_id = uuid.UUID(p.id) if p else None
    session.commit()


@router.put("/personas/{persona_id}", response_model=PersonaOut)
def update_persona(persona_id: uuid.UUID, body: PersonaIn, org: m.Org = Depends(current_org),
                   session: Session = Depends(get_session)) -> m.Persona:
    row = _persona(session, org, persona_id)
    for k, v in body.model_dump().items():
        setattr(row, k, v)
    session.commit()
    _remap_contacts(session, org)
    return row


@router.delete("/personas/{persona_id}", status_code=204)
def delete_persona(persona_id: uuid.UUID, org: m.Org = Depends(current_org),
                   session: Session = Depends(get_session)) -> Response:
    session.delete(_persona(session, org, persona_id))
    session.commit()
    _remap_contacts(session, org)
    return Response(status_code=204)
