from __future__ import annotations

import stat

import pytest

from eol_tako.config import (
    ChannelConfig,
    Config,
    ConfigConflict,
    ConfigError,
    ConfigNotFound,
    ConfigStore,
    Defaults,
    dump_config,
    expand_env,
    parse_config,
    resolved_channel_urls,
    with_channel,
    with_defaults,
    with_subscription,
    without_channel,
)
from support import config_with, subscription

YAML_TEXT = """
version: 1
defaults:
  lead_days: [90, 30]
  channels: [ops]
channels:
  ops:
    apprise: ${OPS_WEBHOOK}
subscriptions:
  - id: python-3-13
    product: python
    cycle: "3.13"
    events: [eol_approaching, eol_reached]
"""


def test_roundtrip_preserves_secret_tokens() -> None:
    config = parse_config(YAML_TEXT)
    dumped = dump_config(config)
    assert "${OPS_WEBHOOK}" in dumped
    assert "super-secret" not in dumped
    assert parse_config(dumped).get_subscription("python-3-13") is not None


def test_expand_env_uses_value_and_default() -> None:
    assert expand_env("${TOKEN}", {"TOKEN": "abc"}) == "abc"
    assert expand_env("${TOKEN:-fallback}", {}) == "fallback"


def test_expand_env_missing_raises() -> None:
    with pytest.raises(ConfigError):
        expand_env("${MISSING_TOKEN}", {})


def test_expand_env_prefers_process_env_over_the_secret_sidecar() -> None:
    assert expand_env("${TOKEN}", {"TOKEN": "env"}, {"TOKEN": "sidecar"}) == "env"
    assert expand_env("${TOKEN}", {}, {"TOKEN": "sidecar"}) == "sidecar"
    assert expand_env("${TOKEN:-fallback}", {}, {}) == "fallback"


def test_resolved_channel_urls_uses_the_secret_sidecar() -> None:
    config = config_with(subscription())

    resolved, errors = resolved_channel_urls(config, {}, {"OPS_URL": "https://example.test/hook"})

    assert resolved == {"ops": "https://example.test/hook"}
    assert errors == {}


def test_duplicate_ids_are_rejected() -> None:
    text = """
channels: {ops: {apprise: "json://localhost"}}
subscriptions:
  - {id: dup, product: python}
  - {id: dup, product: alpine}
"""
    with pytest.raises(ConfigError, match="duplicate subscription id"):
        parse_config(text)


def test_unknown_channel_is_rejected() -> None:
    text = """
channels: {ops: {apprise: "json://localhost"}}
subscriptions:
  - {id: python, product: python, channels: [missing]}
"""
    with pytest.raises(ConfigError, match="unknown channel"):
        parse_config(text)


def test_numeric_cycle_must_be_quoted() -> None:
    text = """
channels: {ops: {apprise: "json://localhost"}}
subscriptions:
  - {id: python, product: python, cycle: 3.10}
"""
    with pytest.raises(ConfigError, match="quoted string"):
        parse_config(text)


def test_store_roundtrip_and_permissions(tmp_path) -> None:
    store = ConfigStore(tmp_path / "subscriptions.yaml")
    store.ensure()
    assert store.path.exists()
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    loaded = store.write(parse_config(YAML_TEXT))
    assert store.load().config == loaded.config


def test_store_rejects_stale_digest(tmp_path) -> None:
    store = ConfigStore(tmp_path / "subscriptions.yaml")
    loaded = store.write(parse_config(YAML_TEXT))
    store.write(Config())
    with pytest.raises(ConfigConflict):
        store.update(lambda config: config, expected_digest=loaded.digest)


def test_without_channel_refuses_channel_in_use() -> None:
    config = config_with(subscription())
    with pytest.raises(ConfigError, match="still used"):
        without_channel(config, "ops")


def test_invalid_defaults_are_rejected() -> None:
    with pytest.raises(ConfigError, match="lead_days"):
        parse_config("defaults: {lead_days: []}")
    with pytest.raises(ConfigError, match="lead_days"):
        parse_config("defaults: {lead_days: [0]}")
    with pytest.raises(ConfigError, match="timezone"):
        parse_config("defaults: {timezone: Mars/Olympus}")
    with pytest.raises(ConfigError, match="run_hour"):
        parse_config("defaults: {run_hour: 24}")


def test_check_schedule_defaults_and_validation() -> None:
    defaults = Defaults()
    assert defaults.check_every_days == 1
    assert defaults.check_weekday is None

    parsed = parse_config("defaults: {check_every_days: 7, check_weekday: 0}")
    assert parsed.defaults.check_every_days == 7
    assert parsed.defaults.check_weekday == 0

    with pytest.raises(ConfigError, match="check_every_days"):
        parse_config("defaults: {check_every_days: 0}")
    with pytest.raises(ConfigError, match="check_every_days"):
        parse_config("defaults: {check_every_days: 31}")
    with pytest.raises(ConfigError, match="check_weekday"):
        parse_config("defaults: {check_weekday: 7}")

    assert "check_weekday" not in dump_config(Config())


def test_with_defaults_keeps_channels_and_subscriptions() -> None:
    config = config_with(subscription(), channels=("ops",))
    defaults = Defaults(
        channels=["ops"],
        timezone="Europe/Rome",
        check_every_days=7,
        check_weekday=0,
    )

    updated = with_defaults(config, defaults)

    assert updated.version == config.version
    assert updated.channels == config.channels
    assert updated.subscriptions == config.subscriptions
    assert updated.defaults.timezone == "Europe/Rome"
    assert updated.defaults.channels == ["ops"]
    assert updated.defaults.check_every_days == 7
    assert updated.defaults.check_weekday == 0


def test_invalid_subscription_fields_are_rejected() -> None:
    with pytest.raises(ConfigError, match="lowercase"):
        parse_config("subscriptions: [{id: Upper, product: python}]")
    with pytest.raises(ConfigError, match="cycle must not be empty"):
        parse_config('subscriptions: [{id: p, product: python, cycle: "  "}]')


def test_empty_channel_url_is_rejected() -> None:
    with pytest.raises(ConfigError, match="apprise URL must not be empty"):
        parse_config('channels: {ops: {apprise: "  "}}')


def test_yaml_must_be_a_mapping() -> None:
    with pytest.raises(ConfigError, match="mapping"):
        parse_config("- just\n- a list\n")


def test_disabled_channel_urls_are_not_resolved() -> None:
    config = Config(
        defaults=Defaults(channels=["on", "off"]),
        channels={
            "on": ChannelConfig(apprise="${ON_URL}"),
            "off": ChannelConfig(apprise="${OFF_URL}", enabled=False),
        },
    )

    resolved, errors = resolved_channel_urls(config, {"ON_URL": "on-url"})

    assert resolved == {"on": "on-url"}
    assert errors == {}


def test_store_load_of_a_missing_file_raises(tmp_path) -> None:
    with pytest.raises(ConfigNotFound):
        ConfigStore(tmp_path / "missing.yaml").load()


def test_store_update_creates_a_missing_file(tmp_path) -> None:
    store = ConfigStore(tmp_path / "missing.yaml")

    loaded = store.update(lambda config: config)

    assert loaded.config.subscriptions == []
    assert (tmp_path / "missing.yaml").exists()


def test_store_update_wraps_mutator_errors(tmp_path) -> None:
    store = ConfigStore(tmp_path / "subscriptions.yaml")
    store.ensure()

    def boom(config: Config) -> Config:
        raise ValueError("nope")

    with pytest.raises(ConfigError, match="nope"):
        store.update(boom)


def test_store_update_on_a_missing_file_with_a_digest_conflicts(tmp_path) -> None:
    with pytest.raises(ConfigConflict):
        ConfigStore(tmp_path / "missing.yaml").update(lambda config: config, expected_digest="stale")


def test_with_channel_adds_and_without_channel_removes() -> None:
    config = config_with(subscription(), channels=())

    updated = with_channel(config, "ops", ChannelConfig(apprise="${OPS_URL}"))
    assert "ops" in updated.channels

    assert without_channel(updated, "ops").channels == {}


def test_with_subscription_keeps_order_and_appends_new_ids() -> None:
    config = config_with(
        subscription("b", product="alpine"),
        subscription("a", product="python"),
    )

    updated = with_subscription(config, subscription("b", product="alpine", name="Renamed"))
    assert [sub.id for sub in updated.subscriptions] == ["b", "a"]

    added = with_subscription(updated, subscription("c", product="go"))
    assert [sub.id for sub in added.subscriptions] == ["b", "a", "c"]
