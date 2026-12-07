from __future__ import annotations

import runpy
from datetime import UTC, datetime

import pytest

from eol_tako import __version__, cli
from support import FakeClient, FakeNotifier, snapshot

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


@pytest.fixture(autouse=True)
def _clear_settings() -> None:
    cli.get_settings.cache_clear()
    yield
    cli.get_settings.cache_clear()


def _config(tmp_path, monkeypatch):
    monkeypatch.setenv("OPS_URL", "https://example.test/hook/SECRET")
    monkeypatch.setenv("EOL_TAKO_DATABASE_URL", "sqlite://")
    monkeypatch.setenv("EOL_TAKO_ENABLE_SCHEDULER", "false")
    cli.get_settings.cache_clear()
    path = tmp_path / "subscriptions.yaml"
    path.write_text(CONFIG_TEXT, encoding="utf-8")
    return path


def test_version_flag(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])

    assert exc.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_module_entry_point(monkeypatch) -> None:
    monkeypatch.setattr("sys.argv", ["eol-tako", "--version"])

    with pytest.raises(SystemExit):
        runpy.run_module("eol_tako", run_name="__main__")


def test_validate_prints_a_summary(tmp_path, monkeypatch, capsys) -> None:
    path = _config(tmp_path, monkeypatch)

    assert cli.main(["validate", "--config", str(path)]) == 0
    assert "1 subscription(s)" in capsys.readouterr().out


def test_validate_reports_a_broken_file(tmp_path, monkeypatch, capsys) -> None:
    path = _config(tmp_path, monkeypatch)
    path.write_text("subscriptions: [unclosed", encoding="utf-8")

    assert cli.main(["validate", "--config", str(path)]) == 1
    assert "error:" in capsys.readouterr().err


def test_check_runs_an_evaluation(tmp_path, monkeypatch, capsys) -> None:
    path = _config(tmp_path, monkeypatch)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz is not None else NOW

    monkeypatch.setattr("eol_tako.runner.datetime", FrozenDateTime)
    fake = FakeClient(cycles={"python": [snapshot(eol="2026-01-31")]})
    notifier = FakeNotifier()
    monkeypatch.setattr(cli, "EolClient", lambda **kwargs: fake)
    monkeypatch.setattr(cli, "AppriseNotifier", lambda: notifier)

    assert cli.main(["check", "--config", str(path)]) == 0

    assert "checked 1 product(s), 1 event(s)" in capsys.readouterr().out
    assert len(notifier.sent) == 1


def test_check_warns_about_upstream_failures(tmp_path, monkeypatch, capsys) -> None:
    path = _config(tmp_path, monkeypatch)
    fake = FakeClient(fail_products=("python",))
    monkeypatch.setattr(cli, "EolClient", lambda **kwargs: fake)
    monkeypatch.setattr(cli, "AppriseNotifier", lambda: FakeNotifier())

    assert cli.main(["check", "--config", str(path)]) == 0

    assert "warning:" in capsys.readouterr().err


def test_serve_passes_the_app_to_uvicorn(tmp_path, monkeypatch) -> None:
    path = _config(tmp_path, monkeypatch)
    calls: dict[str, object] = {}

    def fake_run(app, **kwargs) -> None:
        calls["app"] = app
        calls["kwargs"] = kwargs

    monkeypatch.setattr("uvicorn.run", fake_run)
    monkeypatch.setattr("eol_tako.web.create_app", lambda settings, start_scheduler: object())

    assert cli.main(["serve", "--config", str(path), "--host", "192.0.2.1", "--no-scheduler"]) == 0

    assert calls["app"] is not None
    assert calls["kwargs"] == {"host": "192.0.2.1", "port": 8000}
