"""Клиент календаря на подменённом транспорте: ни одного запроса в сеть."""

from __future__ import annotations

import asyncio
from datetime import date

import httpx
import pytest

from app.clients.calendar import ProductionCalendarClient

pytestmark = pytest.mark.asyncio

MONDAY = date(2026, 9, 7)
SATURDAY = date(2026, 9, 12)


async def no_sleep(_: float) -> None:
    return None


class Upstream:
    """Подменённый календарь: считает запросы и отвечает по сценарию."""

    def __init__(self, *responses: object) -> None:
        self.responses = list(responses)
        self.calls = 0

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        answer = self.responses[min(self.calls, len(self.responses)) - 1]
        if isinstance(answer, Exception):
            raise answer
        if callable(answer):
            return await answer(request)
        status, body = answer
        return httpx.Response(status, text=body)


def make_client(upstream: Upstream, **kwargs: object) -> ProductionCalendarClient:
    http = httpx.AsyncClient(
        base_url="http://calendar.test", transport=httpx.MockTransport(upstream)
    )
    options = {"max_retries": 2, "sleep": no_sleep, "jitter": lambda: 0.0, **kwargs}
    return ProductionCalendarClient(http, **options)


async def test_answer_is_cached_and_not_requested_twice():
    upstream = Upstream((200, "0"))
    client = make_client(upstream)

    first = await client.is_working_day(MONDAY)
    second = await client.is_working_day(MONDAY)

    assert (first.is_working, first.stale) == (True, False)
    assert second == first
    assert upstream.calls == 1


async def test_day_off_answer():
    client = make_client(Upstream((200, "1")))
    info = await client.is_working_day(SATURDAY)
    assert (info.is_working, info.stale) == (False, False)


async def test_5xx_is_retried_then_falls_back_and_fallback_is_not_cached():
    upstream = Upstream((500, "down"))
    client = make_client(upstream)

    info = await client.is_working_day(MONDAY)

    assert (info.is_working, info.stale) == (True, True)
    assert upstream.calls == 3, "одна попытка и два повтора"

    upstream.responses = [(200, "1")]
    upstream.calls = 0
    recovered = await client.is_working_day(MONDAY)
    assert (recovered.is_working, recovered.stale) == (False, False)
    assert upstream.calls == 1, "запасной результат не должен попадать в кеш"


async def test_4xx_is_not_retried():
    upstream = Upstream((404, "not found"))
    info = await make_client(upstream).is_working_day(SATURDAY)
    assert upstream.calls == 1
    assert (info.is_working, info.stale) == (False, True), "суббота по запасному правилу"


async def test_timeout_and_disconnect_are_retried():
    upstream = Upstream(httpx.ReadTimeout("slow"), httpx.ConnectError("reset"), (200, "0"))
    info = await make_client(upstream).is_working_day(MONDAY)
    assert upstream.calls == 3
    assert (info.is_working, info.stale) == (True, False)


async def test_unexpected_body_falls_back_without_retry():
    upstream = Upstream((200, "100"))
    info = await make_client(upstream).is_working_day(MONDAY)
    assert upstream.calls == 1
    assert info.stale is True


async def test_total_deadline_caps_slow_upstream():
    async def hang(_: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        return httpx.Response(200, text="0")

    client = make_client(Upstream(hang), total_timeout=0.2)
    started = asyncio.get_running_loop().time()
    info = await client.is_working_day(MONDAY)

    assert asyncio.get_running_loop().time() - started < 2
    assert info.stale is True


async def test_concurrent_requests_for_same_day_share_one_call():
    async def slow_ok(_: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.05)
        return httpx.Response(200, text="0")

    upstream = Upstream(slow_ok)
    client = make_client(upstream)
    results = await asyncio.gather(*[client.is_working_day(MONDAY) for _ in range(5)])

    assert upstream.calls == 1
    assert all(r.is_working and not r.stale for r in results)
