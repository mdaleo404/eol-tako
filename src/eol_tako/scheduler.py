"""Interval tick behind the daily evaluation and delivery retries."""

from __future__ import annotations

from apscheduler.schedulers.background import BackgroundScheduler

from .runner import Runner

TICK_MINUTES = 15
MISFIRE_GRACE_SECONDS = 60 * 60


def build_scheduler(runner: Runner) -> BackgroundScheduler:
    scheduler = BackgroundScheduler(daemon=True)
    scheduler.add_job(
        runner.tick,
        "interval",
        minutes=TICK_MINUTES,
        id="eol-tick",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=MISFIRE_GRACE_SECONDS,
    )
    return scheduler
