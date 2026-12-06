"""Cached read-only access to a product's lifecycle cycles.

The subscription form asks for a product's cycles as soon as the product is
selected. This cache keeps that lookup off the upstream API for repeated form
loads and edits; the runner's persisted ``cycle_state`` is the long-term store
for subscribed products.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from .eol import EolApiError, EolClient
from .models import Meta

CYCLE_CACHE_PREFIX = "cycles:"
CYCLE_FETCHED_PREFIX = "cycles_at:"
DEFAULT_MAX_AGE = timedelta(hours=1)


def _cache_key(prefix: str, product: str) -> str:
    return f"{prefix}{product}"


def _get_meta(session: Session, key: str) -> str | None:
    row = session.get(Meta, key)
    return row.value if row else None


def _set_meta(session: Session, key: str, value: str) -> None:
    session.merge(Meta(key=key, value=value))


def _parse_cycles(value: str | None) -> list[dict[str, Any]]:
    if not value:
        return []
    try:
        data = json.loads(value)
    except ValueError:
        return []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]


def cached_cycles(
    session: Session,
    client: EolClient,
    product: str,
    *,
    max_age: timedelta = DEFAULT_MAX_AGE,
) -> list[dict[str, Any]]:
    """Return a product's cycles as JSON-safe dicts, cached for ``max_age``."""

    cached = _get_meta(session, _cache_key(CYCLE_CACHE_PREFIX, product))
    fetched_raw = _get_meta(session, _cache_key(CYCLE_FETCHED_PREFIX, product))
    fetched_at: datetime | None = None
    if fetched_raw:
        try:
            fetched_at = datetime.fromisoformat(fetched_raw)
        except ValueError:
            fetched_at = None

    if cached and fetched_at is not None:
        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=UTC)
        if datetime.now(UTC) - fetched_at < max_age:
            return _parse_cycles(cached)

    try:
        snapshots = client.get_cycles(product)
    except EolApiError:
        if cached:
            return _parse_cycles(cached)
        raise

    cycles = [
        {
            "cycle": snapshot.cycle,
            "eol": snapshot.eol_date.isoformat() if snapshot.eol_date else None,
            "is_eol": snapshot.is_eol,
            "latest": snapshot.latest,
        }
        for snapshot in snapshots
    ]
    _set_meta(session, _cache_key(CYCLE_CACHE_PREFIX, product), json.dumps(cycles))
    _set_meta(session, _cache_key(CYCLE_FETCHED_PREFIX, product), datetime.now(UTC).isoformat())
    session.commit()
    return cycles
