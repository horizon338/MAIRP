"""W7:HITL 审批单与通知表

- `approvals` 增加归属事故、有效期与状态,支持按事故查询和超时扫描;
- 新增 `notifications` 表,mock IM 通知留痕(审批超时通知值班人);
- 事故删除时级联清理审批与通知。

Revision ID: 0007_hitl_approvals
Revises: 0006_knowledge_chunks
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007_hitl_approvals"
down_revision: str | None = "0006_knowledge_chunks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
NOW = sa.text("now()")


def upgrade() -> None:
    op.add_column("approvals", sa.Column("incident_id", UUID, nullable=True))
    op.create_foreign_key(
        "approvals_incident_id_fkey",
        "approvals",
        "incidents",
        ["incident_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.add_column("approvals", sa.Column("request_id", UUID, nullable=True))
    op.create_index("ix_approvals_request_id", "approvals", ["request_id"])
    op.add_column(
        "approvals",
        sa.Column("requested_at", sa.DateTime(timezone=True), server_default=NOW, nullable=True),
    )
    op.add_column("approvals", sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "approvals",
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
    )
    op.create_index("ix_approvals_incident_status", "approvals", ["incident_id", "status"])

    op.create_table(
        "notifications",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("incident_id", UUID, sa.ForeignKey("incidents.id", ondelete="CASCADE")),
        sa.Column("channel", sa.String(length=32), server_default="mock_im", nullable=False),
        sa.Column("recipient", sa.Text()),
        sa.Column("subject", sa.Text()),
        sa.Column("body", sa.Text()),
        sa.Column("status", sa.String(length=16), server_default="sent", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
    )
    op.create_index("ix_notifications_incident_id", "notifications", ["incident_id"])


def downgrade() -> None:
    op.drop_index("ix_notifications_incident_id", table_name="notifications")
    op.drop_table("notifications")

    op.drop_index("ix_approvals_incident_status", table_name="approvals")
    op.drop_index("ix_approvals_request_id", table_name="approvals")
    op.drop_column("approvals", "status")
    op.drop_column("approvals", "expires_at")
    op.drop_column("approvals", "requested_at")
    op.drop_column("approvals", "request_id")
    op.drop_constraint("approvals_incident_id_fkey", "approvals", type_="foreignkey")
    op.drop_column("approvals", "incident_id")
