"""Command line entry point."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from . import __version__
from .config import ConfigError, ConfigStore
from .db import create_engine_from_url, init_db, make_session_factory
from .delivery import AppriseNotifier
from .eol import EolClient
from .runner import Runner
from .settings import Settings, get_settings


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def _settings_with_config(settings: Settings, config: Path | None) -> Settings:
    if config is None:
        return settings
    return settings.model_copy(update={"config_path": config})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="eol-tako",
        description="Self-hosted EOL subscriptions and notifications for endoflife.date",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    serve = commands.add_parser("serve", help="run the web application")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--config", type=Path, default=None)
    serve.add_argument(
        "--no-scheduler",
        action="store_true",
        help="disable the in-process scheduler",
    )

    check = commands.add_parser("check", help="run one evaluation and deliver pending notifications")
    check.add_argument("--config", type=Path, default=None)

    validate = commands.add_parser("validate", help="validate the subscriptions file")
    validate.add_argument("--config", type=Path, default=None)

    args = parser.parse_args(argv)
    settings = _settings_with_config(get_settings(), getattr(args, "config", None))
    _configure_logging(settings.log_level)

    if args.command == "serve":
        import uvicorn

        from .web import create_app

        uvicorn.run(
            create_app(settings, start_scheduler=not args.no_scheduler),
            host=args.host,
            port=args.port,
        )
        return 0

    store = ConfigStore(settings.config_path)

    if args.command == "validate":
        try:
            loaded = store.load()
        except ConfigError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        config = loaded.config
        print(
            f"ok: {len(config.subscriptions)} subscription(s), "
            f"{len(config.channels)} channel(s), "
            f"timezone {config.defaults.timezone}"
        )
        return 0

    database_engine = create_engine_from_url(settings.database_url)
    init_db(database_engine)
    client = EolClient(base_url=settings.api_root, user_agent=settings.user_agent)
    try:
        runner = Runner(
            settings=settings,
            store=store,
            session_factory=make_session_factory(database_engine),
            client=client,
            notifier=AppriseNotifier(),
        )
        result = runner.run_once(actor="cli")
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        client.close()

    print(
        f"checked {result.products} product(s), {result.events} event(s); "
        f"delivered {result.delivered}, failed {result.failed}"
    )
    for error in result.errors:
        print(f"warning: {error}", file=sys.stderr)
    return 0
