from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session, sessionmaker

from eol_tako.catalog import CATALOG_FETCHED_KEY, get_catalog
from eol_tako.db import create_engine_from_url, init_db, make_session_factory
from eol_tako.models import Meta
from support import FakeClient


def _sessions() -> sessionmaker[Session]:
    engine = create_engine_from_url("sqlite://")
    init_db(engine)
    return make_session_factory(engine)


def test_catalog_is_fetched_once_and_cached() -> None:
    client = FakeClient(products=["python", "alpine"])
    sessions = _sessions()

    with sessions() as session:
        assert get_catalog(session, client) == ["alpine", "python"]
        assert get_catalog(session, client) == ["alpine", "python"]

    assert client.list_requests == 1


def test_stale_catalog_is_refreshed() -> None:
    client = FakeClient(products=["python"])
    sessions = _sessions()
    with sessions() as session:
        get_catalog(session, client)
        row = session.get(Meta, CATALOG_FETCHED_KEY)
        assert row is not None
        row.value = (datetime.now(UTC) - timedelta(days=2)).isoformat()
        session.commit()

    with sessions() as session:
        assert get_catalog(session, client) == ["python"]

    assert client.list_requests == 2


def test_catalogue_failure_falls_back_to_the_cache() -> None:
    sessions = _sessions()
    with sessions() as session:
        get_catalog(session, FakeClient(products=["python"]))
        failing = FakeClient(products=["python"], fail_listing=True)
        row = session.get(Meta, CATALOG_FETCHED_KEY)
        assert row is not None
        row.value = (datetime.now(UTC) - timedelta(days=2)).isoformat()
        session.commit()

        assert get_catalog(session, failing) == ["python"]


def test_catalogue_failure_without_a_cache_returns_empty() -> None:
    sessions = _sessions()
    with sessions() as session:
        assert get_catalog(session, FakeClient(fail_listing=True)) == []
