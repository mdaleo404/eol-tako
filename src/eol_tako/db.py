"""Engine/session helpers and schema migrations."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, event, inspect
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from .models import Base

LOGGER = logging.getLogger(__name__)
# 1: the original schema. 2: delivery backoff and the events.created_at index.
LATEST_SCHEMA_VERSION = 2


def _ensure_sqlite_parent(url: str) -> None:
    prefix = "sqlite:///"
    if not url.startswith(prefix):
        return
    raw = url[len(prefix) :]
    if not raw or raw.startswith(":memory:"):
        return
    parent = Path(raw).parent
    if str(parent) not in ("", "."):
        parent.mkdir(parents=True, exist_ok=True)


def _set_sqlite_pragmas(dbapi_connection: Any, _record: Any) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def create_engine_from_url(url: str) -> Engine:
    if url.startswith("sqlite"):
        if ":memory:" in url or url == "sqlite://":
            engine = create_engine(
                url,
                connect_args={"check_same_thread": False},
                poolclass=StaticPool,
            )
        else:
            _ensure_sqlite_parent(url)
            engine = create_engine(url, connect_args={"check_same_thread": False})
        event.listen(engine, "connect", _set_sqlite_pragmas)
        return engine
    return create_engine(url)


def _schema_version(connection: Connection) -> int:
    return int(connection.exec_driver_sql("PRAGMA user_version").scalar_one())


def _set_schema_version(connection: Connection, version: int) -> None:
    connection.exec_driver_sql(f"PRAGMA user_version = {int(version)}")


def _migrate_to_v2(connection: Connection) -> None:
    columns = {column["name"] for column in inspect(connection).get_columns("deliveries")}
    if "next_attempt_at" not in columns:
        connection.exec_driver_sql("ALTER TABLE deliveries ADD COLUMN next_attempt_at DATETIME")
    connection.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_events_created_at ON events (created_at)")


# MIGRATIONS[n] upgrades a version-n database to version n + 1.
MIGRATIONS = {1: _migrate_to_v2}


def init_db(engine: Engine) -> None:
    """Create or upgrade the schema, refusing databases newer than the code."""

    with engine.begin() as connection:
        version = _schema_version(connection)
        if version > LATEST_SCHEMA_VERSION:
            raise RuntimeError(
                f"database schema version {version} is newer than this build "
                f"supports ({LATEST_SCHEMA_VERSION}); upgrade eol-tako"
            )

        if not inspect(connection).get_table_names():
            Base.metadata.create_all(connection)
            _set_schema_version(connection, LATEST_SCHEMA_VERSION)
            return

        # Heal missing tables/indexes first so a migration always has its table.
        Base.metadata.create_all(connection)
        if version == 0:
            # Created before schema versioning; the original schema is version 1.
            version = 1
        while version < LATEST_SCHEMA_VERSION:
            LOGGER.info("migrating database schema from version %s to %s", version, version + 1)
            MIGRATIONS[version](connection)
            version += 1
        _set_schema_version(connection, version)


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)
