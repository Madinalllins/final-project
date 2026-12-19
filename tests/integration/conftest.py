"""
Интеграционные тесты: приложение в процессе теста, настоящая PostgreSQL,
календарь подменён транспортом httpx (сеть не используется).

Нужна отдельная пустая база, адрес — в TEST_DATABASE_URL, например:
    TEST_DATABASE_URL=postgresql+asyncpg://booking:booking@localhost:5432/booking_test
Без переменной тесты этого каталога пропускаются.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import Settings
from app.main import create_app

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
PROJECT_ROOT = Path(__file__).resolve().parents[2]
MSK = ZoneInfo("Europe/Moscow")

USERS = {"alice": "alice-secret", "bob": "bob-secret", "admin": "admin-secret"}


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if TEST_DATABASE_URL:
        return
    skip = pytest.mark.skip(reason="TEST_DATABASE_URL не задан")
    for item in items:
        if "integration" in item.path.parts:
            item.add_marker(skip)


def run_alembic(*args: str) -> None:
    """Запускает alembic отдельным процессом — так же, как entrypoint контейнера."""
    assert TEST_DATABASE_URL
    env = {**os.environ, "DATABASE_URL": TEST_DATABASE_URL}
    subprocess.run(  # noqa: S603 — фиксированная команда без пользовательского ввода
        [sys.executable, "-m", "alembic", *args], cwd=PROJECT_ROOT, env=env, check=True
    )


@pytest.fixture(scope="session")
def migrated_database() -> str:
    """
    Схема с нуля на пустой базе: upgrade head → downgrade base → upgrade head.
    Заодно проверяет, что все миграции обратимы на пустой базе; откат на базе
    с данными — отдельный тест в test_migrations.py.
    """
    assert TEST_DATABASE_URL

    from sqlalchemy.engine import make_url

    database = make_url(TEST_DATABASE_URL).database or ""
    if not database.endswith("_test"):
        pytest.fail("Для пересоздания схемы нужна отдельная база с суффиксом _test")

    async def reset_schema() -> None:
        engine = create_async_engine(TEST_DATABASE_URL)
        async with engine.begin() as conn:
            await conn.execute(text("DROP SCHEMA public CASCADE"))
            await conn.execute(text("CREATE SCHEMA public"))
        await engine.dispose()

    asyncio.run(reset_schema())
    for args in (["upgrade", "head"], ["downgrade", "base"], ["upgrade", "head"]):
        run_alembic(*args)
    return TEST_DATABASE_URL


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime.now(UTC).replace(microsecond=0)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


class FakeCalendar:
    """
    Ответы в стиле isdayoff: пн–пт рабочие. mode='fail' — календарь лежит.
    on_call вызывается на каждый запрос: так тест имитирует медленный ответ,
    сдвигая часы, пока «календарь думает».
    """

    def __init__(self) -> None:
        self.mode = "ok"
        self.calls = 0
        self.on_call: Callable[[], None] | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        if self.on_call is not None:
            self.on_call()
        if self.mode == "fail":
            return httpx.Response(503, text="down")
        day = datetime.strptime(request.url.path.strip("/"), "%Y%m%d").date()
        return httpx.Response(200, text="1" if day.weekday() >= 5 else "0")


@dataclass
class Harness:
    app: FastAPI
    clock: FakeClock
    calendar: FakeCalendar
    clients: dict[str, httpx.AsyncClient]

    def __getitem__(self, username: str) -> httpx.AsyncClient:
        return self.clients[username]


@pytest_asyncio.fixture
async def harness(migrated_database: str) -> AsyncIterator[Harness]:
    engine = create_async_engine(migrated_database)
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "TRUNCATE waitlist_entries, bookings, idempotency_keys, "
                "resource_equipment, equipment, resources RESTART IDENTITY CASCADE"
            )
        )
    await engine.dispose()

    clock = FakeClock()
    calendar = FakeCalendar()
    settings = Settings(
        database_url=migrated_database,
        jwt_secret="integration-tests-only-0123456789abcdef",
        jwt_ttl_minutes=24 * 60,
        calendar_base_url="http://calendar.test",
        calendar_backoff_base=0.0,
        calendar_backoff_jitter=0.0,
        db_pool_size=20,
    )
    app = create_app(
        settings,
        calendar_transport=httpx.MockTransport(calendar),
        clock=clock,
        run_background_tasks=False,
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        clients: dict[str, httpx.AsyncClient] = {
            "anonymous": httpx.AsyncClient(transport=transport, base_url="http://test/api/v1")
        }
        for username, password in USERS.items():
            client = httpx.AsyncClient(transport=transport, base_url="http://test/api/v1")
            token = (
                await client.post("/auth/token", json={"username": username, "password": password})
            ).json()["access_token"]
            client.headers["Authorization"] = f"Bearer {token}"
            clients[username] = client
        try:
            yield Harness(app=app, clock=clock, calendar=calendar, clients=clients)
        finally:
            for client in clients.values():
                await client.aclose()


@pytest_asyncio.fixture
async def db_engine(harness: Harness) -> AsyncIterator[AsyncEngine]:
    """Отдельное подключение к той же базе — «второй участник» гонки."""
    engine = create_async_engine(TEST_DATABASE_URL or "")
    try:
        yield engine
    finally:
        await engine.dispose()


async def wait_until_blocked(engine: AsyncEngine, task: asyncio.Task[Any]) -> None:
    """
    Ждёт, пока запрос приложения встанет в очередь на блокировку в PostgreSQL.
    Если запрос завершился раньше — значит, блокировку он не ждал, и тест
    сразу падает с его ответом.
    """
    query = text(
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    async with engine.connect() as conn:
        for _ in range(250):
            if task.done():
                response = task.result()
                raise AssertionError(
                    f"запрос не ждал блокировку: {response.status_code} {response.text}"
                )
            if (await conn.execute(query)).scalar_one() > 0:
                return
            await asyncio.sleep(0.02)
    raise AssertionError("запрос так и не встал на блокировку")


@pytest_asyncio.fixture
async def room(harness: Harness) -> dict[str, Any]:
    response = await harness["admin"].post(
        "/resources", json={"name": f"Room-{uuid4().hex[:6]}", "capacity": 8}
    )
    assert response.status_code == 201, response.text
    return response.json()


def working_day(clock: FakeClock, offset_days: int = 7) -> date:
    day = clock.now.astimezone(MSK).date() + timedelta(days=offset_days)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


def slot(
    resource_id: int, day: date, hour: int, minutes: int = 60, minute: int = 0
) -> dict[str, Any]:
    starts = datetime.combine(day, time(hour, minute), tzinfo=MSK)
    return {
        "resource_id": resource_id,
        "starts_at": starts.isoformat(),
        "ends_at": (starts + timedelta(minutes=minutes)).isoformat(),
    }


def idem() -> dict[str, str]:
    return {"Idempotency-Key": str(uuid4())}
