from __future__ import annotations

import pytest
from sqlalchemy import inspect

from eol_tako.db import LATEST_SCHEMA_VERSION, create_engine_from_url, init_db


def _version(engine) -> int:
    with engine.connect() as connection:
        return int(connection.exec_driver_sql("PRAGMA user_version").scalar_one())


def _delivery_columns(engine) -> set[str]:
    return {column["name"] for column in inspect(engine).get_columns("deliveries")}


def _event_indexes(engine) -> set[str]:
    return {index["name"] for index in inspect(engine).get_indexes("events")}


def test_fresh_database_is_stamped_at_the_latest_version(tmp_path) -> None:
    engine = create_engine_from_url(f"sqlite:///{tmp_path / 'fresh.db'}")
    init_db(engine)

    assert _version(engine) == LATEST_SCHEMA_VERSION
    assert "next_attempt_at" in _delivery_columns(engine)
    assert "ix_events_created_at" in _event_indexes(engine)


def test_legacy_database_is_upgraded(tmp_path) -> None:
    engine = create_engine_from_url(f"sqlite:///{tmp_path / 'legacy.db'}")
    init_db(engine)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX ix_events_created_at")
        connection.exec_driver_sql("ALTER TABLE deliveries DROP COLUMN next_attempt_at")
        connection.exec_driver_sql("PRAGMA user_version = 0")

    init_db(engine)

    assert _version(engine) == LATEST_SCHEMA_VERSION
    assert "next_attempt_at" in _delivery_columns(engine)
    assert "ix_events_created_at" in _event_indexes(engine)


def test_init_db_is_idempotent(tmp_path) -> None:
    engine = create_engine_from_url(f"sqlite:///{tmp_path / 'twice.db'}")
    init_db(engine)
    init_db(engine)

    assert _version(engine) == LATEST_SCHEMA_VERSION


def test_database_newer_than_the_code_refuses_to_start(tmp_path) -> None:
    engine = create_engine_from_url(f"sqlite:///{tmp_path / 'future.db'}")
    init_db(engine)
    with engine.begin() as connection:
        connection.exec_driver_sql(f"PRAGMA user_version = {LATEST_SCHEMA_VERSION + 1}")

    with pytest.raises(RuntimeError, match="newer"):
        init_db(engine)
