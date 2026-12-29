from __future__ import annotations

import os

# Point the app at the test database *before* anything reads settings.
TEST_DB = os.environ.get("SIGNALSCOUT_TEST_DATABASE_URL")
if TEST_DB:
    os.environ["DATABASE_URL"] = TEST_DB
if not os.environ.get("SECRET_KEY"):  # integration credentials need a Fernet key
    from cryptography.fernet import Fernet

    os.environ["SECRET_KEY"] = Fernet.generate_key().decode()

import subprocess  # noqa: E402
import sys  # noqa: E402
from pathlib import Path  # noqa: E402

import httpx  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from apps.api.main import create_app  # noqa: E402
from apps.api.routers.health import get_checks  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"

requires_db = pytest.mark.skipif(not TEST_DB, reason="SIGNALSCOUT_TEST_DATABASE_URL not set")


def fixture_html(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def mock_site(routes: dict[str, tuple[int, str] | tuple[int, str, dict]]) -> httpx.AsyncClient:
    """An httpx client served from a dict: url -> (status, body[, headers]). Others 404.
    A route whose body is the string 'RAISE' simulates a connection error."""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(url)
        if url not in routes:
            return httpx.Response(404, text="not found", headers={"content-type": "text/html"})
        status, body, *rest = routes[url]
        if body == "RAISE":
            raise httpx.ConnectError("refused", request=request)
        headers = {"content-type": "text/html; charset=utf-8", **(rest[0] if rest else {})}
        return httpx.Response(status, text=body, headers=headers)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    client.calls = calls  # type: ignore[attr-defined]
    return client


def fake_resolver(records: dict[tuple[str, str], list[str]]):
    async def resolve(domain: str, rtype: str) -> list[str]:
        return records.get((domain, rtype), [])

    return resolve


@pytest.fixture
def make_client():
    """API client whose /readyz uses the given fake checks (no real services)."""

    def _make(checks: dict) -> TestClient:
        app = create_app(with_lifespan=False)
        app.dependency_overrides[get_checks] = lambda: checks
        return TestClient(app)

    return _make


# --- database ---------------------------------------------------------------------------

@pytest.fixture(scope="session")
def migrated_db():
    if not TEST_DB:
        pytest.skip("SIGNALSCOUT_TEST_DATABASE_URL not set")
    env = {**os.environ, "ALEMBIC_DATABASE_URL": TEST_DB}
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT, env=env,
                   check=True, capture_output=True)
    return TEST_DB


@pytest.fixture
def db(migrated_db):
    """A clean database per test (all tables truncated)."""
    from sqlalchemy import text

    from apps.api.db import get_engine, session_scope
    from apps.api.models import Base

    names = ", ".join(t.name for t in Base.metadata.sorted_tables)
    with get_engine().begin() as conn:
        conn.execute(text(f"TRUNCATE {names} CASCADE"))
    with session_scope() as session:
        yield session


@pytest.fixture
def api(db):
    """API client on the test DB with a recording fake queue instead of Celery."""
    from apps.api.routers.accounts import get_enqueue, get_enqueue_sync
    from apps.api.routers.contacts import get_enqueue_contacts
    from apps.api.routers.outreach import get_enqueue_draft, get_enqueue_research

    app = create_app(with_lifespan=False)
    queued: list = []
    app.dependency_overrides[get_enqueue] = lambda: queued.append
    app.dependency_overrides[get_enqueue_sync] = lambda: queued.append
    app.dependency_overrides[get_enqueue_contacts] = lambda: queued.append
    app.dependency_overrides[get_enqueue_research] = lambda: queued.append
    app.dependency_overrides[get_enqueue_draft] = lambda: queued.append
    client = TestClient(app)
    client.queued = queued  # type: ignore[attr-defined]
    return client
