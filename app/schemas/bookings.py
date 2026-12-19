from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import BookingStatus
from app.schemas.common import MAX_BIGINT, InputDatetime, Pagination, UtcDatetime


class CreateBookingRequest(BaseModel):
    """
    Тело создания брони. id, user_id и status клиент задать не может:
    таких полей в схеме нет, лишние поля игнорируются.
    """

    model_config = ConfigDict(extra="ignore")

    resource_id: int = Field(ge=1, le=MAX_BIGINT)
    # InputDatetime: время без часового пояса неоднозначно и отклоняется (422).
    starts_at: InputDatetime
    ends_at: InputDatetime
    comment: str | None = Field(default=None, max_length=500)


class BookingResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    resource_id: int
    user_id: int
    starts_at: UtcDatetime
    ends_at: UtcDatetime
    status: BookingStatus
    comment: str | None
    created_at: UtcDatetime
    calendar_data_stale: bool = False


class BookingList(BaseModel):
    data: list[BookingResponse]
    pagination: Pagination
