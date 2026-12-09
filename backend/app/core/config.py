from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def normalize_database_url(url: str) -> str:
    """Make a plain PostgreSQL / Neon URL usable by SQLAlchemy with the psycopg 3 driver.

    Neon hands out URLs like ``postgresql://user:pw@host/db?sslmode=require``.
    SQLAlchemy would pick psycopg2 for ``postgresql://``, so we switch the scheme
    to ``postgresql+psycopg://``. Query parameters such as ``sslmode`` and
    ``channel_binding`` are passed through to libpq unchanged.
    """
    url = url.strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    if url.startswith("sqlite"):
        raise ValueError("SQLite is not supported. Use a PostgreSQL DATABASE_URL.")
    return url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "SpendWise API"
    environment: str = "development"

    database_url: str = Field(..., alias="DATABASE_URL")
    test_database_url: str | None = Field(default=None, alias="TEST_DATABASE_URL")
    db_pool_size: int = Field(default=5, ge=1, alias="DB_POOL_SIZE")
    db_max_overflow: int = Field(default=5, ge=0, alias="DB_MAX_OVERFLOW")
    db_pool_timeout_seconds: float = Field(default=5.0, gt=0, alias="DB_POOL_TIMEOUT_SECONDS")
    # Requests one worker process handles at once. Each request uses at most one pooled connection,
    # so 0 (default) means DB_POOL_SIZE + DB_MAX_OVERFLOW: extra requests wait in a cheap queue
    # instead of grabbing a request thread and then timing out on the pool.
    max_concurrent_requests: int = Field(default=0, ge=0, alias="MAX_CONCURRENT_REQUESTS")
    # How long a request may wait in that queue before getting 503 + Retry-After.
    request_queue_timeout_seconds: float = Field(default=30.0, gt=0, alias="REQUEST_QUEUE_TIMEOUT_SECONDS")

    jwt_secret_key: str = Field(..., alias="JWT_SECRET_KEY")
    jwt_algorithm: str = Field(default="HS256", alias="JWT_ALGORITHM")
    access_token_expire_minutes: int = Field(default=60, alias="ACCESS_TOKEN_EXPIRE_MINUTES")

    cors_origins_raw: str = Field(
        default="http://localhost:5173,http://127.0.0.1:5173", alias="CORS_ORIGINS"
    )

    # Phase 2 AI features.
    # Categories, quick add, insights and the assistant use SpendWise's own models and are always on.
    # Receipt scanning needs an LLM: AI_PROVIDER "ollama" (free, local) or "anthropic" (Claude API, paid);
    # "off" (default) hides receipt scanning.
    ai_provider: Literal["ollama", "anthropic", "off"] = Field(default="off", alias="AI_PROVIDER")

    ollama_url: str = Field(default="http://127.0.0.1:11434", alias="OLLAMA_URL")
    ollama_model: str = Field(default="qwen2.5:3b", alias="OLLAMA_MODEL")
    ollama_vision_model: str = Field(default="gemma3:4b", alias="OLLAMA_VISION_MODEL")
    ollama_timeout_seconds: float = Field(default=300.0, alias="OLLAMA_TIMEOUT_SECONDS")

    # Assistant chat: "rules" (default) = SpendWise's own assistant, free and instant;
    # "agent" = an LLM decides which read-only data lookups to make.
    # The agent has its own provider, separate from AI_PROVIDER, so receipts and the user guide
    # keep their own setting. "ollama" (default) is free and local; "anthropic" is paid.
    # The agent falls back to the built-in assistant if the model is busy, down or fails.
    ai_assistant_mode: Literal["rules", "agent"] = Field(default="rules", alias="AI_ASSISTANT_MODE")
    ai_agent_provider: Literal["ollama", "anthropic"] = Field(default="ollama", alias="AI_AGENT_PROVIDER")
    # Ollama model for the agent; must support tool calling. Empty = OLLAMA_MODEL.
    ai_agent_ollama_model: str = Field(default="", alias="AI_AGENT_OLLAMA_MODEL")
    ai_agent_max_steps: int = Field(default=6, ge=1, le=12, alias="AI_AGENT_MAX_STEPS")
    ai_agent_max_concurrent: int = Field(default=2, ge=1, alias="AI_AGENT_MAX_CONCURRENT")

    # Budget alert emails. "log" (default) writes each email to the server log instead of sending it;
    # "smtp" sends it, e.g. Gmail: SMTP_HOST=smtp.gmail.com, SMTP_PORT=587, SMTP_USERNAME=<you>@gmail.com,
    # SMTP_PASSWORD=<an App Password>. Users can switch alerts off in Settings.
    email_mode: Literal["log", "smtp"] = Field(default="log", alias="EMAIL_MODE")
    smtp_host: str = Field(default="", alias="SMTP_HOST")
    smtp_port: int = Field(default=587, alias="SMTP_PORT")
    smtp_username: str = Field(default="", alias="SMTP_USERNAME")
    smtp_password: str = Field(default="", alias="SMTP_PASSWORD")
    smtp_from: str = Field(default="", alias="SMTP_FROM")  # empty = SMTP_USERNAME
    smtp_starttls: bool = Field(default=True, alias="SMTP_STARTTLS")
    app_url: str = Field(default="http://localhost:5173", alias="APP_URL")  # links in emails

    # Background jobs inside the API (monthly review emails). Checks hourly; sends last month's
    # review during the first days of each month to users who haven't had it yet.
    scheduler_enabled: bool = Field(default=True, alias="SCHEDULER_ENABLED")
    scheduler_interval_seconds: int = Field(default=3600, ge=60, alias="SCHEDULER_INTERVAL_SECONDS")
    monthly_review_send_days: int = Field(default=7, ge=1, le=28, alias="MONTHLY_REVIEW_SEND_DAYS")
    # Let the agent's model (AI_AGENT_PROVIDER, free with Ollama) write a short friendly opening.
    # Figures always come from code; an opening with any figure not in the data is dropped.
    monthly_review_ai_summary: bool = Field(default=True, alias="MONTHLY_REVIEW_AI_SUMMARY")
    # Alert explainer: add a one-sentence tip from the agent's model to unusual-payment alerts.
    # The context lines (budget, usual month, goals behind) are always added, computed by code.
    alert_ai_summary: bool = Field(default=True, alias="ALERT_AI_SUMMARY")

    anthropic_api_key: str | None = Field(default=None, alias="ANTHROPIC_API_KEY")
    ai_model: str = Field(default="claude-opus-5-5", alias="AI_MODEL")

    @field_validator("ai_provider", "ai_assistant_mode", "ai_agent_provider", mode="before")
    @classmethod
    def _normalize_provider(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value

    @property
    def anthropic_key_set(self) -> bool:
        key = (self.anthropic_api_key or "").strip()
        return bool(key) and not key.startswith("CHANGE_ME")

    @field_validator("database_url")
    @classmethod
    def _normalize_db_url(cls, value: str) -> str:
        return normalize_database_url(value)

    @field_validator("jwt_secret_key")
    @classmethod
    def _check_secret(cls, value: str) -> str:
        if len(value) < 32 or value.startswith("CHANGE_ME"):
            raise ValueError(
                "JWT_SECRET_KEY must be a random string of at least 32 characters "
                "(not the placeholder from .env.example)."
            )
        return value

    @property
    def request_concurrency(self) -> int:
        return self.max_concurrent_requests or (self.db_pool_size + self.db_max_overflow)

    @property
    def cors_origins(self) -> list[str]:
        return [o.strip() for o in self.cors_origins_raw.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]


settings = get_settings()
