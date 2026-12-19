from __future__ import annotations

from datetime import date

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import Pagination, UtcDatetime


class CreateResourceRequest(BaseModel):
    # Поля, которых нет в схеме (id, created_at), молча игнорируются.
    model_config = ConfigDict(extra="ignore")

    name: str = Field(min_length=1, max_length=120, pattern=r"\S")
    capacity: int = Field(ge=1, le=500)
    is_active: bool = True


class ResourceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    capacity: int
    is_active: bool
    created_at: UtcDatetime


class ResourceList(BaseModel):
    data: list[ResourceResponse]
    pagination: Pagination


class AvailabilitySlot(BaseModel):
    starts_at: UtcDatetime
    ends_at: UtcDatetime


class AvailabilityResponse(BaseModel):
    resource_id: int
    date: date
    slots: list[AvailabilitySlot]
