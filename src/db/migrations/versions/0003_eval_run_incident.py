"""eval_runs 增加 incident_id 列(关联回放时创建的事故,事故删除后置空)

Revision ID: 0003_eval_run_incident
Revises: 0002_langgraph_schema
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_eval_run_incident"
down_revision: str | None = "0002_langgraph_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "eval_runs",
        sa.Column("incident_id", sa.UUID(), nullable=True),
    )
    op.create_foreign_key(
        "fk_eval_runs_incident_id",
        "eval_runs",
        "incidents",
        ["incident_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_eval_runs_incident_id", "eval_runs", ["incident_id"])


def downgrade() -> None:
    op.drop_index("ix_eval_runs_incident_id", table_name="eval_runs")
    op.drop_constraint("fk_eval_runs_incident_id", "eval_runs", type_="foreignkey")
    op.drop_column("eval_runs", "incident_id")
