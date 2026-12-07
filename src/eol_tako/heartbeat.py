"""Outbound heartbeat ping for an external dead-man's-switch monitor."""

from __future__ import annotations

import logging
from typing import Protocol

import httpx

LOGGER = logging.getLogger(__name__)
PING_TIMEOUT_SECONDS = 5.0


class Heartbeat(Protocol):
    """Sends one liveness ping and reports whether the monitor accepted it."""

    def ping(self) -> bool: ...


class HttpHeartbeat:
    """Ping a monitor URL.

    The URL grants the ability to silence the monitor, so it is treated as a
    secret: it is never logged and is sent only in the request itself.
    """

    def __init__(self, url: str, *, timeout: float = PING_TIMEOUT_SECONDS) -> None:
        self._url = url
        self._timeout = timeout

    def ping(self) -> bool:
        try:
            response = httpx.get(self._url, timeout=self._timeout)
        except httpx.HTTPError as exc:
            LOGGER.warning("heartbeat ping failed: %s", type(exc).__name__)
            return False
        if response.is_success:
            return True
        LOGGER.warning("heartbeat ping rejected: HTTP %s", response.status_code)
        return False
