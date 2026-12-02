"""eval_runs.agent_version 加宽到 VARCHAR(128)

W5 起 AGENT_VERSION 派生串含 triage/investigator/supervisor/mitigator/comms
全部提示词版本,长度会超过原 VARCHAR(64),需加宽避免写入截断。

Revision ID: 0004_eval_run_agent_version_128
Revises: 0003_eval_run_incident
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_eval_run_agent_version_128"
down_revision: str | None = "0003_eval_run_incident"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "eval_runs",
        "agent_version",
        existing_type=sa.VARCHAR(length=64),
        type_=sa.String(length=128),
        existing_nullable=True,
    )


def downgrade() -> None:
    op.alter_column(
        "eval_runs",
        "agent_version",
        existing_type=sa.String(length=128),
        type_=sa.VARCHAR(length=64),
        existing_nullable=True,
    )
