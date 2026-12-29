"""Celery app, per-stage queues and the beat schedule."""

from __future__ import annotations

from celery import Celery
from kombu import Queue

from core.config import get_settings
from workers.queues import ALL_QUEUES, DEFAULT_QUEUE, route_task

settings = get_settings()

app = Celery(
    "signalscout",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=["workers.tasks"],
)

app.conf.update(
    task_queues=[Queue(q) for q in ALL_QUEUES],
    task_default_queue=DEFAULT_QUEUE,
    task_routes=(route_task,),
    # Idempotent jobs + at-least-once delivery: ack after the task finishes.
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    result_expires=3600,
    timezone="UTC",
    enable_utc=True,
    broker_connection_retry_on_startup=True,
    beat_schedule={
        "heartbeat": {
            "task": "signalscout.system.heartbeat",
            "schedule": settings.heartbeat_interval_s,
            "options": {"expires": settings.heartbeat_interval_s * 2},
        },
        "send-tick": {
            "task": "signalscout.send.tick",
            "schedule": settings.send_tick_s,
            "options": {"expires": settings.send_tick_s},
        },
        "reply-poll": {
            "task": "signalscout.track.poll_all",
            "schedule": settings.reply_poll_s,
            "options": {"expires": settings.reply_poll_s},
        },
        # M8 adds per-workflow cron entries: run_workflow(workflow_id).
    },
)
