"""Contacts from a CSV the user uploads (free). Columns, case-insensitive:
domain (or company_domain / website), first_name, last_name (or name), title, email,
linkedin_url. Rows are matched to accounts by domain."""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterator

from adapters.base import ContactCandidate

ALIASES = {  # compared after lower-casing and turning spaces/hyphens into "_"
    "domain": ("domain", "company_domain", "website", "company_website"),
    "first_name": ("first_name", "firstname"),
    "last_name": ("last_name", "lastname", "surname"),
    "name": ("name", "full_name"),
    "title": ("title", "job_title"),
    "email": ("email", "work_email", "email_address"),
    "linkedin_url": ("linkedin_url", "linkedin", "linkedin_profile"),
}


def _norm(header: str | None) -> str:
    return re.sub(r"[\s\-]+", "_", (header or "").strip().lower())


class CsvError(ValueError):
    pass


def read_contacts_csv(text: str) -> Iterator[tuple[int, str, ContactCandidate]]:
    """Yields (line number, raw domain, candidate)."""
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    cols = {_norm(c): c for c in reader.fieldnames or []}

    def col(key: str) -> str | None:
        return next((cols[a] for a in ALIASES[key] if a in cols), None)

    dcol = col("domain")
    if dcol is None:
        raise CsvError("CSV needs a domain column (domain, company_domain or website)")
    get = {k: col(k) for k in ALIASES}
    for line, row in enumerate(reader, start=2):
        def v(key: str, row=row) -> str:
            c = get[key]
            return (row.get(c) or "").strip() if c else ""
        first, last = v("first_name"), v("last_name")
        if not (first or last) and v("name"):
            first, _, last = v("name").partition(" ")
        if not (first or last or v("email")):
            continue
        yield line, v("domain"), ContactCandidate(
            first_name=first, last_name=last, title=v("title") or None,
            email=v("email").lower() or None, linkedin_url=v("linkedin_url") or None,
            provider="csv")
