from __future__ import annotations

from fastapi import APIRouter

from app.schemas.common import HealthResponse

router = APIRouter(tags=["system"])


@router.get("/health", operation_id="healthCheck", summary="Проверка живости сервиса")
async def health_check() -> HealthResponse:
    return HealthResponse()
