"""Сценарии ядра, которые приёмочные тесты не покрывают."""

from __future__ import annotations

import asyncio
from datetime import datetime, time

import pytest

from app.services.bookings import ExpiryService

from .conftest import MSK, Harness, idem, slot, working_day

pytestmark = pytest.mark.asyncio


async def test_pending_booking_is_cancelled_by_expiry_after_ttl(harness: Harness, room):
    day = working_day(harness.clock)
    created = await harness["alice"].post(
        "/bookings", json=slot(room["id"], day, 10), headers=idem()
    )
    assert created.status_code == 201
    booking_id = created.json()["id"]

    container = harness.app.state.container
    harness.clock.advance(minutes=14)
    async with container.sessionmaker() as session:
        result = await ExpiryService(session, container.policy, harness.clock).run()
    assert result.cancelled_bookings == 0, "раньше 15 минут бронь трогать нельзя"

    harness.clock.advance(minutes=1)
    async with container.sessionmaker() as session:
        result = await ExpiryService(session, container.policy, harness.clock).run()
    assert result.cancelled_bookings == 1

    booking = await harness["alice"].get(f"/bookings/{booking_id}")
    assert booking.json()["status"] == "cancelled"

    again = await harness["alice"].post("/bookings", json=slot(room["id"], day, 10), headers=idem())
    assert again.status_code == 201, "автоотмена освобождает слот"


async def test_confirm_after_ttl_is_rejected_even_before_background_sweep(harness: Harness, room):
    day = working_day(harness.clock)
    created = await harness["alice"].post(
        "/bookings", json=slot(room["id"], day, 11), headers=idem()
    )
    booking_id = created.json()["id"]

    harness.clock.advance(minutes=16)
    response = await harness["alice"].post(f"/bookings/{booking_id}/confirm")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "INVALID_STATE"
    current = await harness["alice"].get(f"/bookings/{booking_id}")
    assert current.json()["status"] == "cancelled", "отмена сохраняется, а не откатывается"


async def test_parallel_requests_cannot_exceed_active_limit(harness: Harness, room):
    """Десять одновременных броней на разные часы: лимит 5 не обходится гонкой."""
    day = working_day(harness.clock)
    responses = await asyncio.gather(
        *[
            harness["alice"].post("/bookings", json=slot(room["id"], day, hour), headers=idem())
            for hour in range(8, 18)
        ]
    )
    codes = sorted(r.status_code for r in responses)
    assert codes == [201] * 5 + [409] * 5, codes
    assert {r.json()["error"]["code"] for r in responses if r.status_code == 409} == {
        "BOOKING_LIMIT_REACHED"
    }


async def test_replay_after_start_returns_original_booking_within_key_ttl(harness: Harness, room):
    """
    Повтор через несколько часов, когда бронь уже началась: идемпотентность
    проверяется раньше правила «только будущее». После TTL ключа (24 ч)
    запрос считается новым и проходит все проверки заново.
    """
    day = working_day(harness.clock)
    harness.clock.now = datetime.combine(day, time(9, 0), tzinfo=MSK)
    payload = slot(room["id"], day, 10)
    key = idem()
    first = await harness["alice"].post("/bookings", json=payload, headers=key)
    assert first.status_code == 201, first.text

    harness.clock.now = datetime.combine(day, time(12, 0), tzinfo=MSK)  # бронь уже прошла
    replay = await harness["alice"].post("/bookings", json=payload, headers=key)
    assert replay.status_code == 201
    assert replay.json() == first.json()

    harness.clock.advance(hours=25)
    expired = await harness["alice"].post("/bookings", json=payload, headers=key)
    assert expired.status_code == 422, "ключ забыт, время брони в прошлом"


async def test_same_key_is_scoped_per_user(harness: Harness, room):
    day = working_day(harness.clock)
    key = idem()
    alice = await harness["alice"].post("/bookings", json=slot(room["id"], day, 9), headers=key)
    bob = await harness["bob"].post("/bookings", json=slot(room["id"], day, 13), headers=key)
    assert (alice.status_code, bob.status_code) == (201, 201)
    assert alice.json()["id"] != bob.json()["id"]


async def test_booking_across_midnight_and_naive_time_are_rejected(harness: Harness, room):
    day = working_day(harness.clock)
    overnight = await harness["alice"].post(
        "/bookings", json=slot(room["id"], day, 22, minutes=180), headers=idem()
    )
    assert overnight.status_code == 422
    assert overnight.json()["error"]["details"][0]["field"] == "ends_at"

    naive = slot(room["id"], day, 10)
    naive["starts_at"] = naive["starts_at"][:-6]  # без смещения часового пояса
    response = await harness["alice"].post("/bookings", json=naive, headers=idem())
    assert response.status_code == 422
    assert response.json()["error"]["details"][0]["field"] == "starts_at"


async def test_calendar_outage_marks_booking_as_stale(harness: Harness, room):
    harness.calendar.mode = "fail"
    day = working_day(harness.clock, offset_days=21)
    response = await harness["alice"].post(
        "/bookings", json=slot(room["id"], day, 10), headers=idem()
    )
    assert response.status_code == 201
    assert response.json()["calendar_data_stale"] is True
    stored = await harness["alice"].get(f"/bookings/{response.json()['id']}")
    assert stored.json()["calendar_data_stale"] is True, "признак сохраняется в БД"


async def test_user_sees_only_own_bookings_and_cannot_read_others(harness: Harness, room):
    day = working_day(harness.clock)
    created = await harness["alice"].post(
        "/bookings", json=slot(room["id"], day, 10), headers=idem()
    )
    booking_id = created.json()["id"]

    listing = await harness["bob"].get("/bookings", params={"resource_id": room["id"]})
    assert listing.json()["pagination"]["total"] == 0

    foreign = await harness["bob"].get(f"/bookings/{booking_id}")
    assert foreign.status_code == 403
    assert foreign.json()["error"]["code"] == "FORBIDDEN"
