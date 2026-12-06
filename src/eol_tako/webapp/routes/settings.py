"""Settings routes: schedule, timezone, and default lead days."""

from __future__ import annotations

import contextlib

from fastapi import APIRouter, Form, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import ValidationError

from ...config import Config, ConfigConflict, ConfigError, Defaults, with_defaults
from ..common import WEEKDAY_NAMES, audit, load_config, parse_lead_days, redirect, render

router = APIRouter()


def _form_from(defaults: Defaults) -> dict[str, str]:
    return {
        "timezone": defaults.timezone,
        "run_hour": str(defaults.run_hour),
        "check_every_days": str(defaults.check_every_days),
        "check_weekday": "" if defaults.check_weekday is None else str(defaults.check_weekday),
        "lead_days": ", ".join(str(day) for day in defaults.lead_days),
    }


def _error_text(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        parts: list[str] = []
        for error in exc.errors():
            field = ".".join(str(item) for item in error["loc"])
            message = str(error["msg"])
            parts.append(f"{field}: {message}" if field else message)
        return "; ".join(parts)
    return str(exc)


def _render_settings(
    request: Request,
    config: Config,
    digest: str,
    *,
    form: dict[str, str],
    error: str = "",
    status_code: int = 200,
    msg: str = "",
    level: str = "info",
) -> Response:
    return render(
        request,
        "settings.html",
        {
            "active": "settings",
            "config": config,
            "config_digest": digest,
            "form": form,
            "weekdays": list(enumerate(WEEKDAY_NAMES)),
            "error": error,
            "msg": msg,
            "level": level,
        },
        status_code=status_code,
    )


@router.get("/settings", response_class=HTMLResponse)
def settings(request: Request, msg: str = "", level: str = "info") -> Response:
    try:
        loaded = load_config(request)
    except ConfigError as exc:
        return render(
            request,
            "error.html",
            {"title": "Configuration error", "error": str(exc)},
            status_code=500,
        )
    return _render_settings(
        request,
        loaded.config,
        loaded.digest,
        form=_form_from(loaded.config.defaults),
        msg=msg,
        level=level,
    )


@router.post("/settings")
def save_settings(
    request: Request,
    timezone: str = Form(""),
    run_hour: int = Form(9),
    check_every_days: int = Form(1),
    check_weekday: str = Form(""),
    lead_days: str = Form(""),
    config_digest: str = Form(""),
) -> Response:
    try:
        loaded = load_config(request)
    except ConfigError as exc:
        return render(
            request,
            "error.html",
            {"title": "Configuration error", "error": str(exc)},
            status_code=500,
        )

    current = loaded.config
    form = {
        "timezone": timezone,
        "run_hour": str(run_hour),
        "check_every_days": str(check_every_days),
        "check_weekday": check_weekday,
        "lead_days": lead_days,
    }
    try:
        days = parse_lead_days(lead_days)
        if days is None:
            raise ValueError("lead days must contain at least one value")
        defaults = Defaults(
            lead_days=days,
            channels=list(current.defaults.channels),
            timezone=timezone.strip(),
            run_hour=run_hour,
            check_every_days=check_every_days,
            check_weekday=int(check_weekday) if check_weekday.strip() else None,
        )
        request.app.state.store.update(
            lambda cfg: with_defaults(cfg, defaults),
            expected_digest=config_digest or None,
        )
    except (ConfigConflict, ConfigError, ValidationError, ValueError) as exc:
        digest = loaded.digest
        if isinstance(exc, ConfigConflict):
            with contextlib.suppress(ConfigError):
                digest = load_config(request).digest
        return _render_settings(
            request,
            current,
            digest,
            form=form,
            error=_error_text(exc),
            status_code=409 if isinstance(exc, ConfigConflict) else 400,
        )

    audit(request, "settings.update", None, f"{defaults.timezone} {defaults.run_hour:02d}:00")
    return redirect("/settings", "Settings saved")
