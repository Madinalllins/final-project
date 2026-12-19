from __future__ import annotations

from datetime import datetime

from sqlalchemy import delete, func, literal, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.db.models import Equipment, Resource, ResourceEquipment
from app.domain.enums import EquipmentKind
from app.domain.errors import EquipmentNameTakenError
from app.repositories.common import Page

UNIQUE_VIOLATION = "23505"
NAME_UNIQUE_INDEX = "uq_equipment_name_lower"


class EquipmentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, equipment_id: int) -> Equipment | None:
        return await self._session.get(Equipment, equipment_id)

    async def name_exists(self, name: str) -> bool:
        query = select(
            select(Equipment.id)
            .where(
                func.lower(Equipment.name.collate("und-x-icu"))
                == func.lower(literal(name).collate("und-x-icu"))
            )
            .exists()
        )
        return bool((await self._session.execute(query)).scalar())

    async def list(self, *, kind: EquipmentKind | None, limit: int, offset: int) -> Page[Equipment]:
        query = select(Equipment)
        count_query = select(func.count()).select_from(Equipment)
        if kind is not None:
            query = query.where(Equipment.kind == kind.value)
            count_query = count_query.where(Equipment.kind == kind.value)
        total = (await self._session.execute(count_query)).scalar_one()
        rows = await self._session.execute(query.order_by(Equipment.id).limit(limit).offset(offset))
        return Page(items=list(rows.scalars()), total=total)

    async def add(self, equipment: Equipment) -> Equipment:
        self._session.add(equipment)
        try:
            await self._session.flush()
        except IntegrityError as exc:
            if _violates(exc, NAME_UNIQUE_INDEX):
                raise EquipmentNameTakenError from exc
            raise
        return equipment

    async def install(self, resource_id: int, equipment_id: int, now: datetime) -> bool:
        """False — оборудование уже установлено. Гонку решает первичный ключ."""
        statement = (
            insert(ResourceEquipment)
            .values(resource_id=resource_id, equipment_id=equipment_id, installed_at=now)
            .on_conflict_do_nothing(index_elements=["resource_id", "equipment_id"])
            .returning(ResourceEquipment.resource_id)
        )
        return (await self._session.execute(statement)).scalar_one_or_none() is not None

    async def uninstall(self, resource_id: int, equipment_id: int) -> bool:
        statement = (
            delete(ResourceEquipment)
            .where(
                ResourceEquipment.resource_id == resource_id,
                ResourceEquipment.equipment_id == equipment_id,
            )
            .returning(ResourceEquipment.resource_id)
        )
        return (await self._session.execute(statement)).scalar_one_or_none() is not None

    async def get_installed(self, resource_id: int, equipment_id: int) -> ResourceEquipment | None:
        query = (
            select(ResourceEquipment)
            .options(joinedload(ResourceEquipment.equipment))
            .where(
                ResourceEquipment.resource_id == resource_id,
                ResourceEquipment.equipment_id == equipment_id,
            )
        )
        return (await self._session.execute(query)).scalar_one_or_none()

    async def list_installed(
        self, resource_id: int, *, limit: int, offset: int
    ) -> Page[ResourceEquipment]:
        where = ResourceEquipment.resource_id == resource_id
        total = (
            await self._session.execute(
                select(func.count()).select_from(ResourceEquipment).where(where)
            )
        ).scalar_one()
        # joinedload: оборудование приходит тем же запросом, без N+1.
        rows = await self._session.execute(
            select(ResourceEquipment)
            .options(joinedload(ResourceEquipment.equipment))
            .where(where)
            .order_by(ResourceEquipment.equipment_id)
            .limit(limit)
            .offset(offset)
        )
        return Page(items=list(rows.scalars()), total=total)

    async def list_resources_with(
        self, equipment_id: int, *, is_active: bool | None, limit: int, offset: int
    ) -> Page[Resource]:
        conditions = [ResourceEquipment.equipment_id == equipment_id]
        if is_active is not None:
            conditions.append(Resource.is_active.is_(is_active))
        joined = select(Resource).join(
            ResourceEquipment, ResourceEquipment.resource_id == Resource.id
        )
        total = (
            await self._session.execute(
                select(func.count())
                .select_from(Resource)
                .join(ResourceEquipment, ResourceEquipment.resource_id == Resource.id)
                .where(*conditions)
            )
        ).scalar_one()
        rows = await self._session.execute(
            joined.where(*conditions).order_by(Resource.id).limit(limit).offset(offset)
        )
        return Page(items=list(rows.scalars()), total=total)


def _violates(exc: IntegrityError, constraint: str) -> bool:
    orig = exc.orig
    sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    if sqlstate != UNIQUE_VIOLATION:
        return False
    name = getattr(getattr(orig, "__cause__", None), "constraint_name", None)
    return name in (None, constraint)
