"""
App configuration.

Every setting is read from environment variables, or from the local .env
file during development (copy .env.example to .env to get started).
There are no hardcoded values here: if a setting is missing, the app
refuses to start and names the missing variable.
"""

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    redis_url: str

    jwt_secret: str
    webhook_secret: str

    # Turns on the POST /api/eval/actors test hook.
    eval_enabled: bool

    @field_validator("database_url")
    @classmethod
    def use_asyncpg_driver(cls, url: str) -> str:
        # Hosting providers like Render give a plain "postgres://..." URL.
        # SQLAlchemy needs the async driver named in the URL, so we rewrite it.
        for prefix in ("postgres://", "postgresql://"):
            if url.startswith(prefix):
                return "postgresql+asyncpg://" + url[len(prefix):]
        return url


settings = Settings()
