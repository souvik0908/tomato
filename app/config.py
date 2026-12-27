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

    # Dispatch: search these radii around the restaurant, in order, until a
    # free rider is found. In .env as a JSON list, e.g. [3000,5000,8000].
    dispatch_radii_meters: list[int] = Field(min_length=1)
    # A rider has this long to accept an offer before it moves to the next rider.
    offer_timeout_seconds: int
    # How often READY orders still without a rider are dispatched again.
    # Must divide 60 (it's also the schedule of the job that does it).
    dispatch_retry_seconds: int
    # Batching: a rider still heading to their (only) order's restaurant may get
    # a second order whose restaurant is within BATCH_PICKUP_METERS of it, if it
    # adds at most BATCH_MAX_DETOUR_METERS to their trip. Off = plain nearest rider.
    batching_enabled: bool
    batch_pickup_meters: float = Field(gt=0)
    batch_max_detour_meters: float = Field(ge=0)
    # Surge: an area within SURGE_AREA_METERS of a restaurant is surging when its
    # waiting READY orders >= SURGE_RATIO x its idle online riders. Then, if
    # nobody is found in the normal radii, SURGE_EXTRA_RADIUS_METERS is searched too.
    surge_enabled: bool
    surge_area_meters: float = Field(gt=0)
    surge_ratio: float = Field(gt=0)
    surge_extra_radius_meters: float = Field(gt=0)
    # Run the queue worker inside the API process (for hosts without separate
    # worker services, e.g. Render's free tier) instead of as its own process.
    run_worker_in_api: bool

    # Live tracking ETA: straight-line distance, stretched by the road factor
    # (roads aren't straight), at this average speed.
    eta_speed_kmh: float = Field(gt=0)
    eta_road_factor: float = Field(ge=1)
    # An idle tracking stream sends a heartbeat this often, so proxies don't
    # close it and clients can tell the connection is alive.
    track_heartbeat_seconds: int = Field(gt=0)

    # AI support: any OpenAI-compatible chat API. Empty key = no LLM; answers
    # are then built from templates (the same facts, just less conversational).
    openai_api_key: str
    openai_base_url: str
    openai_model: str
    llm_timeout_seconds: float = Field(gt=0)
    # Most tool-calling rounds per question before giving up on the LLM.
    support_max_tool_rounds: int = Field(ge=1)
    # Most earlier conversation messages a client may send with a question.
    support_max_history: int = Field(ge=0)

    # Delay classification: how long each stage may take before the order
    # counts as late (minutes). Delivery may take the ETA plus the slack.
    delay_payment_minutes: float = Field(gt=0)
    delay_accept_minutes: float = Field(gt=0)
    delay_cooking_minutes: float = Field(gt=0)
    delay_assign_minutes: float = Field(gt=0)
    delay_pickup_minutes: float = Field(gt=0)
    delay_delivery_slack_minutes: float = Field(ge=0)

    # Rate limiting: requests per minute per caller, per group (see app/rate_limit.py).
    rate_limit_enabled: bool
    rate_limit_default_per_minute: int = Field(ge=1)
    rate_limit_pings_per_minute: int = Field(ge=1)
    rate_limit_support_per_minute: int = Field(ge=1)
    # Login and register, counted per IP.
    rate_limit_auth_per_minute: int = Field(ge=1)

    # Turns on the POST /api/eval/actors test hook.
    eval_enabled: bool
    # Lifetime of access tokens handed out by the eval hook (longer than normal,
    # so automated test runs don't hit expired tokens halfway through).
    eval_token_minutes: int
    # Eval actors are placed randomly within this distance of the "near" point.
    eval_spread_meters: int
    # Most actors of each type (riders, restaurants, customers) one eval request may create.
    eval_max_actors_per_type: int
    # Fixed demo logins (a customer, a restaurant, a rider) created at startup, for
    # reviewers of a deployment. They all use DEMO_PASSWORD, which is meant to be public.
    demo_accounts_enabled: bool
    demo_password: str = Field(min_length=8)

    @field_validator("dispatch_retry_seconds")
    @classmethod
    def divides_a_minute(cls, seconds: int) -> int:
        if seconds < 1 or 60 % seconds:
            raise ValueError("must divide 60 (e.g. 5, 10, 15, 30)")
        return seconds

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
