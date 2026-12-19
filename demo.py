"""Локальная демонстрация через HTTP. Запускать только на учебном стенде."""

import argparse
from datetime import datetime, time, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx


def demo(port: int) -> None:
    with httpx.Client(
        base_url=f"http://127.0.0.1:{port}/api/v1", timeout=15, trust_env=False
    ) as api:
        tokens = {}
        for user in ("admin", "alice", "bob"):
            response = api.post(
                "/auth/token", json={"username": user, "password": f"{user}-secret"}
            )
            response.raise_for_status()
            tokens[user] = response.json()["access_token"]

        def call(user, method, path, body=None, *, expected=200, key=None):
            headers = {"Authorization": f"Bearer {tokens[user]}"}
            if key:
                headers["Idempotency-Key"] = key
            result = api.request(method, path, headers=headers, json=body)
            if result.status_code != expected:
                raise RuntimeError(
                    f"{method} {path}: HTTP {result.status_code} {result.text[:250]}"
                )
            return result.json()

        # Отдельная комната для показа: существующие брони и оборудование не меняем.
        suffix = uuid4().hex[:8]
        room = call(
            "admin", "POST", "/resources", {"name": f"Демо {suffix}", "capacity": 6}, expected=201
        )
        rid = room["id"]
        equipment = call(
            "admin",
            "POST",
            "/equipment",
            {"name": f"Экран {suffix}", "kind": "display"},
            expected=201,
        )
        install = {"equipment_id": equipment["id"]}
        path = f"/resources/{rid}/equipment"
        call("admin", "POST", path, install, expected=201)
        duplicate = call("admin", "POST", path, install, expected=409)
        print(f"1. Зал {rid}: экран установлен. Повтор → 409", duplicate["error"]["code"])
        tz = ZoneInfo("Europe/Moscow")
        day = datetime.now(tz).date() + timedelta(days=1)
        while day.weekday() >= 5:
            day += timedelta(days=1)
        start = datetime.combine(day, time(10), tzinfo=tz)
        payload = {
            "resource_id": rid,
            "starts_at": start.isoformat(),
            "ends_at": (start + timedelta(hours=1)).isoformat(),
        }
        key = str(uuid4())
        booking = call("alice", "POST", "/bookings", payload, expected=201, key=key)
        bid = booking["id"]
        repeated = call("alice", "POST", "/bookings", payload, expected=201, key=key)
        if repeated["id"] != bid:
            raise RuntimeError("При повторе появился дубликат")
        print(
            f"2. Alice забронировала зал на {day}, 10:00–11:00 МСК. Повтор вернул тот же ID {bid}."
        )
        item = call("bob", "POST", "/waitlist", payload, expected=201)
        print("3. Bob в очереди. Позиция", item["position"])
        call("alice", "POST", f"/bookings/{bid}/cancel")
        status = call("bob", "GET", f"/waitlist/{item['id']}")
        if status["status"] != "fulfilled" or not status["booking_id"]:
            raise RuntimeError("Передача отложена. Проверьте лимит активных броней Bob.")
        booking_path = f"/bookings/{status['booking_id']}"
        print("4. Alice отменила бронь. Заявка Bob получила статус fulfilled.")
        confirmed = call("bob", "POST", booking_path + "/confirm")
        print("5. Bob подтвердил бронь", confirmed["id"], confirmed["status"])
        call("bob", "POST", booking_path + "/cancel")
        print(
            "6. Демонстрация завершена. Время снова свободно. Зал и экран остались для просмотра."
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    try:
        demo(parser.parse_args().port)
    except (httpx.HTTPError, RuntimeError) as err:
        raise SystemExit(f"Ошибка демонстрации: {err}") from err
