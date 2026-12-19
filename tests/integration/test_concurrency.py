"""
Гонки и «свежесть» времени в сценариях броней.

Где нужно детерминированно поставить запрос в очередь на блокировку, второй
участник гонки — отдельное подключение к PostgreSQL (фикстура db_engine):
оно берёт блокировку, тест убеждается, что запрос приложения её ждёт,
меняет мир (часы, данные) и только потом отпускает блокировку.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, time
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.services.bookings import ExpiryService

from .conftest import MSK, Harness, idem, slot, wait_until_blocked, working_day

pytestmark = pytest.mark.asyncio


async def count_bookings(engine: AsyncEngine, resource_id: int) -> int:
    async with engine.connect() as conn:
        query = text("SELECT count(*) FROM bookings WHERE resource_id = :id")
        return (await conn.execute(query, {"id": resource_id})).scalar_one()


def assert_no_server_errors(responses: list[Any]) -> None:
    errors = [(r.status_code, r.text) for r in responses if r.status_code >= 500]
    assert not errors, errors


# --- 3.1. Время берётся после ожиданий, а не до них ---------------------------------


async def test_start_time_is_rechecked_after_slow_calendar(harness: Harness, room, db_engine):
    """Пока календарь отвечал, время начала брони наступило — бронь не создаётся."""
    day = working_day(harness.clock)
    harness.clock.now = datetime.combine(day, time(9, 50), tzinfo=MSK)
    harness.calendar.on_call = lambda: harness.clock.advance(minutes=15)

    response = await harness["alice"].post(
        "/bookings", json=slot(room["id"], day, 10), headers=idem()
    )

    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert error["details"][0]["field"] == "starts_at"
    assert error["details"][0]["issue"] == "business_rule"
    assert harness.calendar.calls == 1
    assert await count_bookings(db_engine, room["id"]) == 0


async def test_booking_created_at_uses_time_after_calendar(harness: Harness, room):
    day = working_day(harness.clock)
    harness.clock.now = datetime.combine(day, time(8, 0), tzinfo=MSK)
    harness.calendar.on_call = lambda: harness.clock.advance(seconds=5)

    response = await harness["alice"].post(
        "/bookings", json=slot(room["id"], day, 10), headers=idem()
    )

    assert response.status_code == 201
    created_at = datetime.fromisoformat(response.json()["created_at"])
    assert created_at == harness.clock.now, "15 минут на подтверждение отсчитываются от вставки"


async def test_confirm_boundary_is_exactly_fifteen_minutes(harness: Harness, room):
    day = working_day(harness.clock)
    first = await harness["alice"].post("/bookings", json=slot(room["id"], day, 10), headers=idem())
    second = await harness["alice"].post(
        "/bookings", json=slot(room["id"], day, 12), headers=idem()
    )

    harness.clock.advance(minutes=14, seconds=59)
    in_time = await harness["alice"].post(f"/bookings/{first.json()['id']}/confirm")
    assert in_time.status_code == 200
    assert in_time.json()["status"] == "confirmed"

    harness.clock.advance(seconds=1)  # ровно 15:00 с момента создания
    late = await harness["alice"].post(f"/bookings/{second.json()['id']}/confirm")
    assert late.status_code == 409
    assert late.json()["error"]["code"] == "INVALID_STATE"
    current = await harness["alice"].get(f"/bookings/{second.json()['id']}")
    assert current.json()["status"] == "cancelled"


async def test_confirm_uses_time_after_waiting_for_row_lock(harness: Harness, room, db_engine):
    """
    Подтверждение пришло на 10-й минуте, но ждало блокировку строки брони
    (её держала автоотмена или параллельная отмена) до 16-й. Решение
    принимается по времени после ожидания: 409 и бронь отменена.
    """
    day = working_day(harness.clock)
    created = await harness["alice"].post(
        "/bookings", json=slot(room["id"], day, 10), headers=idem()
    )
    booking_id = created.json()["id"]
    harness.clock.advance(minutes=10)

    async with db_engine.connect() as conn:
        tx = await conn.begin()
        await conn.execute(
            text("SELECT id FROM bookings WHERE id = :id FOR UPDATE"), {"id": booking_id}
        )
        task = asyncio.create_task(harness["alice"].post(f"/bookings/{booking_id}/confirm"))
        await wait_until_blocked(db_engine, task)
        harness.clock.advance(minutes=6)
        await tx.commit()

    response = await task
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "INVALID_STATE"
    current = await harness["alice"].get(f"/bookings/{booking_id}")
    assert current.json()["status"] == "cancelled"


async def test_cancel_uses_time_after_waiting_for_row_lock(harness: Harness, room, db_engine):
    day = working_day(harness.clock)
    harness.clock.now = datetime.combine(day, time(9, 0), tzinfo=MSK)
    created = await harness["alice"].post(
        "/bookings", json=slot(room["id"], day, 10), headers=idem()
    )
    booking_id = created.json()["id"]
    await harness["alice"].post(f"/bookings/{booking_id}/confirm")
    harness.clock.now = datetime.combine(day, time(10, 59), tzinfo=MSK)

    async with db_engine.connect() as conn:
        tx = await conn.begin()
        await conn.execute(
            text("SELECT id FROM bookings WHERE id = :id FOR UPDATE"), {"id": booking_id}
        )
        task = asyncio.create_task(harness["alice"].post(f"/bookings/{booking_id}/cancel"))
        await wait_until_blocked(db_engine, task)
        harness.clock.now = datetime.combine(day, time(11, 0), tzinfo=MSK)  # бронь закончилась
        await tx.commit()

    response = await task
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "INVALID_STATE"
    current = await harness["alice"].get(f"/bookings/{booking_id}")
    assert current.json()["status"] == "confirmed"


# --- 3.2. Деактивация переговорки во время создания брони --------------------------


async def test_room_deactivated_while_booking_is_created(harness: Harness, room, db_engine):
    """
    Администратор деактивирует переговорку (транзакция ещё не закоммичена),
    в этот момент сотрудник бронирует. Бронь ждёт исхода деактивации и после
    commit получает 409 RESOURCE_INACTIVE, а не создаётся в неактивной переговорке.
    """
    day = working_day(harness.clock)
    async with db_engine.connect() as conn:
        tx = await conn.begin()
        await conn.execute(
            text("UPDATE resources SET is_active = false WHERE id = :id"), {"id": room["id"]}
        )
        task = asyncio.create_task(
            harness["alice"].post("/bookings", json=slot(room["id"], day, 10), headers=idem())
        )
        await wait_until_blocked(db_engine, task)
        await tx.commit()

    response = await task
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "RESOURCE_INACTIVE"
    assert await count_bookings(db_engine, room["id"]) == 0


async def test_rolled_back_deactivation_does_not_block_booking(harness: Harness, room, db_engine):
    day = working_day(harness.clock)
    async with db_engine.connect() as conn:
        tx = await conn.begin()
        await conn.execute(
            text("UPDATE resources SET is_active = false WHERE id = :id"), {"id": room["id"]}
        )
        task = asyncio.create_task(
            harness["alice"].post("/bookings", json=slot(room["id"], day, 10), headers=idem())
        )
        await wait_until_blocked(db_engine, task)
        await tx.rollback()

    response = await task
    assert response.status_code == 201, response.text
    assert await count_bookings(db_engine, room["id"]) == 1


async def test_parallel_bookings_and_deactivation_stay_consistent(
    harness: Harness, room, db_engine
):
    """
    Без ручных блокировок: что бы ни успело первым, бронь не вставляется после
    деактивации. Деактивация считает брони сразу после своего UPDATE, ещё до
    commit: к этому моменту все брони, читавшие переговорку под FOR SHARE, уже
    закоммичены, а новые ждут её исхода. Значит, позже броней стать не должно.
    """
    day = working_day(harness.clock)
    seen_by_deactivation: list[int] = []

    async def deactivate() -> None:
        async with db_engine.begin() as conn:
            await conn.execute(
                text("UPDATE resources SET is_active = false WHERE id = :id"), {"id": room["id"]}
            )
            count = text("SELECT count(*) FROM bookings WHERE resource_id = :id")
            seen_by_deactivation.append(
                (await conn.execute(count, {"id": room["id"]})).scalar_one()
            )

    requests = [
        harness[user].post("/bookings", json=slot(room["id"], day, hour), headers=idem())
        for user, hour in [("alice", 9), ("bob", 11), ("alice", 13), ("bob", 15)]
    ]
    *responses, _ = await asyncio.gather(*requests, deactivate())

    assert_no_server_errors(responses)
    assert {r.status_code for r in responses} <= {201, 409}
    for response in responses:
        if response.status_code == 409:
            assert response.json()["error"]["code"] == "RESOURCE_INACTIVE"
    created = sum(r.status_code == 201 for r in responses)
    assert await count_bookings(db_engine, room["id"]) == created == seen_by_deactivation[0]

    after = await harness["alice"].post("/bookings", json=slot(room["id"], day, 17), headers=idem())
    assert after.status_code == 409
    assert after.json()["error"]["code"] == "RESOURCE_INACTIVE"


# --- 3.3. Идемпотентность под нагрузкой ---------------------------------------------


async def test_parallel_same_key_same_body_creates_one_booking(harness: Harness, room, db_engine):
    day = working_day(harness.clock)
    key = idem()
    payload = slot(room["id"], day, 10)

    responses = await asyncio.gather(
        *[harness["alice"].post("/bookings", json=payload, headers=key) for _ in range(5)]
    )

    assert [r.status_code for r in responses] == [201] * 5, [r.text for r in responses]
    assert len({r.json()["id"] for r in responses}) == 1
    assert all(r.json() == responses[0].json() for r in responses)
    assert await count_bookings(db_engine, room["id"]) == 1


async def test_parallel_same_key_different_bodies(harness: Harness, room, db_engine):
    day = working_day(harness.clock)
    key = idem()

    responses = await asyncio.gather(
        *[
            harness["alice"].post("/bookings", json=slot(room["id"], day, hour), headers=key)
            for hour in (9, 11, 13, 15, 17)
        ]
    )

    codes = sorted(r.status_code for r in responses)
    assert codes == [201, 409, 409, 409, 409], [r.text for r in responses]
    assert {r.json()["error"]["code"] for r in responses if r.status_code == 409} == {
        "IDEMPOTENCY_MISMATCH"
    }
    assert await count_bookings(db_engine, room["id"]) == 1


async def test_key_reused_after_ttl_with_new_body_creates_new_booking(
    harness: Harness, room, db_engine
):
    day = working_day(harness.clock)
    key = idem()
    first = await harness["alice"].post("/bookings", json=slot(room["id"], day, 10), headers=key)
    assert first.status_code == 201

    harness.clock.advance(hours=24)  # ровно TTL ключа: ключ уже считается истёкшим
    second = await harness["alice"].post("/bookings", json=slot(room["id"], day, 14), headers=key)
    assert second.status_code == 201, second.text
    assert second.json()["id"] != first.json()["id"]

    replay = await harness["alice"].post("/bookings", json=slot(room["id"], day, 14), headers=key)
    assert replay.json() == second.json(), "ключ теперь привязан к новой брони"
    mismatch = await harness["alice"].post("/bookings", json=slot(room["id"], day, 10), headers=key)
    assert mismatch.status_code == 409
    assert mismatch.json()["error"]["code"] == "IDEMPOTENCY_MISMATCH"
    assert await count_bookings(db_engine, room["id"]) == 2


async def test_parallel_reuse_of_expired_key_with_sweeper(harness: Harness, room, db_engine):
    """
    Пять одновременных запросов с истёкшим ключом и параллельно — фоновая
    очистка, которая удаляет этот же ключ. Ни одного 500, ровно одна новая бронь.
    """
    day = working_day(harness.clock)
    key = idem()
    old = await harness["alice"].post("/bookings", json=slot(room["id"], day, 9), headers=key)
    assert old.status_code == 201
    harness.clock.advance(hours=25)

    container = harness.app.state.container

    async def sweep() -> None:
        async with container.sessionmaker() as session:
            await ExpiryService(session, container.policy, harness.clock).run()

    payload = slot(room["id"], day, 12)
    *responses, _ = await asyncio.gather(
        *[harness["alice"].post("/bookings", json=payload, headers=key) for _ in range(5)],
        sweep(),
    )

    assert_no_server_errors(responses)
    assert [r.status_code for r in responses] == [201] * 5, [r.text for r in responses]
    new_ids = {r.json()["id"] for r in responses}
    assert len(new_ids) == 1
    assert new_ids != {old.json()["id"]}
    assert await count_bookings(db_engine, room["id"]) == 2


# --- Ленивая автоотмена внутри создания и фоновая задача одновременно ---------------


async def test_lazy_expiry_frees_slot_for_another_user(harness: Harness, room):
    day = working_day(harness.clock)
    stale = await harness["alice"].post("/bookings", json=slot(room["id"], day, 10), headers=idem())
    harness.clock.advance(minutes=15)

    taken_over = await harness["bob"].post(
        "/bookings", json=slot(room["id"], day, 10), headers=idem()
    )

    assert taken_over.status_code == 201, "просроченный pending слот не занимает"
    current = await harness["alice"].get(f"/bookings/{stale.json()['id']}")
    assert current.json()["status"] == "cancelled"


async def test_creators_and_sweeper_in_parallel_never_fail(harness: Harness, room):
    """
    Просроченные pending в одной переговорке, две фоновые очистки и создатели
    броней на те же слоты одновременно. Взаимных блокировок и 500 нет.
    """
    day = working_day(harness.clock)
    for user, hours in (("alice", range(8, 13)), ("bob", range(13, 18))):
        for hour in hours:
            created = await harness[user].post(
                "/bookings", json=slot(room["id"], day, hour), headers=idem()
            )
            assert created.status_code == 201
    harness.clock.advance(minutes=16)

    container = harness.app.state.container

    async def sweep() -> None:
        async with container.sessionmaker() as session:
            await ExpiryService(session, container.policy, harness.clock).run()

    # Каждый занимает слоты другого: bob — утренние слоты alice, alice — вечерние bob.
    plan = [("bob", hour) for hour in range(8, 13)] + [("alice", hour) for hour in range(13, 18)]

    def book(user: str, hour: int) -> Any:
        return harness[user].post("/bookings", json=slot(room["id"], day, hour), headers=idem())

    *responses, _, _ = await asyncio.gather(
        *[book(user, hour) for user, hour in plan], sweep(), sweep()
    )

    assert_no_server_errors(responses)
    for response in responses:
        if response.status_code != 201:
            # Строку держала фоновая очистка: создание её не ждёт, а честно
            # видит слот ещё занятым. Повтор через мгновение проходит.
            assert response.status_code == 409, response.text
            assert response.json()["error"]["code"] == "SLOT_TAKEN"
    retried = await asyncio.gather(
        *[
            book(user, hour)
            for (user, hour), response in zip(plan, responses, strict=True)
            if response.status_code != 201
        ]
    )
    assert all(r.status_code == 201 for r in retried), [r.text for r in retried]
