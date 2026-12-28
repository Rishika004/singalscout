"""One Celery queue per pipeline stage (§3, §6)."""

from __future__ import annotations

from typing import Any

STAGES: tuple[str, ...] = (
    "detect",
    "score",
    "crm_sync",
    "contacts",
    "research",
    "outreach_draft",
    "approval",
    "send",
    "track",
)
DEFAULT_QUEUE = "default"
ALL_QUEUES: tuple[str, ...] = (DEFAULT_QUEUE, *STAGES)


def route_task(name: str, args: Any = None, kwargs: Any = None, options: Any = None,
               task: Any = None, **kw: Any) -> dict[str, str]:
    """Tasks named `signalscout.<stage>.<name>` go to that stage's queue."""
    parts = name.split(".")
    if len(parts) >= 3 and parts[0] == "signalscout" and parts[1] in STAGES:
        return {"queue": parts[1]}
    return {"queue": DEFAULT_QUEUE}
