"""The channel secrets sidecar.

Secret values referenced from ``subscriptions.yaml`` as ``${NAME}`` may live in
this file instead of the process environment. The file is written by the GUI,
mode 0600, and never read by an API response.
"""

from __future__ import annotations

import fcntl
import os
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

from .atomic import atomic_write_text

ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class SecretError(Exception):
    """The secrets sidecar cannot be parsed or written."""


class SecretStore:
    """Reads and writes the sidecar ``NAME=value`` file."""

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

    def load(self) -> dict[str, str]:
        with self._lock(exclusive=False):
            return self._read()

    def update(self, mutator: Callable[[dict[str, str]], Mapping[str, str]]) -> dict[str, str]:
        with self._lock(exclusive=True):
            current = self._read()
            updated = dict(mutator(dict(current)))
            self._validate(updated)
            self._write(updated)
            return updated

    def set(self, values: Mapping[str, str]) -> dict[str, str]:
        return self.update(lambda current: {**current, **values})

    def delete(self, names: Iterable[str]) -> dict[str, str]:
        removed = set(names)
        return self.update(lambda current: {name: value for name, value in current.items() if name not in removed})

    def _read(self) -> dict[str, str]:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}

        values: dict[str, str] = {}
        for line_number, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            name, separator, value = stripped.partition("=")
            name = name.strip()
            if not separator or not ENV_NAME_RE.match(name):
                raise SecretError(f"{self.path}:{line_number}: expected NAME=value")
            values[name] = value.strip()
        return values

    def _validate(self, values: Mapping[str, str]) -> None:
        for name, value in values.items():
            if not ENV_NAME_RE.match(name):
                raise SecretError(f"invalid secret name {name!r}")
            if "\n" in value or "\r" in value:
                raise SecretError(f"secret {name!r} must not contain a newline")

    def _write(self, values: Mapping[str, str]) -> None:
        lines = [f"{name}={value}" for name, value in values.items()]
        atomic_write_text(self.path, "\n".join(lines) + ("\n" if lines else ""))
