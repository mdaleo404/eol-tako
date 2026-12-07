"""Notification history and retry routes."""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from sqlalchemy import delete, func, select
from sqlalchemy.orm import selectinload
from sqlalchemy.sql.elements import ColumnElement

from ...config import ConfigError
from ...models import Delivery, Event
from ..common import audit, load_config, redirect, render

router = APIRouter()

PAGE_SIZE = 50
HISTORY_STATUSES = ("pending", "sent", "failed", "skipped")


def _filters(status: str, product: str) -> list[ColumnElement[bool]]:
    clauses: list[ColumnElement[bool]] = []
    if status in HISTORY_STATUSES:
        clauses.append(Event.status == status)
    if product:
        clauses.append(Event.product == product)
    return clauses


def _filter_query(status: str, product: str) -> str:
    params = {key: value for key, value in (("status", status), ("product", product)) if value}
    return urlencode(params)


@router.get("/history", response_class=HTMLResponse)
def history(
    request: Request,
    msg: str = "",
    level: str = "info",
    page: int = 1,
    status: str = "",
    product: str = "",
) -> Response:
    try:
        config = load_config(request).config
    except ConfigError as exc:
        return render(
            request,
            "error.html",
            {"title": "Configuration error", "error": str(exc)},
            status_code=500,
        )
    status = status if status in HISTORY_STATUSES else ""
    filters = _filters(status, product)
    page = max(1, page)
    with request.app.state.session_factory() as session:
        total = session.scalar(select(func.count()).select_from(Event).where(*filters)) or 0
        events = session.scalars(
            select(Event)
            .where(*filters)
            .options(selectinload(Event.deliveries))
            .order_by(Event.created_at.desc(), Event.id.desc())
            .limit(PAGE_SIZE)
            .offset((page - 1) * PAGE_SIZE)
        ).all()
        products = session.scalars(select(Event.product).distinct().order_by(Event.product)).all()
    return render(
        request,
        "history.html",
        {
            "active": "history",
            "config": config,
            "events": events,
            "msg": msg,
            "level": level,
            "page": page,
            "pages": max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE),
            "total": total,
            "status": status,
            "product": product,
            "products": products,
            "statuses": HISTORY_STATUSES,
            "filter_query": _filter_query(status, product),
            "has_filters": bool(filters),
        },
    )


@router.post("/history/clear")
def clear_history(
    request: Request,
    status: str = Form(""),
    product: str = Form(""),
) -> Response:
    status = status if status in HISTORY_STATUSES else ""
    filters = _filters(status, product)
    with request.app.state.session_factory() as session:
        count = session.scalar(select(func.count()).select_from(Event).where(*filters)) or 0
        matching = select(Event.id).where(*filters)
        session.execute(delete(Delivery).where(Delivery.event_id.in_(matching)))
        session.execute(delete(Event).where(*filters))
        session.commit()
    query = _filter_query(status, product)
    audit(request, "history.clear", None, f"{count} events{' (' + query + ')' if query else ''}")
    event_word = "event" if count == 1 else "events"
    target = f"/history?{query}" if query else "/history"
    return redirect(target, f"Cleared {count} {event_word}")


@router.post("/events/{event_id}/retry")
def retry_event(request: Request, event_id: int) -> Response:
    with request.app.state.session_factory() as session:
        event = session.get(Event, event_id)
        if event is None:
            raise HTTPException(status_code=404, detail="event not found")
        # Re-arm failed deliveries without touching an in-flight "sending" one.
        for delivery in event.deliveries:
            if delivery.status in {"pending", "failed"}:
                delivery.status = "pending"
                delivery.attempts = 0
                delivery.next_attempt_at = None
        event.status = "pending"
        event.attempts = 0
        session.commit()
    delivered, failed = request.app.state.runner.deliver_pending()
    return redirect(
        "/history",
        f"Retry finished: {delivered} delivered, {failed} failed",
        "info" if failed == 0 else "error",
    )
