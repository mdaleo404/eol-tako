"""Notification delivery through Apprise."""

from __future__ import annotations

import logging
import threading
from typing import Protocol

import apprise

LOGGER = logging.getLogger(__name__)


class Notifier(Protocol):
    def send(self, *, channel: str, url: str, title: str, body: str) -> None: ...


class AppriseNotifier:
    """Thin wrapper that caches one Apprise client per resolved URL."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._clients: dict[str, apprise.Apprise] = {}

    def send(self, *, channel: str, url: str, title: str, body: str) -> None:
        client = self._client_for(url)
        if not client.notify(body=body, title=title):
            raise RuntimeError(f"Apprise could not deliver through {channel!r}")

    def _client_for(self, url: str) -> apprise.Apprise:
        with self._lock:
            client = self._clients.get(url)
            if client is None:
                client = apprise.Apprise()
                if not client.add(url):
                    raise ValueError("Apprise rejected the configured URL")
                self._clients[url] = client
            return client


def redact(text: str, secrets: dict[str, str]) -> str:
    """Replace resolved secrets with a safe placeholder and bound the length."""

    for secret, name in secrets.items():
        if secret:
            text = text.replace(secret, f"<{name}>")
    return text[:2000]
