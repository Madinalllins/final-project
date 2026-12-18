from __future__ import annotations

from datetime import timedelta

from anyio import to_thread
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.core.security import (
    InvalidTokenError,
    create_access_token,
    decode_access_token,
    verify_password,
)
from app.domain.errors import AuthenticationError
from app.domain.users import CurrentUser
from app.repositories.users import UserRepository


class TokenCodec:
    """Выпуск и проверка токенов. Без состояния и без БД."""

    def __init__(self, *, secret: str, algorithm: str, ttl_minutes: int, clock: Clock) -> None:
        self._secret = secret
        self._algorithm = algorithm
        self._ttl_minutes = ttl_minutes
        self._clock = clock

    def issue(self, user_id: int, role: str) -> str:
        return create_access_token(
            user_id=user_id,
            role=role,
            secret=self._secret,
            algorithm=self._algorithm,
            ttl=timedelta(minutes=self._ttl_minutes),
            now=self._clock(),
        )

    def resolve(self, token: str | None) -> CurrentUser:
        if not token:
            raise AuthenticationError
        try:
            claims = decode_access_token(token, secret=self._secret, algorithm=self._algorithm)
        except InvalidTokenError as exc:
            raise AuthenticationError("Токен недействителен или истёк") from exc
        return CurrentUser(id=claims.user_id, role=claims.role)


class AuthService:
    def __init__(self, session: AsyncSession, tokens: TokenCodec) -> None:
        self._session = session
        self._users = UserRepository(session)
        self._tokens = tokens

    async def issue_token(self, username: str, password: str) -> str:
        async with self._session.begin():
            user = await self._users.get_by_username(username)

        # bcrypt намеренно медленный и синхронный: уносим его из event loop.
        password_hash = user.password_hash if user else None
        valid = await to_thread.run_sync(verify_password, password, password_hash)
        if user is None or not valid:
            raise AuthenticationError("Неверный логин или пароль")
        return self._tokens.issue(user.id, user.role)
