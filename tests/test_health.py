from __future__ import annotations

import time

import pytest

from apps.api.services import health


def _ok():
    return "fine"


def _boom():
    raise ConnectionError("refused")


def test_healthz_is_live_without_dependencies(make_client):
    r = make_client({}).get("/healthz")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_readyz_ok_when_all_checks_pass(make_client):
    r = make_client({"postgres": _ok, "redis": _ok}).get("/readyz")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert [c["name"] for c in body["checks"]] == ["postgres", "redis"]
    assert all(c["ok"] for c in body["checks"])


def test_readyz_503_and_reports_failing_check(make_client):
    r = make_client({"postgres": _ok, "redis": _boom}).get("/readyz")
    assert r.status_code == 503
    body = r.json()
    assert body["status"] == "degraded"
    failing = {c["name"]: c for c in body["checks"]}["redis"]
    assert failing["ok"] is False
    assert "ConnectionError: refused" in failing["detail"]


def test_default_checks_cover_every_dependency():
    assert set(health.default_checks()) == {"postgres", "redis", "object_storage", "worker"}


class _FakeRedis:
    def __init__(self, value):
        self.value = value

    def get(self, key):
        assert key == health.HEARTBEAT_KEY
        return self.value


def test_worker_heartbeat_fresh(monkeypatch):
    monkeypatch.setattr(health, "_redis", lambda: _FakeRedis(str(time.time() - 3)))
    assert "last heartbeat" in health.check_worker_heartbeat()


def test_worker_heartbeat_stale(monkeypatch):
    monkeypatch.setattr(health, "_redis", lambda: _FakeRedis(str(time.time() - 600)))
    with pytest.raises(RuntimeError, match="last heartbeat"):
        health.check_worker_heartbeat()


def test_worker_heartbeat_missing(monkeypatch):
    monkeypatch.setattr(health, "_redis", lambda: _FakeRedis(None))
    with pytest.raises(RuntimeError, match="no heartbeat"):
        health.check_worker_heartbeat()
