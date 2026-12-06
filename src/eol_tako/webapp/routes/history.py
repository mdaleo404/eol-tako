"""Notification history and retry routes."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from sqlalchemy import delete, func, select
from sqlalchemy.orm import selectinload

from ...config import ConfigError
from ...models import Delivery, Event
from ..common import audit, load_config, redirect, render

router = APIRouter()


@router.get("/history", response_class=HTMLResponse)
def history(request: Request, msg: str = "", level: str = "info") -> Response:
    try:
        config = load_config(request).config
    except ConfigError as exc:
        return render(
            request,
            "error.html",
            {"title": "Configuration error", "error": str(exc)},
            status_code=500,
        )
    with request.app.state.session_factory() as session:
        events = session.scalars(
            select(Event).options(selectinload(Event.deliveries)).order_by(Event.created_at.desc()).limit(200)
        ).all()
    return render(
        request,
        "history.html",
        {
            "active": "history",
            "config": config,
            "events": events,
            "msg": msg,
            "level": level,
        },
    )


@router.post("/history/clear")
def clear_history(request: Request) -> Response:
    with request.app.state.session_factory() as session:
        count = session.scalar(select(func.count()).select_from(Event)) or 0
        session.execute(delete(Delivery))
        session.execute(delete(Event))
        session.commit()
    audit(request, "history.clear", None, f"{count} events")
    event_word = "event" if count == 1 else "events"
    return redirect("/history", f"Cleared {count} {event_word}")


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
