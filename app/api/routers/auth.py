from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import Auth
from app.schemas.auth import TokenRequest, TokenResponse

router = APIRouter(tags=["auth"])


@router.post("/auth/token", operation_id="issueToken", summary="Получить токен доступа")
async def issue_token(body: TokenRequest, auth: Auth) -> TokenResponse:
    token = await auth.issue_token(body.username, body.password)
    return TokenResponse(access_token=token)
