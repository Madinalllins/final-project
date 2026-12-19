"""Сборка приложения: настройки, lifespan, middleware, обработчики ошибок, роутеры."""

from __future__ import annotations

import logging
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI

from app.api.deps import AppContainer
from app.api.errors import RequestIdMiddleware, register_error_handlers
from app.api.routers import auth, bookings, equipment, resources, system, waitlist
from app.clients.calendar import ProductionCalendarClient
from app.core.clock import Clock, utcnow
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.db.session import create_engine, create_sessionmaker
from app.services.auth import TokenCodec
from app.services.bookings import BookingPolicy, ExpiryService
from app.workers.expiry import ExpiryWorker

logger = logging.getLogger(__name__)


def _jwt_secret(settings: Settings) -> str:
    if settings.jwt_secret is not None:
        return settings.jwt_secret.get_secret_value()
    logger.warning(
        "JWT_SECRET не задан: сгенерирован временный секрет, токены не переживут перезапуск"
    )
    return secrets.token_urlsafe(32)


def create_app(
    settings: Settings | None = None,
    *,
    calendar_transport: httpx.AsyncBaseTransport | None = None,
    clock: Clock = utcnow,
    run_background_tasks: bool = True,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_engine(settings)
        sessionmaker = create_sessionmaker(engine)
        policy = BookingPolicy(
            tz=settings.timezone,
            pending_ttl=settings.pending_ttl,
            idempotency_ttl=settings.idempotency_ttl,
        )
        # Один HTTP-клиент на всё приложение: пул соединений переиспользуется.
        http = httpx.AsyncClient(
            base_url=settings.calendar_base_url,
            timeout=httpx.Timeout(
                connect=settings.calendar_connect_timeout,
                read=settings.calendar_read_timeout,
                write=settings.calendar_read_timeout,
                pool=settings.calendar_connect_timeout,
            ),
            transport=calendar_transport,
        )
        calendar = ProductionCalendarClient(
            http,
            max_retries=settings.calendar_max_retries,
            backoff_base=settings.calendar_backoff_base,
            backoff_jitter=settings.calendar_backoff_jitter,
            total_timeout=settings.calendar_total_timeout,
            cache_size=settings.calendar_cache_size,
        )
        app.state.container = AppContainer(
            settings=settings,
            sessionmaker=sessionmaker,
            calendar=calendar,
            tokens=TokenCodec(
                secret=_jwt_secret(settings),
                algorithm=settings.jwt_algorithm,
                ttl_minutes=settings.jwt_ttl_minutes,
                clock=clock,
            ),
            policy=policy,
            clock=clock,
        )
        worker = ExpiryWorker(
            sessionmaker,
            lambda session: ExpiryService(session, policy, clock),
            interval_seconds=settings.expiry_sweep_interval_seconds,
        )
        if run_background_tasks:
            worker.start()
        try:
            yield
        finally:
            # Порядок обратный созданию: сначала перестаём порождать работу,
            # потом закрываем клиентов, которыми она пользуется.
            await worker.stop()
            await http.aclose()
            await engine.dispose()

    app = FastAPI(
        title=settings.app_name,
        version="1.0.0",
        lifespan=lifespan,
        openapi_url=f"{settings.api_prefix}/openapi.json",
        docs_url=f"{settings.api_prefix}/docs",
        redoc_url=None,
    )
    app.add_middleware(RequestIdMiddleware)
    register_error_handlers(app)
    for module in (auth, resources, bookings, system, equipment, waitlist):
        app.include_router(module.router, prefix=settings.api_prefix)
    return app


app = create_app()
