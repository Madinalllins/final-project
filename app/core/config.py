"""Настройки сервиса. Единственный источник конфигурации — переменные окружения и .env."""

from __future__ import annotations

from datetime import timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class DatabaseSettings(BaseSettings):
    """Минимальный набор настроек для Alembic: миграциям не нужны JWT и календарь."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "postgresql+asyncpg://booking:booking@localhost:5432/booking"
    db_pool_size: int = Field(default=10, ge=1)
    db_max_overflow: int = Field(default=10, ge=0)
    db_echo: bool = False


class Settings(DatabaseSettings):
    app_name: str = "Meeting Room Booking API"
    api_prefix: str = "/api/v1"
    log_level: str = "INFO"

    jwt_secret: SecretStr | None = None
    jwt_algorithm: str = "HS256"
    jwt_ttl_minutes: int = Field(default=60, ge=1)

    app_timezone: str = "Europe/Moscow"

    calendar_base_url: str = "https://isdayoff.ru"
    calendar_connect_timeout: float = Field(default=1.0, gt=0)
    calendar_read_timeout: float = Field(default=2.0, gt=0)
    calendar_max_retries: int = Field(default=2, ge=0, le=5)
    calendar_backoff_base: float = Field(default=0.2, ge=0)
    calendar_backoff_jitter: float = Field(default=0.1, ge=0)
    calendar_total_timeout: float = Field(default=8.0, gt=0)
    calendar_cache_size: int = Field(default=4096, ge=1)

    booking_pending_ttl_minutes: int = Field(default=15, ge=1)
    expiry_sweep_interval_seconds: float = Field(default=30.0, gt=0)
    idempotency_ttl_hours: int = Field(default=24, ge=1)

    @field_validator("jwt_secret", mode="before")
    @classmethod
    def _empty_secret_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("calendar_base_url")
    @classmethod
    def _strip_trailing_slash(cls, value: str) -> str:
        return value.rstrip("/")

    @property
    def timezone(self) -> ZoneInfo:
        return ZoneInfo(self.app_timezone)

    @property
    def pending_ttl(self) -> timedelta:
        return timedelta(minutes=self.booking_pending_ttl_minutes)

    @property
    def idempotency_ttl(self) -> timedelta:
        return timedelta(hours=self.idempotency_ttl_hours)


@lru_cache
def get_settings() -> Settings:
    return Settings()
