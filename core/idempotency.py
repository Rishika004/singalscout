"""Deterministic idempotency keys for pipeline jobs (§3).

Retries of the same logical job produce the same key, so the `jobs.idempotency_key`
unique constraint stops double CRM writes and double sends.
"""

from __future__ import annotations

from datetime import date


def normalise_domain(domain: str) -> str:
    d = domain.strip().lower()
    for prefix in ("https://", "http://"):
        if d.startswith(prefix):
            d = d[len(prefix):]
    d = d.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    d = d.rsplit("@", 1)[-1].split(":", 1)[0]  # drop userinfo and port
    if d.startswith("www."):
        d = d[4:]
    return d.rstrip(".")


def job_key(stage: str, org_id: object, *parts: object, day: date | None = None) -> str:
    """Build a stable key, e.g. detect:<org>:acme.com:2026-01-05.

    >>> job_key("detect", "o1", "acme.com", day=date(2026, 1, 5))
    'detect:o1:acme.com:2026-01-05'
    """
    if not stage or ":" in stage:
        raise ValueError(f"invalid stage {stage!r}")
    items = [stage, str(org_id), *(str(p) for p in parts)]
    if day is not None:
        items.append(day.isoformat())
    return ":".join(items)
