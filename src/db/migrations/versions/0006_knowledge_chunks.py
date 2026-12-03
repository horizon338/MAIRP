"""W6:启用 pgvector 并新增知识块向量表

- `vector` 扩展由 pgvector/pgvector 镜像自带,迁移里以 owner 身份启用;
- `knowledge_chunks` 存 runbook / 历史事故 / 故障模式,embedding 为 256 维本地确定性向量;
- provenance 记录来源与抓取时间,保证检索结果可溯源。

Revision ID: 0006_knowledge_chunks
Revises: 0005_fk_ondelete_cascade
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision: str = "0006_knowledge_chunks"
down_revision: str | None = "0005_fk_ondelete_cascade"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "knowledge_chunks",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=True),
        sa.Column("provenance", postgresql.JSONB(), nullable=True),
        sa.Column("embedding", Vector(256), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False, unique=True),
        sa.Column(
            "fetched_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_index("ix_knowledge_chunks_kind", "knowledge_chunks", ["kind"])


def downgrade() -> None:
    op.drop_index("ix_knowledge_chunks_kind", table_name="knowledge_chunks")
    op.drop_table("knowledge_chunks")
