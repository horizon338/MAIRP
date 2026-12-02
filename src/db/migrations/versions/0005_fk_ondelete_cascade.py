"""外键级联:事故删除时级联清理 agent_runs / tool_actions,审批置空

W5 起 Mitigator 会写 tool_actions;测试/eval 清理事故时若外键为 NO ACTION
会阻塞删除。改为:
  - agent_runs.incident_id / tool_actions.incident_id → ON DELETE CASCADE
  - approvals.action_id → ON DELETE SET NULL(保留审批记录行)

Revision ID: 0005_fk_ondelete_cascade
Revises: 0004_eval_run_agent_version_128
Create Date: 2026-12-02
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0005_fk_ondelete_cascade"
down_revision: str | None = "0004_eval_run_agent_version_128"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("agent_runs_incident_id_fkey", "agent_runs", type_="foreignkey")
    op.create_foreign_key(
        "agent_runs_incident_id_fkey",
        "agent_runs",
        "incidents",
        ["incident_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.drop_constraint("tool_actions_incident_id_fkey", "tool_actions", type_="foreignkey")
    op.create_foreign_key(
        "tool_actions_incident_id_fkey",
        "tool_actions",
        "incidents",
        ["incident_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.drop_constraint("approvals_action_id_fkey", "approvals", type_="foreignkey")
    op.create_foreign_key(
        "approvals_action_id_fkey",
        "approvals",
        "tool_actions",
        ["action_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint("approvals_action_id_fkey", "approvals", type_="foreignkey")
    op.create_foreign_key(
        "approvals_action_id_fkey", "approvals", "tool_actions", ["action_id"], ["id"]
    )
    op.drop_constraint("tool_actions_incident_id_fkey", "tool_actions", type_="foreignkey")
    op.create_foreign_key(
        "tool_actions_incident_id_fkey",
        "tool_actions",
        "incidents",
        ["incident_id"],
        ["id"],
    )
    op.drop_constraint("agent_runs_incident_id_fkey", "agent_runs", type_="foreignkey")
    op.create_foreign_key(
        "agent_runs_incident_id_fkey",
        "agent_runs",
        "incidents",
        ["incident_id"],
        ["id"],
    )
