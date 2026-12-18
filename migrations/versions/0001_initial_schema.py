"""Схема ядра: пользователи, переговорки, брони, ключи идемпотентности.

Исключающее ограничение bookings_no_overlap написано вручную: autogenerate его
не создаёт. Оно и есть гарантия непересечения броней — проверка в сервисе
только даёт понятный ответ в обычном случае.

Revision ID: 0001
Revises:
Create Date: 2026-12-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ACTIVE = "status IN ('pending', 'confirmed')"


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    ]


def upgrade() -> None:
    # btree_gist нужен, чтобы в одном GiST-ограничении сравнивать
    # resource_id на равенство и интервалы на пересечение.
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")

    op.create_table(
        "users",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("username", sa.String(64), nullable=False),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("role", sa.String(16), server_default="user", nullable=False),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
        sa.UniqueConstraint("username", name="uq_users_username"),
        sa.CheckConstraint("role IN ('user', 'admin')", name=op.f("ck_users_role_valid")),
    )

    op.create_table(
        "resources",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("capacity", sa.Integer(), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name="pk_resources"),
        sa.CheckConstraint("capacity BETWEEN 1 AND 500", name=op.f("ck_resources_capacity_range")),
    )

    op.create_table(
        "bookings",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("resource_id", sa.BigInteger(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(16), server_default="pending", nullable=False),
        sa.Column("comment", sa.String(500), nullable=True),
        sa.Column(
            "calendar_data_stale", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        *_timestamps(),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_bookings"),
        sa.ForeignKeyConstraint(
            ["resource_id"],
            ["resources.id"],
            name="fk_bookings_resource_id_resources",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_bookings_user_id_users", ondelete="RESTRICT"
        ),
        sa.CheckConstraint("ends_at > starts_at", name=op.f("ck_bookings_interval_valid")),
        sa.CheckConstraint(
            "status IN ('pending', 'confirmed', 'cancelled')", name=op.f("ck_bookings_status_valid")
        ),
    )

    # Главная гарантия: две активные брони одной переговорки не пересекаются.
    # '[)' — полуоткрытый интервал, поэтому 10:00–11:00 и 11:00–12:00 совместимы.
    # WHERE по статусу: отменённая бронь слот не занимает.
    op.execute(
        f"""
        ALTER TABLE bookings
        ADD CONSTRAINT bookings_no_overlap
        EXCLUDE USING gist (
            resource_id WITH =,
            tstzrange(starts_at, ends_at, '[)') WITH &&
        )
        WHERE ({ACTIVE})
        """
    )

    # Список своих броней с сортировкой по starts_at (по умолчанию) или created_at.
    op.create_index("ix_bookings_user_id_starts_at", "bookings", ["user_id", "starts_at"])
    op.create_index("ix_bookings_user_id_created_at", "bookings", ["user_id", "created_at"])
    # Фильтр по переговорке и расчёт доступности на дату.
    op.create_index("ix_bookings_resource_id_starts_at", "bookings", ["resource_id", "starts_at"])
    # Подсчёт активных броней пользователя для лимита.
    op.create_index(
        "ix_bookings_user_id_ends_at_active",
        "bookings",
        ["user_id", "ends_at"],
        postgresql_where=sa.text(ACTIVE),
    )
    # Фоновая автоотмена: только pending, по времени создания.
    op.create_index(
        "ix_bookings_created_at_pending",
        "bookings",
        ["created_at"],
        postgresql_where=sa.text("status = 'pending'"),
    )

    op.create_table(
        "idempotency_keys",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("key", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("booking_id", sa.BigInteger(), nullable=True),
        sa.Column("response_body", postgresql.JSONB(), nullable=True),
        *_timestamps(),
        sa.PrimaryKeyConstraint("user_id", "key", name="pk_idempotency_keys"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_idempotency_keys_user_id_users", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["booking_id"],
            ["bookings.id"],
            name="fk_idempotency_keys_booking_id_bookings",
            ondelete="CASCADE",
        ),
    )
    # Очистка устаревших ключей по TTL.
    op.create_index("ix_idempotency_keys_created_at", "idempotency_keys", ["created_at"])


def downgrade() -> None:
    op.drop_table("idempotency_keys")
    op.drop_table("bookings")
    op.drop_table("resources")
    op.drop_table("users")
    # Расширение не удаляем: им могут пользоваться другие схемы этой базы.
