"""Расширение «Оборудование»."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from .conftest import Harness

pytestmark = pytest.mark.asyncio


async def create_equipment(
    harness: Harness, name: str = "Проектор Epson", kind: str = "projector"
) -> dict[str, Any]:
    response = await harness["admin"].post("/equipment", json={"name": name, "kind": kind})
    assert response.status_code == 201, response.text
    return response.json()


async def test_admin_creates_equipment_and_everyone_can_read_it(harness: Harness):
    response = await harness["admin"].post(
        "/equipment", json={"name": "Доска магнитная", "kind": "whiteboard", "id": 999}
    )
    assert response.status_code == 201
    body = response.json()
    assert body["id"] != 999, "идентификатор назначает сервер"
    assert set(body) == {"id", "name", "kind", "created_at"}
    assert response.headers["Location"].endswith(f"/equipment/{body['id']}")

    fetched = await harness["alice"].get(f"/equipment/{body['id']}")
    assert fetched.status_code == 200
    assert fetched.json() == body

    listing = await harness["alice"].get("/equipment", params={"kind": "whiteboard"})
    assert [item["id"] for item in listing.json()["data"]] == [body["id"]]
    assert listing.json()["pagination"]["total"] == 1


async def test_only_admin_manages_equipment(harness: Harness, room):
    equipment = await create_equipment(harness)

    create = await harness["alice"].post("/equipment", json={"name": "ВКС", "kind": "other"})
    install = await harness["alice"].post(
        f"/resources/{room['id']}/equipment", json={"equipment_id": equipment["id"]}
    )
    uninstall = await harness["alice"].delete(
        f"/resources/{room['id']}/equipment/{equipment['id']}"
    )

    for response in (create, install, uninstall):
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "FORBIDDEN"


async def test_equipment_name_is_unique_ignoring_case_and_spaces(harness: Harness):
    await create_equipment(harness, name="Проектор Epson")

    duplicate = await harness["admin"].post(
        "/equipment", json={"name": "  проектор   EPSON ", "kind": "projector"}
    )

    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "EQUIPMENT_NAME_TAKEN"


async def test_concurrent_duplicate_names_create_only_one(harness: Harness):
    """Проверка в сервисе не спасает от гонки — спасает уникальный индекс."""
    responses = await asyncio.gather(
        *[
            harness["admin"].post("/equipment", json={"name": "Экран 85", "kind": "display"})
            for _ in range(5)
        ]
    )
    codes = sorted(r.status_code for r in responses)
    assert codes == [201, 409, 409, 409, 409], codes


async def test_install_and_filter_rooms_by_equipment(harness: Harness, room):
    projector = await create_equipment(harness)
    other_room = (
        await harness["admin"].post(
            "/resources", json={"name": "Без проектора", "capacity": 4, "is_active": False}
        )
    ).json()

    installed = await harness["admin"].post(
        f"/resources/{room['id']}/equipment", json={"equipment_id": projector["id"]}
    )
    assert installed.status_code == 201
    assert installed.json()["equipment"] == projector
    location = installed.headers["Location"]
    assert location.endswith(f"/resources/{room['id']}/equipment/{projector['id']}")

    rooms = await harness["alice"].get(f"/equipment/{projector['id']}/resources")
    assert [r["id"] for r in rooms.json()["data"]] == [room["id"]]
    assert other_room["id"] not in [r["id"] for r in rooms.json()["data"]]

    inactive_only = await harness["alice"].get(
        f"/equipment/{projector['id']}/resources", params={"is_active": False}
    )
    assert inactive_only.json()["pagination"]["total"] == 0

    room_equipment = await harness["alice"].get(f"/resources/{room['id']}/equipment")
    assert room_equipment.json()["data"][0]["equipment"]["name"] == "Проектор Epson"


async def test_installing_same_equipment_twice_is_conflict(harness: Harness, room):
    projector = await create_equipment(harness)
    path = f"/resources/{room['id']}/equipment"

    first = await harness["admin"].post(path, json={"equipment_id": projector["id"]})
    second = await harness["admin"].post(path, json={"equipment_id": projector["id"]})

    assert first.status_code == 201
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "EQUIPMENT_ALREADY_INSTALLED"


async def test_uninstall_frees_equipment_for_reinstall(harness: Harness, room):
    projector = await create_equipment(harness)
    path = f"/resources/{room['id']}/equipment"
    await harness["admin"].post(path, json={"equipment_id": projector["id"]})

    removed = await harness["admin"].delete(f"{path}/{projector['id']}")
    assert removed.status_code == 204
    assert removed.content == b""

    again = await harness["admin"].delete(f"{path}/{projector['id']}")
    assert again.status_code == 404

    missing = await harness["alice"].get(f"{path}/{projector['id']}")
    assert missing.status_code == 404

    reinstalled = await harness["admin"].post(path, json={"equipment_id": projector["id"]})
    assert reinstalled.status_code == 201


async def test_unknown_room_equipment_and_kind_are_rejected(harness: Harness, room):
    projector = await create_equipment(harness)

    no_room = await harness["admin"].post(
        "/resources/99999/equipment", json={"equipment_id": projector["id"]}
    )
    no_equipment = await harness["admin"].post(
        f"/resources/{room['id']}/equipment", json={"equipment_id": 99999}
    )
    bad_kind = await harness["admin"].post("/equipment", json={"name": "Кофемашина", "kind": "tea"})

    assert no_room.status_code == 404
    assert no_equipment.status_code == 404
    assert bad_kind.status_code == 422
    assert bad_kind.json()["error"]["details"][0] == {
        "field": "kind",
        "issue": "enum",
        "message": bad_kind.json()["error"]["details"][0]["message"],
    }
