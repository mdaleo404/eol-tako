from __future__ import annotations

from eol_tako.config import ConfigStore
from eol_tako.db import create_engine_from_url, init_db, make_session_factory
from eol_tako.runner import Runner
from eol_tako.scheduler import build_scheduler
from eol_tako.settings import Settings
from support import FakeClient, FakeNotifier


def test_scheduler_registers_the_daily_job(tmp_path) -> None:
    config_path = tmp_path / "subscriptions.yaml"
    store = ConfigStore(config_path)
    store.ensure()
    engine = create_engine_from_url("sqlite://")
    init_db(engine)
    runner = Runner(
        settings=Settings(config_path=config_path, database_url="sqlite://"),
        store=store,
        session_factory=make_session_factory(engine),
        client=FakeClient(),
        notifier=FakeNotifier(),
    )

    scheduler = build_scheduler(runner)
    scheduler.start()
    try:
        job = scheduler.get_job("eol-tick")
        assert job is not None
    finally:
        scheduler.shutdown(wait=False)
