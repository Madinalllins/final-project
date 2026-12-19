"""Расширение «Лист ожидания»: очередь сотрудников на занятые слоты.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

WAITING = sa.text("status = 'waiting'")


def upgrade() -> None:
    op.create_table(
        "waitlist_entries",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("resource_id", sa.BigInteger(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("comment", sa.String(500), nullable=True),
        sa.Column("status", sa.String(16), server_default="waiting", nullable=False),
        sa.Column("booking_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "calendar_data_stale", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_waitlist_entries"),
        sa.ForeignKeyConstraint(
            ["resource_id"],
            ["resources.id"],
            name="fk_waitlist_entries_resource_id_resources",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_waitlist_entries_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["booking_id"],
            ["bookings.id"],
            name="fk_waitlist_entries_booking_id_bookings",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("ends_at > starts_at", name=op.f("ck_waitlist_entries_interval_valid")),
        sa.CheckConstraint(
            "status IN ('waiting', 'fulfilled', 'cancelled', 'expired')",
            name=op.f("ck_waitlist_entries_status_valid"),
        ),
        sa.CheckConstraint(
            "status <> 'fulfilled' OR booking_id IS NOT NULL",
            name=op.f("ck_waitlist_entries_fulfilled_has_booking"),
        ),
    )
    # Дубликат заявки отсекает база: два одновременных запроса одного сотрудника
    # на тот же слот не создадут две записи в очереди.
    op.create_index(
        "uq_waitlist_entries_waiting_slot",
        "waitlist_entries",
        ["user_id", "resource_id", "starts_at", "ends_at"],
        unique=True,
        postgresql_where=WAITING,
    )
    # Очередь переговорки в порядке поступления: передача слота и номер в очереди.
    op.create_index(
        "ix_waitlist_entries_resource_id_id_waiting",
        "waitlist_entries",
        ["resource_id", "id"],
        postgresql_where=WAITING,
    )
    # Фоновое истечение заявок, время которых наступило.
    op.create_index(
        "ix_waitlist_entries_starts_at_waiting",
        "waitlist_entries",
        ["starts_at"],
        postgresql_where=WAITING,
    )
    # Список своих заявок.
    op.create_index("ix_waitlist_entries_user_id_id", "waitlist_entries", ["user_id", "id"])


def downgrade() -> None:
    op.drop_table("waitlist_entries")
