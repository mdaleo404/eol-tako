"""Channel setup recipes.

A recipe turns the few values a person knows (a webhook URL, a bot token, an
SMTP host) into a valid Apprise URL with the credentials replaced by
``${TOKEN}`` references. The values go to the secrets sidecar; the template goes
to ``subscriptions.yaml``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import quote, unquote, urlsplit

from ..config import env_names

SECRET_PREFIX = "EOL_TAKO_CHANNEL"  # noqa: S105 - a name prefix, not a credential
TELEGRAM_TOKEN_RE = re.compile(r"^[0-9]+:[A-Za-z0-9_-]+$")


class RecipeError(ValueError):
    """A recipe input is missing or not in the expected shape."""


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    placeholder: str = ""
    required: bool = True
    secret: bool = False
    help: str = ""
    help_url: str | None = None
    input_type: str = "text"
    default: str = ""
    options: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class BuiltChannel:
    apprise: str
    secrets: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Recipe:
    id: str
    label: str
    summary: str
    fields: tuple[Field, ...]
    help_url: str | None = None

    def build(self, slug: str, values: Mapping[str, str]) -> BuiltChannel:
        raise NotImplementedError

    def parse(self, apprise: str) -> dict[str, str] | None:
        return None


def secret_name(slug: str, key: str) -> str:
    base = re.sub(r"[^A-Za-z0-9]+", "_", slug).strip("_").upper() or "CHANNEL"
    return f"{SECRET_PREFIX}_{base}_{key.upper()}"


def _token(name: str) -> str:
    return "${" + name + "}"


def _value(values: Mapping[str, str], field: Field) -> str:
    value = (values.get(field.key) or "").strip()
    if field.required and not value:
        raise RecipeError(f"{field.label} is required")
    if "\n" in value or "\r" in value:
        raise RecipeError(f"{field.label} must not contain a newline")
    return value


def _origin(value: str, label: str) -> tuple[str, str]:
    parsed = urlsplit(value.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise RecipeError(f"{label} must be an http:// or https:// URL")
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise RecipeError(f"{label} must be the server origin without a path, query, or fragment")
    scheme = "https" if parsed.scheme == "https" else "http"
    netloc = parsed.netloc
    return scheme, netloc


class SlackRecipe(Recipe):
    def __init__(self) -> None:
        super().__init__(
            id="slack",
            label="Slack",
            summary="Paste an incoming webhook URL from your Slack workspace.",
            fields=(
                Field(
                    key="webhook",
                    label="Slack webhook URL",
                    placeholder="https://hooks.slack.com/services/T000/B000/XXXX",
                    input_type="url",
                    secret=True,
                    help="Slack → Apps → Incoming Webhooks → Add New Webhook",
                    help_url="https://api.slack.com/messaging/webhooks",
                ),
            ),
            help_url="https://api.slack.com/messaging/webhooks",
        )

    def build(self, slug: str, values: Mapping[str, str]) -> BuiltChannel:
        field = self.fields[0]
        raw = _value(values, field)
        parsed = urlsplit(raw)
        if parsed.scheme != "https" or parsed.hostname != "hooks.slack.com":
            raise RecipeError("Paste the https://hooks.slack.com/services/... webhook URL")
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) != 4 or parts[0] != "services":
            raise RecipeError("The Slack webhook URL is incomplete")
        names = [secret_name(slug, f"t{index}") for index in range(1, 4)]
        template = f"slack://{_token(names[0])}/{_token(names[1])}/{_token(names[2])}"
        return BuiltChannel(template, dict(zip(names, parts[1:], strict=True)))

    def parse(self, apprise: str) -> dict[str, str] | None:
        if not apprise.startswith("slack://"):
            return None
        return {"webhook": ""}


class DiscordRecipe(Recipe):
    def __init__(self) -> None:
        super().__init__(
            id="discord",
            label="Discord",
            summary="Paste a channel webhook URL from Discord.",
            fields=(
                Field(
                    key="webhook",
                    label="Discord webhook URL",
                    placeholder="https://discord.com/api/webhooks/123.../token",
                    input_type="url",
                    secret=True,
                    help="Server settings → Integrations → Webhooks → Copy Webhook URL",
                    help_url="https://support.discord.com/hc/articles/228383668",
                ),
            ),
            help_url="https://support.discord.com/hc/articles/228383668",
        )

    def build(self, slug: str, values: Mapping[str, str]) -> BuiltChannel:
        raw = _value(values, self.fields[0])
        parsed = urlsplit(raw)
        if parsed.scheme != "https" or parsed.hostname not in {"discord.com", "discordapp.com"}:
            raise RecipeError("Paste the https://discord.com/api/webhooks/... webhook URL")
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) != 4 or parts[:2] != ["api", "webhooks"]:
            raise RecipeError("The Discord webhook URL is incomplete")
        name = secret_name(slug, "token")
        return BuiltChannel(f"discord://{parts[2]}/{_token(name)}", {name: parts[3]})

    def parse(self, apprise: str) -> dict[str, str] | None:
        if not apprise.startswith("discord://"):
            return None
        return {"webhook": ""}


class TelegramRecipe(Recipe):
    def __init__(self) -> None:
        super().__init__(
            id="telegram",
            label="Telegram",
            summary="Create a bot with BotFather, then send it a message.",
            fields=(
                Field(
                    key="token",
                    label="Bot token",
                    placeholder="123456789:AA...",
                    secret=True,
                    help="Talk to @BotFather and copy the bot token.",
                    help_url="https://t.me/BotFather",
                ),
                Field(
                    key="chat",
                    label="Chat ID",
                    placeholder="-1001234567890 or @channel",
                    help="Send the bot a message, then copy the chat id from getUpdates.",
                    help_url="https://core.telegram.org/bots/api#getupdates",
                ),
            ),
            help_url="https://t.me/BotFather",
        )

    def build(self, slug: str, values: Mapping[str, str]) -> BuiltChannel:
        token = _value(values, self.fields[0])
        chat = _value(values, self.fields[1])
        if not TELEGRAM_TOKEN_RE.match(token):
            raise RecipeError("The Telegram bot token looks wrong (expected 123456:ABC...)")
        if " " in chat or "/" in chat:
            raise RecipeError("The Telegram chat ID must not contain spaces or slashes")
        name = secret_name(slug, "token")
        return BuiltChannel(f"tgram://{_token(name)}/{chat}", {name: token})

    def parse(self, apprise: str) -> dict[str, str] | None:
        match = re.match(r"^tgram://[^/]+/(?P<chat>.+)$", apprise)
        if not match:
            return None
        return {"token": "", "chat": match.group("chat")}


class EmailRecipe(Recipe):
    def __init__(self) -> None:
        super().__init__(
            id="email",
            label="Email",
            summary="Send through an SMTP server. The password stays in the sidecar.",
            fields=(
                Field(key="host", label="SMTP host", placeholder="smtp.example.com"),
                Field(key="port", label="Port", placeholder="587", input_type="number", default="587"),
                Field(
                    key="secure",
                    label="Security",
                    input_type="select",
                    default="starttls",
                    options=(("starttls", "STARTTLS (usually 587)"), ("ssl", "SSL (usually 465)")),
                ),
                Field(key="user", label="Username", placeholder="alerts@example.com"),
                Field(key="password", label="Password", secret=True, placeholder="SMTP password"),
                Field(key="to", label="Send to", placeholder="you@example.com", input_type="email"),
            ),
            help_url="https://github.com/caronc/apprise/wiki/Notify_email",
        )

    def build(self, slug: str, values: Mapping[str, str]) -> BuiltChannel:
        host = _value(values, self.fields[0])
        if "/" in host or "://" in host:
            raise RecipeError("SMTP host must be a hostname, not a URL")
        port = _value(values, self.fields[1])
        if not port.isdigit() or not 1 <= int(port) <= 65535:
            raise RecipeError("SMTP port must be a number between 1 and 65535")
        secure = _value(values, self.fields[2])
        if secure not in {"starttls", "ssl"}:
            raise RecipeError("Choose STARTTLS or SSL")
        user = _value(values, self.fields[3])
        password = _value(values, self.fields[4])
        recipient = _value(values, self.fields[5])
        if "@" not in recipient:
            raise RecipeError("Send-to must be an email address")
        name = secret_name(slug, "password")
        scheme = "mailtos" if secure == "ssl" else "mailto"
        user_part = quote(user, safe="")
        recipient_part = quote(recipient, safe="@")
        template = f"{scheme}://{user_part}:{_token(name)}@{host}:{port}/{recipient_part}"
        return BuiltChannel(template, {name: password})

    def parse(self, apprise: str) -> dict[str, str] | None:
        match = re.match(
            r"^(?P<scheme>mailtos?)://(?P<user>[^:@/]*)(?::[^@/]*)?@(?P<host>[^:/]+)(?::(?P<port>\d+))?/(?P<to>[^?]+)",
            apprise,
        )
        if not match:
            return None
        return {
            "host": match.group("host"),
            "port": match.group("port") or "587",
            "secure": "ssl" if match.group("scheme") == "mailtos" else "starttls",
            "user": unquote(match.group("user")),
            "password": "",
            "to": unquote(match.group("to")),
        }


class NtfyRecipe(Recipe):
    def __init__(self) -> None:
        super().__init__(
            id="ntfy",
            label="ntfy",
            summary="Publish to a topic on ntfy.sh or your own server.",
            fields=(
                Field(
                    key="server",
                    label="Server",
                    placeholder="https://ntfy.sh",
                    input_type="url",
                    default="https://ntfy.sh",
                ),
                Field(
                    key="topic",
                    label="Topic",
                    placeholder="my-eol-alerts",
                    secret=True,
                    help="Treat the topic like a password: anyone who knows it can subscribe.",
                ),
            ),
            help_url="https://docs.ntfy.sh/",
        )

    def build(self, slug: str, values: Mapping[str, str]) -> BuiltChannel:
        scheme, netloc = _origin(_value(values, self.fields[0]), "ntfy server")
        topic = _value(values, self.fields[1])
        if "/" in topic or " " in topic:
            raise RecipeError("The ntfy topic must not contain spaces or slashes")
        name = secret_name(slug, "topic")
        apprise_scheme = "ntfys" if scheme == "https" else "ntfy"
        return BuiltChannel(f"{apprise_scheme}://{netloc}/{_token(name)}", {name: topic})

    def parse(self, apprise: str) -> dict[str, str] | None:
        match = re.match(r"^(?P<scheme>ntfys?)://(?P<netloc>[^/]+)/[^/]+", apprise)
        if not match:
            return None
        scheme = "https" if match.group("scheme") == "ntfys" else "http"
        return {"server": f"{scheme}://{match.group('netloc')}", "topic": ""}


class GotifyRecipe(Recipe):
    def __init__(self) -> None:
        super().__init__(
            id="gotify",
            label="Gotify",
            summary="Send to a Gotify application token on your server.",
            fields=(
                Field(
                    key="server",
                    label="Server",
                    placeholder="https://gotify.example.com",
                    input_type="url",
                    default="https://gotify.example.com",
                ),
                Field(key="token", label="Application token", secret=True, placeholder="A..."),
            ),
            help_url="https://gotify.net/docs/pushmsg",
        )

    def build(self, slug: str, values: Mapping[str, str]) -> BuiltChannel:
        scheme, netloc = _origin(_value(values, self.fields[0]), "Gotify server")
        token = _value(values, self.fields[1])
        name = secret_name(slug, "token")
        apprise_scheme = "gotifys" if scheme == "https" else "gotify"
        return BuiltChannel(f"{apprise_scheme}://{netloc}/{_token(name)}", {name: token})

    def parse(self, apprise: str) -> dict[str, str] | None:
        match = re.match(r"^(?P<scheme>gotifys?)://(?P<netloc>[^/]+)/[^/]+", apprise)
        if not match:
            return None
        scheme = "https" if match.group("scheme") == "gotifys" else "http"
        return {"server": f"{scheme}://{match.group('netloc')}", "token": ""}


class CustomRecipe(Recipe):
    def __init__(self) -> None:
        super().__init__(
            id="custom",
            label="Custom Apprise URL",
            summary="Advanced: paste any Apprise URL; use ${VAR} for a secret.",
            fields=(
                Field(
                    key="apprise",
                    label="Apprise URL",
                    placeholder="json://example.com/hook or ${MY_WEBHOOK}",
                    help="Any Apprise URL. Secrets may be stored in the sidecar.",
                ),
            ),
            help_url="https://github.com/caronc/apprise/wiki",
        )

    def build(self, slug: str, values: Mapping[str, str]) -> BuiltChannel:
        del slug
        value = _value(values, self.fields[0])
        if any(character.isspace() for character in value):
            raise RecipeError("The Apprise URL must not contain whitespace")
        return BuiltChannel(value)

    def parse(self, apprise: str) -> dict[str, str] | None:
        return {"apprise": apprise}


RECIPES: dict[str, Recipe] = {
    recipe.id: recipe
    for recipe in (
        SlackRecipe(),
        DiscordRecipe(),
        TelegramRecipe(),
        EmailRecipe(),
        NtfyRecipe(),
        GotifyRecipe(),
        CustomRecipe(),
    )
}


def editable_recipe(slug: str, apprise: str) -> Recipe:
    """The recipe to use in the edit form.

    A hand-written channel may use arbitrary environment names such as
    ``${SMTP_PASS}``. Opening that through the Email recipe would generate a
    different sidecar key and lose the value, so fall back to the raw custom
    editor unless every token belongs to this channel's managed namespace.
    """

    names = env_names(apprise)
    prefix = secret_name(slug, "")
    if not names or all(name.startswith(prefix) for name in names):
        return recipe_from_apprise(apprise)
    return RECIPES["custom"]


def recipe_from_apprise(apprise: str) -> Recipe:
    if apprise.startswith("slack://"):
        return RECIPES["slack"]
    if apprise.startswith("discord://"):
        return RECIPES["discord"]
    if apprise.startswith("tgram://"):
        return RECIPES["telegram"]
    if apprise.startswith(("mailto://", "mailtos://")):
        return RECIPES["email"]
    if apprise.startswith(("ntfy://", "ntfys://")):
        return RECIPES["ntfy"]
    if apprise.startswith(("gotify://", "gotifys://")):
        return RECIPES["gotify"]
    return RECIPES["custom"]
