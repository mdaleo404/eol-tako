"""Subscription CRUD routes."""

from __future__ import annotations

from fastapi import APIRouter, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import ValidationError

from ...config import (
    ConfigConflict,
    ConfigError,
    EventType,
    Subscription,
    with_subscription,
    without_subscription,
)
from ..common import (
    audit,
    catalog,
    empty_form,
    form_from_sub,
    form_values,
    load_config,
    parse_labels,
    parse_lead_days,
    redirect,
    render,
    slugify,
    unique_id,
    validate_product,
)

router = APIRouter()


@router.get("/subscriptions/new", response_class=HTMLResponse)
def new_subscription(request: Request) -> Response:
    try:
        loaded = load_config(request)
    except ConfigError as exc:
        return render(
            request,
            "error.html",
            {"title": "Configuration error", "error": str(exc)},
            status_code=500,
        )
    config = loaded.config
    return render(
        request,
        "form.html",
        {
            "active": "subscriptions",
            "config": config,
            "form": empty_form(config),
            "is_new": True,
            "catalog": catalog(request),
            "all_channels": sorted(config.channels),
            "event_types": list(EventType),
            "config_digest": loaded.digest,
        },
    )


@router.get("/subscriptions/{sub_id}/edit", response_class=HTMLResponse)
def edit_subscription(request: Request, sub_id: str) -> Response:
    try:
        loaded = load_config(request)
    except ConfigError as exc:
        return render(
            request,
            "error.html",
            {"title": "Configuration error", "error": str(exc)},
            status_code=500,
        )
    config = loaded.config
    sub = config.get_subscription(sub_id)
    if sub is None:
        raise HTTPException(status_code=404, detail="subscription not found")
    return render(
        request,
        "form.html",
        {
            "active": "subscriptions",
            "config": config,
            "form": form_from_sub(config, sub),
            "is_new": False,
            "catalog": catalog(request),
            "all_channels": sorted(config.channels),
            "event_types": list(EventType),
            "config_digest": loaded.digest,
        },
    )


def save_subscription(
    request: Request,
    *,
    is_new: bool,
    requested_id: str,
    product: str,
    cycle: str,
    name: str,
    events: list[str],
    lead_days: str,
    channels: list[str],
    enabled: bool,
    labels: str,
    config_digest: str,
) -> Response:
    try:
        loaded = load_config(request)
    except ConfigError as exc:
        return render(
            request,
            "error.html",
            {"title": "Configuration error", "error": str(exc)},
            status_code=500,
        )
    config = loaded.config
    if not is_new and config.get_subscription(requested_id) is None:
        raise HTTPException(status_code=404, detail="subscription not found")

    form = form_values(
        sub_id=requested_id,
        product=product,
        cycle=cycle,
        name=name,
        events=events,
        lead_days=lead_days,
        channels=channels,
        enabled=enabled,
        labels=labels,
    )

    def fail(message: str, status_code: int = 400) -> Response:
        return render(
            request,
            "form.html",
            {
                "active": "subscriptions",
                "config": config,
                "form": form,
                "is_new": is_new,
                "catalog": catalog(request),
                "all_channels": sorted(config.channels),
                "event_types": list(EventType),
                "config_digest": config_digest or loaded.digest,
                "error": message,
            },
            status_code=status_code,
        )

    validation_error = validate_product(request, product, cycle)
    if validation_error:
        return fail(validation_error)

    try:
        event_values = [EventType(value) for value in events]
    except ValueError:
        return fail("one or more event types are invalid")
    if not event_values:
        return fail("choose at least one event")

    try:
        leads = parse_lead_days(lead_days)
        if is_new:
            final_id = unique_id(
                config,
                slugify(requested_id or name or f"{product}-{cycle or 'all'}"),
            )
        else:
            final_id = requested_id
        sub = Subscription(
            id=final_id,
            product=product.strip(),
            cycle=cycle.strip() or None,
            name=name.strip() or None,
            events=event_values,
            lead_days=leads,
            channels=list(channels),
            enabled=enabled,
            labels=parse_labels(labels),
        )
    except (ValidationError, ValueError) as exc:
        return fail(str(exc))

    try:
        request.app.state.store.update(
            lambda cfg: with_subscription(cfg, sub),
            expected_digest=config_digest or None,
        )
    except ConfigConflict as exc:
        return fail(str(exc), status_code=409)
    except ConfigError as exc:
        return fail(str(exc))

    audit(request, "subscription.save", sub.id, sub.model_dump_json())
    refreshed = request.app.state.runner.refresh_product(sub.product)
    message = f"Saved {sub.display_name}"
    if not refreshed:
        message += "; lifecycle data will arrive with the next check"
    return redirect("/", message, "info" if refreshed else "warning")


@router.post("/subscriptions")
def create_subscription(
    request: Request,
    sub_id: str = Form(""),
    product: str = Form(...),
    cycle: str = Form(""),
    name: str = Form(""),
    events: list[str] = Form([]),
    lead_days: str = Form(""),
    channels: list[str] = Form([]),
    enabled: bool = Form(False),
    labels: str = Form(""),
    config_digest: str = Form(""),
) -> Response:
    return save_subscription(
        request,
        is_new=True,
        requested_id=sub_id,
        product=product,
        cycle=cycle,
        name=name,
        events=events,
        lead_days=lead_days,
        channels=channels,
        enabled=enabled,
        labels=labels,
        config_digest=config_digest,
    )


@router.post("/subscriptions/{sub_id}")
def update_subscription(
    request: Request,
    sub_id: str,
    product: str = Form(...),
    cycle: str = Form(""),
    name: str = Form(""),
    events: list[str] = Form([]),
    lead_days: str = Form(""),
    channels: list[str] = Form([]),
    enabled: bool = Form(False),
    labels: str = Form(""),
    config_digest: str = Form(""),
) -> Response:
    return save_subscription(
        request,
        is_new=False,
        requested_id=sub_id,
        product=product,
        cycle=cycle,
        name=name,
        events=events,
        lead_days=lead_days,
        channels=channels,
        enabled=enabled,
        labels=labels,
        config_digest=config_digest,
    )


@router.post("/subscriptions/{sub_id}/delete")
def delete_subscription(request: Request, sub_id: str, config_digest: str = Form("")) -> Response:
    try:
        request.app.state.store.update(
            lambda cfg: without_subscription(cfg, sub_id),
            expected_digest=config_digest or None,
        )
    except ConfigConflict as exc:
        return redirect("/", str(exc), "error")
    except ConfigError as exc:
        return redirect("/", str(exc), "error")
    audit(request, "subscription.delete", sub_id)
    return redirect("/", f"Deleted {sub_id}")
