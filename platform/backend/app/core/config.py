"""
Settings for the platform backend.

Reads the same .env as the legacy app (repo root), so both talk to the same
PostgreSQL database while the rewrite is in progress.
"""
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[4]
load_dotenv(REPO_ROOT / ".env")  # never overrides variables already set

_WEAK_SECRETS = {"", "change-me-in-production", "change-this-to-a-random-long-string"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    postgres_host: str = "127.0.0.1"
    postgres_port: int = 5432
    postgres_db: str = "monitor_machine"
    postgres_user: str = "admin"
    postgres_password: str = ""

    # Signs session tokens. Falls back to FLASK_SECRET so local dev works with
    # the existing .env; set its own value in production.
    platform_secret: str = ""
    flask_secret: str = ""

    session_days: int = 7
    two_factor_minutes: int = 5
    # Set to 0 only for plain http://localhost
    session_cookie_secure: bool = Field(default=True)

    @property
    def secret(self) -> str:
        s = self.platform_secret or self.flask_secret
        if s in _WEAK_SECRETS or len(s) < 32:
            raise RuntimeError(
                "PLATFORM_SECRET (or FLASK_SECRET) must be a random value of at least 32 characters "
                "(python -c \"import secrets; print(secrets.token_hex(32))\")")
        return s

    @property
    def database_url(self) -> str:
        from sqlalchemy.engine import URL
        return URL.create(
            "postgresql+psycopg2",
            username=self.postgres_user, password=self.postgres_password,
            host=self.postgres_host, port=self.postgres_port, database=self.postgres_db,
        ).render_as_string(hide_password=False)


@lru_cache
def get_settings() -> Settings:
    return Settings()
