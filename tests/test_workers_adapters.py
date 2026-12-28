from __future__ import annotations

import pytest

import workers.tasks  # noqa: F401  (registers tasks, as the worker does via include=)
from adapters import base, registry
from workers.celery_app import app
from workers.queues import ALL_QUEUES, STAGES, route_task


def test_one_queue_per_pipeline_stage():
    assert STAGES == (
        "detect", "score", "crm_sync", "contacts", "research",
        "outreach_draft", "approval", "send", "track",
    )
    assert {q.name for q in app.conf.task_queues} == set(ALL_QUEUES)


@pytest.mark.parametrize(
    "name, queue",
    [
        ("signalscout.detect.scan_domain", "detect"),
        ("signalscout.outreach_draft.draft_sequence", "outreach_draft"),
        ("signalscout.system.heartbeat", "default"),
        ("something.else", "default"),
    ],
)
def test_task_routing(name, queue):
    assert route_task(name) == {"queue": queue}


def test_beat_schedules_heartbeat():
    assert app.conf.beat_schedule["heartbeat"]["task"] == "signalscout.system.heartbeat"
    assert "signalscout.system.heartbeat" in app.tasks


def test_acks_late_for_idempotent_retries():
    assert app.conf.task_acks_late is True
    assert app.conf.worker_prefetch_multiplier == 1


def test_registry_register_and_lookup():
    @registry.register("calendar", "test-cal")
    class TestCal(base.Calendar):
        def booking_link(self):
            return "https://cal.example/x"

        def parse_webhook(self, payload):
            return None

    assert registry.get("calendar", "test-cal") is TestCal
    assert TestCal.name == "test-cal"
    assert "test-cal" in registry.available("calendar")


def test_registry_rejects_wrong_interface():
    with pytest.raises(TypeError):
        registry.register("crm", "not-a-crm")(object)


def test_registry_unknown_lookup_lists_available():
    with pytest.raises(LookupError, match="available"):
        registry.get("mail", "carrier-pigeon")


def test_interfaces_are_abstract():
    for cls in (base.TechDataProvider, base.ContactProvider, base.CRM, base.Mailer,
                base.LinkedInChannel, base.LLM, base.Calendar, base.EmailVerifier):
        with pytest.raises(TypeError):
            cls()
