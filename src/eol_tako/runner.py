"""Orchestration: fetch, evaluate, persist, deliver, prune."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Result, delete, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session, sessionmaker

from .config import Config, ConfigError, ConfigStore, Defaults, resolved_channel_urls
from .delivery import Notifier, redact
from .engine import CycleSnapshot, evaluate
from .engine import Event as EvaluatedEvent
from .eol import EolClient
from .heartbeat import Heartbeat
from .models import Audit, CycleState, Delivery, Event, Meta, utcnow
from .secrets import SecretStore
from .settings import Settings

LOGGER = logging.getLogger(__name__)
MAX_ATTEMPTS = 5
# Delay before retrying a failed delivery, indexed by the attempt that failed.
RETRY_DELAYS = (
    timedelta(minutes=15),
    timedelta(hours=1),
    timedelta(hours=6),
    timedelta(hours=24),
)
# A delivery in "sending" state older than this is presumed abandoned (crash or
# killed worker) and may be claimed again. Long enough to outlive a slow send.
DELIVERY_CLAIM_LEASE = timedelta(hours=1)


def _affected_rows(result: Result[Any]) -> int:
    if not isinstance(result, CursorResult):
        raise TypeError("expected a cursor result from a DML statement")
    return result.rowcount


@dataclass
class RunResult:
    today: date
    products: int = 0
    events: int = 0
    delivered: int = 0
    failed: int = 0
    errors: list[str] = field(default_factory=list)


class Runner:
    def __init__(
        self,
        *,
        settings: Settings,
        store: ConfigStore,
        session_factory: sessionmaker[Session],
        client: EolClient,
        notifier: Notifier,
        heartbeat: Heartbeat | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.secrets = SecretStore(settings.resolved_secrets_path)
        self.session_factory = session_factory
        self.client = client
        self.notifier = notifier
        self.heartbeat = heartbeat

    def run_once(self, *, actor: str = "scheduler", now: datetime | None = None) -> RunResult:
        config = self.store.load().config
        tz = ZoneInfo(config.defaults.timezone)
        moment = now or datetime.now(UTC)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        today = moment.astimezone(tz).date()

        products = sorted({sub.product for sub in config.subscriptions if sub.enabled})
        current: dict[tuple[str, str], CycleSnapshot] = {}
        result = RunResult(today=today, products=len(products))

        for product in products:
            try:
                for snapshot in self.client.get_cycles(product):
                    current[(product, snapshot.cycle)] = snapshot
            except Exception as exc:
                message = f"{product}: {exc}"
                LOGGER.warning("could not refresh %s", message)
                result.errors.append(message)

        with self.session_factory() as session:
            previous = self._load_previous(session, products)
            events = evaluate(config, current, previous, today)
            result.events = len(events)
            self._insert_events(session, config, events)
            session.commit()

            delivered, failed = self._deliver_pending(session, config)
            result.delivered = delivered
            result.failed = failed
            self._upsert_state(session, current)
            self._set_meta(session, "last_run_at", utcnow().isoformat())
            self._set_meta(session, "last_run_actor", actor)
            self._set_meta(session, "last_run_date", today.isoformat())
            if not result.errors:
                self._set_meta(session, "last_success_at", utcnow().isoformat())
            session.commit()
            self._prune(session, config)
            session.commit()

        if not result.errors and self.heartbeat is not None:
            self._ping_heartbeat(self.heartbeat)

        return result

    def _ping_heartbeat(self, heartbeat: Heartbeat) -> None:
        """Ping the external monitor and record the outcome.

        Runs outside the session: a slow monitor must not hold a write lock,
        and a failed ping must never fail or undo a successful check.
        """

        ok = heartbeat.ping()
        with self.session_factory() as session:
            self._set_meta(session, "last_heartbeat_at", utcnow().isoformat())
            self._set_meta(session, "last_heartbeat_ok", "true" if ok else "false")
            session.commit()

    def deliver_pending(self) -> tuple[int, int]:
        config = self.store.load().config
        with self.session_factory() as session:
            delivered, failed = self._deliver_pending(session, config)
            session.commit()
        return delivered, failed

    def refresh_product(self, product: str) -> bool:
        """Fetch and persist one product's lifecycle data without evaluating it.

        Saving a subscription should show its real EOL window immediately; it
        must not create or deliver events before the next scheduled check.
        """

        try:
            snapshots = self.client.get_cycles(product)
            current = {(snapshot.product, snapshot.cycle): snapshot for snapshot in snapshots}
            with self.session_factory() as session:
                self._upsert_state(session, current)
                session.commit()
        except Exception as exc:
            LOGGER.warning("could not refresh lifecycle data for %s: %s", product, exc)
            return False
        return True

    def tick(self, *, now: datetime | None = None) -> None:
        """Run the evaluation when due, otherwise retry deliveries.

        The scheduler calls this every few minutes. The evaluation runs at
        most once per ``check_every_days`` local days, at or after
        ``run_hour`` and, when ``check_weekday`` is set, only on that weekday.
        The config is re-read on every tick, so schedule and timezone edits
        apply without a restart.
        """

        try:
            config = self.store.load().config
        except ConfigError as exc:
            LOGGER.warning("skipping scheduled tick: %s", exc)
            return

        moment = now or datetime.now(UTC)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        local = moment.astimezone(ZoneInfo(config.defaults.timezone))
        if local.hour >= config.defaults.run_hour and self._is_due(config.defaults, local.date()):
            self.run_once(actor="scheduler", now=moment)
        else:
            self.deliver_pending()

    def _is_due(self, defaults: Defaults, day: date) -> bool:
        """Return whether a scheduled evaluation may run on ``day`` (local time).

        A manual or CLI run records ``last_run_date`` too, so it resets the
        interval; a future row (clock rollback) is treated as not due.
        """

        if defaults.check_weekday is not None and day.weekday() != defaults.check_weekday:
            return False
        last = self._last_run_date()
        if last is None:
            return True
        return (day - last).days >= defaults.check_every_days

    def _last_run_date(self) -> date | None:
        with self.session_factory() as session:
            row = session.get(Meta, "last_run_date")
        if row is None:
            return None
        try:
            return date.fromisoformat(row.value)
        except ValueError:
            return None

    def _load_previous(self, session: Session, products: list[str]) -> dict[tuple[str, str], CycleSnapshot]:
        if not products:
            return {}
        rows = session.scalars(select(CycleState).where(CycleState.product.in_(products))).all()
        return {
            (row.product, row.cycle): CycleSnapshot(
                product=row.product,
                cycle=row.cycle,
                eol_date=row.eol_date,
                is_eol=row.is_eol,
                latest=row.latest,
                support_date=row.support_date,
                release_date=row.release_date,
                fetched_at=row.fetched_at,
            )
            for row in rows
        }

    def _insert_events(self, session: Session, config: Config, events: list[EvaluatedEvent]) -> None:
        subscriptions = {sub.id: sub for sub in config.subscriptions}
        rows: list[dict[str, object]] = []
        for event in events:
            sub = subscriptions.get(event.subscription_id)
            channels = config.channels_for(sub) if sub is not None else []
            if not channels:
                continue
            rows.append(
                {
                    "dedupe_key": event.dedupe_key,
                    "subscription_id": event.subscription_id,
                    "product": event.product,
                    "cycle": event.cycle,
                    "type": event.type.value,
                    "value": event.value,
                    "subject": event.subject,
                    "message": event.message,
                    "channels": channels,
                    "scheduled_for": event.scheduled_for,
                    "created_at": utcnow(),
                    "status": "pending",
                    "attempts": 0,
                }
            )
        if rows:
            statement = sqlite_insert(Event).values(rows).on_conflict_do_nothing(index_elements=["dedupe_key"])
            session.execute(statement)

    def _deliver_pending(self, session: Session, config: Config) -> tuple[int, int]:
        resolved, resolve_errors = resolved_channel_urls(config, secrets=self.secrets.load())
        secrets = {url: name for name, url in resolved.items()}
        delivered = 0
        failed = 0

        pending = session.scalars(select(Event).where(Event.status == "pending").order_by(Event.id)).all()
        for event in pending:
            if not event.channels:
                event.status = "skipped"
                session.commit()
                continue

            claimed_any = False
            for channel in event.channels:
                now = utcnow()
                attempt = self._claim_delivery(session, event.id, channel, now)
                if attempt is None:
                    continue
                claimed_any = True

                if channel not in resolved:
                    error = resolve_errors.get(channel, "channel missing or disabled")
                    self._finish_delivery(session, event.id, channel, now, attempt=attempt, error=error)
                    failed += 1
                    continue

                try:
                    self.notifier.send(
                        channel=channel,
                        url=resolved[channel],
                        title=event.subject,
                        body=event.message,
                    )
                except Exception as exc:
                    error = redact(str(exc), secrets)
                    self._finish_delivery(session, event.id, channel, now, attempt=attempt, error=error)
                    failed += 1
                    LOGGER.warning(
                        "delivery failed for %s via %s: %s",
                        event.dedupe_key,
                        channel,
                        error,
                    )
                else:
                    self._finish_delivery(session, event.id, channel, now, attempt=attempt, error=None)
                    delivered += 1

            if claimed_any:
                event.attempts += 1

            deliveries = session.execute(
                select(Delivery.status, Delivery.attempts).where(Delivery.event_id == event.id)
            ).all()
            all_sent = bool(deliveries) and all(status == "sent" for status, _attempts in deliveries)
            terminal = bool(deliveries) and all(
                status == "sent" or (status == "failed" and attempts >= MAX_ATTEMPTS) for status, attempts in deliveries
            )
            if all_sent:
                event.status = "sent"
            elif terminal and any(status == "failed" for status, _attempts in deliveries):
                event.status = "failed"
            else:
                event.status = "pending"
            session.commit()

        return delivered, failed

    def _claim_delivery(self, session: Session, event_id: int, channel: str, now: datetime) -> int | None:
        """Atomically claim one event/channel delivery.

        Overlapping runs (scheduler, manual run, CLI) both see the same pending
        event. Only the run whose upsert changes a row may send; the others skip
        it. Failed deliveries are retried once their backoff has elapsed, and a
        stale "sending" row from a killed worker is reclaimable after
        ``DELIVERY_CLAIM_LEASE``. Returns the attempt number, or None if another
        run owns the delivery, it is terminal, or it is still backing off.
        """

        statement = (
            sqlite_insert(Delivery)
            .values(
                event_id=event_id,
                channel=channel,
                status="sending",
                attempts=1,
                attempted_at=now,
            )
            .on_conflict_do_update(
                index_elements=["event_id", "channel"],
                set_={
                    "status": "sending",
                    "attempts": Delivery.attempts + 1,
                    "attempted_at": now,
                    "next_attempt_at": None,
                },
                where=(
                    (
                        Delivery.status.in_(("pending", "failed"))
                        & (Delivery.attempts < MAX_ATTEMPTS)
                        & (Delivery.next_attempt_at.is_(None) | (Delivery.next_attempt_at <= now))
                    )
                    | (
                        (Delivery.status == "sending")
                        & Delivery.attempted_at.is_not(None)
                        & (Delivery.attempted_at < now - DELIVERY_CLAIM_LEASE)
                    )
                ),
            )
        )
        rowcount = _affected_rows(session.execute(statement))
        session.commit()
        if rowcount != 1:
            return None
        return session.scalar(
            select(Delivery.attempts).where(
                Delivery.event_id == event_id,
                Delivery.channel == channel,
            )
        )

    def _finish_delivery(
        self,
        session: Session,
        event_id: int,
        channel: str,
        claimed_at: datetime,
        *,
        attempt: int,
        error: str | None,
    ) -> None:
        next_attempt_at: datetime | None = None
        if error is not None and attempt <= len(RETRY_DELAYS):
            next_attempt_at = claimed_at + RETRY_DELAYS[attempt - 1]
        statement = (
            update(Delivery)
            .where(
                Delivery.event_id == event_id,
                Delivery.channel == channel,
                Delivery.status == "sending",
                Delivery.attempted_at == claimed_at,
            )
            .values(
                status="failed" if error is not None else "sent",
                last_error=error,
                next_attempt_at=next_attempt_at,
            )
        )
        rowcount = _affected_rows(session.execute(statement))
        session.commit()
        if rowcount != 1:
            LOGGER.warning("delivery claim for %s via %s expired before it was recorded", event_id, channel)

    def _upsert_state(self, session: Session, current: dict[tuple[str, str], CycleSnapshot]) -> None:
        if not current:
            return
        rows = [
            {
                "product": snapshot.product,
                "cycle": snapshot.cycle,
                "eol_date": snapshot.eol_date,
                "is_eol": snapshot.is_eol,
                "support_date": snapshot.support_date,
                "latest": snapshot.latest,
                "release_date": snapshot.release_date,
                "fetched_at": snapshot.fetched_at,
            }
            for snapshot in current.values()
        ]
        statement = sqlite_insert(CycleState).values(rows)
        statement = statement.on_conflict_do_update(
            index_elements=["product", "cycle"],
            set_={
                "eol_date": statement.excluded.eol_date,
                "is_eol": statement.excluded.is_eol,
                "support_date": statement.excluded.support_date,
                "latest": statement.excluded.latest,
                "release_date": statement.excluded.release_date,
                "fetched_at": statement.excluded.fetched_at,
            },
        )
        session.execute(statement)

    def _prune(self, session: Session, config: Config) -> None:
        cutoff = utcnow() - timedelta(days=self.settings.retention_days)
        session.execute(delete(Event).where(Event.created_at < cutoff))
        session.execute(delete(Audit).where(Audit.ts < cutoff))

        subscribed = {sub.product for sub in config.subscriptions}
        stale_state = delete(CycleState).where(CycleState.fetched_at < cutoff)
        if subscribed:
            stale_state = stale_state.where(CycleState.product.not_in(subscribed))
        session.execute(stale_state)

    def _set_meta(self, session: Session, key: str, value: str) -> None:
        session.merge(Meta(key=key, value=value))


def record_audit(
    session: Session,
    *,
    actor: str,
    action: str,
    subscription_id: str | None = None,
    detail: str = "",
) -> None:
    session.add(
        Audit(
            actor=actor,
            action=action,
            subscription_id=subscription_id,
            detail=detail[:2000],
        )
    )
