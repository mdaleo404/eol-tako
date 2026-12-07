from __future__ import annotations

import logging

import httpx

from eol_tako import heartbeat

URL = "https://monitor.example.test/ping/SECRET"


def _stub(monkeypatch, *, status: int | None = None, error: Exception | None = None) -> list[tuple[str, float]]:
    calls: list[tuple[str, float]] = []

    def fake_get(url: str, timeout: float) -> httpx.Response:
        calls.append((url, timeout))
        if error is not None:
            raise error
        assert status is not None
        return httpx.Response(status)

    monkeypatch.setattr(heartbeat.httpx, "get", fake_get)
    return calls


def test_ping_succeeds_on_a_2xx_response(monkeypatch) -> None:
    calls = _stub(monkeypatch, status=204)

    assert heartbeat.HttpHeartbeat(URL).ping() is True

    assert calls == [(URL, heartbeat.PING_TIMEOUT_SECONDS)]


def test_ping_fails_on_an_error_response_without_logging_the_url(monkeypatch, caplog) -> None:
    _stub(monkeypatch, status=503)

    with caplog.at_level(logging.WARNING):
        assert heartbeat.HttpHeartbeat(URL).ping() is False

    assert "HTTP 503" in caplog.text
    assert "SECRET" not in caplog.text


def test_ping_fails_on_a_transport_error_without_logging_the_url(monkeypatch, caplog) -> None:
    _stub(monkeypatch, error=httpx.ConnectError(f"could not reach {URL}"))

    with caplog.at_level(logging.WARNING):
        assert heartbeat.HttpHeartbeat(URL).ping() is False

    assert "ConnectError" in caplog.text
    assert "SECRET" not in caplog.text
