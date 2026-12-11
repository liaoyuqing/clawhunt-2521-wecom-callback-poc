"""创建企业微信回调事件表

Revision ID: 0001_wecom_callback_event
Revises:
Create Date: 2026-12-11
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_wecom_callback_event"
down_revision = None
branch_labels = None
depends_on = None

TABLE = "wecom_callback_event"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=True),
        sa.Column("site_id", sa.Uuid(), nullable=True),
        sa.Column("dedup_key", sa.String(length=512), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column(
            "payload_json",
            sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="received"),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_wecom_callback_event"),
        sa.UniqueConstraint("dedup_key", name="uq_wecom_callback_event_dedup_key"),
    )
    op.create_index("ix_wecom_callback_event_event_type", TABLE, ["event_type"])
    op.create_index("ix_wecom_callback_event_status", TABLE, ["status"])
    op.create_index("ix_wecom_callback_event_received_at", TABLE, ["received_at"])


def downgrade() -> None:
    op.drop_index("ix_wecom_callback_event_received_at", table_name=TABLE)
    op.drop_index("ix_wecom_callback_event_status", table_name=TABLE)
    op.drop_index("ix_wecom_callback_event_event_type", table_name=TABLE)
    op.drop_table(TABLE)
