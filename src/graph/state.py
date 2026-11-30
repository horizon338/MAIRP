"""编排图的共享状态(对齐 README §4.2 的 IncidentState)。"""

from typing import Any, TypedDict


class IncidentState(TypedDict):
    incident_id: str
    severity: int
    # triaging / investigating / mitigating / communicating / resolved
    phase: str
    # 已确认事实 {claim, evidence_ids, confidence}
    facts: list[dict[str, Any]]
    # 假设 {text, evidence_ids, status}
    hypotheses: list[dict[str, Any]]
    # 提案 {action_id, tool, args, risk_level, rollback_plan}
    proposed_actions: list[dict[str, Any]]
    pending_approval: dict[str, Any] | None
    comms: list[dict[str, Any]]
    # 滚动摘要(Supervisor 维护)
    summary: str
    rounds: int
