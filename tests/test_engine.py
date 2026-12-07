from __future__ import annotations

from eol_tako.config import EventType
from eol_tako.engine import evaluate
from support import BEFORE_TODAY, TODAY, config_with, snapshot, subscription


def test_approaching_fires_nearest_crossed_window() -> None:
    config = config_with(subscription(events=[EventType.EOL_APPROACHING]))
    current = {("python", "3.13"): snapshot(eol="2026-01-31")}
    events = evaluate(config, current, {}, TODAY)
    assert len(events) == 1
    assert events[0].type is EventType.EOL_APPROACHING
    assert events[0].value == "30d"
    assert "30 day" in events[0].message


def test_approaching_outside_all_windows_is_quiet() -> None:
    config = config_with(subscription(events=[EventType.EOL_APPROACHING]))
    current = {("python", "3.13"): snapshot(eol="2026-06-01")}
    assert evaluate(config, current, {}, TODAY) == []


def test_approaching_skips_the_eol_day() -> None:
    config = config_with(subscription(events=[EventType.EOL_APPROACHING]))
    current = {("python", "3.13"): snapshot(eol="2026-01-01")}
    assert evaluate(config, current, {}, TODAY) == []


def test_eol_reached_fires_once_per_snapshot() -> None:
    config = config_with(subscription(events=[EventType.EOL_REACHED]))
    current = {("python", "3.13"): snapshot(eol="2026-01-01")}
    previous = {("python", "3.13"): snapshot(eol="2026-01-01", fetched_at=BEFORE_TODAY)}
    events = evaluate(config, current, previous, TODAY)
    assert len(events) == 1
    assert events[0].type is EventType.EOL_REACHED
    assert events[0].value == "reached"


def test_eol_reached_is_quiet_on_first_observation() -> None:
    config = config_with(subscription(events=[EventType.EOL_REACHED]))
    current = {("python", "3.13"): snapshot(eol="2025-12-01")}
    assert evaluate(config, current, {}, TODAY) == []


def test_eol_reached_uses_the_date_not_a_stale_flag() -> None:
    config = config_with(subscription(events=[EventType.EOL_REACHED]))
    current = {("python", "3.13"): snapshot(eol="2026-01-01", is_eol=False)}
    previous = {("python", "3.13"): snapshot(eol="2026-01-01", is_eol=False, fetched_at=BEFORE_TODAY)}
    events = evaluate(config, current, previous, TODAY)
    assert len(events) == 1
    assert events[0].type is EventType.EOL_REACHED


def test_disabled_subscriptions_are_ignored() -> None:
    config = config_with(subscription(events=[EventType.EOL_REACHED], enabled=False))
    current = {("python", "3.13"): snapshot(eol="2025-12-01")}
    assert evaluate(config, current, {}, TODAY) == []


def test_subscription_without_channels_is_ignored() -> None:
    config = config_with(subscription(events=[EventType.EOL_REACHED]), channels=())
    current = {("python", "3.13"): snapshot(eol="2025-12-01")}
    assert evaluate(config, current, {}, TODAY) == []


def test_date_change_is_reported_when_opted_in() -> None:
    config = config_with(subscription(events=[EventType.EOL_DATE_CHANGED]))
    current = {("python", "3.13"): snapshot(eol="2027-02-01")}
    previous = {("python", "3.13"): snapshot(eol="2027-01-01")}
    events = evaluate(config, current, previous, TODAY)
    assert len(events) == 1
    assert events[0].value == "2027-01-01->2027-02-01"


def test_unchanged_date_is_quiet() -> None:
    config = config_with(subscription(events=[EventType.EOL_DATE_CHANGED]))
    current = {("python", "3.13"): snapshot(eol="2027-01-01")}
    previous = {("python", "3.13"): snapshot(eol="2027-01-01")}
    assert evaluate(config, current, previous, TODAY) == []


def test_status_change_is_reported_when_opted_in() -> None:
    config = config_with(subscription(events=[EventType.EOL_STATUS_CHANGED]))
    current = {("python", "3.13"): snapshot(eol="2027-01-01")}
    previous = {("python", "3.13"): snapshot(eol=None, is_eol=False)}
    events = evaluate(config, current, previous, TODAY)
    assert len(events) == 1
    assert events[0].value.startswith("not-eol-flag->dated")


def test_status_change_is_quiet_on_first_observation() -> None:
    config = config_with(subscription(events=[EventType.EOL_STATUS_CHANGED]))
    current = {("python", "3.13"): snapshot(eol="2027-01-01")}
    assert evaluate(config, current, {}, TODAY) == []


def test_whole_product_does_not_replay_historical_eols() -> None:
    config = config_with(subscription(cycle=None, events=[EventType.EOL_REACHED]))
    current = {
        ("python", "2.7"): snapshot(cycle="2.7", eol="2020-01-01"),
        ("python", "3.12"): snapshot(cycle="3.12", eol="2025-12-01"),
        ("python", "3.13"): snapshot(cycle="3.13", eol="2026-01-01"),
    }
    previous = {
        ("python", "2.7"): snapshot(cycle="2.7", eol="2020-01-01"),
        ("python", "3.12"): snapshot(cycle="3.12", eol="2025-12-01"),
        ("python", "3.13"): snapshot(cycle="3.13", eol="2026-01-01", fetched_at=BEFORE_TODAY),
    }
    events = evaluate(config, current, previous, TODAY)
    assert [event.cycle for event in events] == ["3.13"]


def test_undated_eol_is_quiet_on_first_observation() -> None:
    config = config_with(subscription(events=[EventType.EOL_REACHED]))
    current = {("python", "3.13"): snapshot(eol=None, is_eol=True)}
    assert evaluate(config, current, {}, TODAY) == []


def test_undated_eol_fires_on_observed_transition() -> None:
    config = config_with(subscription(events=[EventType.EOL_REACHED]))
    current = {("python", "3.13"): snapshot(eol=None, is_eol=True)}
    previous = {("python", "3.13"): snapshot(eol=None, is_eol=False)}
    events = evaluate(config, current, previous, TODAY)
    assert len(events) == 1
    assert events[0].type is EventType.EOL_REACHED


def test_alerts_name_the_api_cycle_for_whole_product() -> None:
    config = config_with(subscription(cycle=None, name="Production Python", events=[EventType.EOL_APPROACHING]))
    current = {("python", "3.13"): snapshot(cycle="3.13", eol="2026-01-31")}
    events = evaluate(config, current, {}, TODAY)
    assert len(events) == 1
    assert events[0].subject == "EOL alert: python 3.13"
    assert events[0].message.startswith("python 3.13: ")


def test_whole_product_tracks_every_cycle() -> None:
    config = config_with(subscription(cycle=None, events=[EventType.EOL_REACHED]))
    current = {
        ("python", "3.12"): snapshot(cycle="3.12", eol="2026-01-01"),
        ("python", "3.13"): snapshot(cycle="3.13", eol="2026-01-01"),
    }
    previous = {
        ("python", "3.12"): snapshot(cycle="3.12", eol="2026-01-01", fetched_at=BEFORE_TODAY),
        ("python", "3.13"): snapshot(cycle="3.13", eol="2026-01-01", fetched_at=BEFORE_TODAY),
    }
    events = evaluate(config, current, previous, TODAY)
    assert len(events) == 2
    assert {event.cycle for event in events} == {"3.12", "3.13"}


def test_dedupe_keys_are_stable_and_unique() -> None:
    config = config_with(
        subscription(sub_id="a", events=[EventType.EOL_REACHED]),
        subscription(sub_id="b", events=[EventType.EOL_REACHED]),
    )
    current = {("python", "3.13"): snapshot(eol="2026-01-01")}
    previous = {("python", "3.13"): snapshot(eol="2026-01-01", fetched_at=BEFORE_TODAY)}
    events = evaluate(config, current, previous, TODAY)
    keys = [event.dedupe_key for event in events]
    assert len(keys) == 2
    assert len(set(keys)) == 2
    assert keys == [event.dedupe_key for event in evaluate(config, current, previous, TODAY)]
