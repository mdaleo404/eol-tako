"""The subscriptions file: models, validation, and safe read/write access.

The YAML file is the single source of truth for configuration. The GUI and the
API write to it through :class:`ConfigStore`, which serializes writers with a
file lock, validates every change, and replaces the file atomically.

Secret handling: values may contain ``${ENV_VAR}`` or ``${ENV_VAR:-default}``
references. Those tokens are stored verbatim and only expanded at delivery
time, so the file can be committed to git without leaking credentials.
"""

from __future__ import annotations

import fcntl
import hashlib
import os
import re
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .atomic import atomic_write_text

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
ENV_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


class ConfigError(Exception):
    """The subscriptions file cannot be parsed or validated."""


class ConfigConflict(ConfigError):
    """The file changed on disk since the caller loaded it."""


class ConfigNotFound(ConfigError):
    """The subscriptions file does not exist."""


class EventType(StrEnum):
    EOL_APPROACHING = "eol_approaching"
    EOL_REACHED = "eol_reached"
    EOL_DATE_CHANGED = "eol_date_changed"
    EOL_STATUS_CHANGED = "eol_status_changed"


DEFAULT_LEAD_DAYS = [90, 30, 7]
DEFAULT_EVENTS = [EventType.EOL_APPROACHING, EventType.EOL_REACHED]


def _sorted_lead_days(value: list[int]) -> list[int]:
    if not value:
        raise ValueError("lead_days must contain at least one value")
    if any(day <= 0 for day in value):
        raise ValueError("lead_days must be positive")
    return sorted(set(value), reverse=True)


class ChannelConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    apprise: str
    enabled: bool = True
    description: str | None = None

    @field_validator("apprise")
    @classmethod
    def _apprise_not_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("apprise URL must not be empty")
        return value


class Defaults(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lead_days: list[int] = Field(default_factory=lambda: list(DEFAULT_LEAD_DAYS))
    channels: list[str] = Field(default_factory=list)
    timezone: str = "UTC"
    run_hour: int = 9
    check_every_days: int = 1
    check_weekday: int | None = None

    @field_validator("lead_days")
    @classmethod
    def _valid_lead_days(cls, value: list[int]) -> list[int]:
        return _sorted_lead_days(value)

    @field_validator("channels")
    @classmethod
    def _dedupe_channels(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))

    @field_validator("timezone")
    @classmethod
    def _valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"unknown timezone: {value}") from exc
        return value

    @field_validator("run_hour")
    @classmethod
    def _valid_hour(cls, value: int) -> int:
        if not 0 <= value <= 23:
            raise ValueError("run_hour must be between 0 and 23")
        return value

    @field_validator("check_every_days")
    @classmethod
    def _valid_check_interval(cls, value: int) -> int:
        if not 1 <= value <= 30:
            raise ValueError("check_every_days must be between 1 and 30")
        return value

    @field_validator("check_weekday")
    @classmethod
    def _valid_check_weekday(cls, value: int | None) -> int | None:
        if value is not None and not 0 <= value <= 6:
            raise ValueError("check_weekday must be between 0 (Monday) and 6 (Sunday)")
        return value


class Subscription(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    product: str
    cycle: str | None = None
    name: str | None = None
    events: list[EventType] = Field(default_factory=lambda: list(DEFAULT_EVENTS))
    lead_days: list[int] | None = None
    channels: list[str] | None = None
    enabled: bool = True
    labels: list[str] = Field(default_factory=list)

    @field_validator("id", "product", "cycle", mode="before")
    @classmethod
    def _must_be_string(cls, value: object) -> object:
        if value is not None and not isinstance(value, str):
            raise ValueError('must be a quoted string; quote numeric-looking values such as "3.10"')
        return value

    @field_validator("id", "product")
    @classmethod
    def _slug(cls, value: str) -> str:
        if not SLUG_RE.match(value):
            raise ValueError("must be lowercase letters, digits, '.', '_' or '-'")
        return value

    @field_validator("cycle")
    @classmethod
    def _cycle(cls, value: str | None) -> str | None:
        if value is not None:
            value = value.strip()
            if not value:
                raise ValueError("cycle must not be empty; omit it to track the whole product")
        return value

    @field_validator("events")
    @classmethod
    def _dedupe_events(cls, value: list[EventType]) -> list[EventType]:
        return list(dict.fromkeys(value))

    @field_validator("lead_days")
    @classmethod
    def _valid_lead_days(cls, value: list[int] | None) -> list[int] | None:
        if value is None:
            return None
        return _sorted_lead_days(value)

    @field_validator("channels", "labels")
    @classmethod
    def _dedupe_strings(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return list(dict.fromkeys(value))

    @property
    def display_name(self) -> str:
        if self.name:
            return self.name
        if self.cycle:
            return f"{self.product} {self.cycle}"
        return self.product


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = 1
    defaults: Defaults = Field(default_factory=Defaults)
    channels: dict[str, ChannelConfig] = Field(default_factory=dict)
    subscriptions: list[Subscription] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_references(self) -> Config:
        for channel in self.defaults.channels:
            if channel not in self.channels:
                raise ValueError(f"defaults reference unknown channel {channel!r}")
        seen: set[str] = set()
        for sub in self.subscriptions:
            if sub.id in seen:
                raise ValueError(f"duplicate subscription id: {sub.id!r}")
            seen.add(sub.id)
            for channel in self.channels_for(sub):
                if channel not in self.channels:
                    raise ValueError(f"subscription {sub.id!r} references unknown channel {channel!r}")
        return self

    def channels_for(self, sub: Subscription) -> list[str]:
        if sub.channels is not None:
            return list(sub.channels)
        return list(self.defaults.channels)

    def lead_days_for(self, sub: Subscription) -> list[int]:
        if sub.lead_days is not None:
            return list(sub.lead_days)
        return list(self.defaults.lead_days)

    def get_subscription(self, sub_id: str) -> Subscription | None:
        return next((sub for sub in self.subscriptions if sub.id == sub_id), None)


@dataclass(frozen=True)
class LoadedConfig:
    config: Config
    raw: str
    digest: str


def parse_config(text: str) -> Config:
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError("subscriptions file must contain a mapping at the top level")
    try:
        return Config.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(str(exc)) from exc


def dump_config(config: Config) -> str:
    data = config.model_dump(mode="json", exclude_none=True)
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, default_flow_style=False)


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def env_names(value: str) -> set[str]:
    """Return the variable names referenced by ``${NAME}`` tokens in ``value``."""

    return {match.group(1) for match in ENV_RE.finditer(value)}


def expand_env(
    value: str,
    env: Mapping[str, str] | None = None,
    secrets: Mapping[str, str] | None = None,
) -> str:
    source = os.environ if env is None else env

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        default = match.group(2)
        if name in source:
            return source[name]
        if secrets is not None and name in secrets:
            return secrets[name]
        if default is not None:
            return default
        raise ConfigError(f"environment variable {name!r} is not set (referenced by {value!r})")

    return ENV_RE.sub(replace, value)


def resolved_channel_urls(
    config: Config,
    env: Mapping[str, str] | None = None,
    secrets: Mapping[str, str] | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    """Return ``(resolved, errors)`` keyed by channel name.

    Resolved URLs are never written back to the file and never returned to the
    browser.
    """

    resolved: dict[str, str] = {}
    errors: dict[str, str] = {}
    for name, channel in config.channels.items():
        if not channel.enabled:
            continue
        try:
            resolved[name] = expand_env(channel.apprise, env, secrets)
        except ConfigError as exc:
            errors[name] = str(exc)
    return resolved, errors


def _atomic_write(path: Path, text: str) -> None:
    atomic_write_text(path, text, backup=True)


class ConfigStore:
    """Reads and writes the subscriptions file safely."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock_path = path.with_name(path.name + ".lock")

    @contextmanager
    def _lock(self, exclusive: bool) -> Iterator[None]:
        self._lock_path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(self._lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
            yield
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)

    def exists(self) -> bool:
        return self.path.exists()

    def load(self) -> LoadedConfig:
        with self._lock(exclusive=False):
            try:
                raw = self.path.read_text(encoding="utf-8")
            except FileNotFoundError as exc:
                raise ConfigNotFound(f"{self.path} does not exist") from exc
        return LoadedConfig(config=parse_config(raw), raw=raw, digest=digest(raw))

    def ensure(self, default: Config | None = None) -> LoadedConfig:
        if not self.exists():
            return self.write(default or Config())
        return self.load()

    def write(self, config: Config, *, expected_digest: str | None = None) -> LoadedConfig:
        text = dump_config(config)
        with self._lock(exclusive=True):
            self._check_expected(expected_digest)
            _atomic_write(self.path, text)
        return LoadedConfig(config=config, raw=text, digest=digest(text))

    def update(
        self,
        mutator: Callable[[Config], Config],
        *,
        expected_digest: str | None = None,
    ) -> LoadedConfig:
        with self._lock(exclusive=True):
            self._check_expected(expected_digest)
            try:
                raw = self.path.read_text(encoding="utf-8")
            except FileNotFoundError:
                raw = ""
            current = parse_config(raw)
            try:
                updated = mutator(current)
            except ValueError as exc:
                raise ConfigError(str(exc)) from exc
            text = dump_config(updated)
            _atomic_write(self.path, text)
        return LoadedConfig(config=updated, raw=text, digest=digest(text))

    def _check_expected(self, expected_digest: str | None) -> None:
        if expected_digest is None:
            return
        try:
            current_text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            current_text = ""
        if digest(current_text) != expected_digest:
            raise ConfigConflict("subscriptions file changed on disk; reload the page and try again")


def with_subscription(config: Config, sub: Subscription) -> Config:
    data = config.model_dump(mode="python")
    subscriptions = data["subscriptions"]
    for index, item in enumerate(subscriptions):
        if item["id"] == sub.id:
            subscriptions[index] = sub.model_dump(mode="python")
            break
    else:
        subscriptions.append(sub.model_dump(mode="python"))
    return Config.model_validate(data)


def without_subscription(config: Config, sub_id: str) -> Config:
    data = config.model_dump(mode="python")
    data["subscriptions"] = [item for item in data["subscriptions"] if item["id"] != sub_id]
    return Config.model_validate(data)


def with_channel(config: Config, name: str, channel: ChannelConfig) -> Config:
    data = config.model_dump(mode="python")
    data["channels"] = {**data["channels"], name: channel.model_dump(mode="python")}
    return Config.model_validate(data)


def with_defaults(config: Config, defaults: Defaults) -> Config:
    data = config.model_dump(mode="python")
    data["defaults"] = defaults.model_dump(mode="python")
    return Config.model_validate(data)


def without_channel(config: Config, name: str) -> Config:
    in_use = [sub.id for sub in config.subscriptions if name in config.channels_for(sub)]
    if in_use:
        raise ConfigError(f"channel {name!r} is still used by: {', '.join(sorted(in_use))}")
    data = config.model_dump(mode="python")
    data["channels"].pop(name, None)
    return Config.model_validate(data)
