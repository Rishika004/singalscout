"""In-memory HubSpot for tests, served through httpx.MockTransport.

Strict where real HubSpot is strict: Bearer token required, writing an unknown property
or an enumeration value that is not an option is a 400, deleted records are 404."""

from __future__ import annotations

import itertools
import json
import re

import httpx

GOOD_TOKEN = "pat-test-good-token-123"


class FakeHubSpot:
    def __init__(self, *, rate_limit_first: int = 0, portal_id: int = 4242):
        self.groups: set[str] = set()
        self.props: dict[str, dict] = {
            "domain": {"name": "domain", "type": "string"},
            "name": {"name": "name", "type": "string"},
        }
        self.companies: dict[str, dict] = {}
        self.notes: list[dict] = []
        self.requests: list[str] = []
        self._ids = itertools.count(1001)
        self._rate_limit_left = rate_limit_first
        self.portal_id = portal_id

    # helpers for tests
    def add_company(self, domain: str, name: str = "") -> str:
        cid = str(next(self._ids))
        self.companies[cid] = {"domain": domain, "name": name}
        return cid

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handle),
                                 base_url="https://api.hubapi.com")

    # --- routing --------------------------------------------------------------------------
    def handle(self, req: httpx.Request) -> httpx.Response:
        path, method = req.url.path, req.method
        self.requests.append(f"{method} {path}")
        if req.headers.get("authorization") != f"Bearer {GOOD_TOKEN}":
            return httpx.Response(401, json={
                "status": "error", "category": "INVALID_AUTHENTICATION",
                "message": "Authentication credentials not found."})
        if self._rate_limit_left > 0:
            self._rate_limit_left -= 1
            return httpx.Response(429, json={"errorType": "RATE_LIMIT",
                                             "policyName": "TEN_SECONDLY_ROLLING"})
        body = json.loads(req.content) if req.content else {}

        if path == "/account-info/v3/details":
            return httpx.Response(200, json={"portalId": self.portal_id,
                                             "uiDomain": "app-eu1.hubspot.com",
                                             "timeZone": "Asia/Kolkata"})
        if path == "/crm/v3/properties/companies/groups" and method == "POST":
            if body["name"] in self.groups:
                return httpx.Response(409, json={"message": "group exists"})
            self.groups.add(body["name"])
            return httpx.Response(201, json=body)
        m = re.fullmatch(r"/crm/v3/properties/companies/([\w]+)", path)
        if m and method == "GET":
            prop = self.props.get(m.group(1))
            return httpx.Response(200, json=prop) if prop else httpx.Response(404, json={})
        if m and method == "PATCH":
            self.props[m.group(1)].update(body)
            return httpx.Response(200, json=self.props[m.group(1)])
        if path == "/crm/v3/properties/companies" and method == "POST":
            if body["name"] in self.props:
                return httpx.Response(409, json={"message": "exists"})
            assert body["groupName"] in self.groups, "property group must exist first"
            self.props[body["name"]] = body
            return httpx.Response(201, json=body)
        if path == "/crm/v3/objects/companies/search":
            f = body["filterGroups"][0]["filters"][0]
            wanted = set(f.get("values") or [f.get("value")])
            hits = [{"id": cid, "properties": c, "createdAt": cid}
                    for cid, c in self.companies.items() if c.get("domain") in wanted]
            return httpx.Response(200, json={"total": len(hits), "results": hits})
        m = re.fullmatch(r"/crm/v3/objects/companies/(\d+)", path)
        if m and method == "PATCH":
            if m.group(1) not in self.companies:
                return httpx.Response(404, json={"message": "not found"})
            err = self._validate(body["properties"])
            if err:
                return err
            self.companies[m.group(1)].update(body["properties"])
            return httpx.Response(200, json={"id": m.group(1)})
        if path == "/crm/v3/objects/companies" and method == "POST":
            err = self._validate(body["properties"])
            if err:
                return err
            cid = str(next(self._ids))
            self.companies[cid] = dict(body["properties"])
            return httpx.Response(201, json={"id": cid})
        if path == "/crm/v3/objects/notes" and method == "POST":
            assoc = body["associations"][0]
            assert assoc["types"][0]["associationTypeId"] == 190
            assert assoc["to"]["id"] in self.companies, "note must attach to an existing company"
            nid = str(next(self._ids))
            self.notes.append({"id": nid, "company_id": assoc["to"]["id"], **body["properties"]})
            return httpx.Response(201, json={"id": nid})
        return httpx.Response(404, json={"message": f"no fake route {method} {path}"})

    def _validate(self, properties: dict) -> httpx.Response | None:
        for name, value in properties.items():
            prop = self.props.get(name)
            if prop is None:
                return httpx.Response(400, json={"message": f'Property "{name}" does not exist'})
            if prop.get("type") == "enumeration" and value:
                allowed = {o["value"] for o in prop.get("options", [])}
                bad = [v for v in value.split(";") if v not in allowed]
                if bad:
                    return httpx.Response(
                        400, json={"message": f"{bad} not valid options for {name}"})
        return None
