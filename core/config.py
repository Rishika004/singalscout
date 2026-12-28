"""Settings shared by the API, workers and scheduler.

Values come from environment variables (and a local, gitignored `.env`).
Defaults are for local development only.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    env: str = "dev"
    log_level: str = "INFO"

    # PostgreSQL 16 + pgvector
    database_url: str = (
        "postgresql+psycopg://signalscout:signalscout@localhost:5433/signalscout"
    )

    # Redis 7: Celery broker/result backend, cache, rate limits
    redis_url: str = "redis://localhost:6379/0"

    # S3-compatible object storage (MinIO in dev) for raw HTML snapshots
    s3_endpoint_url: str | None = "http://localhost:9000"
    s3_access_key: str = "signalscout"
    s3_secret_key: SecretStr = SecretStr("signalscout-dev-secret")
    s3_region: str = "us-east-1"
    s3_bucket: str = "signalscout-snapshots"

    # Fernet key used to encrypt integration credentials at rest (§11).
    secret_key: SecretStr | None = None

    # CORS origin(s) for the web app, comma separated
    web_origins: str = "http://localhost:3000"

    # Headless render for JS-only sites (needs `pip install playwright && playwright install
    # chromium`; off by default to keep the image small).
    playwright_enabled: bool = False

    # Worker heartbeat: readiness fails if the last beat-driven heartbeat is older.
    heartbeat_interval_s: float = 15.0
    heartbeat_max_age_s: float = 60.0

    @property
    def web_origin_list(self) -> list[str]:
        return [o.strip() for o in self.web_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
