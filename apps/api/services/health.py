"""Dependency checks behind GET /readyz.

Each check is a zero-arg callable that returns a short detail string on success
and raises on failure, so tests can swap in fakes.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import text

from core.config import get_settings

HEARTBEAT_KEY = "signalscout:worker:heartbeat"

Check = Callable[[], str]


@dataclass
class CheckResult:
    name: str
    ok: bool
    latency_ms: float
    detail: str


def run_checks(checks: dict[str, Check]) -> list[CheckResult]:
    results = []
    for name, fn in checks.items():
        start = time.perf_counter()
        try:
            detail, ok = fn(), True
        except Exception as exc:  # report, never raise from a health endpoint
            detail, ok = f"{type(exc).__name__}: {exc}"[:300], False
        results.append(
            CheckResult(name, ok, round((time.perf_counter() - start) * 1000, 1), detail)
        )
    return results


# --- real checks ----------------------------------------------------------------------

def check_postgres() -> str:
    from apps.api.db import get_engine

    with get_engine().connect() as conn:
        conn.execute(text("SELECT 1"))
        has_vector = conn.execute(
            text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
        ).scalar()
        if not has_vector:
            raise RuntimeError("pgvector extension not installed (run migrations)")
        rev = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
    return f"pgvector ok, migration {rev}"


def _redis():
    import redis

    return redis.Redis.from_url(
        get_settings().redis_url, socket_timeout=2, socket_connect_timeout=2
    )


def check_redis() -> str:
    if not _redis().ping():
        raise RuntimeError("PING failed")
    return "PONG"


def check_object_storage() -> str:
    from apps.api.services.storage import get_s3

    bucket = get_settings().s3_bucket
    get_s3().head_bucket(Bucket=bucket)
    return f"bucket {bucket} ok"


def check_worker_heartbeat() -> str:
    """The beat scheduler enqueues a heartbeat task; a worker runs it and stamps Redis.
    A fresh stamp proves broker + beat + worker are all alive."""
    raw = _redis().get(HEARTBEAT_KEY)
    if raw is None:
        raise RuntimeError("no heartbeat yet (worker or beat not running)")
    age = time.time() - float(raw)
    max_age = get_settings().heartbeat_max_age_s
    if age > max_age:
        raise RuntimeError(f"last heartbeat {age:.0f}s ago (> {max_age:.0f}s)")
    return f"last heartbeat {age:.1f}s ago"


def default_checks() -> dict[str, Check]:
    return {
        "postgres": check_postgres,
        "redis": check_redis,
        "object_storage": check_object_storage,
        "worker": check_worker_heartbeat,
    }
