"""FastAPI application factory for eol-tako."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.staticfiles import StaticFiles

from .. import __version__
from ..config import ConfigError, ConfigStore
from ..db import create_engine_from_url, init_db, make_session_factory
from ..delivery import AppriseNotifier, Notifier
from ..eol import EolClient
from ..heartbeat import HttpHeartbeat
from ..runner import Runner
from ..scheduler import build_scheduler
from ..secrets import SecretStore
from ..settings import Settings, get_settings
from .routes import api, channels, dashboard, history, subscriptions
from .routes import settings as settings_routes
from .security import add_security_middleware, require_csrf

LOGGER = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def create_app(
    settings: Settings | None = None,
    *,
    eol_client: EolClient | None = None,
    notifier: Notifier | None = None,
    start_scheduler: bool | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    if not settings.trust_proxy_auth:
        LOGGER.warning("trust_proxy_auth is disabled; the web UI and API are unauthenticated")
    store = ConfigStore(settings.config_path)
    try:
        store.ensure()
    except ConfigError as exc:
        LOGGER.error("could not initialise %s: %s", settings.config_path, exc)

    database_engine = create_engine_from_url(settings.database_url)
    init_db(database_engine)
    session_factory = make_session_factory(database_engine)
    client = eol_client or EolClient(base_url=settings.api_root, user_agent=settings.user_agent)
    notif = notifier or AppriseNotifier()
    heartbeat = HttpHeartbeat(settings.heartbeat_url) if settings.heartbeat_url else None
    runner = Runner(
        settings=settings,
        store=store,
        session_factory=session_factory,
        client=client,
        notifier=notif,
        heartbeat=heartbeat,
    )

    scheduler_enabled = settings.enable_scheduler if start_scheduler is None else start_scheduler

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        scheduler = None
        if scheduler_enabled:
            scheduler = build_scheduler(runner)
            scheduler.start()
            LOGGER.info("scheduler started")
        try:
            yield
        finally:
            if scheduler is not None:
                scheduler.shutdown(wait=False)
            if eol_client is None:
                client.close()

    app = FastAPI(
        title="eol-tako",
        version=__version__,
        lifespan=lifespan,
        docs_url="/api/docs",
        redoc_url=None,
        dependencies=[Depends(require_csrf)],
    )
    app.state.settings = settings
    app.state.store = store
    app.state.secrets = SecretStore(settings.resolved_secrets_path)
    app.state.session_factory = session_factory
    app.state.eol_client = client
    app.state.notifier = notif
    app.state.runner = runner
    app.state.scheduler_enabled = scheduler_enabled

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    add_security_middleware(app, settings)

    app.include_router(dashboard.router)
    app.include_router(subscriptions.router)
    app.include_router(channels.router)
    app.include_router(history.router)
    app.include_router(settings_routes.router)
    app.include_router(api.router)
    return app
