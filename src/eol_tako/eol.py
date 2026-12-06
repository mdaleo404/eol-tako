"""Client and parsers for the endoflife.date API."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import httpx

from .engine import CycleSnapshot


class EolApiError(Exception):
    """The upstream API returned an unusable response."""


class UnknownProduct(EolApiError):
    """The requested product is not tracked by endoflife.date."""


def parse_date(value: Any) -> date | None:
    if isinstance(value, str) and value:
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None
    return None


def parse_cycle(raw: dict[str, Any], *, product: str, fetched_at: datetime) -> CycleSnapshot:
    eol_raw = raw.get("eol")
    eol_date = parse_date(eol_raw)
    # A dated cycle is not EOL until the evaluator compares the date against the
    # configured timezone's "today"; deriving it here would use the host clock.
    if eol_raw is True:
        is_eol: bool | None = True
    elif eol_raw is False:
        is_eol = False
    else:
        is_eol = None

    cycle = raw.get("cycle")
    if cycle is None:
        raise EolApiError(f"cycle entry for {product!r} is missing a cycle value")

    return CycleSnapshot(
        product=product,
        cycle=str(cycle),
        eol_date=eol_date,
        is_eol=is_eol,
        latest=raw.get("latest") if isinstance(raw.get("latest"), str) else None,
        support_date=parse_date(raw.get("support")),
        release_date=parse_date(raw.get("releaseDate")),
        fetched_at=fetched_at,
    )


class EolClient:
    def __init__(
        self,
        *,
        base_url: str = "https://endoflife.date/api",
        timeout: float = 20.0,
        user_agent: str = "eol-tako/0.1",
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._client = httpx.Client(
            base_url=base_url,
            timeout=timeout,
            headers={"User-Agent": user_agent, "Accept": "application/json"},
            transport=transport,
            follow_redirects=True,
        )

    def close(self) -> None:
        self._client.close()

    def list_products(self) -> list[str]:
        try:
            response = self._client.get("/all.json")
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise EolApiError(f"could not list products: {exc}") from exc
        data = response.json()
        if not isinstance(data, list):
            raise EolApiError("product catalogue was not a list")
        return sorted(str(item) for item in data)

    def get_cycles(self, product: str) -> list[CycleSnapshot]:
        try:
            response = self._client.get(f"/{product}.json")
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                raise UnknownProduct(f"unknown product: {product}") from exc
            raise EolApiError(f"could not fetch {product}: {exc}") from exc
        except httpx.HTTPError as exc:
            raise EolApiError(f"could not fetch {product}: {exc}") from exc

        data = response.json()
        if not isinstance(data, list):
            raise EolApiError(f"cycles for {product} were not a list")
        now = datetime.now(UTC)
        return [parse_cycle(item, product=product, fetched_at=now) for item in data if isinstance(item, dict)]
