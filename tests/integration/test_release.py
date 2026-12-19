"""Проверки границ данных и блокировок, воспроизводимые с настоящей PostgreSQL."""

import asyncio
from datetime import datetime, time
from uuid import uuid4

import pytest
from sqlalchemy import text

from .conftest import MSK, idem, slot, wait_until_blocked, working_day
from .test_waitlist import book, entry, join, sweep

pytestmark = pytest.mark.asyncio


async def test_bad_inputs_are_client_errors(harness, room):
    admin = harness["admin"]
    huge = 2**63
    for url in [
        f"/resources/{huge}",
        f"/equipment/{huge}",
        f"/bookings/{huge}",
        f"/waitlist/{huge}",
        f"/resources?offset={huge}",
        f"/bookings?resource_id={huge}",
        f"/waitlist?resource_id={huge}",
        f"/resources/{room['id']}/availability?date=9999-12-31",
        f"/resources/{room['id']}/availability?date=0001-01-01",
        "/bookings?from=2030-01-02T00:00:00Z&to=2030-01-01T00:00:00Z",
    ]:
        response = await admin.get(url)
        assert response.status_code == 422, (url, response.text)
        assert response.json()["error"]["request_id"] == response.headers["x-request-id"]
    assert (await admin.post("/resources", json={"name": "  ", "capacity": 4})).status_code == 422
    for password in ("x" * 73, "я" * 37):
        result = await harness["anonymous"].post(
            "/auth/token", json={"username": "alice", "password": password}
        )
        assert result.status_code == 401


async def test_both_spellings_share_one_key(harness, room):
    body = slot(room["id"], working_day(harness.clock), 10)
    key = str(uuid4())
    alice = harness["alice"]
    first = await alice.post("/bookings", json=body, headers={"X-Idempotency-Key": key})
    second = await alice.post("/bookings", json=body, headers={"Idempotency-Key": key})
    assert first.status_code == second.status_code == 201
    assert first.json() == second.json()
    bad = await alice.post("/bookings", json=body, headers={**idem(), "X-Idempotency-Key": key})
    assert bad.status_code == 400


@pytest.mark.parametrize("endpoint", ["/bookings", "/waitlist"])
async def test_recheck_start_after_resource_lock(harness, room, db_engine, endpoint):
    day = working_day(harness.clock)
    harness.clock.now = datetime.combine(day, time(9, 59), tzinfo=MSK)
    body = slot(room["id"], day, 10)
    if endpoint == "/waitlist":
        await book(harness, "bob", body)
    async with db_engine.connect() as conn:
        tx = await conn.begin()
        await conn.execute(
            text("SELECT id FROM resources WHERE id=:id FOR UPDATE"), {"id": room["id"]}
        )
        task = asyncio.create_task(harness["alice"].post(endpoint, json=body, headers=idem()))
        await wait_until_blocked(db_engine, task)
        harness.clock.advance(minutes=2)
        await tx.commit()
    assert (await task).status_code == 422


async def test_waiter_keeps_priority_until_next_sweep(harness, room, db_engine):
    day = working_day(harness.clock)
    body = slot(room["id"], day, 10)
    alice = await book(harness, "alice", body)
    bob = await join(harness, "bob", body)
    async with db_engine.connect() as conn:
        tx = await conn.begin()
        await conn.execute(
            text("SELECT id FROM users WHERE id=:id FOR NO KEY UPDATE"), {"id": bob["user_id"]}
        )
        cancelled = await asyncio.wait_for(
            harness["alice"].post(f"/bookings/{alice['id']}/cancel"), timeout=5
        )
        assert cancelled.status_code == 200
        direct = await harness["admin"].post("/bookings", json=body, headers=idem())
        assert direct.status_code == 409
        free = await harness["admin"].get(
            f"/resources/{room['id']}/availability", params={"date": day.isoformat()}
        )
        assert free.status_code == 200
        for interval in free.json()["slots"]:
            assert datetime.fromisoformat(interval["ends_at"]) <= datetime.fromisoformat(
                body["starts_at"]
            ) or datetime.fromisoformat(interval["starts_at"]) >= datetime.fromisoformat(
                body["ends_at"]
            )
        await tx.rollback()
    assert (await sweep(harness)).handed_off == 1
    assert (await entry(harness, "bob", bob["id"]))["status"] == "fulfilled"


async def test_equipment_cyrillic_race(harness):
    async def create(name):
        return await harness["admin"].post("/equipment", json={"name": name, "kind": "display"})

    result = await asyncio.gather(create("ЭКРАН  85"), create(" экран 85 "))
    assert sorted(r.status_code for r in result) == [201, 409]
