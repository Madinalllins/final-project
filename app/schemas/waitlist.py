from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import WaitlistStatus
from app.schemas.common import MAX_BIGINT, InputDatetime, Pagination, UtcDatetime


class JoinWaitlistRequest(BaseModel):
    """
    Тело постановки в очередь. id, user_id, status и booking_id клиент задать
    не может: таких полей в схеме нет, лишние поля игнорируются.
    """

    model_config = ConfigDict(extra="ignore")

    resource_id: int = Field(ge=1, le=MAX_BIGINT)
    starts_at: InputDatetime
    ends_at: InputDatetime
    comment: str | None = Field(default=None, max_length=500)


class WaitlistEntryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    resource_id: int
    user_id: int
    starts_at: UtcDatetime
    ends_at: UtcDatetime
    comment: str | None
    status: WaitlistStatus
    position: int | None = None
    booking_id: int | None
    calendar_data_stale: bool = False
    created_at: UtcDatetime


class WaitlistEntryList(BaseModel):
    data: list[WaitlistEntryResponse]
    pagination: Pagination
