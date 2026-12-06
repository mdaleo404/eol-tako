from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session, sessionmaker

from eol_tako.cycles import CYCLE_FETCHED_PREFIX, cached_cycles
from eol_tako.db import create_engine_from_url, init_db, make_session_factory
from eol_tako.eol import EolApiError
from eol_tako.models import Meta
from support import FakeClient, snapshot


def _sessions() -> sessionmaker[Session]:
    engine = create_engine_from_url("sqlite://")
    init_db(engine)
    return make_session_factory(engine)


def test_cycles_are_fetched_once_and_cached() -> None:
    client = FakeClient(cycles={"python": [snapshot(cycle="3.13", eol="2027-10-31")]})
    sessions = _sessions()

    with sessions() as session:
        cycles = cached_cycles(session, client, "python")
        cached_cycles(session, client, "python")

    assert cycles == [
        {
            "cycle": "3.13",
            "eol": "2027-10-31",
            "is_eol": False,
            "latest": "3.13.5",
        }
    ]
    assert client.cycle_requests == ["python"]


def test_stale_cycles_are_refreshed() -> None:
    client = FakeClient(cycles={"python": [snapshot(cycle="3.13")]})
    sessions = _sessions()
    with sessions() as session:
        cached_cycles(session, client, "python")
        row = session.get(Meta, f"{CYCLE_FETCHED_PREFIX}python")
        assert row is not None
        row.value = (datetime.now(UTC) - timedelta(days=2)).isoformat()
        session.commit()

    with sessions() as session:
        cached_cycles(session, client, "python")

    assert client.cycle_requests == ["python", "python"]


def test_failure_falls_back_to_the_cache() -> None:
    sessions = _sessions()
    with sessions() as session:
        cached_cycles(session, FakeClient(cycles={"python": [snapshot(cycle="3.13")]}), "python")
        row = session.get(Meta, f"{CYCLE_FETCHED_PREFIX}python")
        assert row is not None
        row.value = (datetime.now(UTC) - timedelta(days=2)).isoformat()
        session.commit()

        cycles = cached_cycles(session, FakeClient(fail_products=("python",)), "python")

    assert cycles[0]["cycle"] == "3.13"


def test_failure_without_a_cache_raises() -> None:
    sessions = _sessions()
    with sessions() as session, pytest.raises(EolApiError):
        cached_cycles(session, FakeClient(fail_products=("python",)), "python")
