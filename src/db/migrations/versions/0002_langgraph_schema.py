"""新增 LangGraph checkpoint 独立 schema(表由 saver.setup 在 bootstrap 阶段创建)

Revision ID: 0002_langgraph_schema
Revises: 0001_initial
Create Date: 2026-11-30
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002_langgraph_schema"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS langgraph")


def downgrade() -> None:
    op.execute("DROP SCHEMA IF EXISTS langgraph CASCADE")
