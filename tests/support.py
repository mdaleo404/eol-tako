"""Shared test helpers."""

from __future__ import annotations

from datetime import UTC, date, datetime

from eol_tako.config import ChannelConfig, Config, Defaults, Subscription
from eol_tako.engine import CycleSnapshot
from eol_tako.eol import EolApiError, UnknownProduct

TODAY = date(2026, 1, 1)
FETCHED = datetime(2026, 1, 1, tzinfo=UTC)
BEFORE_TODAY = datetime(2025, 12, 31, tzinfo=UTC)


def snapshot(
    *,
    product: str = "python",
    cycle: str = "3.13",
    eol: str | None = "2027-10-31",
    is_eol: bool | None = None,
    latest: str | None = "3.13.5",
    fetched_at: datetime = FETCHED,
) -> CycleSnapshot:
    eol_date = date.fromisoformat(eol) if isinstance(eol, str) else None
    if is_eol is None:
        is_eol = (eol_date <= TODAY) if eol_date else None
    return CycleSnapshot(
        product=product,
        cycle=cycle,
        eol_date=eol_date,
        is_eol=is_eol,
        latest=latest,
        support_date=None,
        release_date=None,
        fetched_at=fetched_at,
    )


def config_with(
    *subs: Subscription,
    channels: tuple[str, ...] = ("ops",),
) -> Config:
    channel_map = {name: ChannelConfig(apprise=f"${{{name.upper()}_URL}}") for name in channels}
    return Config(
        defaults=Defaults(channels=list(channels)),
        channels=channel_map,
        subscriptions=list(subs),
    )


def subscription(
    sub_id: str = "python-3-13",
    product: str = "python",
    cycle: str | None = "3.13",
    **kwargs: object,
) -> Subscription:
    return Subscription(id=sub_id, product=product, cycle=cycle, **kwargs)


class FakeClient:
    def __init__(
        self,
        cycles: dict[str, list[CycleSnapshot]] | None = None,
        products: list[str] | None = None,
        fail_products: tuple[str, ...] = (),
        fail_listing: bool = False,
    ) -> None:
        self.cycles = cycles or {"python": [snapshot()]}
        self.products = products or ["alpine", "python"]
        self.fail_products = set(fail_products)
        self.fail_listing = fail_listing
        self.cycle_requests: list[str] = []
        self.list_requests = 0

    def get_cycles(self, product: str) -> list[CycleSnapshot]:
        self.cycle_requests.append(product)
        if product in self.fail_products:
            raise EolApiError(f"upstream failed for {product}")
        if product not in self.cycles:
            raise UnknownProduct(product)
        return list(self.cycles[product])

    def list_products(self) -> list[str]:
        self.list_requests += 1
        if self.fail_listing:
            raise EolApiError("catalogue unavailable")
        return sorted(str(product) for product in self.products)

    def close(self) -> None:
        pass


class FakeHeartbeat:
    def __init__(self, ok: bool = True) -> None:
        self.ok = ok
        self.pings = 0

    def ping(self) -> bool:
        self.pings += 1
        return self.ok


class FakeNotifier:
    def __init__(self) -> None:
        self.sent: list[dict[str, str]] = []
        self.fail = False

    def send(self, *, channel: str, url: str, title: str, body: str) -> None:
        if self.fail:
            raise RuntimeError(f"boom {url}")
        self.sent.append({"channel": channel, "url": url, "title": title, "body": body})
