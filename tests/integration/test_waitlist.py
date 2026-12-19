"""Расширение «Лист ожидания»."""

from __future__ import annotations

import asyncio
from datetime import datetime, time, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.services.bookings import ExpiryResult, ExpiryService

from .conftest import MSK, Harness, idem, slot, working_day

pytestmark = pytest.mark.asyncio

ENTRY_FIELDS = {
    "id",
    "resource_id",
    "user_id",
    "starts_at",
    "ends_at",
    "comment",
    "status",
    "position",
    "booking_id",
    "calendar_data_stale",
    "created_at",
}


async def book(harness: Harness, user: str, payload: dict[str, Any]) -> dict[str, Any]:
    response = await harness[user].post("/bookings", json=payload, headers=idem())
    assert response.status_code == 201, response.text
    return response.json()


async def join(harness: Harness, user: str, payload: dict[str, Any]) -> dict[str, Any]:
    response = await harness[user].post("/waitlist", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


async def entry(harness: Harness, user: str, entry_id: int) -> dict[str, Any]:
    response = await harness[user].get(f"/waitlist/{entry_id}")
    assert response.status_code == 200, response.text
    return response.json()


async def sweep(harness: Harness) -> ExpiryResult:
    container = harness.app.state.container
    async with container.sessionmaker() as session:
        return await ExpiryService(session, container.policy, harness.clock).run()


async def active_owners(engine: AsyncEngine, resource_id: int) -> list[int]:
    """Владельцы активных броней переговорки — для проверки «слот достался одному»."""
    async with engine.connect() as conn:
        rows = await conn.execute(
            text(
                "SELECT user_id FROM bookings WHERE resource_id = :id "
                "AND status IN ('pending', 'confirmed') ORDER BY id"
            ),
            {"id": resource_id},
        )
        return list(rows.scalars())


async def create_room(harness: Harness, name: str) -> dict[str, Any]:
    response = await harness["admin"].post("/resources", json={"name": name, "capacity": 4})
    assert response.status_code == 201
    return response.json()


# --- постановка в очередь ------------------------------------------------------------


async def test_join_taken_slot_shows_position_and_is_private(harness: Harness, room):
    day = working_day(harness.clock)
    payload = slot(room["id"], day, 10)
    await book(harness, "alice", payload)

    bob = await harness["bob"].post(
        "/waitlist", json={**payload, "comment": "Очень нужно", "status": "fulfilled", "id": 99}
    )
    assert bob.status_code == 201, bob.text
    body = bob.json()
    assert set(body) == ENTRY_FIELDS
    assert body["status"] == "waiting", "статус задаёт сервер"
    assert body["id"] != 99
    assert body["position"] == 1
    assert body["booking_id"] is None
    assert body["comment"] == "Очень нужно"
    assert bob.headers["Location"].endswith(f"/waitlist/{body['id']}")

    admin = await join(harness, "admin", payload)
    assert admin["position"] == 2

    mine = await harness["bob"].get("/waitlist")
    assert [e["id"] for e in mine.json()["data"]] == [body["id"]]
    assert mine.json()["pagination"]["total"] == 1
    assert (await harness["alice"].get("/waitlist")).json()["pagination"]["total"] == 0

    foreign = await harness["alice"].get(f"/waitlist/{body['id']}")
    assert foreign.status_code == 403
    assert foreign.json()["error"]["code"] == "FORBIDDEN"
    missing = await harness["bob"].get("/waitlist/99999")
    assert missing.status_code == 404


async def test_join_free_slot_is_conflict(harness: Harness, room):
    day = working_day(harness.clock)
    await book(harness, "alice", slot(room["id"], day, 10))

    response = await harness["bob"].post("/waitlist", json=slot(room["id"], day, 12))

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "WAITLIST_SLOT_AVAILABLE"


async def test_partially_taken_slot_can_be_joined(harness: Harness, room):
    day = working_day(harness.clock)
    await book(harness, "alice", slot(room["id"], day, 10))

    created = await join(harness, "bob", slot(room["id"], day, 10, minutes=120))

    assert created["status"] == "waiting"


async def test_duplicate_and_own_slot_are_rejected(harness: Harness, room):
    day = working_day(harness.clock)
    payload = slot(room["id"], day, 10)
    await book(harness, "alice", payload)
    first = await join(harness, "bob", payload)

    again = await harness["bob"].post("/waitlist", json=payload)
    own = await harness["alice"].post("/waitlist", json=payload)

    for response in (again, own):
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "WAITLIST_DUPLICATE"

    left = await harness["bob"].post(f"/waitlist/{first['id']}/cancel")
    assert left.status_code == 200
    rejoined = await join(harness, "bob", payload)
    assert rejoined["id"] != first["id"], "после выхода можно встать снова — в конец очереди"


async def test_parallel_duplicate_joins_create_one_entry(harness: Harness, room):
    day = working_day(harness.clock)
    payload = slot(room["id"], day, 10)
    await book(harness, "alice", payload)

    responses = await asyncio.gather(
        *[harness["bob"].post("/waitlist", json=payload) for _ in range(5)]
    )

    codes = sorted(r.status_code for r in responses)
    assert codes == [201, 409, 409, 409, 409], [r.text for r in responses]
    assert {r.json()["error"]["code"] for r in responses if r.status_code == 409} == {
        "WAITLIST_DUPLICATE"
    }
    assert (await harness["bob"].get("/waitlist")).json()["pagination"]["total"] == 1


async def test_join_applies_booking_rules(harness: Harness, room, db_engine):
    day = working_day(harness.clock)
    await book(harness, "alice", slot(room["id"], day, 10))

    misaligned = await harness["bob"].post("/waitlist", json=slot(room["id"], day, 10, minute=5))
    too_long = await harness["bob"].post(
        "/waitlist", json=slot(room["id"], day, 10, minutes=9 * 60)
    )
    saturday = day + timedelta(days=(5 - day.weekday()) % 7)
    weekend = await harness["bob"].post("/waitlist", json=slot(room["id"], saturday, 10))
    unknown_room = await harness["bob"].post("/waitlist", json=slot(99999, day, 10))
    anonymous = await harness["anonymous"].post("/waitlist", json=slot(room["id"], day, 10))

    for response, field in ((misaligned, "starts_at"), (too_long, "ends_at")):
        assert response.status_code == 422, response.text
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"
        assert response.json()["error"]["details"][0]["field"] == field
    assert weekend.status_code == 422
    assert weekend.json()["error"]["code"] == "NON_WORKING_DAY"
    assert unknown_room.status_code == 404
    assert anonymous.status_code == 401

    harness.clock.now = datetime.combine(day, time(10, 30), tzinfo=MSK)
    past = await harness["bob"].post("/waitlist", json=slot(room["id"], day, 10))
    assert past.status_code == 422
    assert past.json()["error"]["details"][0]["field"] == "starts_at"

    async with db_engine.begin() as conn:
        await conn.execute(
            text("UPDATE resources SET is_active = false WHERE id = :id"), {"id": room["id"]}
        )
    inactive = await harness["bob"].post("/waitlist", json=slot(room["id"], day, 12))
    assert inactive.status_code == 409
    assert inactive.json()["error"]["code"] == "RESOURCE_INACTIVE"


async def test_leave_queue(harness: Harness, room, db_engine):
    day = working_day(harness.clock)
    alice_booking = await book(harness, "alice", slot(room["id"], day, 10))
    bob = await join(harness, "bob", slot(room["id"], day, 10))

    left = await harness["bob"].post(f"/waitlist/{bob['id']}/cancel")
    assert left.status_code == 200
    assert left.json()["status"] == "cancelled"
    assert left.json()["position"] is None

    again = await harness["bob"].post(f"/waitlist/{bob['id']}/cancel")
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "INVALID_STATE"
    foreign = await harness["alice"].post(f"/waitlist/{bob['id']}/cancel")
    assert foreign.status_code == 403

    await harness["alice"].post(f"/bookings/{alice_booking['id']}/cancel")
    assert (await entry(harness, "bob", bob["id"]))["status"] == "cancelled"
    assert await active_owners(db_engine, room["id"]) == [], "вышедшему слот не передаётся"


# --- передача слота ------------------------------------------------------------------


async def test_cancel_hands_slot_to_first_in_queue(harness: Harness, room):
    day = working_day(harness.clock)
    payload = slot(room["id"], day, 10)
    alice_booking = await book(harness, "alice", payload)
    bob = await join(harness, "bob", {**payload, "comment": "Демо заказчику"})
    admin = await join(harness, "admin", payload)
    harness.clock.advance(minutes=3)

    cancelled = await harness["alice"].post(f"/bookings/{alice_booking['id']}/cancel")
    assert cancelled.status_code == 200

    bob_entry = await entry(harness, "bob", bob["id"])
    assert bob_entry["status"] == "fulfilled"
    assert bob_entry["position"] is None
    booking = (await harness["bob"].get(f"/bookings/{bob_entry['booking_id']}")).json()
    assert booking["status"] == "pending", "бронь из очереди тоже нужно подтвердить"
    assert booking["starts_at"] == alice_booking["starts_at"]
    assert booking["comment"] == "Демо заказчику"
    assert datetime.fromisoformat(booking["created_at"]) == harness.clock.now

    admin_entry = await entry(harness, "admin", admin["id"])
    assert admin_entry["status"] == "waiting"
    assert admin_entry["position"] == 1, "очередь сдвинулась"

    confirmed = await harness["bob"].post(f"/bookings/{booking['id']}/confirm")
    assert confirmed.status_code == 200


async def test_unconfirmed_hand_off_passes_slot_down_the_queue(harness: Harness, room):
    day = working_day(harness.clock)
    payload = slot(room["id"], day, 10)
    alice_booking = await book(harness, "alice", payload)
    bob = await join(harness, "bob", payload)
    admin = await join(harness, "admin", payload)
    await harness["alice"].post(f"/bookings/{alice_booking['id']}/cancel")
    bob_booking_id = (await entry(harness, "bob", bob["id"]))["booking_id"]

    harness.clock.advance(minutes=15)
    result = await sweep(harness)

    assert result.cancelled_bookings == 1
    assert result.handed_off == 1
    assert (await harness["bob"].get(f"/bookings/{bob_booking_id}")).json()["status"] == "cancelled"
    admin_entry = await entry(harness, "admin", admin["id"])
    assert admin_entry["status"] == "fulfilled"
    admin_booking = await harness["admin"].get(f"/bookings/{admin_entry['booking_id']}")
    assert admin_booking.json()["status"] == "pending"


async def test_confirm_after_ttl_hands_slot_off_at_once(harness: Harness, room):
    day = working_day(harness.clock)
    payload = slot(room["id"], day, 10)
    alice_booking = await book(harness, "alice", payload)
    bob = await join(harness, "bob", payload)
    harness.clock.advance(minutes=16)

    late = await harness["alice"].post(f"/bookings/{alice_booking['id']}/confirm")

    assert late.status_code == 409
    assert (await entry(harness, "bob", bob["id"]))["status"] == "fulfilled"


async def test_queue_beats_direct_booking_after_auto_cancel(harness: Harness, room):
    """
    Неподтверждённая бронь просрочена, но фоновая задача ещё не прошла.
    Обычно такой слот уже свободен, но на него есть очередь — он обещан ей:
    прямое бронирование получает 409, а не отбирает слот у очереди.
    """
    day = working_day(harness.clock)
    payload = slot(room["id"], day, 10)
    await book(harness, "alice", payload)
    bob = await join(harness, "bob", payload)
    harness.clock.advance(minutes=15)

    availability = await harness["admin"].get(
        f"/resources/{room['id']}/availability", params={"date": day.isoformat()}
    )
    wanted_start = datetime.fromisoformat(payload["starts_at"])
    wanted_end = datetime.fromisoformat(payload["ends_at"])
    for free in availability.json()["slots"]:
        free_start = datetime.fromisoformat(free["starts_at"])
        free_end = datetime.fromisoformat(free["ends_at"])
        assert free_end <= wanted_start or free_start >= wanted_end, "слот обещан очереди"
    direct = await harness["admin"].post("/bookings", json=payload, headers=idem())
    assert direct.status_code == 409
    assert direct.json()["error"]["code"] == "SLOT_TAKEN"

    await sweep(harness)
    assert (await entry(harness, "bob", bob["id"]))["status"] == "fulfilled"


async def test_fifo_skips_entries_the_freed_time_does_not_fit(harness: Harness, room):
    day = working_day(harness.clock)
    first_hour = await book(harness, "alice", slot(room["id"], day, 10))
    await book(harness, "alice", slot(room["id"], day, 11))
    bob = await join(harness, "bob", slot(room["id"], day, 10, minutes=120))  # раньше в очереди
    admin = await join(harness, "admin", slot(room["id"], day, 10))

    await harness["alice"].post(f"/bookings/{first_hour['id']}/cancel")

    assert (await entry(harness, "bob", bob["id"]))["status"] == "waiting", (
        "освободился только час из двух — первому в очереди слот не подходит"
    )
    assert (await entry(harness, "admin", admin["id"]))["status"] == "fulfilled"


async def test_hand_off_respects_active_limit(harness: Harness, room):
    day = working_day(harness.clock)
    other = await create_room(harness, "Соседняя")
    for hour in range(9, 14):
        await book(harness, "bob", slot(other["id"], day, hour))
    payload = slot(room["id"], day, 15)
    alice_booking = await book(harness, "alice", payload)
    bob = await join(harness, "bob", payload)
    admin = await join(harness, "admin", payload)

    await harness["alice"].post(f"/bookings/{alice_booking['id']}/cancel")

    bob_entry = await entry(harness, "bob", bob["id"])
    assert bob_entry["status"] == "waiting", "у bob уже 5 активных броней"
    assert bob_entry["position"] == 1
    assert (await entry(harness, "admin", admin["id"]))["status"] == "fulfilled"


async def test_skipped_entry_gets_free_slot_later(harness: Harness, room):
    """Сотрудник был на лимите, потом освободил место — фоновая сверка отдаёт ему слот."""
    day = working_day(harness.clock)
    other = await create_room(harness, "Соседняя")
    bob_bookings = [await book(harness, "bob", slot(other["id"], day, h)) for h in range(9, 14)]
    payload = slot(room["id"], day, 15)
    alice_booking = await book(harness, "alice", payload)
    bob = await join(harness, "bob", payload)
    await harness["alice"].post(f"/bookings/{alice_booking['id']}/cancel")
    assert (await entry(harness, "bob", bob["id"]))["status"] == "waiting"

    await harness["bob"].post(f"/bookings/{bob_bookings[0]['id']}/cancel")
    result = await sweep(harness)

    assert result.handed_off == 1
    assert (await entry(harness, "bob", bob["id"]))["status"] == "fulfilled"


async def test_started_slot_is_not_handed_off_and_entry_expires(harness: Harness, room, db_engine):
    day = working_day(harness.clock)
    harness.clock.now = datetime.combine(day, time(9, 0), tzinfo=MSK)
    alice_booking = await book(harness, "alice", slot(room["id"], day, 10))
    bob = await join(harness, "bob", slot(room["id"], day, 10))

    harness.clock.now = datetime.combine(day, time(10, 20), tzinfo=MSK)
    await harness["alice"].post(f"/bookings/{alice_booking['id']}/cancel")
    assert await active_owners(db_engine, room["id"]) == [], "начавшийся слот не передаётся"

    result = await sweep(harness)
    assert result.expired_waitlist_entries == 1
    expired = await entry(harness, "bob", bob["id"])
    assert expired["status"] == "expired"
    assert expired["position"] is None


async def test_inactive_room_holds_the_queue_until_reactivated(harness: Harness, room, db_engine):
    day = working_day(harness.clock)
    alice_booking = await book(harness, "alice", slot(room["id"], day, 10))
    bob = await join(harness, "bob", slot(room["id"], day, 10))

    async def set_active(value: bool) -> None:
        async with db_engine.begin() as conn:
            await conn.execute(
                text("UPDATE resources SET is_active = :v WHERE id = :id"),
                {"v": value, "id": room["id"]},
            )

    await set_active(False)
    await harness["alice"].post(f"/bookings/{alice_booking['id']}/cancel")
    assert (await entry(harness, "bob", bob["id"]))["status"] == "waiting"
    assert (await sweep(harness)).handed_off == 0

    await set_active(True)
    assert (await sweep(harness)).handed_off == 1
    assert (await entry(harness, "bob", bob["id"]))["status"] == "fulfilled"


# --- гонки -----------------------------------------------------------------------------


async def test_cancel_racing_direct_bookings_gives_slot_to_queue(harness: Harness, room, db_engine):
    day = working_day(harness.clock)
    payload = slot(room["id"], day, 10)
    alice_booking = await book(harness, "alice", payload)
    bob = await join(harness, "bob", payload)
    bob_id = bob["user_id"]

    cancel, *direct = await asyncio.gather(
        harness["alice"].post(f"/bookings/{alice_booking['id']}/cancel"),
        *[harness["admin"].post("/bookings", json=payload, headers=idem()) for _ in range(3)],
    )

    assert cancel.status_code == 200
    assert [r.status_code for r in direct] == [409, 409, 409], [r.text for r in direct]
    assert await active_owners(db_engine, room["id"]) == [bob_id]


async def test_parallel_cancels_free_a_long_slot_for_the_queue(harness: Harness, room, db_engine):
    """Двухчасовая заявка ждёт, пока освободятся оба часа; их отменяют одновременно."""
    day = working_day(harness.clock)
    first = await book(harness, "alice", slot(room["id"], day, 10))
    second = await book(harness, "admin", slot(room["id"], day, 11))
    bob = await join(harness, "bob", slot(room["id"], day, 10, minutes=120))

    responses = await asyncio.gather(
        harness["alice"].post(f"/bookings/{first['id']}/cancel"),
        harness["admin"].post(f"/bookings/{second['id']}/cancel"),
    )

    assert [r.status_code for r in responses] == [200, 200]
    assert (await entry(harness, "bob", bob["id"]))["status"] == "fulfilled"
    assert await active_owners(db_engine, room["id"]) == [bob["user_id"]]


async def test_joins_racing_a_cancel_never_double_book(harness: Harness, room, db_engine):
    day = working_day(harness.clock)
    payload = slot(room["id"], day, 10)
    alice_booking = await book(harness, "alice", payload)

    responses = await asyncio.gather(
        harness["bob"].post("/waitlist", json=payload),
        harness["admin"].post("/waitlist", json=payload),
        harness["alice"].post(f"/bookings/{alice_booking['id']}/cancel"),
        harness["bob"].post("/waitlist", json=slot(room["id"], day, 10, minutes=30)),
    )

    errors = [(r.status_code, r.text) for r in responses if r.status_code >= 500]
    assert not errors, errors
    for response in responses[:2] + responses[3:]:
        assert response.status_code in (201, 409), response.text
        if response.status_code == 409:
            assert response.json()["error"]["code"] in {
                "WAITLIST_SLOT_AVAILABLE",
                "WAITLIST_DUPLICATE",
            }
    assert len(await active_owners(db_engine, room["id"])) <= 1


async def test_busy_waitlister_is_skipped_without_blocking_cancel(
    harness: Harness, room, db_engine
):
    """
    Пока bob сам создаёт бронь (строка пользователя занята), передача слота его
    не ждёт: слот уходит следующему, а отмена не зависает.
    """
    day = working_day(harness.clock)
    payload = slot(room["id"], day, 10)
    alice_booking = await book(harness, "alice", payload)
    bob = await join(harness, "bob", payload)
    admin = await join(harness, "admin", payload)

    async with db_engine.connect() as conn:
        tx = await conn.begin()
        await conn.execute(
            text("SELECT id FROM users WHERE id = :id FOR NO KEY UPDATE"), {"id": bob["user_id"]}
        )
        cancelled = await asyncio.wait_for(
            harness["alice"].post(f"/bookings/{alice_booking['id']}/cancel"), timeout=5
        )
        await tx.rollback()

    assert cancelled.status_code == 200
    assert (await entry(harness, "bob", bob["id"]))["status"] == "waiting"
    assert (await entry(harness, "admin", admin["id"]))["status"] == "fulfilled"
