"""Shared rendering, formatting, and form helpers for the web interface."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from fastapi import Request, Response
from fastapi.responses import RedirectResponse
from jinja2 import pass_context
from jinja2.runtime import Context
from starlette.templating import Jinja2Templates

from .. import __version__
from ..catalog import get_catalog
from ..config import Config, ConfigStore, Defaults, EventType, LoadedConfig, Subscription
from ..eol import EolApiError, UnknownProduct
from ..models import CycleState
from ..runner import record_audit

LOGGER = logging.getLogger(__name__)
TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def _localize(context: Context, value: datetime) -> datetime:
    config: Config | None = context.get("config")
    zone = ZoneInfo(config.defaults.timezone) if config is not None else UTC
    moment = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return moment.astimezone(zone)


@pass_context
def _localtime(context: Context, value: datetime) -> str:
    return _localize(context, value).strftime("%Y-%m-%d %H:%M")


def _longdate(value: date) -> str:
    return f"{value.day} {value.strftime('%B %Y')}"


@pass_context
def _daystamp(context: Context, value: datetime) -> str:
    return _longdate(_localize(context, value))


def _status_class(value: str) -> str:
    if value == "sent":
        return "is-ok"
    if value == "failed":
        return "is-danger"
    return "is-warn"


templates.env.filters["localtime"] = _localtime
templates.env.filters["longdate"] = _longdate
templates.env.filters["daystamp"] = _daystamp
templates.env.filters["status_class"] = _status_class

WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def schedule_text(defaults: Defaults) -> str:
    """Describe the check schedule for humans, e.g. "once a day" or "every Monday"."""

    if defaults.check_weekday is None:
        if defaults.check_every_days == 1:
            return "once a day"
        return f"every {defaults.check_every_days} days"
    weekday = WEEKDAY_NAMES[defaults.check_weekday]
    if defaults.check_every_days <= 7:
        return f"every {weekday}"
    return f"every {defaults.check_every_days} days on {weekday}s"


templates.env.filters["schedule_text"] = schedule_text

_PRODUCT_LABELS = {
    "alpine": "Alpine Linux",
    "amazon-linux": "Amazon Linux",
    "dotnet": ".NET",
    "kubernetes": "Kubernetes",
    "mariadb": "MariaDB",
    "microsoft-build-of-openjdk": "Microsoft Build of OpenJDK",
    "mssql": "SQL Server",
    "nodejs": "Node.js",
    "openjdk": "OpenJDK",
    "openssl": "OpenSSL",
    "php": "PHP",
    "postgresql": "PostgreSQL",
    "python": "Python",
    "ubuntu": "Ubuntu",
}


def product_label(slug: str) -> str:
    if slug in _PRODUCT_LABELS:
        return _PRODUCT_LABELS[slug]
    return " ".join(part.capitalize() for part in re.split(r"[-_]+", slug) if part)


templates.env.filters["product_label"] = product_label

_EVENT_LABELS = {
    "eol_approaching": "Approaching EOL",
    "eol_reached": "EOL reached",
    "eol_date_changed": "EOL date changed",
    "eol_status_changed": "EOL status changed",
}


def event_label(value: str) -> str:
    return _EVENT_LABELS.get(value, value.replace("_", " ").capitalize())


templates.env.filters["event_label"] = event_label


@dataclass(frozen=True)
class Ruler:
    release: date
    support: date | None
    eol: date
    today: date
    support_pct: int | None
    today_pct: int
    aria_label: str


@dataclass
class Row:
    sub: Subscription
    eol_date: date | None
    days_left: int | None
    latest: str | None
    cycle_count: int
    channels: list[str]
    release_date: date | None = None
    support_date: date | None = None
    ruler: Ruler | None = None


def render(request: Request, name: str, context: dict[str, Any], status_code: int = 200) -> Response:
    base: dict[str, Any] = {
        "request": request,
        "csrf_token": request.state.csrf_token,
        "user": request.state.user,
        "version": __version__,
    }
    base.update(context)
    return templates.TemplateResponse(request, name, base, status_code=status_code)


def redirect(path: str, msg: str, level: str = "info") -> RedirectResponse:
    query = urlencode({"msg": msg, "level": level})
    separator = "&" if "?" in path else "?"
    return RedirectResponse(f"{path}{separator}{query}", status_code=303)


def today(config: Config) -> date:
    return datetime.now(ZoneInfo(config.defaults.timezone)).date()


def load_config(request: Request) -> LoadedConfig:
    store: ConfigStore = request.app.state.store
    return store.load()


def catalog(request: Request) -> list[str]:
    with request.app.state.session_factory() as session:
        return get_catalog(session, request.app.state.eol_client)


def audit(request: Request, action: str, sub_id: str | None, detail: str = "") -> None:
    with request.app.state.session_factory() as session:
        record_audit(
            session,
            actor=request.state.user,
            action=action,
            subscription_id=sub_id,
            detail=detail,
        )
        session.commit()


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9._-]+", "-", value.strip().lower())
    slug = slug.strip("-._")
    if not slug:
        slug = "subscription"
    if not slug[0].isalnum():
        slug = f"sub-{slug}"
    return slug


def unique_id(config: Config, base: str) -> str:
    existing = {sub.id for sub in config.subscriptions}
    if base not in existing:
        return base
    counter = 2
    while f"{base}-{counter}" in existing:
        counter += 1
    return f"{base}-{counter}"


def parse_lead_days(value: str) -> list[int] | None:
    parts = [part for part in re.split(r"[,\s]+", value.strip()) if part]
    if not parts:
        return None
    return [int(part) for part in parts]


def parse_labels(value: str) -> list[str]:
    return [part.strip() for part in value.split(",") if part.strip()]


def validate_product(request: Request, product: str, cycle: str) -> str | None:
    product = product.strip()
    cycle = cycle.strip()
    if not product:
        return "product is required"
    try:
        cycles = request.app.state.eol_client.get_cycles(product)
    except UnknownProduct:
        return f"unknown product: {product!r}"
    except EolApiError as exc:
        LOGGER.warning("could not validate product %s: %s", product, exc)
        return None
    if cycle and all(item.cycle != cycle for item in cycles):
        known = ", ".join(item.cycle for item in cycles[:8])
        return f"unknown cycle {cycle!r} for {product!r} (known: {known})"
    return None


def _ruler(release: date | None, support: date | None, eol: date | None, today: date) -> Ruler | None:
    if release is None or eol is None or eol <= release:
        return None
    span = (eol - release).days

    def percent(value: date) -> int:
        return max(0, min(100, round((value - release).days * 100 / span)))

    support_pct = percent(support) if support is not None and release <= support <= eol else None
    today_pct = percent(today)
    parts = [f"Released {release.isoformat()}"]
    if support is not None:
        parts.append(f"support until {support.isoformat()}")
    parts.append(f"end of life {eol.isoformat()}")
    parts.append(f"today {today.isoformat()}")
    return Ruler(
        release=release,
        support=support,
        eol=eol,
        today=today,
        support_pct=support_pct,
        today_pct=today_pct,
        aria_label=", ".join(parts),
    )


def build_rows(config: Config, states: dict[tuple[str, str], CycleState], today: date) -> list[Row]:
    rows: list[Row] = []
    for sub in config.subscriptions:
        if sub.cycle is not None:
            snapshot = states.get((sub.product, sub.cycle))
            eol_date = snapshot.eol_date if snapshot else None
            latest = snapshot.latest if snapshot else None
            cycle_count = 1 if snapshot else 0
            chosen = snapshot
        else:
            snapshots = [state for (product, _cycle), state in states.items() if product == sub.product]
            dated = [state for state in snapshots if state.eol_date is not None]
            future = [state for state in dated if state.eol_date is not None and state.eol_date >= today]
            chosen = (
                min(future, key=lambda state: state.eol_date or today)
                if future
                else (max(dated, key=lambda state: state.eol_date or today) if dated else None)
            )
            eol_date = chosen.eol_date if chosen else None
            latest = None
            cycle_count = len(snapshots)
        release_date = chosen.release_date if chosen else None
        support_date = chosen.support_date if chosen else None
        rows.append(
            Row(
                sub=sub,
                eol_date=eol_date,
                days_left=(eol_date - today).days if eol_date else None,
                latest=latest,
                cycle_count=cycle_count,
                channels=config.channels_for(sub),
                release_date=release_date,
                support_date=support_date,
                ruler=_ruler(release_date, support_date, eol_date, today),
            )
        )
    rows.sort(
        key=lambda row: (
            row.days_left is None,
            row.days_left if row.days_left is not None else 0,
            row.sub.display_name,
        )
    )
    return rows


def empty_form(config: Config) -> dict[str, Any]:
    return {
        "id": "",
        "product": "",
        "cycle": "",
        "name": "",
        "events": [EventType.EOL_APPROACHING.value, EventType.EOL_REACHED.value],
        "lead_days": "",
        "channels": list(config.defaults.channels),
        "enabled": True,
        "labels": "",
    }


def form_from_sub(config: Config, sub: Subscription) -> dict[str, Any]:
    return {
        "id": sub.id,
        "product": sub.product,
        "cycle": sub.cycle or "",
        "name": sub.name or "",
        "events": [event.value for event in sub.events],
        "lead_days": ", ".join(str(day) for day in sub.lead_days) if sub.lead_days else "",
        "channels": config.channels_for(sub),
        "enabled": sub.enabled,
        "labels": ", ".join(sub.labels),
    }


def form_values(
    *,
    sub_id: str,
    product: str,
    cycle: str,
    name: str,
    events: list[str],
    lead_days: str,
    channels: list[str],
    enabled: bool,
    labels: str,
) -> dict[str, Any]:
    return {
        "id": sub_id,
        "product": product,
        "cycle": cycle,
        "name": name,
        "events": list(events),
        "lead_days": lead_days,
        "channels": list(channels),
        "enabled": enabled,
        "labels": labels,
    }
