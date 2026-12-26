"""
App configuration.

Every setting is read from environment variables, or from the local .env
file during development (copy .env.example to .env to get started).
There are no hardcoded values here: if a setting is missing, the app
refuses to start and names the missing variable.
"""

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    redis_url: str

    # Auth: access tokens are short-lived JWTs; refresh tokens are long-lived
    # random strings stored (hashed) in the database.
    # At least 32 characters: a short secret can be brute-forced, and anyone
    # who knows it can forge tokens for any user, including admins.
    jwt_secret: str = Field(min_length=32)
    jwt_access_minutes: int
    jwt_refresh_days: int

    # The admin account created at startup if it doesn't exist yet.
    admin_email: str
    admin_password: str

    # Payment webhooks are signed with this secret.
    webhook_secret: str
    # A webhook whose signed timestamp is further than this from "now" (either
    # way) is rejected, so a captured request can't be replayed later.
    webhook_tolerance_seconds: int

    # A rider who hasn't sent a location ping for this many seconds is offline
    # and isn't offered orders.
    rider_offline_seconds: int

    # Turns on the POST /api/eval/actors test hook.
    eval_enabled: bool
    # Lifetime of access tokens handed out by the eval hook (longer than normal,
    # so automated test runs don't hit expired tokens halfway through).
    eval_token_minutes: int
    # Eval actors are placed randomly within this distance of the "near" point.
    eval_spread_meters: int
    # Most actors of each type (riders, restaurants, customers) one eval request may create.
    eval_max_actors_per_type: int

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
