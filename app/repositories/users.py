from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import User


class UserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_username(self, username: str) -> User | None:
        result = await self._session.execute(select(User).where(User.username == username))
        return result.scalar_one_or_none()

    async def lock(self, user_id: int) -> None:
        """
        Блокирует строку пользователя до конца транзакции.

        Сериализует создание броней одним пользователем: без этого параллельные
        запросы одновременно увидят «4 активные брони» и вместе превысят лимит.
        """
        # FOR NO KEY UPDATE, а не FOR UPDATE: вставки с внешним ключом на users
        # берут FOR KEY SHARE, и с FOR UPDATE они взаимно блокировались бы.
        await self._session.execute(
            select(User.id).where(User.id == user_id).with_for_update(key_share=True)
        )

    async def try_lock(self, user_id: int) -> bool:
        """
        Та же блокировка, что lock(), но без ожидания: False, если строку прямо
        сейчас держит другая транзакция (сотрудник создаёт бронь). Нужна передаче
        слота из очереди: она не ждёт чужие блокировки и потому не может попасть
        во взаимную блокировку с запросами самого сотрудника.
        """
        result = await self._session.execute(
            select(User.id)
            .where(User.id == user_id)
            .with_for_update(key_share=True, skip_locked=True)
        )
        return result.scalar_one_or_none() is not None
