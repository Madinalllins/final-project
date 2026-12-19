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


async def test_concurrent_install_creates_single_record(harness: Harness, room):
    """Пять одновременных установок одного оборудования в одну переговорку."""
    projector = await create_equipment(harness)
    path = f"/resources/{room['id']}/equipment"

    responses = await asyncio.gather(
        *[harness["admin"].post(path, json={"equipment_id": projector["id"]}) for _ in range(5)]
    )

    codes = sorted(r.status_code for r in responses)
    assert codes == [201, 409, 409, 409, 409], codes
    assert {r.json()["error"]["code"] for r in responses if r.status_code == 409} == {
        "EQUIPMENT_ALREADY_INSTALLED"
    }
    installed = await harness["alice"].get(path)
    assert installed.json()["pagination"]["total"] == 1
    assert [item["equipment"]["id"] for item in installed.json()["data"]] == [projector["id"]]


async def create_room(harness: Harness, name: str, *, is_active: bool = True) -> dict[str, Any]:
    response = await harness["admin"].post(
        "/resources", json={"name": name, "capacity": 6, "is_active": is_active}
    )
    assert response.status_code == 201, response.text
    return response.json()


async def test_rooms_with_equipment_filter_pagination_and_uninstall(harness: Harness, room):
    projector = await create_equipment(harness, name="Проектор")
    display = await create_equipment(harness, name="Экран", kind="display")
    active_b = await create_room(harness, "Активная Б")
    inactive_c = await create_room(harness, "Неактивная В", is_active=False)
    display_only = await create_room(harness, "Только экран")
    await create_room(harness, "Пустая")

    for target in (room, active_b, inactive_c):
        response = await harness["admin"].post(
            f"/resources/{target['id']}/equipment", json={"equipment_id": projector["id"]}
        )
        assert response.status_code == 201
    # Второе оборудование в той же переговорке не должно давать дублей в выдаче.
    for target in (room, display_only):
        await harness["admin"].post(
            f"/resources/{target['id']}/equipment", json={"equipment_id": display["id"]}
        )

    path = f"/equipment/{projector['id']}/resources"

    async def ids(**params: Any) -> tuple[list[int], dict[str, Any]]:
        response = await harness["alice"].get(path, params=params)
        assert response.status_code == 200, response.text
        body = response.json()
        return [r["id"] for r in body["data"]], body["pagination"]

    all_ids, page = await ids()
    assert all_ids == [room["id"], active_b["id"], inactive_c["id"]]
    assert len(all_ids) == len(set(all_ids)), "без дублей"
    assert page == {"total": 3, "limit": 20, "offset": 0, "has_more": False}

    active_ids, page = await ids(is_active="true")
    assert active_ids == [room["id"], active_b["id"]]
    assert page["total"] == 2

    inactive_ids, page = await ids(is_active="false")
    assert inactive_ids == [inactive_c["id"]]
    assert page["total"] == 1

    first, page = await ids(limit=2, offset=0)
    assert first == [room["id"], active_b["id"]]
    assert page == {"total": 3, "limit": 2, "offset": 0, "has_more": True}
    second, page = await ids(limit=2, offset=2)
    assert second == [inactive_c["id"]]
    assert page == {"total": 3, "limit": 2, "offset": 2, "has_more": False}
    beyond, page = await ids(limit=2, offset=10)
    assert beyond == []
    assert page["total"] == 3

    removed = await harness["admin"].delete(
        f"/resources/{active_b['id']}/equipment/{projector['id']}"
    )
    assert removed.status_code == 204
    after, page = await ids()
    assert after == [room["id"], inactive_c["id"]]
    assert page["total"] == 2

    displays, page = await ids_for(harness, display["id"])
    assert displays == [room["id"], display_only["id"]]
    assert page["total"] == 2

    unknown = await harness["alice"].get("/equipment/99999/resources")
    assert unknown.status_code == 404
    assert unknown.json()["error"]["code"] == "NOT_FOUND"


async def ids_for(harness: Harness, equipment_id: int) -> tuple[list[int], dict[str, Any]]:
    body = (await harness["alice"].get(f"/equipment/{equipment_id}/resources")).json()
    return [r["id"] for r in body["data"]], body["pagination"]


def assert_error(response: Any, status: int, code: str, field: str | None = None) -> None:
    """Ответ — по контракту: {"error": {code, message, details[], request_id}}."""
    assert response.status_code == status, response.text
    error = response.json()["error"]
    assert set(error) == {"code", "message", "details", "request_id"}
    assert error["code"] == code
    assert error["message"]
    assert error["request_id"] == response.headers["X-Request-ID"]
    for detail in error["details"]:
        assert set(detail) == {"field", "issue", "message"}
    if field is not None:
        assert field in [d["field"] for d in error["details"]], error["details"]


@pytest.mark.parametrize(
    ("name", "issue"),
    [
        ("", "minimum"),
        ("   ", "format"),
        ("Я" * 121, "maximum"),
        (None, "required"),
    ],
)
async def test_equipment_name_validation(harness: Harness, name: str | None, issue: str):
    body: dict[str, Any] = {"kind": "other"}
    if name is not None:
        body["name"] = name
    response = await harness["admin"].post("/equipment", json=body)
    assert_error(response, 422, "VALIDATION_ERROR", field="name")
    assert response.json()["error"]["details"][0]["issue"] == issue

    listing = await harness["admin"].get("/equipment")
    assert listing.json()["pagination"]["total"] == 0


async def test_equipment_name_of_max_length_is_accepted(harness: Harness):
    response = await harness["admin"].post("/equipment", json={"name": "Я" * 120, "kind": "other"})
    assert response.status_code == 201
    assert response.json()["name"] == "Я" * 120


@pytest.mark.parametrize("equipment_id", [0, -1, "abc", None])
async def test_install_rejects_invalid_equipment_id(harness: Harness, room, equipment_id: Any):
    body = {} if equipment_id is None else {"equipment_id": equipment_id}
    response = await harness["admin"].post(f"/resources/{room['id']}/equipment", json=body)
    assert_error(response, 422, "VALIDATION_ERROR", field="equipment_id")


@pytest.mark.parametrize("equipment_id", ["0", "abc"])
async def test_invalid_equipment_id_in_path(harness: Harness, room, equipment_id: str):
    for response in (
        await harness["alice"].get(f"/equipment/{equipment_id}"),
        await harness["alice"].get(f"/equipment/{equipment_id}/resources"),
        await harness["admin"].delete(f"/resources/{room['id']}/equipment/{equipment_id}"),
    ):
        assert_error(response, 422, "VALIDATION_ERROR", field="equipment_id")


async def test_repeated_uninstall_is_not_found(harness: Harness, room):
    projector = await create_equipment(harness)
    path = f"/resources/{room['id']}/equipment"
    await harness["admin"].post(path, json={"equipment_id": projector["id"]})

    first = await harness["admin"].delete(f"{path}/{projector['id']}")
    second = await harness["admin"].delete(f"{path}/{projector['id']}")
    never_installed = await harness["admin"].delete(f"{path}/99999")

    assert first.status_code == 204
    assert_error(second, 404, "NOT_FOUND")
    assert_error(never_installed, 404, "NOT_FOUND")


async def test_equipment_endpoints_require_authentication(harness: Harness, room):
    anonymous = harness["anonymous"]
    responses = [
        await anonymous.get("/equipment"),
        await anonymous.post("/equipment", json={"name": "ВКС", "kind": "other"}),
        await anonymous.get("/equipment/1"),
        await anonymous.get("/equipment/1/resources"),
        await anonymous.get(f"/resources/{room['id']}/equipment"),
        await anonymous.post(f"/resources/{room['id']}/equipment", json={"equipment_id": 1}),
        await anonymous.get(f"/resources/{room['id']}/equipment/1"),
        await anonymous.delete(f"/resources/{room['id']}/equipment/1"),
    ]
    for response in responses:
        assert_error(response, 401, "UNAUTHORIZED")
        assert response.headers["WWW-Authenticate"].startswith("Bearer")

    broken = await anonymous.get("/equipment", headers={"Authorization": "Bearer not-a-jwt"})
    assert_error(broken, 401, "UNAUTHORIZED")
