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
