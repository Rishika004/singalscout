"""HubSpot CRM adapter (§5.3). Default CRM.

Auth: a HubSpot app access token (Bearer). Writes four company properties in a
"SignalScout" property group, upserts companies by domain, and logs a note with the
signals and their evidence. Uses the CRM v3 object/property APIs and v4 associations.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

import httpx

from adapters.base import CRM, ContactCandidate
from adapters.registry import register

log = logging.getLogger("signalscout.hubspot")

API = "https://api.hubapi.com"
GROUP = "signalscout"
SIGNALS_PROP = "technographic_signals"
NOTE_TO_COMPANY = 190  # HUBSPOT_DEFINED association type: note -> company
CONTACT_PROPS = ["firstname", "lastname", "jobtitle", "email", "hs_linkedin_url"]

PROPERTIES: dict[str, dict[str, Any]] = {
    SIGNALS_PROP: {
        "label": "Technographic signals", "type": "enumeration", "fieldType": "checkbox",
        "description": "Technologies SignalScout found on this company's site/DNS, each "
                       "backed by evidence (see SignalScout notes).",
    },
    "technographic_score": {
        "label": "Technographic score", "type": "number", "fieldType": "number",
        "description": "SignalScout ICP score from technographic signals and firmographics.",
    },
    "technographic_last_scanned": {
        "label": "Technographic last scanned", "type": "datetime", "fieldType": "date",
        "description": "When SignalScout last scanned this company.",
    },
    "technographic_new_signal": {
        "label": "Technographic new signal", "type": "bool", "fieldType": "booleancheckbox",
        "description": "A library technology appeared since the previous scan.",
        "options": [
            {"label": "Yes", "value": "true", "hidden": False, "displayOrder": 0},
            {"label": "No", "value": "false", "hidden": False, "displayOrder": 1},
        ],
    },
}


class HubSpotError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, retryable: bool = False):
        super().__init__(message)
        self.status = status
        self.retryable = retryable


def _option(value: str, order: int) -> dict[str, Any]:
    return {"label": value, "value": value, "hidden": False, "displayOrder": order}


@register("crm", "hubspot")
class HubSpotCRM(CRM):
    def __init__(self, token: str, *, client: httpx.AsyncClient | None = None,
                 portal_id: int | None = None, ui_domain: str | None = None,
                 known_options: Iterable[str] = (), max_retries: int = 4,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        if not token:
            raise ValueError("HubSpot access token is empty")
        self._client = client or httpx.AsyncClient(base_url=API, timeout=30.0)
        self._headers = {"Authorization": f"Bearer {token}"}
        self.portal_id = portal_id
        self.ui_domain = ui_domain or "app.hubspot.com"
        self.known_options = set(known_options)
        self.max_retries = max_retries
        self._sleep = sleep
        self._can_tag_contacts: bool | None = None

    async def aclose(self) -> None:
        await self._client.aclose()

    # --- HTTP ---------------------------------------------------------------------------

    async def _request(self, method: str, path: str, *, json: Any = None,
                       allow: tuple[int, ...] = ()) -> httpx.Response:
        for attempt in range(self.max_retries + 1):
            try:
                resp = await self._client.request(method, path, json=json, headers=self._headers)
            except httpx.TransportError as exc:
                if attempt == self.max_retries:
                    raise HubSpotError(f"{method} {path}: {type(exc).__name__}",
                                       retryable=True) from exc
                await self._sleep(min(2**attempt, 20))
                continue
            if resp.status_code == 429 or resp.status_code >= 500:
                if attempt == self.max_retries:
                    raise HubSpotError(f"{method} {path}: HTTP {resp.status_code}",
                                       resp.status_code, retryable=True)
                retry_after = resp.headers.get("retry-after")
                await self._sleep(float(retry_after) if retry_after and retry_after.isdigit()
                                  else min(2**attempt, 20))
                continue
            if resp.status_code < 400 or resp.status_code in allow:
                return resp
            raise HubSpotError(self._describe(method, path, resp), resp.status_code)
        raise AssertionError("unreachable")

    @staticmethod
    def _describe(method: str, path: str, resp: httpx.Response) -> str:
        try:
            body = resp.json()
        except ValueError:
            return f"{method} {path}: HTTP {resp.status_code}"
        msg = body.get("message") or body.get("category") or ""
        scopes = (body.get("errors") or [{}])[0].get("context", {}).get("requiredGranularScopes")
        if resp.status_code in (401, 403):
            hint = " (check the token and its scopes"
            hint += f": needs {', '.join(scopes)})" if scopes else ")"
            msg += hint
        return f"{method} {path}: HTTP {resp.status_code} {msg}".strip()

    # --- account ------------------------------------------------------------------------

    async def account_details(self) -> dict[str, Any]:
        """Validates the token; returns portalId, uiDomain, timeZone, ..."""
        resp = await self._request("GET", "/account-info/v3/details")
        data = resp.json()
        self.portal_id = data.get("portalId", self.portal_id)
        self.ui_domain = data.get("uiDomain") or self.ui_domain
        return data

    def record_url(self, crm_id: str) -> str | None:
        if not self.portal_id:
            return None
        return f"https://{self.ui_domain}/contacts/{self.portal_id}/record/0-2/{crm_id}"

    # --- properties ---------------------------------------------------------------------

    async def ensure_properties(self, technologies: Iterable[str] = ()) -> None:
        """Create the SignalScout group + properties if missing, and make sure every
        technology is an option of the technographic_signals checkbox property."""
        wanted = sorted(set(technologies))
        if self.known_options and set(wanted) <= self.known_options:
            return
        await self._request("POST", "/crm/v3/properties/companies/groups",
                            json={"name": GROUP, "label": "SignalScout", "displayOrder": -1},
                            allow=(409,))
        for name, spec in PROPERTIES.items():
            resp = await self._request("GET", f"/crm/v3/properties/companies/{name}",
                                       allow=(404,))
            if resp.status_code == 404:
                body = {"name": name, "groupName": GROUP, **spec}
                if name == SIGNALS_PROP:
                    body["options"] = [_option(t, i) for i, t in enumerate(wanted)]
                await self._request("POST", "/crm/v3/properties/companies", json=body,
                                    allow=(409,))
                if name == SIGNALS_PROP:
                    self.known_options = set(wanted)
            elif name == SIGNALS_PROP:
                existing = [o["value"] for o in resp.json().get("options", [])]
                missing = [t for t in wanted if t not in existing]
                if missing:  # PATCH replaces the option list: send old + new
                    options = [_option(v, i) for i, v in enumerate(existing + missing)]
                    await self._request("PATCH", f"/crm/v3/properties/companies/{name}",
                                        json={"options": options})
                self.known_options = set(existing) | set(missing)

    # --- companies ----------------------------------------------------------------------

    async def find_company(self, domain: str) -> str | None:
        values = sorted({domain.lower(), f"www.{domain.lower()}"})
        resp = await self._request("POST", "/crm/v3/objects/companies/search", json={
            "filterGroups": [{"filters": [
                {"propertyName": "domain", "operator": "IN", "values": values}]}],
            "properties": ["domain", "name"], "limit": 5,
        })
        results = resp.json().get("results", [])
        if len(results) > 1:
            log.warning("%d HubSpot companies match %s; using the oldest", len(results), domain)
            results.sort(key=lambda r: r.get("createdAt", ""))
        return results[0]["id"] if results else None

    async def upsert_company(self, domain: str, properties: dict[str, Any], *,
                             crm_id: str | None = None, name: str | None = None) -> str:
        """Idempotent by domain: reuse the known id, else search, else create."""
        if crm_id:
            resp = await self._request("PATCH", f"/crm/v3/objects/companies/{crm_id}",
                                       json={"properties": properties}, allow=(404,))
            if resp.status_code != 404:
                return crm_id
            log.info("HubSpot company %s was deleted; looking up %s again", crm_id, domain)
        found = await self.find_company(domain)
        if found:
            await self._request("PATCH", f"/crm/v3/objects/companies/{found}",
                                json={"properties": properties})
            return found
        create = {"domain": domain, **properties}
        if name:
            create["name"] = name
        resp = await self._request("POST", "/crm/v3/objects/companies",
                                   json={"properties": create})
        return resp.json()["id"]

    async def log_activity(self, company_crm_id: str, note: str, *,
                           timestamp: str | None = None) -> str:
        from datetime import UTC, datetime

        ts = timestamp or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        resp = await self._request("POST", "/crm/v3/objects/notes", json={
            "properties": {"hs_timestamp": ts, "hs_note_body": note[:65_000]},
            "associations": [{"to": {"id": company_crm_id}, "types": [
                {"associationCategory": "HUBSPOT_DEFINED",
                 "associationTypeId": NOTE_TO_COMPANY}]}],
        })
        return resp.json()["id"]

    # --- contacts (used from M5) --------------------------------------------------------

    async def list_contacts(self, company_crm_id: str) -> list[ContactCandidate]:
        resp = await self._request(
            "GET", f"/crm/v4/objects/companies/{company_crm_id}/associations/contacts")
        ids = [str(r["toObjectId"]) for r in resp.json().get("results", [])]
        if not ids:
            return []
        resp = await self._request("POST", "/crm/v3/objects/contacts/batch/read", json={
            "properties": CONTACT_PROPS, "inputs": [{"id": i} for i in ids[:100]]})
        out = []
        for r in resp.json().get("results", []):
            p = r.get("properties", {})
            out.append(ContactCandidate(
                first_name=p.get("firstname") or "", last_name=p.get("lastname") or "",
                title=p.get("jobtitle"), email=p.get("email"),
                linkedin_url=p.get("hs_linkedin_url"), provider="hubspot",
                raw={"id": r["id"]}))
        return out

    async def _ensure_contact_tag(self) -> bool:
        """`signalscout_source` on contacts, so people SignalScout added can be filtered.
        Needs crm.schemas.contacts.write; without it we skip tagging rather than fail."""
        if self._can_tag_contacts is None:
            try:
                await self._request("POST", "/crm/v3/properties/contacts/groups",
                                    json={"name": GROUP, "label": "SignalScout"}, allow=(409,))
                resp = await self._request("GET", "/crm/v3/properties/contacts/signalscout_source",
                                           allow=(404,))
                if resp.status_code == 404:
                    await self._request("POST", "/crm/v3/properties/contacts", allow=(409,), json={
                        "name": "signalscout_source", "label": "Found by",
                        "groupName": GROUP, "type": "string", "fieldType": "text",
                        "description": "Set to 'signalscout' on contacts SignalScout added."})
                self._can_tag_contacts = True
            except HubSpotError as exc:
                if exc.status not in (401, 403):
                    raise
                log.warning("cannot create contact property (%s); contacts won't be tagged", exc)
                self._can_tag_contacts = False
        return self._can_tag_contacts

    async def upsert_contact(self, company_crm_id: str, contact: ContactCandidate) -> str:
        props = {"firstname": contact.first_name, "lastname": contact.last_name,
                 "jobtitle": contact.title or "", "email": contact.email or ""}
        props = {k: v for k, v in props.items() if v}
        contact_id = None
        if contact.email:
            resp = await self._request("POST", "/crm/v3/objects/contacts/search", json={
                "filterGroups": [{"filters": [{"propertyName": "email", "operator": "EQ",
                                               "value": contact.email.lower()}]}],
                "limit": 1})
            hits = resp.json().get("results", [])
            contact_id = hits[0]["id"] if hits else None
        if contact_id:
            await self._request("PATCH", f"/crm/v3/objects/contacts/{contact_id}",
                                json={"properties": props})
        else:  # only contacts we create are tagged; existing CRM people are left as they are
            if await self._ensure_contact_tag():
                props["signalscout_source"] = "signalscout"
            resp = await self._request("POST", "/crm/v3/objects/contacts",
                                       json={"properties": props})
            contact_id = resp.json()["id"]
        await self._request("PUT", f"/crm/v4/objects/contact/{contact_id}/associations/"
                                   f"default/company/{company_crm_id}")
        return contact_id
