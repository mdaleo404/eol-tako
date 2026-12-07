from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from eol_tako.config import ConfigStore
from eol_tako.db import create_engine_from_url, init_db, make_session_factory
from eol_tako.models import Audit, CycleState, Delivery, Event, Meta, utcnow
from eol_tako.runner import MAX_ATTEMPTS, Runner
from eol_tako.settings import Settings
from support import FakeClient, FakeHeartbeat, FakeNotifier, snapshot

CONFIG_TEXT = """
version: 1
defaults:
  channels: [ops]
channels:
  ops:
    apprise: ${OPS_URL}
subscriptions:
  - id: python-3-13
    product: python
    cycle: "3.13"
    events: [eol_approaching]
"""

NOW = datetime(2026, 1, 1, tzinfo=UTC)


class BlockingNotifier(FakeNotifier):
    """Blocks the next send so two runs can be forced to overlap."""

    def __init__(self) -> None:
        super().__init__()
        self.first_started = threading.Event()
        self.release_first = threading.Event()
        self._lock = threading.Lock()
        self._block_next = False

    def block_next(self) -> None:
        with self._lock:
            self._block_next = True

    def send(self, *, channel: str, url: str, title: str, body: str) -> None:
        with self._lock:
            block = self._block_next
            self._block_next = False
        if block:
            self.first_started.set()
            self.release_first.wait(timeout=10)
        super().send(channel=channel, url=url, title=title, body=body)


def _build(
    tmp_path,
    monkeypatch,
    *,
    fail: bool = False,
    apprise: str = "${OPS_URL}",
    notifier: FakeNotifier | None = None,
    database_url: str = "sqlite://",
    timezone: str = "UTC",
    run_hour: int = 9,
    check_every_days: int = 1,
    check_weekday: int | None = None,
    heartbeat: FakeHeartbeat | None = None,
    fail_products: tuple[str, ...] = (),
) -> tuple[Runner, FakeNotifier, sessionmaker]:
    monkeypatch.setenv("OPS_URL", "https://example.test/hook/SECRET")
    monkeypatch.delenv("MISSING_TOKEN", raising=False)
    path = tmp_path / "subscriptions.yaml"
    weekday = f"\n  check_weekday: {check_weekday}" if check_weekday is not None else ""
    text = CONFIG_TEXT.replace(
        "defaults:\n  channels: [ops]",
        f"defaults:\n  channels: [ops]\n  timezone: {timezone}\n  run_hour: {run_hour}"
        f"\n  check_every_days: {check_every_days}{weekday}",
    ).replace("${OPS_URL}", apprise)
    path.write_text(text, encoding="utf-8")
    engine = create_engine_from_url(database_url)
    init_db(engine)
    settings = Settings(config_path=path, database_url=database_url, retention_days=90)
    notifier = notifier or FakeNotifier()
    notifier.fail = fail
    sessions = make_session_factory(engine)
    runner = Runner(
        settings=settings,
        store=ConfigStore(path),
        session_factory=sessions,
        client=FakeClient(
            cycles={"python": [snapshot(eol="2026-01-31")]},
            fail_products=fail_products,
        ),
        notifier=notifier,
        heartbeat=heartbeat,
    )
    return runner, notifier, sessions


def test_successful_run_pings_the_heartbeat(tmp_path, monkeypatch) -> None:
    beat = FakeHeartbeat()
    runner, _notifier, sessions = _build(tmp_path, monkeypatch, heartbeat=beat)

    result = runner.run_once(now=NOW)

    assert result.errors == []
    assert beat.pings == 1
    with sessions() as session:
        assert session.get(Meta, "last_success_at") is not None
        assert session.get(Meta, "last_heartbeat_ok") is not None
        assert session.get(Meta, "last_heartbeat_ok").value == "true"


def test_failed_ping_is_recorded_without_failing_the_run(tmp_path, monkeypatch) -> None:
    beat = FakeHeartbeat(ok=False)
    runner, notifier, sessions = _build(tmp_path, monkeypatch, heartbeat=beat)

    result = runner.run_once(now=NOW)

    assert result.errors == []
    assert result.delivered == 1
    assert len(notifier.sent) == 1
    with sessions() as session:
        assert session.get(Meta, "last_heartbeat_ok") is not None
        assert session.get(Meta, "last_heartbeat_ok").value == "false"


def test_a_run_with_fetch_errors_does_not_ping(tmp_path, monkeypatch) -> None:
    beat = FakeHeartbeat()
    runner, _notifier, sessions = _build(
        tmp_path,
        monkeypatch,
        heartbeat=beat,
        fail_products=("python",),
    )

    result = runner.run_once(now=NOW)

    assert result.errors != []
    assert beat.pings == 0
    with sessions() as session:
        assert session.get(Meta, "last_success_at") is None
        assert session.get(Meta, "last_heartbeat_at") is None


def test_a_run_without_a_heartbeat_still_records_success(tmp_path, monkeypatch) -> None:
    runner, _notifier, sessions = _build(tmp_path, monkeypatch)

    runner.run_once(now=NOW)

    with sessions() as session:
        assert session.get(Meta, "last_success_at") is not None
        assert session.get(Meta, "last_heartbeat_at") is None


def test_run_delivers_and_dedupes(tmp_path, monkeypatch) -> None:
    runner, notifier, sessions = _build(tmp_path, monkeypatch)

    first = runner.run_once(now=NOW)
    assert first.events == 1
    assert first.delivered == 1
    assert notifier.sent[0]["url"] == "https://example.test/hook/SECRET"

    with sessions() as session:
        event = session.scalars(select(Event)).one()
        delivery = session.scalars(select(Delivery)).one()
        assert event.status == "sent"
        assert delivery.status == "sent"

    second = runner.run_once(now=NOW)
    assert second.delivered == 0
    assert len(notifier.sent) == 1


def test_failure_is_retried_and_secrets_are_redacted(tmp_path, monkeypatch) -> None:
    runner, notifier, sessions = _build(tmp_path, monkeypatch, fail=True)

    result = runner.run_once(now=NOW)
    assert result.failed == 1

    with sessions() as session:
        event = session.scalars(select(Event)).one()
        delivery = session.scalars(select(Delivery)).one()
        assert event.status == "pending"
        assert delivery.status == "failed"
        assert "SECRET" not in (delivery.last_error or "")
        assert "<ops>" in (delivery.last_error or "")
        delivery.next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
        session.commit()

    notifier.fail = False
    delivered, failed = runner.deliver_pending()
    assert (delivered, failed) == (1, 0)


def test_missing_secret_is_reported_without_crashing(tmp_path, monkeypatch) -> None:
    runner, notifier, sessions = _build(tmp_path, monkeypatch, apprise="${MISSING_TOKEN}")

    result = runner.run_once(now=NOW)
    assert result.failed == 1
    assert notifier.sent == []

    with sessions() as session:
        delivery = session.scalars(select(Delivery)).one()
        assert delivery.status == "failed"
        assert "MISSING_TOKEN" in (delivery.last_error or "")


def test_failed_delivery_waits_for_its_retry_window(tmp_path, monkeypatch) -> None:
    runner, notifier, sessions = _build(tmp_path, monkeypatch, fail=True)
    runner.run_once(now=NOW)

    assert runner.deliver_pending() == (0, 0)
    assert notifier.sent == []

    with sessions() as session:
        delivery = session.scalars(select(Delivery)).one()
        assert delivery.next_attempt_at is not None
        delivery.next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
        session.commit()

    notifier.fail = False
    assert runner.deliver_pending() == (1, 0)
    assert len(notifier.sent) == 1
    with sessions() as session:
        delivery = session.scalars(select(Delivery)).one()
        assert delivery.status == "sent"
        assert delivery.next_attempt_at is None


def test_exhausted_delivery_is_terminal_and_fails_the_event(tmp_path, monkeypatch) -> None:
    runner, notifier, sessions = _build(tmp_path, monkeypatch, fail=True)
    runner.run_once(now=NOW)
    with sessions() as session:
        delivery = session.scalars(select(Delivery)).one()
        delivery.attempts = MAX_ATTEMPTS
        delivery.next_attempt_at = None
        session.commit()

    notifier.fail = False
    assert runner.deliver_pending() == (0, 0)
    assert notifier.sent == []
    with sessions() as session:
        assert session.scalars(select(Event)).one().status == "failed"


def test_run_prunes_old_events_audit_and_unsubscribed_state(tmp_path, monkeypatch) -> None:
    runner, _notifier, sessions = _build(tmp_path, monkeypatch)
    old = utcnow() - timedelta(days=91)
    with sessions() as session:
        session.add(
            Event(
                dedupe_key="old-event",
                subscription_id="old",
                product="python",
                cycle="3.13",
                type="eol_reached",
                value="reached",
                subject="old",
                message="old",
                channels=["ops"],
                scheduled_for=old.date(),
                created_at=old,
                status="sent",
            )
        )
        session.add(
            Event(
                dedupe_key="recent-event",
                subscription_id="old",
                product="python",
                cycle="3.13",
                type="eol_reached",
                value="reached",
                subject="recent",
                message="recent",
                channels=["ops"],
                scheduled_for=NOW.date(),
                status="sent",
            )
        )
        session.add(Audit(ts=old, action="old-action"))
        session.add(CycleState(product="gone", cycle="1", fetched_at=old))
        session.add(CycleState(product="python", cycle="3.12", fetched_at=old))
        session.commit()

    runner.run_once(now=NOW)

    with sessions() as session:
        keys = set(session.scalars(select(Event.dedupe_key)))
        assert "old-event" not in keys
        assert "recent-event" in keys
        assert session.scalars(select(Audit)).all() == []
        cycles = {(state.product, state.cycle) for state in session.scalars(select(CycleState))}
        assert ("gone", "1") not in cycles
        assert ("python", "3.12") in cycles


def test_tick_runs_once_per_local_day_at_run_hour(tmp_path, monkeypatch) -> None:
    runner, _notifier, _sessions = _build(
        tmp_path,
        monkeypatch,
        timezone="Europe/Rome",
        run_hour=9,
    )
    client = runner.client

    runner.tick(now=datetime(2026, 1, 1, 7, 59, tzinfo=UTC))
    assert client.cycle_requests == []  # 08:59 local

    runner.tick(now=datetime(2026, 1, 1, 8, 0, tzinfo=UTC))
    assert client.cycle_requests == ["python"]  # 09:00 local

    runner.tick(now=datetime(2026, 1, 1, 12, 0, tzinfo=UTC))
    assert client.cycle_requests == ["python"]  # already ran today


def test_tick_honours_the_check_interval(tmp_path, monkeypatch) -> None:
    runner, _notifier, _sessions = _build(tmp_path, monkeypatch, check_every_days=7)
    client = runner.client

    runner.tick(now=datetime(2026, 1, 1, 12, 0, tzinfo=UTC))
    assert client.cycle_requests == ["python"]

    runner.tick(now=datetime(2026, 1, 3, 12, 0, tzinfo=UTC))
    assert client.cycle_requests == ["python"]  # only two days later

    runner.tick(now=datetime(2026, 1, 8, 12, 0, tzinfo=UTC))
    assert client.cycle_requests == ["python", "python"]  # seven days later


def test_tick_only_runs_on_the_configured_weekday(tmp_path, monkeypatch) -> None:
    runner, _notifier, _sessions = _build(tmp_path, monkeypatch, check_weekday=0)
    client = runner.client

    runner.tick(now=datetime(2026, 1, 1, 12, 0, tzinfo=UTC))  # Thursday
    assert client.cycle_requests == []

    runner.tick(now=datetime(2026, 1, 5, 12, 0, tzinfo=UTC))  # Monday
    assert client.cycle_requests == ["python"]

    runner.tick(now=datetime(2026, 1, 6, 12, 0, tzinfo=UTC))  # Tuesday
    assert client.cycle_requests == ["python"]

    runner.tick(now=datetime(2026, 1, 12, 12, 0, tzinfo=UTC))  # next Monday
    assert client.cycle_requests == ["python", "python"]


def test_manual_run_resets_the_check_interval(tmp_path, monkeypatch) -> None:
    runner, _notifier, _sessions = _build(tmp_path, monkeypatch, check_every_days=7)
    client = runner.client

    runner.tick(now=datetime(2026, 1, 1, 12, 0, tzinfo=UTC))
    assert client.cycle_requests == ["python"]

    runner.run_once(now=datetime(2026, 1, 3, 12, 0, tzinfo=UTC))
    assert client.cycle_requests == ["python", "python"]

    runner.tick(now=datetime(2026, 1, 8, 12, 0, tzinfo=UTC))
    assert client.cycle_requests == ["python", "python"]  # five days after the manual run

    runner.tick(now=datetime(2026, 1, 10, 12, 0, tzinfo=UTC))
    assert client.cycle_requests == ["python", "python", "python"]  # seven days after it


def test_tick_treats_a_future_last_run_as_not_due(tmp_path, monkeypatch) -> None:
    runner, _notifier, sessions = _build(tmp_path, monkeypatch)
    with sessions() as session:
        session.merge(Meta(key="last_run_date", value="2026-01-20"))
        session.commit()

    runner.tick(now=datetime(2026, 1, 5, 12, 0, tzinfo=UTC))
    assert runner.client.cycle_requests == []


def test_abandoned_sending_delivery_is_reclaimed(tmp_path, monkeypatch) -> None:
    runner, notifier, sessions = _build(tmp_path, monkeypatch, fail=True)
    runner.run_once(now=NOW)

    with sessions() as session:
        delivery = session.scalars(select(Delivery)).one()
        delivery.status = "sending"
        delivery.attempted_at = datetime.now(UTC) - timedelta(hours=2)
        session.commit()

    notifier.fail = False
    assert runner.deliver_pending() == (1, 0)
    assert len(notifier.sent) == 1

    with sessions() as session:
        assert session.scalars(select(Delivery)).one().status == "sent"


def test_overlapping_runs_deliver_each_notification_once(tmp_path, monkeypatch) -> None:
    notifier = BlockingNotifier()
    runner, notifier, _sessions = _build(
        tmp_path,
        monkeypatch,
        fail=True,
        notifier=notifier,
        database_url=f"sqlite:///{tmp_path / 'runner.db'}",
    )
    runner.run_once(now=NOW)
    with _sessions() as session:
        delivery = session.scalars(select(Delivery)).one()
        delivery.next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
        session.commit()

    notifier.fail = False
    notifier.block_next()
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(runner.deliver_pending)
        assert notifier.first_started.wait(timeout=5)
        second = runner.deliver_pending()
        notifier.release_first.set()
        assert first.result(timeout=5) == (1, 0)

    assert second == (0, 0)
    assert len(notifier.sent) == 1
