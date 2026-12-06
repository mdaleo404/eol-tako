"""Cached access to the endoflife.date product catalogue."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from .eol import EolApiError, EolClient
from .models import Meta

CATALOG_KEY = "product_catalog"
CATALOG_FETCHED_KEY = "product_catalog_fetched_at"


def _get_meta(session: Session, key: str) -> str | None:
    row = session.get(Meta, key)
    return row.value if row else None


def _set_meta(session: Session, key: str, value: str) -> None:
    session.merge(Meta(key=key, value=value))


def _parse_catalog(value: str | None) -> list[str]:
    if not value:
        return []
    try:
        data = json.loads(value)
    except ValueError:
        return []
    if not isinstance(data, list):
        return []
    return [str(item) for item in data]


def get_catalog(
    session: Session,
    client: EolClient,
    *,
    max_age: timedelta = timedelta(hours=24),
) -> list[str]:
    cached = _get_meta(session, CATALOG_KEY)
    fetched_raw = _get_meta(session, CATALOG_FETCHED_KEY)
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
            return _parse_catalog(cached)

    try:
        products = client.list_products()
    except EolApiError:
        return _parse_catalog(cached)

    _set_meta(session, CATALOG_KEY, json.dumps(products))
    _set_meta(session, CATALOG_FETCHED_KEY, datetime.now(UTC).isoformat())
    session.commit()
    return products
