"""
Клиент производственного календаря (контракт isdayoff.ru).

GET {base}/YYYYMMDD → "0" рабочий день, "1" выходной, "100" некорректная дата.

Свойства клиента:
- один httpx.AsyncClient на приложение (создаётся и закрывается в lifespan);
- раздельные тайм-ауты на соединение и чтение, плюс общий дедлайн на определение дня;
- повторы только при тайм-ауте, обрыве соединения и 5xx — с растущей паузой
  и случайной добавкой; на 4xx и непонятный ответ повторов нет;
- кеш: день, по которому календарь ответил, повторно не запрашивается;
  одновременные запросы одного дня делят один HTTP-вызов;
- календарь недоступен → запасное правило «пн–пт рабочие» и stale=True;
  запасной результат не кешируется, чтобы после восстановления взять настоящий.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date

import httpx

logger = logging.getLogger(__name__)

WORKING = "0"
DAY_OFF = "1"


@dataclass(frozen=True, slots=True)
class WorkdayInfo:
    is_working: bool
    stale: bool


class CalendarUnavailableError(Exception):
    """Календарь не дал достоверного ответа. Наружу клиента не выходит."""


class _RetryableError(CalendarUnavailableError):
    pass


def weekday_fallback(day: date) -> bool:
    return day.weekday() < 5


class ProductionCalendarClient:
    def __init__(
        self,
        http: httpx.AsyncClient,
        *,
        max_retries: int = 2,
        backoff_base: float = 0.2,
        backoff_jitter: float = 0.1,
        total_timeout: float = 8.0,
        cache_size: int = 4096,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        self._http = http
        self._max_retries = max_retries
        self._backoff_base = backoff_base
        self._backoff_jitter = backoff_jitter
        self._total_timeout = total_timeout
        self._cache: OrderedDict[date, bool] = OrderedDict()
        self._cache_size = cache_size
        self._inflight: dict[date, asyncio.Task[WorkdayInfo]] = {}
        self._sleep = sleep
        self._jitter = jitter

    async def is_working_day(self, day: date) -> WorkdayInfo:
        cached = self._cache.get(day)
        if cached is not None:
            self._cache.move_to_end(day)
            return WorkdayInfo(is_working=cached, stale=False)

        task = self._inflight.get(day)
        if task is None:
            task = asyncio.create_task(self._resolve(day), name=f"calendar-{day:%Y%m%d}")
            self._inflight[day] = task
            task.add_done_callback(lambda _: self._inflight.pop(day, None))
        # shield: отмена одного ожидающего запроса не отменяет общий вызов.
        return await asyncio.shield(task)

    async def _resolve(self, day: date) -> WorkdayInfo:
        try:
            async with asyncio.timeout(self._total_timeout):
                is_working = await self._fetch_with_retries(day)
        except (CalendarUnavailableError, TimeoutError) as exc:
            logger.warning("Календарь недоступен для %s, запасное правило пн–пт: %r", day, exc)
            return WorkdayInfo(is_working=weekday_fallback(day), stale=True)

        self._remember(day, is_working)
        return WorkdayInfo(is_working=is_working, stale=False)

    async def _fetch_with_retries(self, day: date) -> bool:
        attempt = 0
        while True:
            try:
                return await self._fetch_once(day)
            except _RetryableError:
                if attempt >= self._max_retries:
                    raise
                await self._sleep(self._backoff(attempt))
                attempt += 1

    async def _fetch_once(self, day: date) -> bool:
        try:
            response = await self._http.get(f"/{day:%Y%m%d}")
        except httpx.TransportError as exc:  # тайм-ауты и обрывы соединения
            raise _RetryableError(type(exc).__name__) from exc

        if response.status_code >= 500:
            raise _RetryableError(f"HTTP {response.status_code}")
        if response.status_code >= 400:
            raise CalendarUnavailableError(f"HTTP {response.status_code}")

        body = response.text.strip()
        if body == WORKING:
            return True
        if body == DAY_OFF:
            return False
        raise CalendarUnavailableError(f"unexpected answer {body[:20]!r}")

    def _backoff(self, attempt: int) -> float:
        return self._backoff_base * (2**attempt) + self._jitter() * self._backoff_jitter

    def _remember(self, day: date, is_working: bool) -> None:
        self._cache[day] = is_working
        self._cache.move_to_end(day)
        while len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)
