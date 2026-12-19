from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import EquipmentKind
from app.schemas.common import MAX_BIGINT, Pagination, UtcDatetime


class CreateEquipmentRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(min_length=1, max_length=120, pattern=r"\S")
    kind: EquipmentKind


class EquipmentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    kind: EquipmentKind
    created_at: UtcDatetime


class EquipmentList(BaseModel):
    data: list[EquipmentResponse]
    pagination: Pagination


class InstallEquipmentRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    equipment_id: int = Field(ge=1, le=MAX_BIGINT)


class InstalledEquipmentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    resource_id: int
    equipment: EquipmentResponse
    installed_at: UtcDatetime


class InstalledEquipmentList(BaseModel):
    data: list[InstalledEquipmentResponse]
    pagination: Pagination
