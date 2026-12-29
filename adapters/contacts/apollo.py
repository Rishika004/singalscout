"""Apollo.io contacts.

Search (`mixed_people/api_search`) costs no credits but returns no emails and only an
obfuscated last name. Revealing a person (`people/match`) costs credits (1 for the email;
phones are never requested), so we reveal only as many people as `limit` allows.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from adapters.base import ContactCandidate, ContactProvider
from adapters.http import request
from adapters.registry import register

API = "https://api.apollo.io/api/v1"
SENIORITIES = {"owner", "founder", "c_suite", "partner", "vp", "head", "director", "manager",
               "senior", "entry", "intern"}


@register("contacts", "apollo")
class ApolloContacts(ContactProvider):
    name = "apollo"

    def __init__(self, api_key: str, *, client: httpx.AsyncClient | None = None,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        if not api_key:
            raise ValueError("Apollo API key is empty")
        self._client = client or httpx.AsyncClient(timeout=30.0)
        self._headers = {"x-api-key": api_key, "accept": "application/json",
                         "cache-control": "no-cache"}
        self._sleep = sleep

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _post(self, path: str, params: list[tuple[str, Any]]) -> dict[str, Any]:
        resp = await request(self._client, "apollo", "POST", f"{API}/{path}", params=params,
                             headers=self._headers, sleep=self._sleep)
        return resp.json()

    async def search(self, domain: str, title_keywords: list[str],
                     seniority: list[str] | None = None, per_page: int = 25,
                     ) -> list[dict[str, Any]]:
        """Free search. People with an email on file, best matches first."""
        params: list[tuple[str, Any]] = [("q_organization_domains_list[]", domain),
                                         ("include_similar_titles", "true"),
                                         ("per_page", per_page), ("page", 1)]
        params += [("person_titles[]", t) for t in title_keywords]
        params += [("person_seniorities[]", s) for s in (seniority or []) if s in SENIORITIES]
        data = await self._post("mixed_people/api_search", params)
        return [p for p in data.get("people", []) if p.get("has_email")]

    async def reveal(self, person_id: str) -> dict[str, Any] | None:
        data = await self._post("people/match", [("id", person_id),
                                                 ("reveal_personal_emails", "false"),
                                                 ("reveal_phone_number", "false")])
        return data.get("person")

    async def find_contacts(self, domain: str, title_keywords: list[str], limit: int = 10,
                            seniority: list[str] | None = None) -> list[ContactCandidate]:
        if limit <= 0:
            return []
        out: list[ContactCandidate] = []
        for hit in await self.search(domain, title_keywords, seniority):
            if len(out) >= limit:
                break
            person = await self.reveal(hit["id"])
            if not person:
                continue
            org = person.get("organization") or {}
            site = (org.get("website_url") or org.get("primary_domain") or "").lower()
            if site and domain not in site:
                continue  # Apollo matched someone at another company: don't keep them
            out.append(ContactCandidate(
                first_name=person.get("first_name") or "", last_name=person.get("last_name") or "",
                title=person.get("title"), email=(person.get("email") or None),
                linkedin_url=person.get("linkedin_url"), provider="apollo",
                email_status=person.get("email_status"), provider_ref=str(person.get("id")),
                credits=1,
                raw={k: person.get(k) for k in ("id", "title", "seniority", "departments",
                                                "email_status", "linkedin_url")}))
        return out
