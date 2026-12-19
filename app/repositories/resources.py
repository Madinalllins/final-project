from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Resource
from app.repositories.common import Page


class ResourceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, resource_id: int) -> Resource | None:
        return await self._session.get(Resource, resource_id)

    async def get_for_share(self, resource_id: int) -> Resource | None:
        """
        Читает переговорку и держит FOR SHARE до конца транзакции.

        FOR SHARE конфликтует с UPDATE строки: пока бронь создаётся, деактивация
        ждёт её commit, а если деактивация началась раньше — бронь ждёт её исхода
        и видит уже новое значение is_active. Внешний ключ bookings → resources
        сам берёт только FOR KEY SHARE, а он с UPDATE обычных колонок не конфликтует.
        """
        query = (
            select(Resource)
            .where(Resource.id == resource_id)
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
        return (await self._session.execute(query)).scalar_one_or_none()

    async def list(self, *, is_active: bool | None, limit: int, offset: int) -> Page[Resource]:
        query = select(Resource)
        count_query = select(func.count()).select_from(Resource)
        if is_active is not None:
            query = query.where(Resource.is_active.is_(is_active))
            count_query = count_query.where(Resource.is_active.is_(is_active))

        total = (await self._session.execute(count_query)).scalar_one()
        rows = await self._session.execute(query.order_by(Resource.id).limit(limit).offset(offset))
        return Page(items=list(rows.scalars()), total=total)

    async def add(self, resource: Resource) -> Resource:
        self._session.add(resource)
        await self._session.flush()
        return resource
