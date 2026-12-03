"""编排图的共享状态(对齐 README §4.2 的 IncidentState)。

W3 扩展:
- scenario / services:事故来自哪个回放场景、涉及哪些服务;
- triage:结构化分诊结论;
- evidence:证据链摘要(只放 evidence_id + 摘要,原始输出在 artifacts 表)。
"""

from typing import Any, TypedDict

# 滚动摘要长度上限(字符)。Supervisor / Mitigator / Comms 写 summary 时必须遵守,
# 否则多轮拼接会让摘要随轮次无限膨胀。
SUMMARY_MAX = 200


class IncidentState(TypedDict):
    incident_id: str
    severity: int
    # triaging / investigating / mitigating / communicating / resolved
    phase: str
    # 已确认事实 {claim, evidence_ids, confidence}
    facts: list[dict[str, Any]]
    # 假设 {text, evidence_ids, status, confidence}
    hypotheses: list[dict[str, Any]]
    # 提案 {action_id, tool, args, risk_level, rollback_plan}
    proposed_actions: list[dict[str, Any]]
    pending_approval: dict[str, Any] | None
    comms: list[dict[str, Any]]
    # 滚动摘要(Supervisor 维护)
    summary: str
    rounds: int
    # 回放场景与涉及服务
    scenario: str
    services: list[str]
    # 结构化分诊(severity / 影响面 / 疑似组件 / 证据)
    triage: dict[str, Any] | None
    # 证据链摘要 [{evidence_id, kind, source, summary, sha256}]
    evidence: list[dict[str, Any]]
    # 升级人工原因(rounds_exceeded / duplicate_proposal / low_confidence),未升级为 None
    escalation_reason: str | None
    # Supervisor 本轮路由决策(图条件边据此选择下一节点),未决策为 None
    supervisor_next: str | None
    # Mitigator 本轮是否重复提出与已有提案同签名的动作;重复说明模型在原地打转,需转人工
    duplicate_proposal: bool
    # 调查是否已穷尽(由 Investigator 显式回写):没有任何 supported 假设时置 True。
    # 与"假设已确认"并列构成 spec §3 的"调查收敛"前提,Supervisor 不自行推断。
    investigation_exhausted: bool
