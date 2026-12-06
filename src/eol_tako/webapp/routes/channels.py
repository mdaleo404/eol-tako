"""Notification channel routes."""

from __future__ import annotations

import os
from html import escape
from typing import Any

from fastapi import APIRouter, Form, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import ValidationError

from ...config import (
    ENV_RE,
    ChannelConfig,
    ConfigConflict,
    ConfigError,
    env_names,
    expand_env,
    resolved_channel_urls,
    with_channel,
    without_channel,
)
from ...delivery import redact
from ...secrets import SecretError
from ..common import audit, load_config, redirect, render, slugify
from ..recipes import RECIPES, BuiltChannel, Recipe, RecipeError, editable_recipe, secret_name

router = APIRouter()


def _recipe_for(channel_type: str) -> Recipe:
    recipe = RECIPES.get(channel_type)
    if recipe is None:
        raise RecipeError(f"unknown channel type {channel_type!r}")
    return recipe


def _form_values(form: Any, recipe: Recipe) -> dict[str, str]:
    return {field.key: str(form.get(f"{recipe.id}_{field.key}", "")) for field in recipe.fields}


def _is_enabled(form: Any) -> bool:
    return str(form.get("enabled", "")).lower() in {"1", "true", "on", "yes"}


def _draft_values(
    form: Any,
    recipe: Recipe,
    slug: str,
    *,
    editing: bool,
    existing: dict[str, str],
) -> dict[str, str]:
    values = _form_values(form, recipe)
    if editing:
        for field in recipe.fields:
            if field.secret and not values[field.key]:
                stored = secret_name(slug, field.key)
                if stored in existing:
                    values[field.key] = existing[stored]
    return values


def _channels_context(request: Request, *, edit: str = "", msg: str = "", level: str = "info") -> dict[str, Any]:
    loaded = load_config(request)
    config = loaded.config
    secrets = request.app.state.secrets.load()
    _resolved, errors = resolved_channel_urls(config, secrets=secrets)
    usage: dict[str, int] = {}
    for sub in config.subscriptions:
        for channel_name in config.channels_for(sub):
            usage[channel_name] = usage.get(channel_name, 0) + 1

    selected_type = "slack"
    form_name = ""
    form_description = ""
    form_enabled = True
    editing = ""
    values: dict[str, str] = {}
    secret_configured = False
    selected = config.channels.get(edit) if edit else None
    if selected is not None:
        recipe = editable_recipe(edit, selected.apprise)
        selected_type = recipe.id
        values = recipe.parse(selected.apprise) or {}
        form_name = edit
        form_description = selected.description or ""
        form_enabled = selected.enabled
        editing = edit
        secret_configured = bool(ENV_RE.search(selected.apprise))

    channel_rows = [
        {
            "name": name,
            "channel": channel,
            "recipe": editable_recipe(name, channel.apprise),
            "usage": usage.get(name, 0),
            "error": errors.get(name),
        }
        for name, channel in config.channels.items()
    ]
    return {
        "active": "channels",
        "config": config,
        "channels": config.channels,
        "channel_rows": channel_rows,
        "channel_errors": errors,
        "usage": usage,
        "config_digest": loaded.digest,
        "recipes": list(RECIPES.values()),
        "selected_type": selected_type,
        "form_name": form_name,
        "form_description": form_description,
        "form_enabled": form_enabled,
        "form_values": values,
        "editing": editing,
        "secret_configured": secret_configured,
        "msg": msg,
        "level": level,
    }


@router.get("/channels", response_class=HTMLResponse)
def channels(request: Request, edit: str = "", msg: str = "", level: str = "info") -> Response:
    try:
        context = _channels_context(request, edit=edit, msg=msg, level=level)
    except (ConfigError, SecretError) as exc:
        return render(
            request,
            "error.html",
            {"title": "Configuration error", "error": str(exc)},
            status_code=500,
        )
    return render(request, "channels.html", context)


@router.post("/channels")
async def save_channel(request: Request) -> Response:
    form = await request.form()
    name = str(form.get("name", "")).strip()
    editing = str(form.get("editing", "")).strip()
    channel_type = str(form.get("channel_type", "custom"))
    description = str(form.get("description", "")).strip()
    enabled = _is_enabled(form)
    digest = str(form.get("config_digest", ""))
    slug = slugify(editing or name)

    try:
        if not name:
            raise RecipeError("Channel name is required")
        recipe = _recipe_for(channel_type)
        existing_secrets = request.app.state.secrets.load()
        values = _draft_values(form, recipe, slug, editing=bool(editing), existing=existing_secrets)
        existing_channel = load_config(request).config.channels.get(slug) if editing else None
        if editing and existing_channel is not None and recipe.id in {"slack", "discord"} and not values["webhook"]:
            built = BuiltChannel(existing_channel.apprise, {})
        else:
            built = recipe.build(slug, values)
        channel = ChannelConfig(
            apprise=built.apprise,
            enabled=enabled,
            description=description or None,
        )
        request.app.state.store.update(
            lambda cfg: with_channel(cfg, slug, channel),
            expected_digest=digest or None,
        )
        try:
            request.app.state.secrets.set(built.secrets)
        except SecretError as exc:
            audit(request, "channel.save", None, name)
            return redirect("/channels", f"Saved {name}, but could not store its secrets: {exc}", "error")
    except (ConfigConflict, ConfigError, SecretError, ValidationError, RecipeError, ValueError) as exc:
        return redirect("/channels", str(exc), "error")
    audit(request, "channel.save", None, name)
    return redirect("/channels", f"Saved channel {name}")


@router.post("/channels/{name}/delete")
def delete_channel(request: Request, name: str, config_digest: str = Form("")) -> Response:
    try:
        loaded = load_config(request)
        channel = loaded.config.channels.get(name)
        if channel is None:
            return redirect("/channels", f"Unknown channel {name!r}", "error")
        updated = request.app.state.store.update(
            lambda cfg: without_channel(cfg, name),
            expected_digest=config_digest or None,
        )
        removed_names = env_names(channel.apprise)
        still_used: set[str] = set()
        for other in updated.config.channels.values():
            still_used.update(env_names(other.apprise))
        request.app.state.secrets.delete(removed_names - still_used)
    except (ConfigConflict, ConfigError, SecretError) as exc:
        return redirect("/channels", str(exc), "error")
    audit(request, "channel.delete", None, name)
    return redirect("/channels", f"Deleted channel {name}")


@router.post("/channels/test")
async def test_draft_channel(request: Request) -> Response:
    form = await request.form()
    name = str(form.get("name", "")).strip() or "channel"
    editing = str(form.get("editing", "")).strip()
    channel_type = str(form.get("channel_type", "custom"))
    is_htmx = request.headers.get("HX-Request") == "true"

    def respond(message: str, level: str) -> Response:
        if is_htmx:
            return HTMLResponse(f'<span class="flash flash-{level}">{escape(message)}</span>')
        return redirect("/channels", message, level)

    try:
        recipe = _recipe_for(channel_type)
        existing = request.app.state.secrets.load()
        slug = slugify(editing or name)
        values = _draft_values(form, recipe, slug, editing=bool(editing), existing=existing)
        existing_channel = load_config(request).config.channels.get(slug) if editing else None
        if editing and existing_channel is not None and recipe.id in {"slack", "discord"} and not values["webhook"]:
            built = BuiltChannel(existing_channel.apprise, {})
        else:
            built = recipe.build(slug, values)
        draft_env = {**os.environ, **built.secrets}
        url = expand_env(built.apprise, env=draft_env, secrets=existing)
    except (ConfigError, SecretError, RecipeError, ValueError) as exc:
        return respond(str(exc), "error")
    try:
        request.app.state.notifier.send(
            channel=name,
            url=url,
            title="eol-tako test notification",
            body=f"This is a test from eol-tako for the {name!r} channel.",
        )
    except Exception as exc:
        secrets = {url: name, **{value: key for key, value in built.secrets.items()}}
        return respond(f"Test failed: {redact(str(exc), secrets)}", "error")
    return respond(f"Test sent through {name}", "info")


@router.post("/channels/{name}/test")
def test_channel(request: Request, name: str) -> Response:
    is_htmx = request.headers.get("HX-Request") == "true"

    def respond(message: str, level: str) -> Response:
        if is_htmx:
            return HTMLResponse(f'<span class="flash flash-{level}">{escape(message)}</span>')
        return redirect("/channels", message, level)

    try:
        config = load_config(request).config
        secrets = request.app.state.secrets.load()
    except (ConfigError, SecretError) as exc:
        return respond(str(exc), "error")
    channel = config.channels.get(name)
    if channel is None:
        return respond(f"Unknown channel {name!r}", "error")
    try:
        url = expand_env(channel.apprise, secrets=secrets)
    except ConfigError as exc:
        return respond(f"Channel {name!r} is not configured: {exc}", "error")
    try:
        request.app.state.notifier.send(
            channel=name,
            url=url,
            title="eol-tako test notification",
            body=f"This is a test from eol-tako for the {name!r} channel.",
        )
    except Exception as exc:
        return respond(f"Test failed: {redact(str(exc), {url: name})}", "error")
    return respond(f"Test sent through {name}", "info")
