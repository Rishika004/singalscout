from __future__ import annotations

from fastapi import APIRouter, Depends, Response

from apps.api import __version__
from apps.api.schemas.health import CheckOut, ReadinessOut
from apps.api.services.health import Check, default_checks, run_checks

router = APIRouter(tags=["health"])


@router.get("/healthz")
def healthz() -> dict[str, str]:
    """Liveness: the process is up. Used by the container health check."""
    return {"status": "ok", "version": __version__}


def get_checks() -> dict[str, Check]:
    return default_checks()


@router.get("/readyz", response_model=ReadinessOut)
def readyz(response: Response, checks: dict[str, Check] = Depends(get_checks)) -> ReadinessOut:
    """Readiness: every dependency (Postgres+pgvector, Redis, MinIO, worker via beat)."""
    results = run_checks(checks)
    ok = all(r.ok for r in results)
    response.status_code = 200 if ok else 503
    return ReadinessOut(
        status="ok" if ok else "degraded",
        version=__version__,
        checks=[CheckOut(**r.__dict__) for r in results],
    )
