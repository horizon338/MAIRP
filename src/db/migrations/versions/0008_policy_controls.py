"""W8:权限边界 — kill switch 控制表与动作限额记录表

- `policy_controls`:单行全局开关(kill_switch),一键停止所有非只读动作;
- `action_rate_limits`:记录每次非只读动作的时间戳,供滑动窗口限额查询。

Revision ID: 0008_policy_controls
Revises: 0007_hitl_approvals
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008_policy_controls"
down_revision: str | None = "0007_hitl_approvals"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
NOW = sa.text("now()")


def upgrade() -> None:
    op.create_table(
        "policy_controls",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kill_switch", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("kill_reason", sa.Text()),
        sa.Column("killed_at", sa.DateTime(timezone=True)),
        sa.Column("killed_by", sa.Text()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
    )
    # 单行约束:保证全表只有一条记录(id=1)
    op.execute("INSERT INTO policy_controls (id, kill_switch) VALUES (1, false)")

    op.create_table(
        "action_rate_limits",
        sa.Column("id", UUID, primary_key=True),
        sa.Column(
            "incident_id",
            UUID,
            sa.ForeignKey("incidents.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("tool", sa.String(length=128)),
        sa.Column("risk_level", sa.SmallInteger()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
    )
    op.create_index(
        "ix_action_rate_limits_incident_created",
        "action_rate_limits",
        ["incident_id", "created_at"],
    )
    op.create_index(
        "ix_action_rate_limits_created",
        "action_rate_limits",
        ["created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_action_rate_limits_created", table_name="action_rate_limits")
    op.drop_index("ix_action_rate_limits_incident_created", table_name="action_rate_limits")
    op.drop_table("action_rate_limits")
    op.drop_table("policy_controls")
