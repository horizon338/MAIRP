"""初始数据模型:README §8 全部表 + audit_log append-only 约束

Revision ID: 0001_initial
Revises:
Create Date: 2026-11-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB
NOW = sa.text("now()")
GEN_UUID = sa.text("gen_random_uuid()")


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "incidents",
        sa.Column("id", UUID, primary_key=True, server_default=GEN_UUID),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("severity", sa.SmallInteger(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="open"),
        sa.Column("source", sa.String(32)),
        sa.Column("payload", JSONB),
        sa.Column("slack_channel", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("severity BETWEEN 1 AND 3", name="ck_incidents_severity"),
    )
    op.create_index("ix_incidents_status_created_at", "incidents", ["status", "created_at"])

    op.create_table(
        "artifacts",
        sa.Column("id", UUID, primary_key=True, server_default=GEN_UUID),
        sa.Column("incident_id", UUID, sa.ForeignKey("incidents.id"), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("content_ref", sa.Text()),
        sa.Column("summary", sa.Text()),
        sa.Column("source", sa.Text()),
        sa.Column("sha256", sa.String(64)),
        sa.Column("created_by", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
    )
    op.create_index("ix_artifacts_incident_id", "artifacts", ["incident_id"])

    op.create_table(
        "agent_runs",
        sa.Column("id", UUID, primary_key=True, server_default=GEN_UUID),
        sa.Column("incident_id", UUID, sa.ForeignKey("incidents.id")),
        sa.Column("agent", sa.String(64)),
        sa.Column("graph_run_id", UUID),
        sa.Column("status", sa.String(32)),
        sa.Column("tokens_used", sa.Integer()),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_agent_runs_incident_id", "agent_runs", ["incident_id"])

    op.create_table(
        "tool_actions",
        sa.Column("id", UUID, primary_key=True, server_default=GEN_UUID),
        sa.Column("incident_id", UUID, sa.ForeignKey("incidents.id")),
        sa.Column("agent", sa.String(64)),
        sa.Column("tool", sa.String(128)),
        sa.Column("args", JSONB),
        sa.Column("risk_level", sa.SmallInteger()),
        sa.Column("status", sa.String(32)),
        sa.Column("rollback_plan", JSONB),
        sa.Column("idempotency_key", sa.String(128), unique=True),
        sa.Column("executed_by", sa.Text()),
        sa.Column("audit", JSONB),
    )
    op.create_index("ix_tool_actions_incident_id", "tool_actions", ["incident_id"])

    op.create_table(
        "approvals",
        sa.Column("id", UUID, primary_key=True, server_default=GEN_UUID),
        sa.Column("action_id", UUID, sa.ForeignKey("tool_actions.id")),
        sa.Column("requested_by", sa.Text()),
        sa.Column("decided_by", sa.Text()),
        sa.Column("decision", sa.String(16)),
        sa.Column("edited_payload", JSONB),
        sa.Column("reason", sa.Text()),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_approvals_action_id", "approvals", ["action_id"])

    op.create_table(
        "audit_log",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("ts", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.Column("actor", sa.Text()),
        sa.Column("event_type", sa.String(64)),
        sa.Column("incident_id", UUID),
        sa.Column("detail", JSONB),
    )
    op.create_index("ix_audit_log_incident_id_ts", "audit_log", ["incident_id", "ts"])

    op.create_table(
        "eval_cases",
        sa.Column("id", UUID, primary_key=True, server_default=GEN_UUID),
        sa.Column("name", sa.Text()),
        sa.Column("scenario", JSONB),
        sa.Column("golden", JSONB),
        sa.Column("version", sa.Integer()),
    )

    op.create_table(
        "eval_runs",
        sa.Column("id", UUID, primary_key=True, server_default=GEN_UUID),
        sa.Column("case_id", UUID, sa.ForeignKey("eval_cases.id")),
        sa.Column("agent_version", sa.String(64)),
        sa.Column("prompt_version", sa.String(64)),
        sa.Column("policy_version", sa.String(64)),
        sa.Column("metrics", JSONB),
        sa.Column("verdict", sa.String(32)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
    )
    op.create_index("ix_eval_runs_case_id", "eval_runs", ["case_id"])

    # audit_log append-only:任何 UPDATE / DELETE / TRUNCATE 直接在数据库层拒绝。
    op.execute(
        """
        CREATE FUNCTION audit_log_forbid_mutation() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'audit_log 为 append-only,% 被拒绝', TG_OP
                USING ERRCODE = 'insufficient_privilege';
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        """
        CREATE TRIGGER audit_log_no_update BEFORE UPDATE ON audit_log
        FOR EACH ROW EXECUTE FUNCTION audit_log_forbid_mutation()
        """
    )
    op.execute(
        """
        CREATE TRIGGER audit_log_no_delete BEFORE DELETE ON audit_log
        FOR EACH ROW EXECUTE FUNCTION audit_log_forbid_mutation()
        """
    )
    op.execute(
        """
        CREATE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON audit_log
        FOR EACH STATEMENT EXECUTE FUNCTION audit_log_forbid_mutation()
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS audit_log_no_truncate ON audit_log")
    op.execute("DROP TRIGGER IF EXISTS audit_log_no_delete ON audit_log")
    op.execute("DROP TRIGGER IF EXISTS audit_log_no_update ON audit_log")
    op.execute("DROP FUNCTION IF EXISTS audit_log_forbid_mutation()")

    op.drop_table("eval_runs")
    op.drop_table("eval_cases")
    op.drop_table("audit_log")
    op.drop_table("approvals")
    op.drop_table("tool_actions")
    op.drop_table("agent_runs")
    op.drop_table("artifacts")
    op.drop_table("incidents")
