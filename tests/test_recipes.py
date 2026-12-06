from __future__ import annotations

import re

import apprise
import pytest

from eol_tako.config import ENV_RE, expand_env
from eol_tako.webapp.recipes import (
    RECIPES,
    RecipeError,
    editable_recipe,
    recipe_from_apprise,
    secret_name,
)


def _resolved(recipe_id: str, slug: str, values: dict[str, str]) -> str:
    built = RECIPES[recipe_id].build(slug, values)
    return expand_env(built.apprise, env=built.secrets)


def test_secret_names_are_valid_environment_names() -> None:
    names = [
        secret_name("ops-slack", "t1"),
        secret_name("My Channel.1", "password"),
        secret_name("", "token"),
    ]
    assert all(ENV_RE.fullmatch("${" + name + "}") for name in names)
    assert names[0] == "EOL_TAKO_CHANNEL_OPS_SLACK_T1"


def test_slack_webhook_becomes_a_valid_apprise_url() -> None:
    url = _resolved(
        "slack",
        "ops",
        {"webhook": "https://hooks.slack.com/services/T000/B000/XXXX"},
    )
    assert url.startswith("slack://")
    assert apprise.Apprise().add(url)


def test_slack_rejects_a_non_webhook_url() -> None:
    with pytest.raises(RecipeError, match="hooks.slack.com"):
        RECIPES["slack"].build("ops", {"webhook": "https://example.com/hook"})


def test_discord_webhook_becomes_a_valid_apprise_url() -> None:
    url = _resolved(
        "discord",
        "ops",
        {"webhook": "https://discord.com/api/webhooks/123456789/tokenvalue"},
    )
    assert url == "discord://123456789/tokenvalue"
    assert apprise.Apprise().add(url)


def test_telegram_bot_and_chat_become_a_valid_apprise_url() -> None:
    url = _resolved(
        "telegram",
        "ops",
        {"token": "123456:ABC-DEF", "chat": "-1001234567890"},
    )
    assert url == "tgram://123456:ABC-DEF/-1001234567890"
    assert apprise.Apprise().add(url)


def test_telegram_rejects_a_malformed_bot_token() -> None:
    with pytest.raises(RecipeError, match="bot token"):
        RECIPES["telegram"].build("ops", {"token": "not-a-token", "chat": "123"})


def test_email_builds_a_valid_apprise_url_and_round_trips() -> None:
    values = {
        "host": "smtp.example.com",
        "port": "587",
        "secure": "starttls",
        "user": "alerts@example.com",
        "password": "p@ss word",
        "to": "you@example.com",
    }
    url = _resolved("email", "ops", values)
    assert url.startswith("mailto://")
    assert apprise.Apprise().add(url)
    assert RECIPES["email"].parse("mailto://alerts%40example.com:secret@smtp.example.com:587/you@example.com") == {
        "host": "smtp.example.com",
        "port": "587",
        "secure": "starttls",
        "user": "alerts@example.com",
        "password": "",
        "to": "you@example.com",
    }


def test_ntfy_and_gotify_build_valid_apprise_urls() -> None:
    ntfy = _resolved("ntfy", "ops", {"server": "https://ntfy.sh", "topic": "eol-alerts"})
    gotify = _resolved("gotify", "ops", {"server": "https://gotify.example.com", "token": "abc"})

    assert ntfy == "ntfys://ntfy.sh/eol-alerts"
    assert gotify == "gotifys://gotify.example.com/abc"
    assert apprise.Apprise().add(ntfy)
    assert apprise.Apprise().add(gotify)


def test_custom_url_is_kept_verbatim() -> None:
    built = RECIPES["custom"].build("ops", {"apprise": "${MY_WEBHOOK}"})
    assert built.apprise == "${MY_WEBHOOK}"
    assert built.secrets == {}


@pytest.mark.parametrize(
    ("apprise_url", "recipe_id"),
    [
        ("slack://a/b/c", "slack"),
        ("discord://a/b", "discord"),
        ("tgram://a/b", "telegram"),
        ("mailto://a:b@c/d", "email"),
        ("mailtos://a:b@c/d", "email"),
        ("ntfy://host/topic", "ntfy"),
        ("ntfys://host/topic", "ntfy"),
        ("gotify://host/token", "gotify"),
        ("gotifys://host/token", "gotify"),
        ("json://host/path", "custom"),
    ],
)
def test_recipe_is_inferred_from_the_saved_url(apprise_url: str, recipe_id: str) -> None:
    assert recipe_from_apprise(apprise_url).id == recipe_id


def test_hand_written_tokens_open_in_the_custom_editor() -> None:
    assert editable_recipe("email", "mailto://${SMTP_USER}:${SMTP_PASS}@smtp.example.com").id == "custom"
    assert editable_recipe("ops", "${SLACK_WEBHOOK}").id == "custom"


def test_wizard_managed_tokens_keep_their_recipe() -> None:
    token = secret_name("ops-slack", "t1")
    assert editable_recipe("ops-slack", f"slack://${{{token}}}/${{{secret_name('ops-slack', 't2')}}}/x").id == "slack"


def test_every_recipe_has_a_unique_key_and_label() -> None:
    assert len(RECIPES) == 7
    for recipe in RECIPES.values():
        keys = [field.key for field in recipe.fields]
        assert len(keys) == len(set(keys))
        assert all(re.match(r"^[a-z][a-z0-9_]*$", key) for key in keys)
