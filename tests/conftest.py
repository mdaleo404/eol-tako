from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from eol_tako.settings import Settings
from eol_tako.web import create_app
from support import FakeClient, FakeNotifier


@pytest.fixture
def app_client(tmp_path, monkeypatch) -> Iterator[tuple[TestClient, FakeNotifier, Settings, FakeClient]]:
    monkeypatch.setenv("OPS_URL", "https://example.test/hook/SECRET")
    settings = Settings(
        config_path=tmp_path / "subscriptions.yaml",
        database_url="sqlite://",
        trust_proxy_auth=False,
        enable_scheduler=False,
    )
    fake_client = FakeClient()
    notifier = FakeNotifier()
    app = create_app(
        settings,
        eol_client=fake_client,
        notifier=notifier,
        start_scheduler=False,
    )
    with TestClient(app) as test_client:
        yield test_client, notifier, settings, fake_client
