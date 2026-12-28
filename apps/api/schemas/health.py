from __future__ import annotations

from pydantic import BaseModel


class CheckOut(BaseModel):
    name: str
    ok: bool
    latency_ms: float
    detail: str


class ReadinessOut(BaseModel):
    status: str
    version: str
    checks: list[CheckOut]
