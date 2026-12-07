"""Pure lifecycle evaluation.

``evaluate`` is deliberately free of I/O: it receives the configuration, the
freshly fetched cycle snapshots, the previously stored snapshots, and the
current date. Everything about scheduling, persistence, and delivery lives
outside this module, which is what makes the alerting rules cheap to test.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from .config import Config, EventType, Subscription


@dataclass(frozen=True)
class CycleSnapshot:
    product: str
    cycle: str
    eol_date: date | None
    is_eol: bool | None
    latest: str | None
    support_date: date | None
    release_date: date | None
    fetched_at: datetime


@dataclass(frozen=True)
class Event:
    subscription_id: str
    product: str
    cycle: str
    type: EventType
    value: str
    dedupe_key: str
    subject: str
    message: str
    scheduled_for: date


def evaluate(
    config: Config,
    current: dict[tuple[str, str], CycleSnapshot],
    previous: dict[tuple[str, str], CycleSnapshot],
    today: date,
) -> list[Event]:
    """Return the events implied by the current snapshots.

    Events are deduplicated by ``dedupe_key`` downstream, so re-running against
    unchanged data produces the same keys and sends nothing new.
    """

    events: list[Event] = []
    for sub in config.subscriptions:
        if not sub.enabled:
            continue
        if not config.channels_for(sub):
            # Nothing to notify; skip so adding a channel later still allows the
            # current state to fire.
            continue
        for cycle in _cycles_for(sub, current):
            snapshot = current.get((sub.product, cycle))
            if snapshot is None:
                continue
            prior = previous.get((sub.product, cycle))
            events.extend(_events_for(sub, snapshot, prior, config, today))
    return events


def _cycles_for(sub: Subscription, current: dict[tuple[str, str], CycleSnapshot]) -> list[str]:
    if sub.cycle is not None:
        return [sub.cycle]
    return sorted(cycle for product, cycle in current if product == sub.product)


def _events_for(
    sub: Subscription,
    snapshot: CycleSnapshot,
    prior: CycleSnapshot | None,
    config: Config,
    today: date,
) -> list[Event]:
    events: list[Event] = []
    label = f"{snapshot.product} {snapshot.cycle}"
    leads = config.lead_days_for(sub)

    if EventType.EOL_APPROACHING in sub.events and snapshot.eol_date is not None:
        days_left = (snapshot.eol_date - today).days
        candidates = [lead for lead in leads if 0 < days_left <= lead]
        if candidates:
            # Fire only the nearest crossed window. A subscription added late
            # should not send every historical lead-time alert at once.
            lead = min(candidates)
            events.append(
                _event(
                    sub,
                    snapshot,
                    EventType.EOL_APPROACHING,
                    f"{lead}d",
                    f"{label}: end of life in {days_left} day(s) "
                    f"on {snapshot.eol_date.isoformat()} (within {lead}-day window)",
                    today,
                )
            )

    if EventType.EOL_REACHED in sub.events and _should_report_reached(snapshot, prior, today):
        when = snapshot.eol_date.isoformat() if snapshot.eol_date else "an unknown date"
        events.append(
            _event(
                sub,
                snapshot,
                EventType.EOL_REACHED,
                "reached",
                f"{label}: end of life reached on {when}",
                today,
            )
        )

    if (
        EventType.EOL_DATE_CHANGED in sub.events
        and prior is not None
        and prior.eol_date is not None
        and snapshot.eol_date is not None
        and prior.eol_date != snapshot.eol_date
    ):
        detail = f"{prior.eol_date.isoformat()}->{snapshot.eol_date.isoformat()}"
        events.append(
            _event(
                sub,
                snapshot,
                EventType.EOL_DATE_CHANGED,
                detail,
                f"{label}: end-of-life date changed from "
                f"{prior.eol_date.isoformat()} to {snapshot.eol_date.isoformat()}",
                today,
            )
        )

    if EventType.EOL_STATUS_CHANGED in sub.events and prior is not None:
        before = _eol_kind(prior)
        after = _eol_kind(snapshot)
        if before != after:
            detail = f"{before}->{after}:{_eol_value(snapshot)}"
            events.append(
                _event(
                    sub,
                    snapshot,
                    EventType.EOL_STATUS_CHANGED,
                    detail,
                    f"{label}: end-of-life information changed from {before} to {after}",
                    today,
                )
            )

    return events


def _should_report_reached(
    snapshot: CycleSnapshot,
    prior: CycleSnapshot | None,
    today: date,
) -> bool:
    """Return whether an EOL is news rather than history.

    `eol_reached` is edge-triggered: it fires when a cycle that was not EOL at
    the previous observation is EOL now. A subscription may start long after
    its product has gone through many releases; those cycles are already EOL at
    their first observation, so they are history and are not replayed.
    """

    if not _has_reached_eol(snapshot, today):
        return False
    if prior is None:
        return False
    return not _was_reached(prior)


def _was_reached(snapshot: CycleSnapshot) -> bool:
    """Return whether the snapshot was already EOL when it was fetched.

    The fetch time tells us this, not the evaluation date, so a crossing
    observed a few days late still counts as a crossing.
    """

    if snapshot.eol_date is not None:
        return snapshot.eol_date <= snapshot.fetched_at.date()
    return snapshot.is_eol is True


def _has_reached_eol(snapshot: CycleSnapshot, today: date) -> bool:
    """Use the configured date when present, so timezone boundaries agree."""

    if snapshot.is_eol is True:
        return True
    return snapshot.eol_date is not None and snapshot.eol_date <= today


def _eol_kind(snapshot: CycleSnapshot | None) -> str:
    if snapshot is None:
        return "unknown"
    if snapshot.eol_date is not None:
        return "dated"
    if snapshot.is_eol is True:
        return "eol-flag"
    if snapshot.is_eol is False:
        return "not-eol-flag"
    return "unknown"


def _eol_value(snapshot: CycleSnapshot) -> str:
    if snapshot.eol_date is not None:
        return snapshot.eol_date.isoformat()
    if snapshot.is_eol is True:
        return "true"
    if snapshot.is_eol is False:
        return "false"
    return "unknown"


def _event(
    sub: Subscription,
    snapshot: CycleSnapshot,
    event_type: EventType,
    detail: str,
    message: str,
    today: date,
) -> Event:
    return Event(
        subscription_id=sub.id,
        product=snapshot.product,
        cycle=snapshot.cycle,
        type=event_type,
        value=detail,
        dedupe_key=(f"{sub.id}|{snapshot.product}|{snapshot.cycle}|{event_type.value}|{detail}"),
        subject=f"EOL alert: {snapshot.product} {snapshot.cycle}",
        message=message,
        scheduled_for=today,
    )
