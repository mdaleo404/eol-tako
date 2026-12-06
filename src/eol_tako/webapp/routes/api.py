"""Read-only API and config export routes."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response

from ...config import SLUG_RE, ConfigError
from ...cycles import cached_cycles
from ...eol import EolApiError, UnknownProduct
from ..common import catalog, load_config, today

router = APIRouter()


@router.get("/api/subscriptions")
def api_subscriptions(request: Request) -> JSONResponse:
    try:
        loaded = load_config(request)
    except ConfigError as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)
    return JSONResponse(
        {
            "config_digest": loaded.digest,
            "subscriptions": [sub.model_dump(mode="json") for sub in loaded.config.subscriptions],
        }
    )


@router.get("/export/subscriptions.yaml")
def export_subscriptions(request: Request) -> Response:
    store = request.app.state.store
    try:
        store.load()
        content = store.path.read_text(encoding="utf-8")
    except (ConfigError, OSError) as exc:
        return PlainTextResponse(f"Could not export subscriptions: {exc}", status_code=500)
    return Response(
        content,
        media_type="application/yaml",
        headers={
            "Content-Disposition": 'attachment; filename="subscriptions.yaml"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/api/products")
def api_products(request: Request) -> JSONResponse:
    return JSONResponse({"products": catalog(request)})


@router.get("/api/products/{product}/cycles")
def api_cycles(request: Request, product: str) -> JSONResponse:
    if not SLUG_RE.match(product):
        return JSONResponse({"error": f"unknown product: {product!r}"}, status_code=404)
    try:
        with request.app.state.session_factory() as session:
            cycles = cached_cycles(session, request.app.state.eol_client, product)
        current = today(load_config(request).config)
    except UnknownProduct:
        return JSONResponse({"error": f"unknown product: {product!r}"}, status_code=404)
    except EolApiError as exc:
        return JSONResponse({"error": str(exc)}, status_code=502)
    except ConfigError as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)

    for cycle in cycles:
        if cycle.get("is_eol"):
            continue
        eol = cycle.get("eol")
        if eol:
            try:
                cycle["is_eol"] = date.fromisoformat(eol) < current
            except ValueError:
                cycle["is_eol"] = False
    return JSONResponse({"product": product, "cycles": cycles})
