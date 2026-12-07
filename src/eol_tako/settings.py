"""Runtime settings, read from the environment with the ``EOL_TAKO_`` prefix."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuration for the process, not for the subscriptions file."""

    model_config = SettingsConfigDict(
        env_prefix="EOL_TAKO_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    config_path: Path = Path("subscriptions.yaml")
    secrets_path: Path | None = None
    database_url: str = "sqlite:///./data/eol-tako.db"
    retention_days: int = 90
    log_level: str = "INFO"

    enable_scheduler: bool = True
    base_url: str = ""
    heartbeat_url: str | None = None

    trust_proxy_auth: bool = False
    proxy_user_header: str = "Remote-User"
    proxy_secret_header: str = "X-Proxy-Secret"  # noqa: S105 - header name, not a credential
    proxy_secret: str | None = None

    user_agent: str = "eol-tako/0.1 (+https://github.com/)"
    api_root: str = "https://endoflife.date/api"

    @property
    def resolved_secrets_path(self) -> Path:
        return self.secrets_path or self.config_path.with_name("secrets.env")

    @property
    def cookie_secure(self) -> bool:
        return self.base_url.startswith("https://")


@lru_cache
def get_settings() -> Settings:
    return Settings()
