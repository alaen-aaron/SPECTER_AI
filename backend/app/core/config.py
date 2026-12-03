"""
Application configuration.

Single source of truth for all environment-derived settings. Loaded once
per process via ``get_settings()`` (LRU-cached), so every consumer shares
the same immutable ``Settings`` instance instead of re-reading the
environment on every access.

Env var names intentionally match SRS §12.2 exactly, so the frozen SRS
remains the canonical reference for what each variable means.
"""

from __future__ import annotations

from enum import Enum
from functools import lru_cache

from pydantic import Field, PostgresDsn, RedisDsn
from pydantic_settings import BaseSettings, SettingsConfigDict


class AppEnvironment(str, Enum):
    """Deployment environment. Controls logging format and debug behavior."""

    LOCAL = "local"
    STAGING = "staging"
    PRODUCTION = "production"
    TEST = "test"


class LLMProvider(str, Enum):
    """Which LLM backend the AI Engine talks to (SRS §8.3)."""

    OLLAMA = "ollama"
    OPENAI_COMPATIBLE = "openai_compatible"


class Settings(BaseSettings):
    """
    Process-wide configuration, populated from environment variables
    (or a `.env` file in local development).

    This class has no business logic — it is a typed, validated view
    over the environment and nothing else.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    # --- General -----------------------------------------------------
    APP_NAME: str = "SPECTER_AI"
    APP_ENV: AppEnvironment = AppEnvironment.LOCAL
    API_V1_PREFIX: str = "/api/v1"
    LOG_LEVEL: str = "INFO"

    # --- CORS ----------------------------------------------------------
    CORS_ALLOW_ORIGINS: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])

    # --- Database --------------------------------------------------------
    DATABASE_URL: PostgresDsn = Field(
        default=PostgresDsn("postgresql+asyncpg://specter:specter@postgres:5432/specter"),
    )

    # --- Redis / Celery --------------------------------------------------
    REDIS_URL: RedisDsn = Field(default=RedisDsn("redis://redis:6379/0"))

    # --- Auth (values are read now; auth logic itself lands in a later
    # milestone per the frozen SRS — Milestone 1 does not implement auth) --
    JWT_SECRET: str = Field(default="changeme-in-production")
    JWT_ACCESS_TTL_MIN: int = Field(default=15)

    # --- Object storage (MinIO / S3-compatible) ---------------------------
    OBJECT_STORAGE_ENDPOINT: str = Field(default="http://minio:9000")
    OBJECT_STORAGE_ACCESS_KEY: str = Field(default="specter")
    OBJECT_STORAGE_SECRET_KEY: str = Field(default="specter-secret")
    OBJECT_STORAGE_BUCKET: str = Field(default="specter-evidence")

    # --- AI provider (config only in Milestone 1; no AI logic yet) --------
    LLM_PROVIDER: LLMProvider = Field(default=LLMProvider.OLLAMA)
    LLM_BASE_URL: str = Field(default="http://ollama:11434")
    LLM_MODEL: str = Field(default="qwen2.5:14b")

    # --- Scope Guard (SRS §16.3) -------------------------------------------
    SCOPE_GUARD_STRICT: bool = Field(default=True)

    # --- Scan execution (Milestone 3) ---------------------------------------
    SCAN_ARTIFACTS_DIR: str = Field(default="/tmp/specter-artifacts")
    SCAN_DEFAULT_TIMEOUT_SECONDS: int = Field(default=120)

    # --- Plugin executor (Milestone 7.1 — per-plugin container isolation) ----
    # When EXECUTOR_ENABLED is true, the Celery worker dispatches plugin
    # commands to the `executor` service instead of running subprocesses in
    # the worker container. The executor owns the Docker socket and runs each
    # plugin in a hardened ephemeral container (non-root, read-only rootfs,
    # dropped capabilities, resource limits, target-only network policy).
    EXECUTOR_ENABLED: bool = Field(default=False)
    EXECUTOR_URL: str = Field(default="http://executor:8000")
    EXECUTOR_IMAGE: str = Field(default="specter-plugins:local")
    EXECUTOR_CPU_LIMIT: float = Field(default=1.0)
    EXECUTOR_MEMORY_LIMIT: str = Field(default="512m")

    # --- Autonomous recovery (M7.4 Phase 4) -----------------------------------
    # Only TRANSPORT failures (the plugin never ran) are retried, and at most
    # once per action. Stale (heartbeat-lost) non-terminal runs surface to the
    # recovery supervisor after this many seconds.
    AUTONOMOUS_MAX_RETRIES_PER_ACTION: int = Field(default=1)
    AUTONOMOUS_STALLED_THRESHOLD_SECONDS: int = Field(default=300)

    # --- Event outbox relay (M7.5 Phase 4-B2/B3) ------------------------------
    # Gates the `specter.outbox_relay` beat task. When false (default) the task
    # no-ops so an operator must explicitly opt a deployment in. The relay
    # claims a batch of pending outbox events and "delivers" them via the
    # injected delivery callable (dry-run in 4-B2; real HTTP delivery lands in
    # 4-B4). Batch size caps both the claim and how many events are touched
    # per beat tick.
    OUTBOX_RELAY_ENABLED: bool = Field(default=False)
    OUTBOX_RELAY_BATCH_LIMIT: int = Field(default=50)
    # Retry/backoff knobs (4-B3). First failed attempt schedules a retry at the
    # base delay after the failure, doubling each attempt up to the max delay.
    # Jitter is a one-sided half-range: each event gets a stable deterministic
    # jitter in [-jitter, +jitter] so a retrying batch re-collides evenly rather
    # than stampeding. Terminal failures (TerminalDeliveryError or hitting
    # max_attempts) ignore these knobs and dead-letter instead.
    OUTBOX_RELAY_RETRY_BASE_DELAY_SECONDS: float = Field(default=5.0)
    OUTBOX_RELAY_RETRY_MAX_DELAY_SECONDS: float = Field(default=300.0)
    OUTBOX_RELAY_RETRY_JITTER_SECONDS: float = Field(default=5.0)

    @property
    def is_local(self) -> bool:
        return self.APP_ENV == AppEnvironment.LOCAL

    @property
    def is_production(self) -> bool:
        return self.APP_ENV == AppEnvironment.PRODUCTION


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """
    Return the process-wide ``Settings`` singleton.

    Cached so repeated calls (e.g. once per request via ``Depends``)
    don't re-parse the environment. Tests can bypass the cache with
    ``get_settings.cache_clear()`` after monkey-patching ``os.environ``.
    """
    return Settings()
