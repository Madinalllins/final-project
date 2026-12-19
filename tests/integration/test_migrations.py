"""Миграции откатываются и накатываются заново на базе с живыми данными."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from .conftest import Harness, idem, run_alembic, slot, working_day

pytestmark = pytest.mark.asyncio


async def scalars(engine: AsyncEngine, sql: str) -> list[object]:
    async with engine.connect() as conn:
        return list((await conn.execute(text(sql))).scalars())


async def test_downgrade_and_upgrade_keep_bookings(harness: Harness, room, db_engine):
    day = working_day(harness.clock)
    booking = await harness["alice"].post(
        "/bookings", json=slot(room["id"], day, 10), headers=idem()
    )
    assert booking.status_code == 201
    projector = await harness["admin"].post(
        "/equipment", json={"name": "Проектор", "kind": "projector"}
    )
    installed = await harness["admin"].post(
        f"/resources/{room['id']}/equipment", json={"equipment_id": projector.json()["id"]}
    )
    assert installed.status_code == 201
    queued = await harness["bob"].post("/waitlist", json=slot(room["id"], day, 10))
    assert queued.status_code == 201

    # Откат 0004 (лист ожидания), 0003 (оборудование) и 0002 (начальные
    # пользователи) при живых данных.
    run_alembic("downgrade", "0001")
    assert await scalars(db_engine, "SELECT to_regclass('waitlist_entries')::text") == [None]
    assert await scalars(db_engine, "SELECT to_regclass('equipment')::text") == [None]
    assert await scalars(db_engine, "SELECT username FROM users ORDER BY username") == ["alice"], (
        "пользователь с бронями остаётся, остальные начальные удалены"
    )
    assert await scalars(db_engine, "SELECT id FROM bookings") == [booking.json()["id"]]

    run_alembic("upgrade", "head")
    assert await scalars(db_engine, "SELECT username FROM users ORDER BY username") == [
        "admin",
        "alice",
        "bob",
    ]
    assert await scalars(db_engine, "SELECT count(*) FROM bookings") == [1]
    assert await scalars(db_engine, "SELECT count(*) FROM equipment") == [0]
    assert await scalars(db_engine, "SELECT count(*) FROM waitlist_entries") == [0]

    # Схема снова на head — следующие тесты работают как обычно.
    run_alembic("downgrade", "base")
    run_alembic("upgrade", "head")
