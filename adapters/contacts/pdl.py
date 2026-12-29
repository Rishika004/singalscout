"""People Data Labs Person Search. 1 credit per record returned; a 404 means no matches
(and costs nothing), so `size` is the credit cap."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from adapters.base import ContactCandidate, ContactProvider
from adapters.http import request
from adapters.registry import register

API = "https://api.peopledatalabs.com/v5/person/search"
# our seniority words -> PDL canonical job_title_levels
LEVELS = {"c_suite": ["cxo"], "founder": ["owner", "cxo"], "owner": ["owner"], "vp": ["vp"],
          "head": ["director", "vp"], "director": ["director"], "manager": ["manager"],
          "senior": ["senior"], "partner": ["partner"], "entry": ["entry"]}


def build_query(domain: str, title_keywords: list[str],
                seniority: list[str] | None = None) -> dict[str, Any]:
    must: list[dict[str, Any]] = [{"term": {"job_company_website": domain}}]
    if title_keywords:
        must.append({"bool": {"should": [{"match_phrase": {"job_title": k}}
                                         for k in title_keywords], "minimum_should_match": 1}})
    levels = sorted({lv for s in seniority or [] for lv in LEVELS.get(s, [])})
    if levels:
        must.append({"terms": {"job_title_levels": levels}})
    return {"bool": {"must": must}}


def _str(v: Any) -> str | None:
    return v if isinstance(v, str) and v else None  # free plans return booleans


@register("contacts", "pdl")
class PdlContacts(ContactProvider):
    name = "pdl"

    def __init__(self, api_key: str, *, client: httpx.AsyncClient | None = None,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        if not api_key:
            raise ValueError("People Data Labs API key is empty")
        self._client = client or httpx.AsyncClient(timeout=30.0)
        self._headers = {"X-Api-Key": api_key}
        self._sleep = sleep

    async def aclose(self) -> None:
        await self._client.aclose()

    async def search(self, query: dict[str, Any], size: int) -> list[dict[str, Any]]:
        resp = await request(self._client, "pdl", "POST", API, headers=self._headers,
                             json={"query": query, "size": size, "titlecase": True},
                             allow=(404,), sleep=self._sleep)
        return [] if resp.status_code == 404 else resp.json().get("data", [])

    async def find_contacts(self, domain: str, title_keywords: list[str], limit: int = 10,
                            seniority: list[str] | None = None) -> list[ContactCandidate]:
        if limit <= 0:
            return []
        rows = await self.search(build_query(domain, title_keywords, seniority),
                                 size=min(limit, 100))
        out = []
        for p in rows:
            email = _str(p.get("work_email"))
            linkedin = _str(p.get("linkedin_url"))
            if linkedin and not linkedin.startswith("http"):
                linkedin = f"https://{linkedin}"
            out.append(ContactCandidate(
                first_name=_str(p.get("first_name")) or "",
                last_name=_str(p.get("last_name")) or "",
                title=_str(p.get("job_title")), email=email, linkedin_url=linkedin,
                provider="pdl", provider_ref=_str(p.get("id")), credits=1,
                email_status=None if email else ("hidden" if p.get("work_email") is True else None),
                raw={"id": p.get("id"), "job_title_levels": p.get("job_title_levels")}))
        return out
