# eol-tako security model

eol-tako is designed for personal and small-team self-hosting. It deliberately
has no user accounts, so the web UI is an administrative interface: do not
expose it to the public internet without an authenticated reverse proxy
(TinyAuth, oauth2-proxy, or similar) or a private network such as Tailscale.
Network reachability is the access-control boundary.

## Access model

- Authentication is delegated to a reverse proxy. `EOL_TAKO_TRUST_PROXY_AUTH`
  and the `Remote-User` header are opt-in; when enabled, every non-public
  request must carry the configured user header and, if a proxy secret is
  configured, the secret header. `/health`, `/ready`, and `/static` stay public
  for probes and assets.
- Mutating requests are protected by a same-origin CSRF token; the API is
  read-only and never returns channel configuration or resolved URLs.
- The strict Content Security Policy forbids inline scripts, inline styles, and
  external assets.

## Configuration and secrets

- `subscriptions.yaml` is the single configuration source and may be committed:
  it contains `${ENV_VAR}` references, never credential values.
- Credential values live in `secrets.env`, written atomically with mode `0600`
  by `SecretStore`. The file is gitignored and is not encrypted at rest; protect
  the config directory, back it up separately, and never commit it.
- Process environment variables take precedence over the sidecar, so a
  deployment can override a GUI-managed value.
- Apprise URLs are redacted from logs and API responses.

## Writes and delivery

- Configuration writes are serialized with a file lock and replaced atomically;
  form posts carry a `config_digest` and stale writes are refused rather than
  silently overwriting a hand-edited file.
- Notifications are inserted as events before delivery, deduplicated by
  `dedupe_key`, and claimed atomically before sending, so concurrent runs cannot
  send the same notification twice.
- The in-process scheduler assumes a single application worker. Multiple workers
  are not supported; delivery claims still prevent duplicate sends, but do not
  rely on a second scheduler.

## Network boundary

The application talks outbound to the configured `EOL_TAKO_API_ROOT`
(endoflife.date by default) and to the Apprise endpoints you configure. There is
no permissive CORS policy; browser API access is same-origin.

## Reporting a vulnerability

Report suspected vulnerabilities privately through the repository's Gitea
security advisory form rather than a public issue. Please include the version
(`/health` reports it), the deployment mode (reverse proxy, proxy auth on/off),
and reproduction steps.
