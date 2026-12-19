"""Первоначальные пользователи из задания: alice, bob, admin.

Пароли демонстрационные и опубликованы в задании; в базе хранится только
bcrypt-хеш. Код приложения миграция не импортирует, чтобы будущие правки
приложения не ломали старые миграции.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-18
"""

from collections.abc import Sequence

import bcrypt
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SEED_USERS = (
    ("alice", "alice-secret", "user"),
    ("bob", "bob-secret", "user"),
    ("admin", "admin-secret", "admin"),
)

users = sa.table(
    "users",
    sa.column("id", sa.BigInteger),
    sa.column("username", sa.String),
    sa.column("password_hash", sa.String),
    sa.column("role", sa.String),
)
bookings = sa.table("bookings", sa.column("user_id", sa.BigInteger))


def upgrade() -> None:
    for username, password, role in SEED_USERS:
        password_hash = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
        # ON CONFLICT DO NOTHING: повторный прогон на базе с этими логинами не падает.
        op.execute(
            postgresql.insert(users)
            .values(username=username, password_hash=password_hash, role=role)
            .on_conflict_do_nothing(index_elements=["username"])
        )


def downgrade() -> None:
    # Удаляем только тех, у кого нет броней. Брони — данные сотрудников, откат
    # начальных пользователей не должен их уничтожать, а внешний ключ
    # bookings → users (RESTRICT) иначе сорвал бы весь откат. Оставшиеся строки
    # схеме 0001 не мешают, а повторный upgrade их пропустит (ON CONFLICT DO NOTHING).
    has_bookings = sa.exists().where(bookings.c.user_id == users.c.id)
    op.execute(
        users.delete().where(
            users.c.username.in_([u for u, _, _ in SEED_USERS]),
            ~has_bookings,
        )
    )
