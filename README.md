[![Licence](https://img.shields.io/badge/AGPL--3.0--only-orange?label=Licence)](https://git.sysmd.uk/mdaleo404/eol-tako/src/branch/main/LICENSE)
[![Gitea Release](https://img.shields.io/gitea/v/release/mdaleo404/eol-tako?gitea_url=https%3A%2F%2Fgit.sysmd.uk%2F&style=flat&color=orange&logo=gitea)](https://git.sysmd.uk/mdaleo404/eol-tako/releases)
[![pre-commit](https://img.shields.io/badge/pre--commit-enabled-blue?logo=pre-commit&style=flat)](https://git.sysmd.uk/mdaleo404/eol-tako/src/branch/main/.pre-commit-config.yaml)

# eol-tako

<div align="center">
  <img src="https://git.sysmd.uk/mdaleo404/eol-tako/raw/branch/main/eol-tako.png" alt="eol-tako logo" width="256" />
</div>

Self-hosted end-of-life subscriptions and notifications for [endoflife.date](https://endoflife.date).

eol-tako is a small web app that watches the lifecycle data of the software you
care about and notifies you through [Apprise](https://github.com/caronc/apprise)
when a release approaches or reaches end of life. It is aimed at personal and
small-team use: one container, a SQLite file, and a committable
`subscriptions.yaml`.

## Why

- **endoflife.date has the data, not the notifications.** No more hand-written
  cron scripts per product.
- **Apprise handles the integrations.** Slack, Teams, Discord, email, ntfy,
  Telegram and many more, without writing a connector each.
- **Config-as-code plus a GUI.** The YAML file is the source of truth. Commit it,
  seed a new instance from it, and still let people manage subscriptions in the
  browser.
- **Small on purpose.** FastAPI + HTMX, one process, SQLite. No Redis, no Celery,
  no Postgres.

## Features

- Per-product or per-cycle subscriptions (`python` or `python` + `3.13`).
- EOL events: approaching (lead days), reached, date changed, and status
  changed (date announced or withdrawn).
- Guided channel setup: pick Slack, Discord, Telegram, email, ntfy, Gotify, or
  a custom Apprise URL; test before saving. Credentials go to a private
  `secrets.env` sidecar, so the YAML stays safe to commit.
- Fuzzy product finder and a cycle picker that shows the real EOL date and
  status. A lifecycle ruler puts release, support, today, and EOL in one glance.
- Apprise channels with `${ENV_VAR}` secret references; process environment
  overrides the sidecar.
- Atomic, locked writes with optimistic concurrency: the GUI never silently
  clobbers a hand-edited file.
- Notification history, per-channel delivery status, retries, and safe error
  redaction. Clear the history in one action.
- Optional outbound heartbeat after each fully successful check, so an external
  monitor notices when this instance stops checking.
- Instance settings for timezone, check hour, interval and optional weekday, and
  default lead days — editable in the GUI or in `subscriptions.yaml`.
- Download the current `subscriptions.yaml` from the side panel.
- Read-only JSON API (`/api/subscriptions`, `/api/products`, per-product
  cycles), a liveness check, and a readiness check.
- Reverse-proxy authentication (TinyAuth, oauth2-proxy) plus CSRF protection.

## Quick start (Docker)

```sh
cp .env.example .env
mkdir -p config data
cp subscriptions.example.yaml config/subscriptions.yaml
docker compose up -d --build
```

Open <http://127.0.0.1:8000>. Put TinyAuth or another authenticating proxy in
front before exposing it.

The compose file runs the container as your host UID/GID (override with
`EOL_TAKO_UID`/`EOL_TAKO_GID`) so the GUI can rewrite
`./config/subscriptions.yaml`. That file is the thing you commit. The GUI writes
channel credentials to `./config/secrets.env` (mode `0600`, gitignored); process
environment variables still override it. The SQLite database lives in `./data`.

Both are mounted as directories rather than single files because the atomic
write uses `os.replace`, which needs write access to the containing directory.

Published images are built from `main` as `dev`, scanned with Grype, and
promoted to a CalVer tag on release (`vYYYY.MM.DD`). Non-prerelease releases
also move `latest`:

```sh
docker pull git.sysmd.uk/mdaleo404/eol-tako:latest
```

The compose file in this repository builds from source. To run the published
image instead, remove its `build: .` line and set
`image: git.sysmd.uk/mdaleo404/eol-tako:latest`. `/health` reports the version
baked into the image.

## Quick start (local)

Requires [mise](https://mise.jdx.dev/) (recommended) or Python 3.11+ and uv.

```sh
mise install   # uv 0.13.9 and Python 3.13 from mise.toml
uv sync
cp .env.example .env
cp subscriptions.example.yaml subscriptions.yaml
PYTHONPATH=src uv run python -m eol_tako serve
```

Without mise, install a recent uv yourself and start from `uv sync`.

Run one evaluation without the web server:

```sh
PYTHONPATH=src uv run python -m eol_tako check
```

Validate the file:

```sh
PYTHONPATH=src uv run python -m eol_tako validate
```

## Configuration

Everything in `subscriptions.yaml` is validated when it is loaded or written.
The app refuses to save an invalid file and shows the error in the UI.

```yaml
version: 1

defaults:
  lead_days: [90, 30, 7]
  channels: [ops-slack]
  timezone: Europe/Rome
  run_hour: 9
  check_every_days: 1        # 1-30; longer intervals mean slower notice
  check_weekday: 0           # optional, 0=Monday; with 7 days this is weekly

channels:
  ops-slack:
    apprise: ${SLACK_WEBHOOK}
    enabled: true

subscriptions:
  - id: python-3-13          # stable identifier, used for history and dedupe
    product: python
    cycle: "3.13"            # omit to track every cycle of the product
    name: Python 3.13
    events: [eol_approaching, eol_reached, eol_date_changed]
    lead_days: [90, 30]      # overrides defaults
    channels: [ops-slack]    # overrides defaults
    labels: [backend]
```

The Settings page edits `timezone`, `run_hour`, `check_every_days`,
`check_weekday`, and `lead_days`; `defaults.channels` remains hand-edited.

### Secrets

Lists and strings may contain `${NAME}` or `${NAME:-default}`. Tokens are kept
verbatim in the file and expanded only at delivery time. Resolved URLs are never
logged or returned by the API.

The GUI asks only for the values a service needs and writes the credentials to
`secrets.env` next to `subscriptions.yaml` (mode `0600`, atomic, gitignored).
The YAML keeps a template such as `slack://${...}/${...}/${...}` or
`mailto://${...}:${...}@smtp.example.com`. Process environment variables take
precedence over the sidecar, so a deployment can override a GUI-managed value.
The sidecar is not encrypted at rest; protect the config directory, back it up
separately, and never commit it.

You can still write channels by hand:

```yaml
channels:
  ops-slack:
    apprise: ${SLACK_WEBHOOK}
  email-team:
    apprise: "mailto://${SMTP_USER}:${SMTP_PASS}@${SMTP_HOST}"
  ntfy:
    apprise: ${NTFY_URL}
```

The channel test button uses the values in the form, keeps them in memory for
the test, and never persists or logs them.

### Cycle values

Cycle values are strings. Quote numeric-looking ones so YAML does not turn
`3.10` into the float `3.1`:

```yaml
cycle: "3.10"
```

The app rejects an unquoted numeric cycle with a clear error.

## Event semantics

- `eol_approaching`: fires when a dated EOL is within a configured lead window.
  Only the nearest crossed window fires per run, so a late addition does not
  send every historical threshold at once.
- `eol_reached`: fires once per subscription and cycle when a cycle that was
  not EOL at the previous observation has since reached EOL. Cycles that are
  already EOL when a subscription starts are history and are not replayed;
  undated `eol: true` flags follow the same edge rule.
- `eol_date_changed`: fires when a previously known date moves. Never fires on
  the first observation.
- `eol_status_changed`: fires when the information changes shape, for example a
  date is announced for a cycle that previously had `eol: false`. Like
  `eol_date_changed`, it never fires on the first observation.

Every alert names the product and the upstream cycle it applies to, so a
whole-product subscription still says which release went EOL. Every event has a
deterministic dedupe key, so re-fetching unchanged data sends nothing.

## File authority and concurrency

`subscriptions.yaml` is the only configuration source. The GUI and API are
clients of one `ConfigStore`:

- a file lock serializes writers;
- changes are read-modify-write under the lock;
- writes go to a temp file, `fsync`, then `os.replace`;
- the form carries the digest it loaded, so a concurrent hand edit produces a
  conflict instead of a lost update;
- a `.bak` copy is kept;
- the file is written with mode `0600`.

The `secrets.env` sidecar is written by the same atomic, locked discipline and
mode `0600`. It is not configuration: the YAML remains the source of channels and
subscriptions, while the sidecar only supplies values for `${...}` tokens.
Deleting a channel removes its sidecar values when no other channel references
them.

The app never runs `git commit`; that is your pipeline's job.

## Authentication

By default the app has no login. Run it behind an authenticating reverse proxy
and enable:

```dotenv
EOL_TAKO_TRUST_PROXY_AUTH=true
EOL_TAKO_PROXY_USER_HEADER=Remote-User
# optional shared secret, checked before trusting the user header
EOL_TAKO_PROXY_SECRET_HEADER=X-Proxy-Secret
EOL_TAKO_PROXY_SECRET=change-me
```

Bind the app to localhost or an internal network so clients cannot reach it
directly and spoof the header. The proxy must overwrite the user header, never
pass a client-supplied one through.

## API

- `GET /health` is a static liveness check; `GET /healthz` remains a
  compatibility alias.
- `GET /ready` checks the config, the database, and (when the scheduler is
  enabled) whether the last successful run is recent relative to the configured
  check interval. It also reports the pending delivery queue and the last
  heartbeat result; it returns `503` when the instance is not ready. `GET
  /readyz` remains a compatibility alias.
- `GET /api/subscriptions` returns subscriptions and the current config digest
  (channels and secrets are not included).
- `GET /api/products` returns the cached endoflife.date product list.
- `GET /api/products/{product}/cycles` returns that product's cycles with EOL
  dates, sorted as upstream provides them. Cycles whose date has passed are
  marked `is_eol` using the configured timezone; the subscription picker hides
  them. The result is cached for an hour and never includes channel secrets.
- `GET /api/docs` OpenAPI UI.

## Monitoring

`GET /ready` is the machine-readable state of the instance: config, database,
whether the last *successful* run is inside the expected window, the pending
delivery queue, and the last heartbeat result. A run counts as successful only
when every enabled product was fetched without error, so an upstream outage
longer than the window turns readiness red instead of hiding behind a "last
attempted" timestamp. The container `HEALTHCHECK` uses this endpoint, so
`docker ps` reports the container as unhealthy in the same situation.

For deployments a monitor cannot reach, set `EOL_TAKO_HEARTBEAT_URL` to a push
URL:

```dotenv
EOL_TAKO_HEARTBEAT_URL=https://hc-ping.com/xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
```

The app sends one `GET` after each fully successful check and nothing on
failure, so the monitor's own period and grace are the threshold. The URL is a
capability secret: it is never logged, returned by the API, or written to
`subscriptions.yaml`. Set the monitor's period to cover `check_every_days` plus
its grace (for the default daily check, a 25-hour period with a 2-hour grace is
enough).

## Development

`mise install` once to get the pinned uv and Python (or use uv directly).

```sh
uv sync
uv run pre-commit run --all-files
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src
```

Tests are offline: the endoflife.date client and the Apprise notifier are
injected fakes. The core evaluation function (`eol_tako.engine.evaluate`) is
pure and takes an explicit `today`, so date-based rules are deterministic.

## Releasing

1. Bump `__version__` in `src/eol_tako/__init__.py` and `version` in
   `pyproject.toml` to the release date (`YYYY.MM.DD`); `tests/test_version.py`
   keeps them in sync.
2. Merge to `main` and wait for the `dev` image build to publish and pass the
   Grype gate.
3. Publish a Gitea release tagged `vYYYY.MM.DD`. The release workflow refuses to
   promote a `dev` image whose reported version does not match the tag, and
   moves `latest` for non-prerelease releases.

## Upgrading

Back up `./config` and `./data` before upgrading. Pull the new image (or
rebuild), then recreate the container. The SQLite schema migrates on startup,
and the app refuses to start against a database written by a newer version.

## Architecture

```
src/eol_tako/
  config.py     models, validation, secret tokens, atomic ConfigStore
  atomic.py     atomic private-file writes shared by config and secrets
  secrets.py    the GUI-managed secrets.env sidecar
  settings.py   process settings from the EOL_TAKO_* environment
  engine.py     pure EOL evaluation -> events
  eol.py        endoflife.date client and parsers
  cycles.py     cached per-product cycle lookup for the form
  models.py     SQLAlchemy runtime state (snapshots, events, deliveries, audit)
  db.py         engine/session helpers (SQLite WAL)
  runner.py     fetch, evaluate, persist, deliver, prune
  delivery.py   Apprise notifier and secret redaction
  scheduler.py  in-process tick: due evaluation plus delivery retries
  web.py        public shim exposing create_app
  webapp/       app factory, security, recipes, shared helpers, and routers
  templates/    server-rendered GUI
  static/       stylesheet and progressive-enhancement JavaScript
```

## Known limitations

- YAML comments and formatting are not preserved when the GUI rewrites the file;
  subscription order is preserved.
- The scheduler runs a tick every 15 minutes in-process. It runs the evaluation
  at most once every `check_every_days` local days (default 1), at or after
  `run_hour` and, when `check_weekday` is set, only on that weekday. Failed
  deliveries still retry on a 15m/1h/6h/24h backoff (terminal after five
  attempts). Schedule and timezone edits apply on the next tick without a
  restart, and a manual run or CLI check counts as a check: it resets the
  interval.
- The scheduler is designed for a single app worker. Delivery claims still
  prevent duplicate sends if you accidentally run more.
- The secrets sidecar is not encrypted at rest; it relies on mode `0600` and the
  config directory's permissions. Back it up separately from the committed YAML.
- The product finder and cycle picker use JavaScript for the fast path; without
  it, the product datalist and the cycle text field still work.
- Only EOL lifecycle events are supported. Release monitoring is out of scope.
- The heartbeat fires only after a fully successful check. A product that fails
  on every run withholds the ping until it is fixed or removed.

## Support

If you find **eol-tako** useful, consider supporting its development:

[![Support me on Ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/mdaleo404)

## License

AGPL-3.0-only. See `LICENSE`.
