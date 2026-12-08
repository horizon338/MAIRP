"""业务数据模型(对应 README §8)。

约定:
- 状态字段用 TEXT 存枚举值,避免状态机演进时改表;
- 所有时间字段带时区,默认由数据库 now() 生成;
- audit_log 的 append-only 由数据库层保证(触发器 + 权限),见迁移 0001。
"""

import uuid
from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    func,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base

UUIDPK = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB


class Incident(Base):
    __tablename__ = "incidents"

    id: Mapped[uuid.UUID] = mapped_column(UUIDPK, primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="open")
    source: Mapped[str | None] = mapped_column(String(32))
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    slack_channel: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_incidents_status_created_at", "status", "created_at"),)


class Artifact(Base):
    """证据与工具输出原始载体;进上下文的只有 summary。"""

    __tablename__ = "artifacts"

    id: Mapped[uuid.UUID] = mapped_column(UUIDPK, primary_key=True, default=uuid.uuid4)
    incident_id: Mapped[uuid.UUID] = mapped_column(
        UUIDPK, ForeignKey("incidents.id"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    content_ref: Mapped[str | None] = mapped_column(Text)
    summary: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str | None] = mapped_column(Text)
    sha256: Mapped[str | None] = mapped_column(String(64))
    created_by: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("ix_artifacts_incident_id", "incident_id"),)


class AgentRun(Base):
    __tablename__ = "agent_runs"

    id: Mapped[uuid.UUID] = mapped_column(UUIDPK, primary_key=True, default=uuid.uuid4)
    # W5:事故删除时级联清理运行记录,避免 FK 阻塞清理/测试回收
    incident_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDPK, ForeignKey("incidents.id", ondelete="CASCADE"), nullable=True
    )
    agent: Mapped[str | None] = mapped_column(String(64))
    graph_run_id: Mapped[uuid.UUID | None] = mapped_column(UUIDPK)
    status: Mapped[str | None] = mapped_column(String(32))
    tokens_used: Mapped[int | None] = mapped_column(Integer)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_agent_runs_incident_id", "incident_id"),)


class ToolAction(Base):
    """动作全生命周期:proposed → approved → executing → succeeded/failed → rolled_back。"""

    __tablename__ = "tool_actions"

    id: Mapped[uuid.UUID] = mapped_column(UUIDPK, primary_key=True, default=uuid.uuid4)
    # W5:事故删除时级联清理其提案,避免 FK 阻塞清理/测试回收
    incident_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDPK, ForeignKey("incidents.id", ondelete="CASCADE"), nullable=True
    )
    agent: Mapped[str | None] = mapped_column(String(64))
    tool: Mapped[str | None] = mapped_column(String(128))
    args: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    risk_level: Mapped[int | None] = mapped_column(SmallInteger)
    status: Mapped[str | None] = mapped_column(String(32))
    rollback_plan: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), unique=True)
    executed_by: Mapped[str | None] = mapped_column(Text)
    audit: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    __table_args__ = (Index("ix_tool_actions_incident_id", "incident_id"),)


class Approval(Base):
    """W7 审批单:pending → approved / rejected / terminated。

    一个审批单对应一个待审动作(强制审批演示模式下动作可为空);
    incident_id 用于按事故批量查询与超时扫描。
    """

    __tablename__ = "approvals"

    id: Mapped[uuid.UUID] = mapped_column(UUIDPK, primary_key=True, default=uuid.uuid4)
    # W5:删除工具动作时保留审批行,仅置空 action_id
    action_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDPK, ForeignKey("tool_actions.id", ondelete="SET NULL"), nullable=True
    )
    # W7:审批单归属事故;事故删除时级联清理审批与通知
    incident_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDPK, ForeignKey("incidents.id", ondelete="CASCADE"), nullable=True
    )
    # W7:同一次挂起可能涉及多条动作,用 request_id 分组,回注时整组决策
    request_id: Mapped[uuid.UUID | None] = mapped_column(UUIDPK, nullable=True)
    requested_by: Mapped[str | None] = mapped_column(Text)
    requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    decided_by: Mapped[str | None] = mapped_column(Text)
    decision: Mapped[str | None] = mapped_column(String(16))
    edited_payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    reason: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index("ix_approvals_action_id", "action_id"),
        Index("ix_approvals_request_id", "request_id"),
        Index("ix_approvals_incident_status", "incident_id", "status"),
    )


class Notification(Base):
    """W7 mock IM 通知留痕:审批超时通知值班人等。"""

    __tablename__ = "notifications"

    id: Mapped[uuid.UUID] = mapped_column(UUIDPK, primary_key=True, default=uuid.uuid4)
    incident_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDPK, ForeignKey("incidents.id", ondelete="CASCADE"), nullable=True
    )
    channel: Mapped[str] = mapped_column(String(32), nullable=False, default="mock_im")
    recipient: Mapped[str | None] = mapped_column(Text)
    subject: Mapped[str | None] = mapped_column(Text)
    body: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="sent")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("ix_notifications_incident_id", "incident_id"),)


class AuditLog(Base):
    """append-only:数据库层禁止 UPDATE/DELETE/TRUNCATE。"""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    actor: Mapped[str | None] = mapped_column(Text)
    event_type: Mapped[str | None] = mapped_column(String(64))
    incident_id: Mapped[uuid.UUID | None] = mapped_column(UUIDPK)
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    __table_args__ = (Index("ix_audit_log_incident_id_ts", "incident_id", "ts"),)


class KnowledgeChunk(Base):
    """W6 检索知识块(runbook / 历史事故 / 故障模式),带向量与来源。"""

    __tablename__ = "knowledge_chunks"

    id: Mapped[uuid.UUID] = mapped_column(UUIDPK, primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str | None] = mapped_column(Text)
    provenance: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    embedding: Mapped[list[float]] = mapped_column(Vector(256), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("ix_knowledge_chunks_kind", "kind"),)


class EvalCase(Base):
    __tablename__ = "eval_cases"

    id: Mapped[uuid.UUID] = mapped_column(UUIDPK, primary_key=True, default=uuid.uuid4)
    name: Mapped[str | None] = mapped_column(Text)
    scenario: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    golden: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    version: Mapped[int | None] = mapped_column(Integer)


class EvalRun(Base):
    __tablename__ = "eval_runs"

    id: Mapped[uuid.UUID] = mapped_column(UUIDPK, primary_key=True, default=uuid.uuid4)
    case_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDPK, ForeignKey("eval_cases.id"), nullable=True
    )
    # W5:AGENT_VERSION 派生串含多个提示词版本,会超过 64 字符,放宽到 128
    agent_version: Mapped[str | None] = mapped_column(String(128))
    prompt_version: Mapped[str | None] = mapped_column(String(64))
    policy_version: Mapped[str | None] = mapped_column(String(64))
    incident_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDPK, ForeignKey("incidents.id", ondelete="SET NULL"), nullable=True, index=True
    )
    metrics: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    verdict: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("ix_eval_runs_case_id", "case_id"),)


class PolicyControl(Base):
    """W8 全局 kill switch:单行表(id=1),一键停止所有非只读动作。"""

    __tablename__ = "policy_controls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kill_switch: Mapped[bool] = mapped_column(
        __import__("sqlalchemy").Boolean, nullable=False, default=False
    )
    kill_reason: Mapped[str | None] = mapped_column(Text)
    killed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    killed_by: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ActionRateLimit(Base):
    """W8 动作限额记录:每次非只读动作写一行,滑动窗口计数。"""

    __tablename__ = "action_rate_limits"

    id: Mapped[uuid.UUID] = mapped_column(UUIDPK, primary_key=True, default=uuid.uuid4)
    incident_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDPK, ForeignKey("incidents.id", ondelete="CASCADE"), nullable=True
    )
    tool: Mapped[str | None] = mapped_column(String(128))
    risk_level: Mapped[int | None] = mapped_column(SmallInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("ix_action_rate_limits_incident_created", "incident_id", "created_at"),
        Index("ix_action_rate_limits_created", "created_at"),
    )
