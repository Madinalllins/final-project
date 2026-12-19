"""
Фоновая автоотмена неподтверждённых броней.

Запускается в lifespan при старте приложения. Остановка корректная: задача
получает сигнал через Event и выходит между итерациями, не обрывая транзакцию.
Отмена задачи — только запасной путь, если итерация зависла дольше тайм-аута.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.services.bookings import ExpiryService

logger = logging.getLogger(__name__)


class ExpiryWorker:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        service_factory: Callable[[AsyncSession], ExpiryService],
        *,
        interval_seconds: float,
        stop_timeout_seconds: float = 10.0,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._service_factory = service_factory
        self._interval = interval_seconds
        self._stop_timeout = stop_timeout_seconds
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._task is not None:
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._loop(), name="pending-booking-expiry")
        logger.info("Фоновая автоотмена запущена, интервал %.0f с", self._interval)

    async def stop(self) -> None:
        if self._task is None:
            return
        self._stop.set()
        try:
            await asyncio.wait_for(asyncio.shield(self._task), timeout=self._stop_timeout)
        except TimeoutError:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        finally:
            self._task = None
        logger.info("Фоновая автоотмена остановлена")

    async def run_once(self) -> None:
        async with self._sessionmaker() as session:
            result = await self._service_factory(session).run()
        if any(
            (
                result.cancelled_bookings,
                result.purged_idempotency_keys,
                result.handed_off,
                result.expired_waitlist_entries,
            )
        ):
            logger.info(
                "Автоотмена: отменено броней %d, передано из очереди %d, "
                "истекло заявок %d, удалено ключей идемпотентности %d",
                result.cancelled_bookings,
                result.handed_off,
                result.expired_waitlist_entries,
                result.purged_idempotency_keys,
            )

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self.run_once()
            except Exception:
                # Сбой одной итерации (например, БД недоступна) не убивает задачу.
                logger.exception("Ошибка фоновой автоотмены")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=self._interval)
