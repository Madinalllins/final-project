from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, AwareDatetime, BaseModel, PlainSerializer

MAX_BIGINT = 2**63 - 1


def _safe_timestamp(value: datetime) -> datetime:
    # Оставляем запас для перевода между UTC и часовым поясом офиса.
    if value.year in (1, 9999):
        raise ValueError("Год должен быть в диапазоне от 2 до 9998")
    return value


InputDatetime = Annotated[AwareDatetime, AfterValidator(_safe_timestamp)]


def _to_utc_iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


# Все моменты времени в ответах отдаются в UTC в одном формате.
UtcDatetime = Annotated[datetime, PlainSerializer(_to_utc_iso, return_type=str)]


class Pagination(BaseModel):
    total: int
    limit: int
    offset: int
    has_more: bool

    @classmethod
    def build(cls, *, total: int, limit: int, offset: int, returned: int) -> Pagination:
        return cls(total=total, limit=limit, offset=offset, has_more=offset + returned < total)


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"


class ErrorDetail(BaseModel):
    field: str
    issue: str
    message: str


class ErrorBody(BaseModel):
    code: str
    message: str
    details: list[ErrorDetail]
    request_id: str


class ErrorResponse(BaseModel):
    error: ErrorBody
