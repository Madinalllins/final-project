from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import delete, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import IdempotencyKey


class IdempotencyRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, user_id: int, key: uuid.UUID) -> IdempotencyKey | None:
        return await self._session.get(IdempotencyKey, (user_id, key), populate_existing=True)

    async def try_reserve(
        self, user_id: int, key: uuid.UUID, request_hash: str, now: datetime
    ) -> bool:
        """
        Занимает ключ в текущей транзакции. False — ключ уже занят.

        Если ключ параллельно вставляет другая транзакция, INSERT ждёт её
        завершения на уникальном индексе: после commit конкурента получаем
        False и читаем его результат, после rollback — занимаем ключ сами.
        """
        statement = (
            insert(IdempotencyKey)
            .values(user_id=user_id, key=key, request_hash=request_hash, created_at=now)
            .on_conflict_do_nothing(index_elements=["user_id", "key"])
            .returning(IdempotencyKey.key)
        )
        return (await self._session.execute(statement)).scalar_one_or_none() is not None

    async def complete(
        self, user_id: int, key: uuid.UUID, *, booking_id: int, response_body: dict[str, Any]
    ) -> None:
        await self._session.execute(
            update(IdempotencyKey)
            .where(IdempotencyKey.user_id == user_id, IdempotencyKey.key == key)
            .values(booking_id=booking_id, response_body=response_body)
        )

    async def delete_created_before(self, moment: datetime) -> int:
        result = await self._session.execute(
            delete(IdempotencyKey).where(IdempotencyKey.created_at < moment)
        )
        return result.rowcount or 0
