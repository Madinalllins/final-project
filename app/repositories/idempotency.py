from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import delete, null, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import IdempotencyKey


class IdempotencyRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, user_id: int, key: uuid.UUID) -> IdempotencyKey | None:
        return await self._session.get(IdempotencyKey, (user_id, key), populate_existing=True)

    async def try_reserve(
        self,
        user_id: int,
        key: uuid.UUID,
        request_hash: str,
        *,
        now: datetime,
        expired_before: datetime,
    ) -> bool:
        """
        Занимает ключ в текущей транзакции одной атомарной командой.

        True — ключ свободен или его прежняя запись истекла (created_at <=
        expired_before): запись переписывается под новый запрос, старый ответ
        забывается. False — ключ занят действующей записью, её надо прочитать
        и ответить сохранённым результатом.

        Отдельного «прочитать → удалить истёкший → вставить» нет: между этими
        шагами конкурент или фоновая очистка могли бы изменить строку.
        Если ключ параллельно занимает другая транзакция, команда ждёт её
        завершения на первичном ключе и решает по закоммиченной версии.
        """
        statement = insert(IdempotencyKey).values(
            user_id=user_id, key=key, request_hash=request_hash, created_at=now
        )
        statement = statement.on_conflict_do_update(
            index_elements=["user_id", "key"],
            set_={
                "request_hash": statement.excluded.request_hash,
                "created_at": statement.excluded.created_at,
                # null(), а не None: для JSONB None записался бы как JSON-значение null.
                "booking_id": null(),
                "response_body": null(),
            },
            where=IdempotencyKey.created_at <= expired_before,
        ).returning(IdempotencyKey.key)
        return (await self._session.execute(statement)).scalar_one_or_none() is not None

    async def complete(
        self, user_id: int, key: uuid.UUID, *, booking_id: int, response_body: dict[str, Any]
    ) -> None:
        await self._session.execute(
            update(IdempotencyKey)
            .where(IdempotencyKey.user_id == user_id, IdempotencyKey.key == key)
            .values(booking_id=booking_id, response_body=response_body)
        )

    async def delete_expired(self, expired_before: datetime) -> int:
        """Удаляет записи с created_at <= expired_before — та же граница, что в try_reserve."""
        result = await self._session.execute(
            delete(IdempotencyKey).where(IdempotencyKey.created_at <= expired_before)
        )
        return result.rowcount or 0
