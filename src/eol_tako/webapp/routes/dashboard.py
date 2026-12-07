"""Dashboard, health check, and manual evaluation routes."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import func, select, text

from ... import __version__
from ...config import ConfigError
from ...models import CycleState, Delivery, Event, Meta
from ...runner import RunResult
from ..common import build_rows, load_config, redirect, render, today

LOGGER = logging.getLogger(__name__)
READINESS_STALE_AFTER = timedelta(hours=48)
router = APIRouter()


def _age_seconds(value: datetime | None, now: datetime) -> int | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return max(0, int((now - value).total_seconds()))


@router.get("/health")
@router.get("/healthz", include_in_schema=False)
def health() -> JSONResponse:
    return JSONResponse({"status": "ok", "version": __version__})


@router.get("/ready")
@router.get("/readyz", include_in_schema=False)
def ready(request: Request) -> JSONResponse:
    settings = request.app.state.settings
    checks: dict[str, object] = {
        "config": False,
        "database": False,
        "last_run": None,
        "last_success": None,
        "stale": False,
    }
    interval_days = 1
    try:
        interval_days = request.app.state.store.load().config.defaults.check_every_days
        checks["config"] = True
    except ConfigError:
        pass

    now = datetime.now(UTC)
    last_run: Meta | None = None
    last_success: Meta | None = None
    heartbeat_at: Meta | None = None
    heartbeat_ok: Meta | None = None
    oldest_pending: datetime | None = None
    pending = 0
    try:
        with request.app.state.session_factory() as session:
            session.execute(text("SELECT 1"))
            last_run = session.get(Meta, "last_run_at")
            last_success = session.get(Meta, "last_success_at")
            heartbeat_at = session.get(Meta, "last_heartbeat_at")
            heartbeat_ok = session.get(Meta, "last_heartbeat_ok")
            pending = (
                session.scalar(
                    select(func.count()).select_from(Delivery).where(Delivery.status.in_(("pending", "sending")))
                )
                or 0
            )
            oldest_pending = session.scalar(
                select(func.min(Event.created_at))
                .join(Delivery, Delivery.event_id == Event.id)
                .where(Delivery.status.in_(("pending", "sending")))
            )
        checks["database"] = True
    except Exception:
        LOGGER.exception("readiness database check failed")

    checks["deliveries"] = {
        "pending": pending,
        "oldest_pending_seconds": _age_seconds(oldest_pending, now),
    }
    checks["heartbeat"] = {
        "enabled": bool(settings.heartbeat_url),
        "last_ok_at": heartbeat_at.value if heartbeat_at is not None else None,
        "last_ok": (heartbeat_ok.value == "true") if heartbeat_ok is not None else None,
    }

    if request.app.state.scheduler_enabled:
        checks["last_run"] = last_run.value if last_run is not None else None
        checks["last_success"] = last_success.value if last_success is not None else None
        # A run counts as fresh only when it completed without fetch errors;
        # older databases predate last_success_at, so fall back to the attempt.
        reference = last_success if last_success is not None else last_run
        if reference is not None:
            try:
                moment = datetime.fromisoformat(reference.value)
            except ValueError:
                checks["stale"] = True
            else:
                if moment.tzinfo is None:
                    moment = moment.replace(tzinfo=UTC)
                checks["stale"] = now - moment > READINESS_STALE_AFTER * interval_days

    ok = checks["config"] is True and checks["database"] is True and checks["stale"] is False
    return JSONResponse({"status": "ok" if ok else "error", **checks}, status_code=200 if ok else 503)


@router.get("/", response_class=HTMLResponse)
def dashboard(request: Request, msg: str = "", level: str = "info") -> Response:
    try:
        loaded = load_config(request)
    except ConfigError as exc:
        return render(
            request,
            "error.html",
            {"title": "Configuration error", "error": str(exc)},
            status_code=500,
        )
    config = loaded.config
    now = today(config)
    with request.app.state.session_factory() as session:
        states = {(row.product, row.cycle): row for row in session.scalars(select(CycleState)).all()}
        last_run = session.get(Meta, "last_run_at")
    rows = build_rows(config, states, now)
    next_eol = next((row for row in rows if row.days_left is not None and row.days_left >= 0), None)
    last_run_at = None
    if last_run is not None:
        try:
            last_run_at = datetime.fromisoformat(last_run.value)
        except ValueError:
            last_run_at = None
    return render(
        request,
        "index.html",
        {
            "active": "subscriptions",
            "config": config,
            "rows": rows,
            "next_eol": next_eol,
            "subscription_count": len(rows),
            "channel_count": len(config.channels),
            "today": now,
            "last_run": last_run_at,
            "config_digest": loaded.digest,
            "msg": msg,
            "level": level,
        },
    )


@router.post("/run")
def run_now(request: Request) -> Response:
    try:
        result: RunResult = request.app.state.runner.run_once(actor=request.state.user)
    except ConfigError as exc:
        return redirect("/", str(exc), "error")
    except Exception:
        LOGGER.exception("manual run failed")
        return redirect("/", "Run failed; see the server logs for details.", "error")
    event_word = "event" if result.events == 1 else "events"
    return redirect(
        "/",
        f"Run complete: {result.events} {event_word}, {result.delivered} delivered, {result.failed} failed",
        "info" if result.failed == 0 and not result.errors else "error",
    )
