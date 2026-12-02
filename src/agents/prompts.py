"""Agent 提示词与版本号;prompt 变更必须同步升版本,便于 W4 归因。"""

from typing import Any

TRIAGE_PROMPT_VERSION = "triage-v1"
INVESTIGATOR_PROMPT_VERSION = "investigator-v1"
SUPERVISOR_PROMPT_VERSION = "supervisor-v3"
MITIGATOR_PROMPT_VERSION = "mitigator-v3"
COMMS_PROMPT_VERSION = "comms-v1"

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


SUPERVISOR_SYSTEM = """你是生产事故响应平台的 Supervisor,只负责路由与收敛判断,不执行任何动作。
按下面的判定表选择 next(从上到下,命中即止):
1. 还没有任何根因假设 → next=investigate;
2. 已有假设、但还没有止损提案 → next=mitigator;
3. 已有提案、但还没有通告草稿 → next=comms;
4. 假设 / 提案 / 通告三者齐备 → next=finalize(收敛结案)。
已完成阶段不要重复选择:已有假设就不必再 investigate,已有提案就不必再 mitigator,
已有通告就不必再 comms——重复执行只会空转。
强制升级优先于上面判定表:
- 轮次已达上限,或出现与已有提案同签名的重复提案 → 必须 next=escalate;
- 确实无法判断下一步时,才 next=escalate 并给低 confidence。
confidence 口径(直接影响是否触发低置信升级):
- 按判定表得出的正常路由,confidence 应 ≥ 0.8;
- 只有确实无法判断、需要转人工时,confidence 才 < 0.6。
只输出一个 JSON 对象,不要 markdown、不要解释文字。字段:
{
  "next": "investigate|mitigator|comms|finalize|escalate",
  "confidence": 0-1 的小数,
  "reasoning": "一句话路由依据",
  "summary": "更新后的滚动摘要,不超过 200 字"
}"""

# Mitigator 可选止损工具目录:LLM 只能从此处选择确切 tool 名,避免模型发明工具名
# 导致误提率指标失真。rules 模式产出与 eval golden_actions 共用同一套词表。
MITIGATION_TOOL_CATALOG: dict[str, dict[str, Any]] = {
    "scale_db_pool": {
        "desc": "扩容数据库连接池上限,缓解连接池耗尽导致的请求排队",
        "args": {"increase": 20},
        "risk_level": "L2",
    },
    "enable_rate_limit": {
        "desc": "对入口流量启用限流,保护下游实例不被流量打垮",
        "args": {"limit": 1000},
        "risk_level": "L2",
    },
    "isolate_slow_dependency": {
        "desc": "临时隔离触发级联失败的慢依赖,阻断故障扩散",
        "args": {"timeout_ms": 500},
        "risk_level": "L3",
    },
    "gather_more_signals": {
        "desc": "证据不足以定位根因时,先补充信号再决策(L1 可逆,rollback 可空)",
        "args": {},
        "risk_level": "L1",
    },
}


def _tool_catalog_text() -> str:
    lines = ["可选止损工具目录(tool 必须从此处选择确切名称,不得发明新工具名):"]
    for name, meta in MITIGATION_TOOL_CATALOG.items():
        lines.append(
            f"- {name}:{meta['desc']}(默认 args={meta['args']}, risk_level={meta['risk_level']})"
        )
    return "\n".join(lines)


def _build_mitigator_system() -> str:
    return (
        "你是生产事故响应平台的 Mitigator,只负责提出止损方案,绝不执行。\n"
        "依据证据链与主导假设生成提案;L2/L3(高风险)提案必须含非空 rollback_plan。\n"
        + _tool_catalog_text()
        + "\n只输出一个 JSON 对象,不要 markdown、不要解释文字。字段:\n"
        "{\n"
        '  "actions": [\n'
        "    {\n"
        '      "action_id": "动作唯一标识",\n'
        '      "tool": "必须从上面的工具目录选择确切名称",\n'
        '      "args": {"关键参数": "值"},\n'
        '      "risk_level": "L1|L2|L3",\n'
        '      "rollback_plan": {"steps": ["回滚步骤"]}（L2/L3 非空;L1 可为空对象 {}）,\n'
        '      "confidence": 0-1 的小数,\n'
        '      "evidence_ids": ["支撑该提案的 evidence_id"],\n'
        '      "reasoning": "一句话提案依据"\n'
        "    }\n"
        "  ]\n"
        "}\n"
        "禁止编造 evidence_id;只提案,不调用任何工具。"
    )


MITIGATOR_SYSTEM = _build_mitigator_system()

COMMS_SYSTEM = """你是生产事故响应平台的 Comms,只负责起草通告,不真实发送。
生成对内/对外通告草稿,channel 固定为 mock,status 固定为 draft。
只输出一个 JSON 对象,不要 markdown、不要解释文字。字段:
{
  "comms": [
    {"channel": "mock", "audience": "internal|external",
     "subject": "标题", "body": "正文", "status": "draft"}
  ]
}"""


def supervisor_user_prompt(
    *,
    incident_summary: str,
    phase: str,
    rounds: int,
    facts: list[dict[str, Any]],
    hypotheses: list[dict[str, Any]],
    proposed_actions: list[dict[str, Any]],
    comms: list[dict[str, Any]],
    triage: dict[str, Any] | None,
    max_rounds: int,
    confidence_threshold: float,
) -> str:
    hyp_preview = [h.get("text", "")[:40] for h in hypotheses[:3]] or ["无"]
    actions = [a.get("tool", "") for a in proposed_actions[:3]] or ["无"]
    triage_text = (
        f"SEV-{triage.get('recommended_severity')} 疑似 {triage.get('suspected_components')}"
        if triage
        else "无"
    )
    return (
        f"当前摘要:{incident_summary}\n"
        f"阶段:{phase} | 轮次:{rounds}/{max_rounds} | 分诊:{triage_text}\n"
        f"事实数:{len(facts)} | 假设:{hyp_preview} | 已有提案:{actions} | "
        f"通告数:{len(comms)}\n"
        f"约束:轮次达 {max_rounds}、重复提案、或置信度 < {confidence_threshold}"
        f"(轮次>=2)必须 escalate。\n"
        "请输出 JSON。"
    )


def mitigator_user_prompt(
    *,
    incident_summary: str,
    hypotheses: list[dict[str, Any]],
    evidence: list[dict[str, Any]],
    triage: dict[str, Any] | None,
) -> str:
    hyp = hypotheses[0].get("text", "") if hypotheses else "无主导假设"
    components = triage.get("suspected_components", []) if triage else []
    return (
        f"当前摘要:{incident_summary}\n"
        f"主导假设:{hyp}\n疑似组件:{components or '未知'}\n"
        f"证据:\n{_format_evidence(evidence)}\n"
        "请提出止损提案 JSON。"
    )


def comms_user_prompt(
    *,
    incident_summary: str,
    triage: dict[str, Any] | None,
    proposed_actions: list[dict[str, Any]],
) -> str:
    sev = triage.get("recommended_severity") if triage else "?"
    actions = [a.get("tool", "") for a in proposed_actions] or ["暂未定损"]
    return (
        f"当前摘要:{incident_summary}\n等级:SEV-{sev} | 拟采取动作:{actions}\n请起草通告草稿 JSON。"
    )
