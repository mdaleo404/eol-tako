from __future__ import annotations

import logging
import re
from datetime import UTC, date, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select

from eol_tako.config import (
    ChannelConfig,
    Config,
    ConfigStore,
    Defaults,
    Subscription,
)
from eol_tako.models import CycleState, Delivery, Event, Meta, utcnow
from eol_tako.secrets import SecretStore
from eol_tako.settings import Settings
from eol_tako.web import create_app
from eol_tako.webapp.recipes import secret_name
from support import FakeClient, FakeNotifier, snapshot


def _csrf(client: TestClient) -> str:
    client.get("/")
    token = client.cookies.get("eol_tako_csrf")
    assert token
    return token


def _digest(client: TestClient) -> str:
    return client.get("/api/subscriptions").json()["config_digest"]


def test_dashboard_renders(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    response = client.get("/")
    assert response.status_code == 200
    assert "Subscriptions" in response.text


def test_all_pages_render(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    for path in ("/", "/subscriptions/new", "/channels", "/history", "/settings"):
        response = client.get(path)
        assert response.status_code == 200, path


def test_export_subscriptions_downloads_the_config(app_client) -> None:
    client, _notifier, settings, _fake = app_client
    ConfigStore(settings.config_path).write(
        Config(
            channels={"ops": ChannelConfig(apprise="${OPS_URL}")},
            subscriptions=[Subscription(id="python-3-13", product="python", cycle="3.13")],
        )
    )

    response = client.get("/export/subscriptions.yaml")

    assert response.status_code == 200
    assert response.headers["content-disposition"] == 'attachment; filename="subscriptions.yaml"'
    assert "product: python" in response.text
    assert "${OPS_URL}" in response.text
    assert "https://example.test/hook/SECRET" not in response.text


def test_create_subscription_writes_the_file(app_client) -> None:
    client, _notifier, settings, _fake = app_client
    token = _csrf(client)
    digest = _digest(client)
    response = client.post(
        "/subscriptions",
        data={
            "csrf_token": token,
            "config_digest": digest,
            "sub_id": "python-3-13",
            "product": "python",
            "cycle": "3.13",
            "name": "Python 3.13",
            "events": ["eol_reached"],
            "lead_days": "",
            "channels": [],
            "enabled": "true",
            "labels": "backend, infra",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200

    config = ConfigStore(settings.config_path).load().config
    sub = config.get_subscription("python-3-13")
    assert sub is not None
    assert sub.events[0].value == "eol_reached"
    assert sub.labels == ["backend", "infra"]
    assert client.get("/subscriptions/python-3-13/edit").status_code == 200


def test_csrf_token_is_required(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    client.get("/")
    response = client.post(
        "/subscriptions",
        data={"product": "python", "events": ["eol_reached"]},
    )
    assert response.status_code == 403


def test_unknown_product_is_rejected(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    token = _csrf(client)
    digest = _digest(client)
    response = client.post(
        "/subscriptions",
        data={
            "csrf_token": token,
            "config_digest": digest,
            "product": "not-a-product",
            "events": ["eol_reached"],
        },
    )
    assert response.status_code == 400
    assert "unknown product" in response.text


def test_update_unknown_subscription_returns_404(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    token = _csrf(client)
    response = client.post(
        "/subscriptions/missing",
        data={
            "csrf_token": token,
            "product": "python",
            "cycle": "3.13",
            "events": ["eol_reached"],
            "enabled": "true",
        },
    )
    assert response.status_code == 404


def test_stale_digest_returns_conflict(app_client) -> None:
    client, _notifier, settings, _fake = app_client
    token = _csrf(client)
    digest = _digest(client)
    ConfigStore(settings.config_path).write(Config(channels={"ops": ChannelConfig(apprise="json://localhost")}))
    response = client.post(
        "/subscriptions",
        data={
            "csrf_token": token,
            "config_digest": digest,
            "product": "python",
            "events": ["eol_reached"],
        },
    )
    assert response.status_code == 409
    assert "changed on disk" in response.text


def test_settings_renders_the_current_schedule(app_client) -> None:
    client, _notifier, settings, _fake = app_client
    ConfigStore(settings.config_path).write(
        Config(
            defaults=Defaults(
                timezone="Europe/Rome",
                run_hour=7,
                check_every_days=7,
                check_weekday=0,
                lead_days=[120, 30],
            )
        )
    )

    response = client.get("/settings")

    assert response.status_code == 200
    assert "checked every Monday" in response.text
    assert '<option value="0" selected>Monday</option>' in response.text
    assert 'value="Europe/Rome"' in response.text
    assert 'value="120, 30"' in response.text


def test_settings_save_writes_defaults_and_keeps_channels(app_client) -> None:
    client, _notifier, settings, _fake = app_client
    ConfigStore(settings.config_path).write(
        Config(
            defaults=Defaults(channels=["ops"], lead_days=[90]),
            channels={"ops": ChannelConfig(apprise="${OPS_URL}")},
        )
    )
    token = _csrf(client)
    digest = _digest(client)

    response = client.post(
        "/settings",
        data={
            "csrf_token": token,
            "config_digest": digest,
            "timezone": "Europe/Rome",
            "run_hour": "8",
            "check_every_days": "7",
            "check_weekday": "0",
            "lead_days": "120, 30, 7",
        },
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert "Settings saved" in response.text
    loaded = ConfigStore(settings.config_path).load()
    assert loaded.config.defaults.timezone == "Europe/Rome"
    assert loaded.config.defaults.run_hour == 8
    assert loaded.config.defaults.check_every_days == 7
    assert loaded.config.defaults.check_weekday == 0
    assert loaded.config.defaults.lead_days == [120, 30, 7]
    assert loaded.config.defaults.channels == ["ops"]
    assert loaded.config.channels["ops"].apprise == "${OPS_URL}"


def test_settings_rejects_invalid_values(app_client) -> None:
    client, _notifier, settings, _fake = app_client
    token = _csrf(client)
    digest = _digest(client)
    base = {
        "csrf_token": token,
        "config_digest": digest,
        "timezone": "Europe/Rome",
        "run_hour": "8",
        "check_every_days": "7",
        "check_weekday": "0",
        "lead_days": "90, 30",
    }

    bad_timezone = client.post("/settings", data={**base, "timezone": "Mars/Olympus"})
    assert bad_timezone.status_code == 400
    assert "unknown timezone" in bad_timezone.text

    bad_lead_days = client.post("/settings", data={**base, "lead_days": ""})
    assert bad_lead_days.status_code == 400
    assert "lead days" in bad_lead_days.text

    bad_weekday = client.post("/settings", data={**base, "check_weekday": "9"})
    assert bad_weekday.status_code == 400
    assert "check_weekday" in bad_weekday.text

    loaded = ConfigStore(settings.config_path).load()
    assert loaded.config.defaults.timezone == "UTC"


def test_settings_stale_digest_returns_conflict(app_client) -> None:
    client, _notifier, settings, _fake = app_client
    token = _csrf(client)
    digest = _digest(client)
    ConfigStore(settings.config_path).write(Config(defaults=Defaults(timezone="Europe/Rome")))

    response = client.post(
        "/settings",
        data={
            "csrf_token": token,
            "config_digest": digest,
            "timezone": "Europe/Berlin",
            "run_hour": "8",
            "check_every_days": "1",
            "check_weekday": "",
            "lead_days": "90, 30",
        },
    )

    assert response.status_code == 409
    assert "changed on disk" in response.text


def test_dashboard_copy_follows_the_check_schedule(app_client) -> None:
    client, _notifier, settings, _fake = app_client

    ConfigStore(settings.config_path).write(Config(defaults=Defaults(check_every_days=3)))
    assert "checked every 3 days" in client.get("/").text

    ConfigStore(settings.config_path).write(Config(defaults=Defaults(check_every_days=7, check_weekday=0)))
    assert "checked every Monday" in client.get("/").text


def test_ready_respects_the_check_interval(app_client) -> None:
    client, _notifier, settings, _fake = app_client
    client.app.state.scheduler_enabled = True
    ConfigStore(settings.config_path).write(Config(defaults=Defaults(check_every_days=7)))

    recent = datetime.now(UTC) - timedelta(days=5)
    with client.app.state.session_factory() as session:
        session.merge(Meta(key="last_run_at", value=recent.isoformat()))
        session.commit()
    assert client.get("/ready").json()["stale"] is False

    old = datetime.now(UTC) - timedelta(days=20)
    with client.app.state.session_factory() as session:
        session.merge(Meta(key="last_run_at", value=old.isoformat()))
        session.commit()
    response = client.get("/ready")
    assert response.status_code == 503
    assert response.json()["stale"] is True


def test_channel_recipe_writes_a_template_and_the_secret_sidecar(app_client) -> None:
    client, _notifier, settings, _fake = app_client
    token = _csrf(client)
    digest = _digest(client)
    response = client.post(
        "/channels",
        data={
            "csrf_token": token,
            "config_digest": digest,
            "name": "ops-slack",
            "channel_type": "slack",
            "slack_webhook": "https://hooks.slack.com/services/T111/B222/X333",
            "enabled": "true",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200

    channel = ConfigStore(settings.config_path).load().config.channels["ops-slack"]
    t1 = secret_name("ops-slack", "t1")
    t2 = secret_name("ops-slack", "t2")
    t3 = secret_name("ops-slack", "t3")
    assert channel.apprise == f"slack://${{{t1}}}/${{{t2}}}/${{{t3}}}"
    assert SecretStore(settings.resolved_secrets_path).load() == {
        t1: "T111",
        t2: "B222",
        t3: "X333",
    }

    page = client.get("/channels").text
    assert "Slack" in page
    assert "T111" not in page
    assert "B222" not in page


def test_channel_draft_test_does_not_persist(app_client) -> None:
    client, notifier, settings, _fake = app_client
    token = _csrf(client)
    response = client.post(
        "/channels/test",
        data={
            "csrf_token": token,
            "name": "ops",
            "channel_type": "custom",
            "custom_apprise": "${OPS_URL}",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "Test sent" in response.text
    assert notifier.sent[0]["url"] == "https://example.test/hook/SECRET"
    assert ConfigStore(settings.config_path).load().config.channels == {}
    assert not SecretStore(settings.resolved_secrets_path).exists() or (
        SecretStore(settings.resolved_secrets_path).load() == {}
    )


def test_editing_a_slack_channel_keeps_the_webhook_when_blank(app_client) -> None:
    client, _notifier, settings, _fake = app_client
    t1 = secret_name("ops", "t1")
    t2 = secret_name("ops", "t2")
    t3 = secret_name("ops", "t3")
    SecretStore(settings.resolved_secrets_path).set({t1: "aaa111", t2: "bbb222", t3: "ccc333"})
    ConfigStore(settings.config_path).write(
        Config(
            channels={
                "ops": ChannelConfig(
                    apprise=f"slack://${{{t1}}}/${{{t2}}}/${{{t3}}}",
                    description="old",
                )
            }
        )
    )

    page = client.get("/channels?edit=ops").text
    assert "Leave blank to keep the current value" in page
    assert "aaa111" not in page

    token = _csrf(client)
    digest = _digest(client)
    response = client.post(
        "/channels",
        data={
            "csrf_token": token,
            "config_digest": digest,
            "editing": "ops",
            "name": "ops",
            "channel_type": "slack",
            "slack_webhook": "",
            "description": "new",
            "enabled": "true",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200

    config = ConfigStore(settings.config_path).load().config
    assert config.channels["ops"].apprise == f"slack://${{{t1}}}/${{{t2}}}/${{{t3}}}"
    assert config.channels["ops"].description == "new"
    assert SecretStore(settings.resolved_secrets_path).load() == {
        t1: "aaa111",
        t2: "bbb222",
        t3: "ccc333",
    }


def test_delete_channel_removes_only_unreferenced_secrets(app_client) -> None:
    client, _notifier, settings, _fake = app_client
    SecretStore(settings.resolved_secrets_path).set({"ONLY_ONE": "1", "SHARED": "2"})
    ConfigStore(settings.config_path).write(
        Config(
            channels={
                "one": ChannelConfig(apprise="${ONLY_ONE}"),
                "two": ChannelConfig(apprise="${SHARED}"),
            }
        )
    )
    token = _csrf(client)
    digest = _digest(client)

    client.post(
        "/channels/one/delete",
        data={"csrf_token": token, "config_digest": digest},
        follow_redirects=True,
    )

    assert SecretStore(settings.resolved_secrets_path).load() == {"SHARED": "2"}


def test_channel_recipe_rejects_a_non_webhook_url(app_client) -> None:
    client, _notifier, settings, _fake = app_client
    token = _csrf(client)
    digest = _digest(client)
    response = client.post(
        "/channels",
        data={
            "csrf_token": token,
            "config_digest": digest,
            "name": "ops",
            "channel_type": "slack",
            "slack_webhook": "https://example.com/not-a-webhook",
            "enabled": "true",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "hooks.slack.com" in response.text
    assert ConfigStore(settings.config_path).load().config.channels == {}


def test_dashboard_renders_the_lifecycle_ruler(app_client) -> None:
    client, _notifier, settings, _fake = app_client
    ConfigStore(settings.config_path).write(
        Config(subscriptions=[Subscription(id="python-3-13", product="python", cycle="3.13")])
    )
    with client.app.state.session_factory() as session:
        session.add(
            CycleState(
                product="python",
                cycle="3.13",
                release_date=date(2023, 10, 2),
                support_date=date(2025, 10, 31),
                eol_date=date(2027, 10, 31),
                latest="3.13.5",
                is_eol=False,
            )
        )
        session.commit()

    page = client.get("/").text
    assert '<svg class="ruler"' in page
    assert "Released 2023-10-02" in page
    assert "support until 2025-10-31" in page
    assert "EOL 2027-10-31" in page


def test_new_subscription_renders_lifecycle_without_a_manual_run(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    token = _csrf(client)
    digest = _digest(client)
    response = client.post(
        "/subscriptions",
        data={
            "csrf_token": token,
            "config_digest": digest,
            "sub_id": "python-3-13",
            "product": "python",
            "cycle": "3.13",
            "name": "Python 3.13",
            "events": ["eol_reached"],
            "lead_days": "",
            "channels": [],
            "enabled": "true",
            "labels": "",
        },
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert "No EOL date" not in response.text
    assert "3.13.5" in response.text
    assert "EOL" in response.text


def test_dashboard_shows_a_clear_state_without_eol_data(app_client) -> None:
    client, _notifier, settings, _fake = app_client
    ConfigStore(settings.config_path).write(
        Config(subscriptions=[Subscription(id="ubuntu-24-04", product="ubuntu", cycle="24.04")])
    )

    page = client.get("/").text

    assert "No EOL date" in page
    assert "Not fetched yet" in page
    assert "EOL unknown" not in page


def test_subscription_form_has_the_fuzzy_picker_and_cycle_hook(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    page = client.get("/subscriptions/new").text
    assert "data-combobox" in page
    assert 'id="cycle-select"' in page
    assert 'label="Python"' in page
    assert "/static/app.js" in page


def test_channel_creation_and_test(app_client) -> None:
    client, notifier, _settings, _fake = app_client
    token = _csrf(client)
    digest = _digest(client)
    response = client.post(
        "/channels",
        data={
            "csrf_token": token,
            "config_digest": digest,
            "name": "ops",
            "channel_type": "custom",
            "custom_apprise": "${OPS_URL}",
            "enabled": "true",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200

    response = client.post("/channels/ops/test", data={"csrf_token": token}, follow_redirects=True)
    assert response.status_code == 200
    assert notifier.sent
    assert notifier.sent[0]["url"] == "https://example.test/hook/SECRET"


def test_proxy_auth_is_enforced_when_enabled(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("OPS_URL", "https://example.test/hook")
    settings = Settings(
        config_path=tmp_path / "subscriptions.yaml",
        database_url="sqlite://",
        trust_proxy_auth=True,
        enable_scheduler=False,
    )
    app = create_app(
        settings,
        eol_client=FakeClient(),
        notifier=FakeNotifier(),
        start_scheduler=False,
    )
    with TestClient(app) as client:
        assert client.get("/").status_code == 401
        assert client.get("/", headers={"Remote-User": "alice"}).status_code == 200


def test_security_headers_include_a_strict_csp(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    response = client.get("/")
    csp = response.headers["content-security-policy"]
    assert "default-src 'self'" in csp
    assert "script-src 'self'" in csp
    assert "unsafe-inline" not in csp


def test_frontend_assets_are_vendored(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    page = client.get("/").text
    assert "/static/htmx.min.js" in page
    assert "/static/app.js" in page
    assert "unpkg" not in page
    assert "onsubmit" not in page
    assert client.get("/static/htmx.min.js").status_code == 200
    assert client.get("/static/app.js").status_code == 200
    assert "/static/site.webmanifest" in page
    assert "/static/logo.png" in page
    assert "/static/theme.js" in page
    assert "data-theme-toggle" in page
    assert client.get("/static/favicon.svg").status_code == 200
    assert client.get("/static/site.webmanifest").status_code == 200
    assert client.get("/static/apple-touch-icon.png").status_code == 200
    assert client.get("/static/logo.png").status_code == 200
    assert client.get("/static/theme.js").status_code == 200


def test_health_is_the_canonical_liveness_endpoint(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    response = client.get("/health")
    alias = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == alias.json()
    assert response.json()["status"] == "ok"


def test_ready_reports_healthy_and_keeps_the_readyz_alias(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    response = client.get("/ready")
    assert response.status_code == 200
    payload = response.json()
    assert payload["config"] is True
    assert payload["database"] is True
    assert payload["stale"] is False
    assert client.get("/readyz").json() == payload


def test_ready_fails_when_the_last_run_is_stale(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    client.app.state.scheduler_enabled = True
    stale_at = datetime.now(UTC) - timedelta(days=3)
    with client.app.state.session_factory() as session:
        session.merge(Meta(key="last_run_at", value=stale_at.isoformat()))
        session.commit()

    response = client.get("/ready")
    assert response.status_code == 503
    assert response.json()["stale"] is True


def test_ready_ignores_staleness_without_a_scheduler(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    stale_at = datetime.now(UTC) - timedelta(days=3)
    with client.app.state.session_factory() as session:
        session.merge(Meta(key="last_run_at", value=stale_at.isoformat()))
        session.commit()

    response = client.get("/ready")
    assert response.status_code == 200
    assert response.json()["stale"] is False


def test_ready_uses_the_last_successful_run_for_staleness(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    client.app.state.scheduler_enabled = True
    attempted = datetime.now(UTC) - timedelta(minutes=10)
    succeeded = datetime.now(UTC) - timedelta(days=3)
    with client.app.state.session_factory() as session:
        session.merge(Meta(key="last_run_at", value=attempted.isoformat()))
        session.merge(Meta(key="last_success_at", value=succeeded.isoformat()))
        session.commit()

    response = client.get("/ready")

    payload = response.json()
    assert response.status_code == 503
    assert payload["stale"] is True
    assert payload["last_run"] == attempted.isoformat()
    assert payload["last_success"] == succeeded.isoformat()


def test_ready_ignores_a_failed_attempt_when_the_last_success_is_fresh(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    client.app.state.scheduler_enabled = True
    attempted = datetime.now(UTC) - timedelta(minutes=10)
    succeeded = datetime.now(UTC) - timedelta(hours=1)
    with client.app.state.session_factory() as session:
        session.merge(Meta(key="last_run_at", value=attempted.isoformat()))
        session.merge(Meta(key="last_success_at", value=succeeded.isoformat()))
        session.commit()

    response = client.get("/ready")

    assert response.status_code == 200
    assert response.json()["stale"] is False
    assert response.json()["last_success"] == succeeded.isoformat()


def test_ready_reports_the_pending_delivery_queue(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    created = datetime.now(UTC) - timedelta(minutes=5)
    with client.app.state.session_factory() as session:
        event = Event(
            dedupe_key="python:3.13:eol_approaching:2026-01-01",
            subscription_id="python-3-13",
            product="python",
            cycle="3.13",
            type="eol_approaching",
            value="2026-01-31",
            subject="Python 3.13",
            message="body",
            channels=["ops"],
            scheduled_for=date(2026, 1, 1),
            created_at=created,
        )
        session.add(event)
        session.flush()
        session.add(Delivery(event_id=event.id, channel="ops", status="pending"))
        session.add(Delivery(event_id=event.id, channel="archive", status="sent"))
        session.commit()

    payload = client.get("/ready").json()

    assert payload["deliveries"]["pending"] == 1
    seconds = payload["deliveries"]["oldest_pending_seconds"]
    assert isinstance(seconds, int)
    assert 295 <= seconds < 360


def test_ready_reports_heartbeat_state(app_client) -> None:
    client, _notifier, settings, _fake = app_client
    at = datetime.now(UTC) - timedelta(minutes=5)
    settings.heartbeat_url = "https://monitor.example.test/ping/SECRET"
    with client.app.state.session_factory() as session:
        session.merge(Meta(key="last_heartbeat_at", value=at.isoformat()))
        session.merge(Meta(key="last_heartbeat_ok", value="true"))
        session.commit()

    payload = client.get("/ready").json()

    assert payload["heartbeat"] == {"enabled": True, "last_ok_at": at.isoformat(), "last_ok": True}
    assert "SECRET" not in str(payload)


def test_ready_reports_no_heartbeat_when_unconfigured(app_client) -> None:
    client, _notifier, _settings, _fake = app_client

    payload = client.get("/ready").json()

    assert payload["heartbeat"] == {"enabled": False, "last_ok_at": None, "last_ok": None}


def test_ready_fails_on_an_invalid_config(app_client) -> None:
    client, _notifier, settings, _fake = app_client
    settings.config_path.write_text("subscriptions: [unclosed", encoding="utf-8")
    response = client.get("/ready")
    assert response.status_code == 503
    assert response.json()["config"] is False


def test_history_renders_timestamps_in_the_config_timezone(app_client) -> None:
    client, _notifier, settings, _fake = app_client
    ConfigStore(settings.config_path).write(Config(defaults=Defaults(timezone="Europe/Rome")))
    with client.app.state.session_factory() as session:
        session.add(
            Event(
                dedupe_key="timezone",
                subscription_id="python-3-13",
                product="python",
                cycle="3.13",
                type="eol_reached",
                value="reached",
                subject="Timezone",
                message="Timezone",
                channels=[],
                scheduled_for=date(2026, 1, 1),
                created_at=datetime(2026, 1, 1, 12, 0, tzinfo=UTC),
                status="sent",
            )
        )
        session.commit()

    response = client.get("/history")
    assert response.status_code == 200
    assert "2026-01-01 13:00" in response.text


def _history_event(
    *,
    dedupe_key: str,
    product: str = "python",
    status: str = "sent",
    subject: str | None = None,
    created_at: datetime | None = None,
) -> Event:
    return Event(
        dedupe_key=dedupe_key,
        subscription_id=f"{product}-sub",
        product=product,
        cycle="3.13",
        type="eol_reached",
        value="reached",
        subject=subject or f"Subject {dedupe_key}",
        message="body",
        channels=[],
        scheduled_for=date(2026, 1, 1),
        created_at=created_at or utcnow(),
        status=status,
    )


def test_history_paginates_the_event_list(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    base = datetime(2026, 1, 1, 12, tzinfo=UTC)
    with client.app.state.session_factory() as session:
        for index in range(55):
            session.add(_history_event(dedupe_key=f"page-{index}", created_at=base + timedelta(minutes=index)))
        session.commit()

    first = client.get("/history")
    assert first.text.count('class="event-card"') == 50
    assert "Page 1 of 2" in first.text
    assert re.search(r'href="\?page=2"', first.text)

    second = client.get("/history", params={"page": 2})
    assert second.text.count('class="event-card"') == 5
    assert "Page 2 of 2" in second.text


def test_history_filters_by_status_and_product(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    with client.app.state.session_factory() as session:
        session.add_all(
            [
                _history_event(dedupe_key="python-failed", product="python", status="failed", subject="Python failed"),
                _history_event(dedupe_key="python-sent", product="python", status="sent", subject="Python sent"),
                _history_event(dedupe_key="alpine-failed", product="alpine", status="failed", subject="Alpine failed"),
            ]
        )
        session.commit()

    response = client.get("/history", params={"status": "failed", "product": "python"})

    assert "Python failed" in response.text
    assert "Python sent" not in response.text
    assert "Alpine failed" not in response.text

    unfiltered = client.get("/history", params={"status": "bogus"})
    assert unfiltered.status_code == 200
    assert "Python sent" in unfiltered.text


def test_history_pagination_preserves_filters(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    base = datetime(2026, 1, 1, 12, tzinfo=UTC)
    with client.app.state.session_factory() as session:
        for index in range(55):
            session.add(
                _history_event(
                    dedupe_key=f"filtered-{index}",
                    status="failed",
                    created_at=base + timedelta(minutes=index),
                )
            )
        session.commit()

    response = client.get("/history", params={"status": "failed"})

    assert re.search(r'href="\?page=2&amp;status=failed"', response.text)


def test_history_distinguishes_an_empty_filter_from_empty_history(app_client) -> None:
    client, _notifier, _settings, _fake = app_client

    empty = client.get("/history")
    assert "No events yet" in empty.text

    filtered = client.get("/history", params={"status": "failed"})
    assert "No events match" in filtered.text
    assert 'href="/history"' in filtered.text


def test_clear_history_with_a_filter_deletes_only_matching_events(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    with client.app.state.session_factory() as session:
        for key, product, status in (
            ("python-failed", "python", "failed"),
            ("python-sent", "python", "sent"),
            ("alpine-failed", "alpine", "failed"),
        ):
            event = _history_event(dedupe_key=key, product=product, status=status)
            session.add(event)
            session.flush()
            session.add(Delivery(event_id=event.id, channel="ops", status=status))
        session.commit()

    token = _csrf(client)
    response = client.post(
        "/history/clear",
        data={"csrf_token": token, "status": "failed", "product": "python"},
        follow_redirects=True,
    )

    assert "Cleared 1 event" in response.text
    with client.app.state.session_factory() as session:
        remaining = session.scalars(select(Event)).all()
        assert {event.dedupe_key for event in remaining} == {"python-sent", "alpine-failed"}
        assert len(session.scalars(select(Delivery)).all()) == 2


def test_clear_history_removes_events_and_deliveries(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    with client.app.state.session_factory() as session:
        event = Event(
            dedupe_key="clear-history",
            subscription_id="python-3-13",
            product="python",
            cycle="3.13",
            type="eol_reached",
            value="2027-10-31",
            subject="EOL alert: Python 3.13",
            message="Python 3.13 reached end of life.",
            channels=["ops"],
            scheduled_for=date(2027, 10, 31),
            created_at=utcnow(),
            status="sent",
            attempts=1,
        )
        session.add(event)
        session.flush()
        session.add(Delivery(event_id=event.id, channel="ops", status="sent", attempts=1))
        session.commit()

    token = _csrf(client)
    response = client.post("/history/clear", data={"csrf_token": token}, follow_redirects=True)

    assert response.status_code == 200
    assert "Cleared 1 event" in response.text
    with client.app.state.session_factory() as session:
        assert session.scalars(select(Event)).all() == []
        assert session.scalars(select(Delivery)).all() == []


def test_retry_does_not_steal_an_in_flight_delivery(app_client) -> None:
    client, notifier, settings, _fake = app_client
    ConfigStore(settings.config_path).write(
        Config(
            defaults=Defaults(channels=["ops"]),
            channels={"ops": ChannelConfig(apprise="${OPS_URL}")},
        )
    )
    with client.app.state.session_factory() as session:
        event = Event(
            dedupe_key="in-flight",
            subscription_id="python-3-13",
            product="python",
            cycle="3.13",
            type="eol_reached",
            value="reached",
            subject="EOL alert: Python 3.13",
            message="Python 3.13: end of life reached",
            channels=["ops"],
            scheduled_for=date(2026, 1, 1),
            status="pending",
        )
        session.add(event)
        session.flush()
        session.add(
            Delivery(
                event_id=event.id,
                channel="ops",
                status="sending",
                attempts=1,
                attempted_at=utcnow(),
            )
        )
        session.commit()
        event_id = event.id

    token = _csrf(client)
    response = client.post(f"/events/{event_id}/retry", data={"csrf_token": token}, follow_redirects=True)
    assert response.status_code == 200
    assert notifier.sent == []
    with client.app.state.session_factory() as session:
        assert session.scalars(select(Delivery)).one().status == "sending"


def test_api_lists_subscriptions(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    payload = client.get("/api/subscriptions").json()
    assert payload["subscriptions"] == []
    assert payload["config_digest"]


def test_api_lists_products(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    assert client.get("/api/products").json() == {"products": ["alpine", "python"]}


def test_api_lists_cycles_for_a_product(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    response = client.get("/api/products/python/cycles")
    assert response.status_code == 200
    payload = response.json()
    assert payload["product"] == "python"
    assert payload["cycles"][0]["cycle"] == "3.13"


def test_api_rejects_an_unknown_product_for_cycles(app_client) -> None:
    client, _notifier, _settings, fake = app_client
    fake.cycles = {}
    assert client.get("/api/products/python/cycles").status_code == 404


def test_api_reports_upstream_failures_for_cycles(app_client) -> None:
    client, _notifier, _settings, fake = app_client
    fake.fail_products = {"python"}
    assert client.get("/api/products/python/cycles").status_code == 502


def test_api_rejects_an_invalid_product_slug(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    assert client.get("/api/products/..%2Fsecret/cycles").status_code == 404


def test_api_marks_past_dated_cycles_as_eol(app_client) -> None:
    client, _notifier, _settings, fake = app_client
    fake.cycles = {
        "python": [
            snapshot(cycle="3.12", eol="2020-01-01", is_eol=False),
            snapshot(cycle="3.13", eol="2099-01-01", is_eol=False),
        ]
    }

    cycles = client.get("/api/products/python/cycles").json()["cycles"]

    assert [cycle["is_eol"] for cycle in cycles] == [True, False]


def test_channel_form_requires_only_the_selected_recipe(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    page = client.get("/channels").text
    slack = re.search(r'<input[^>]*id="field-slack-webhook"[^>]*>', page)
    telegram = re.search(r'<input[^>]*id="field-telegram-token"[^>]*>', page)

    assert slack is not None
    assert telegram is not None
    assert 'data-required="true"' in slack.group(0)
    assert 'data-required="true"' in telegram.group(0)
    assert re.search(r"\srequired(?:\s|>)", slack.group(0))
    assert not re.search(r"\srequired(?:\s|>)", telegram.group(0))


def test_api_reports_a_broken_config(app_client) -> None:
    client, _notifier, settings, _fake = app_client
    settings.config_path.write_text("subscriptions: [unclosed", encoding="utf-8")

    response = client.get("/api/subscriptions")
    assert response.status_code == 500
    assert "error" in response.json()


def test_proxy_secret_is_checked_before_the_user_header(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("OPS_URL", "https://example.test/hook")
    settings = Settings(
        config_path=tmp_path / "subscriptions.yaml",
        database_url="sqlite://",
        trust_proxy_auth=True,
        proxy_secret="s3cret",
        enable_scheduler=False,
    )
    app = create_app(
        settings,
        eol_client=FakeClient(),
        notifier=FakeNotifier(),
        start_scheduler=False,
    )
    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/health").status_code == 200
        assert client.get("/ready").status_code == 200
        assert client.get("/").status_code == 403
        assert client.get("/", headers={"Remote-User": "alice"}).status_code == 403
        assert client.get("/", headers={"Remote-User": "alice", "X-Proxy-Secret": "wrong"}).status_code == 403
        assert client.get("/", headers={"Remote-User": "alice", "X-Proxy-Secret": "s3cret"}).status_code == 200


def test_channel_test_reports_unknown_and_unresolved_channels(app_client, monkeypatch) -> None:
    client, notifier, _settings, _fake = app_client
    token = _csrf(client)

    response = client.post("/channels/nope/test", data={"csrf_token": token}, follow_redirects=True)
    assert "Unknown channel" in response.text

    digest = _digest(client)
    client.post(
        "/channels",
        data={
            "csrf_token": token,
            "config_digest": digest,
            "name": "ops",
            "channel_type": "custom",
            "custom_apprise": "${MISSING_CHANNEL_SECRET}",
            "enabled": "true",
        },
        follow_redirects=True,
    )
    monkeypatch.delenv("MISSING_CHANNEL_SECRET", raising=False)
    response = client.post("/channels/ops/test", data={"csrf_token": token}, follow_redirects=True)
    assert "not configured" in response.text
    assert notifier.sent == []


def test_delete_channel_in_use_is_refused(app_client) -> None:
    client, _notifier, settings, _fake = app_client
    ConfigStore(settings.config_path).write(
        Config(
            defaults=Defaults(channels=["ops"]),
            channels={"ops": ChannelConfig(apprise="${OPS_URL}")},
            subscriptions=[Subscription(id="python-3-13", product="python", cycle="3.13")],
        )
    )
    token = _csrf(client)
    digest = _digest(client)

    response = client.post(
        "/channels/ops/delete",
        data={"csrf_token": token, "config_digest": digest},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "still used" in response.text


def test_update_and_delete_a_subscription(app_client) -> None:
    client, _notifier, settings, _fake = app_client
    token = _csrf(client)
    digest = _digest(client)
    client.post(
        "/subscriptions",
        data={
            "csrf_token": token,
            "config_digest": digest,
            "product": "python",
            "cycle": "3.13",
            "name": "First name",
            "events": ["eol_reached"],
            "enabled": "true",
        },
        follow_redirects=True,
    )
    sub = ConfigStore(settings.config_path).load().config.subscriptions[0]

    digest = _digest(client)
    response = client.post(
        f"/subscriptions/{sub.id}",
        data={
            "csrf_token": token,
            "config_digest": digest,
            "product": "python",
            "cycle": "3.13",
            "name": "Renamed",
            "events": ["eol_reached"],
            "enabled": "true",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert ConfigStore(settings.config_path).load().config.get_subscription(sub.id).name == "Renamed"

    digest = _digest(client)
    response = client.post(
        f"/subscriptions/{sub.id}/delete",
        data={"csrf_token": token, "config_digest": digest},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert ConfigStore(settings.config_path).load().config.subscriptions == []


def test_invalid_events_and_lead_days_are_rejected(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    token = _csrf(client)
    digest = _digest(client)

    response = client.post(
        "/subscriptions",
        data={"csrf_token": token, "config_digest": digest, "product": "python", "events": []},
    )
    assert response.status_code == 400
    assert "at least one event" in response.text

    response = client.post(
        "/subscriptions",
        data={
            "csrf_token": token,
            "config_digest": digest,
            "product": "python",
            "events": ["eol_reached"],
            "lead_days": "abc",
        },
    )
    assert response.status_code == 400


def test_unknown_cycle_is_rejected(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    token = _csrf(client)
    digest = _digest(client)

    response = client.post(
        "/subscriptions",
        data={
            "csrf_token": token,
            "config_digest": digest,
            "product": "python",
            "cycle": "9.99",
            "events": ["eol_reached"],
        },
    )
    assert response.status_code == 400
    assert "unknown cycle" in response.text


def test_product_validation_fails_open_when_upstream_is_down(app_client) -> None:
    client, _notifier, _settings, fake = app_client
    fake.fail_products = {"python"}
    token = _csrf(client)
    digest = _digest(client)

    response = client.post(
        "/subscriptions",
        data={
            "csrf_token": token,
            "config_digest": digest,
            "product": "python",
            "events": ["eol_reached"],
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "Saved" in response.text


def test_manual_run_redirects_with_a_summary(app_client) -> None:
    client, _notifier, _settings, _fake = app_client
    token = _csrf(client)

    response = client.post("/run", data={"csrf_token": token}, follow_redirects=True)
    assert response.status_code == 200
    assert "Run complete" in response.text


def test_retry_rearms_a_failed_delivery(app_client) -> None:
    client, notifier, settings, _fake = app_client
    ConfigStore(settings.config_path).write(
        Config(
            defaults=Defaults(channels=["ops"]),
            channels={"ops": ChannelConfig(apprise="${OPS_URL}")},
        )
    )
    with client.app.state.session_factory() as session:
        event = Event(
            dedupe_key="retry-me",
            subscription_id="python-3-13",
            product="python",
            cycle="3.13",
            type="eol_reached",
            value="reached",
            subject="EOL alert: Python 3.13",
            message="Python 3.13: end of life reached",
            channels=["ops"],
            scheduled_for=date(2026, 1, 1),
            status="failed",
            attempts=5,
        )
        session.add(event)
        session.flush()
        session.add(
            Delivery(
                event_id=event.id,
                channel="ops",
                status="failed",
                attempts=5,
            )
        )
        session.commit()
        event_id = event.id

    token = _csrf(client)
    response = client.post(f"/events/{event_id}/retry", data={"csrf_token": token}, follow_redirects=True)
    assert response.status_code == 200
    assert len(notifier.sent) == 1
    with client.app.state.session_factory() as session:
        assert session.get(Event, event_id).status == "sent"


def test_app_warns_when_authentication_is_disabled(tmp_path, monkeypatch, caplog) -> None:
    monkeypatch.setenv("OPS_URL", "https://example.test/hook")
    settings = Settings(
        config_path=tmp_path / "subscriptions.yaml",
        database_url="sqlite://",
        trust_proxy_auth=False,
        enable_scheduler=False,
    )
    caplog.set_level(logging.WARNING)

    create_app(settings, eol_client=FakeClient(), notifier=FakeNotifier(), start_scheduler=False)

    assert "unauthenticated" in caplog.text


def test_app_starts_and_stops_the_scheduler(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("OPS_URL", "https://example.test/hook")
    settings = Settings(
        config_path=tmp_path / "subscriptions.yaml",
        database_url="sqlite://",
        enable_scheduler=True,
    )
    app = create_app(
        settings,
        eol_client=FakeClient(),
        notifier=FakeNotifier(),
        start_scheduler=True,
    )
    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
