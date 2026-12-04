"""控制面 API 契约。"""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class IncidentCreate(BaseModel):
    title: str = Field(min_length=1, max_length=500)
    severity: int = Field(ge=1, le=3, description="1=SEV-1,2=SEV-2,3=SEV-3")
    source: str = "manual"
    payload: dict[str, Any] | None = None
    slack_channel: str | None = None


class IncidentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    severity: int
    status: str
    source: str | None
    slack_channel: str | None
    created_at: datetime
    resolved_at: datetime | None


class RunState(BaseModel):
    """编排图在某个 thread_id 上的可观测状态。"""

    incident_id: UUID
    phase: str
    rounds: int
    summary: str
    next: list[str] = Field(description="下一步待执行节点;为空表示已结束或等待审批")
    interrupted: bool
    completed: bool
    pending_request: dict[str, Any] | None = None
    # W3:分诊结论 + 可溯源证据链
    triage: dict[str, Any] | None = None
    facts: list[dict[str, Any]] = Field(default_factory=list)
    hypotheses: list[dict[str, Any]] = Field(default_factory=list)
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    # W5:止损提案草稿与通告草稿(与 state 一致,缺失时 schema 会静默丢弃)
    proposed_actions: list[dict[str, Any]] = Field(default_factory=list)
    comms: list[dict[str, Any]] = Field(default_factory=list)
    escalation_reason: str | None = None


class ResumeRequest(BaseModel):
    """W7 三路审批 + 终止;edit 必须携带编辑内容。"""

    decision: Literal["approve", "reject", "edit", "terminate"]
    approver: str | None = None
    comment: str | None = None
    edited: dict[str, Any] | None = None
    request_id: str | None = None

    @model_validator(mode="after")
    def _require_edited_for_edit(self) -> "ResumeRequest":
        if self.decision == "edit" and not self.edited:
            raise ValueError("edit 决策必须提供 edited 内容")
        return self


class ApprovalRead(BaseModel):
    """审批单只读视图。"""

    id: UUID
    request_id: UUID | None = None
    action_id: UUID | None = None
    status: str
    requested_by: str | None = None
    requested_at: datetime | None = None
    expires_at: datetime | None = None
    decided_by: str | None = None
    decision: str | None = None
    edited_payload: dict[str, Any] | None = None
    reason: str | None = None
    decided_at: datetime | None = None


class ApprovalDecision(BaseModel):
    """按动作 id 审批;与 README 的 approvals/{action_id} 路由对应。"""

    decision: Literal["approve", "reject", "edit", "terminate"]
    approver: str | None = None
    comment: str | None = None
    edited: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _require_edited_for_edit(self) -> "ApprovalDecision":
        if self.decision == "edit" and not self.edited:
            raise ValueError("edit 决策必须提供 edited 内容")
        return self
