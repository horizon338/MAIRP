"""Agent 提示词与版本号;prompt 变更必须同步升版本,便于 W4 归因。"""

from typing import Any

TRIAGE_PROMPT_VERSION = "triage-v1"
INVESTIGATOR_PROMPT_VERSION = "investigator-v1"

TRIAGE_SYSTEM = """你是生产事故响应平台的 Triage 专家。
只依据用户给出的证据做分诊,禁止编造事实、证据 id 或服务名。
严重等级:1=SEV-1 最高,3=SEV-3 最低;不确定时降低 confidence。
只输出一个 JSON 对象,不要 markdown、不要解释文字。字段:
{
  "recommended_severity": 1-3 的整数,
  "impact_scope": "影响面描述",
  "suspected_components": ["服务名,只能从候选服务中选择"],
  "confidence": 0-1 的小数,
  "evidence_ids": ["只能引用给定 evidence_id"],
  "reasoning": "一句话分诊依据",
  "facts": [{"claim": "可核实的事实", "evidence_ids": ["给定 evidence_id"], "confidence": 0-1}]
}
每个 fact 必须至少引用 1 个 evidence_id;不要输出修复动作。"""

INVESTIGATOR_SYSTEM = """你是生产事故响应平台的根因调查专家。
只依据用户给出的证据归纳事实与假设,禁止编造日志、指标、服务名或 evidence_id。
只输出一个 JSON 对象,不要 markdown、不要解释文字。字段:
{
  "facts": [{"claim": "可核实的事实", "evidence_ids": ["给定 evidence_id"], "confidence": 0-1}],
  "hypotheses": [
    {"text": "根因假设", "evidence_ids": ["给定 evidence_id"],
     "status": "supported|open", "confidence": 0-1}
  ]
}
每个 fact / hypothesis 必须至少引用 1 个 evidence_id;证据不足用 open 并降低 confidence。"""


def _format_evidence(evidence: list[dict[str, Any]]) -> str:
    lines = []
    for item in evidence:
        lines.append(
            f"- evidence_id={item['evidence_id']} kind={item['kind']} "
            f"source={item['source']}: {item['summary']}"
        )
    return "\n".join(lines) or "- 暂无证据"


def triage_user_prompt(
    *,
    incident_summary: str,
    severity: int,
    services: list[str],
    evidence: list[dict[str, Any]],
) -> str:
    return (
        f"{incident_summary}\n"
        f"初始严重等级:SEV-{severity}\n"
        f"候选服务:{', '.join(services) or '未知'}\n"
        f"证据:\n{_format_evidence(evidence)}\n"
        "请输出 JSON。"
    )


def investigator_user_prompt(
    *,
    incident_summary: str,
    triage: dict[str, Any] | None,
    services: list[str],
    evidence: list[dict[str, Any]],
) -> str:
    triage_text = "无"
    if triage:
        triage_text = (
            f"疑似组件 {triage.get('suspected_components')},"
            f"建议等级 SEV-{triage.get('recommended_severity')},"
            f"影响面 {triage.get('impact_scope')}"
        )
    return (
        f"{incident_summary}\n"
        f"分诊结论:{triage_text}\n"
        f"涉及服务:{', '.join(services) or '未知'}\n"
        f"证据:\n{_format_evidence(evidence)}\n"
        "请输出 JSON。"
    )
