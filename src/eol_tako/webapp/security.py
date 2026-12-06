"""Authentication and CSRF handling for the web interface."""

from __future__ import annotations

import secrets
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import PlainTextResponse

from ..settings import Settings

CSRF_COOKIE = "eol_tako_csrf"


async def require_csrf(request: Request) -> None:
    """Reject mutating requests without a matching double-submit token.

    This runs as a dependency (not middleware) so Starlette can cache the
    parsed form and the route handlers still receive their fields.
    """

    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return
    expected = request.cookies.get(CSRF_COOKIE)
    supplied = request.headers.get("X-CSRF-Token")
    if supplied is None:
        form = await request.form()
        value = form.get("csrf_token")
        supplied = str(value) if value is not None else None
    if not expected or not supplied or not secrets.compare_digest(supplied, expected):
        raise HTTPException(status_code=403, detail="CSRF token missing or invalid")


def add_security_middleware(app: FastAPI, settings: Settings) -> None:
    """Install proxy authentication, the CSRF cookie, and security headers."""

    @app.middleware("http")
    async def security_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        path = request.url.path
        public = path in {"/health", "/healthz", "/ready", "/readyz"} or path.startswith("/static")
        actor = "local"
        if settings.trust_proxy_auth and not public:
            if settings.proxy_secret:
                supplied = request.headers.get(settings.proxy_secret_header)
                if not supplied or not secrets.compare_digest(supplied, settings.proxy_secret):
                    return PlainTextResponse("Forbidden", status_code=403)
            header_user = request.headers.get(settings.proxy_user_header)
            if not header_user:
                return PlainTextResponse("Unauthorized", status_code=401)
            actor = header_user
        request.state.user = actor

        token = request.cookies.get(CSRF_COOKIE)
        new_token = token is None
        if token is None:
            token = secrets.token_urlsafe(32)
        request.state.csrf_token = token

        response = await call_next(request)
        if new_token:
            response.set_cookie(
                CSRF_COOKIE,
                token,
                httponly=True,
                samesite="lax",
                secure=settings.cookie_secure,
                max_age=60 * 60 * 12,
                path="/",
            )
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
            "connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
        )
        return response
