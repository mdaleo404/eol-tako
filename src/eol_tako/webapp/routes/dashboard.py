"""Dashboard, health check, and manual evaluation routes."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import select, text

from ... import __version__
from ...config import ConfigError
from ...models import CycleState, Meta
from ...runner import RunResult
from ..common import build_rows, load_config, redirect, render, today

LOGGER = logging.getLogger(__name__)
READINESS_STALE_AFTER = timedelta(hours=48)
router = APIRouter()


@router.get("/health")
@router.get("/healthz", include_in_schema=False)
def health() -> JSONResponse:
    return JSONResponse({"status": "ok", "version": __version__})


@router.get("/ready")
@router.get("/readyz", include_in_schema=False)
def ready(request: Request) -> JSONResponse:
    checks: dict[str, object] = {"config": False, "database": False, "last_run": None, "stale": False}
    interval_days = 1
    try:
        interval_days = request.app.state.store.load().config.defaults.check_every_days
        checks["config"] = True
    except ConfigError:
        pass

    last_run = None
    try:
        with request.app.state.session_factory() as session:
            session.execute(text("SELECT 1"))
            last_run = session.get(Meta, "last_run_at")
        checks["database"] = True
    except Exception:
        LOGGER.exception("readiness database check failed")

    if last_run is not None and request.app.state.scheduler_enabled:
        checks["last_run"] = last_run.value
        try:
            moment = datetime.fromisoformat(last_run.value)
        except ValueError:
            checks["stale"] = True
        else:
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=UTC)
            checks["stale"] = datetime.now(UTC) - moment > READINESS_STALE_AFTER * interval_days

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
