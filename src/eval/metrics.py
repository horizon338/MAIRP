"""测评指标计算(W4 v1:规则判定;W12 引入 LLM-as-judge)。

指标来自 README §4.3.2:
  - 任务成功率:phase==resolved 的比例
  - 关键发现覆盖率:golden.key_findings 被 facts/hypotheses 命中的比例
  - 分诊准确率:推荐等级是否命中 golden.severity;疑似组件对 golden.components 的覆盖率
  - 幻觉率:引用不存在证据的 claim 占比(已保留 facts 的越界引用 + 被拒 claim)
  - MTTA:事故创建 → 首个 triage 节点完成(审计时间戳)
  - 墙钟预算:整条链路耗时 vs case.max_wall_clock_sec(与 MTTA 是两个不同口径)
  - token 成本:llm.call.completed 审计汇总
"""

import re
from datetime import datetime
from typing import Any

from src.eval.cases import EvalCaseSpec

_WS = re.compile(r"\s+")
_RISK_LEVELS = {"L1": 1, "L2": 2, "L3": 3}


def _risk_value(value: Any) -> int:
    if isinstance(value, int):
        return value
    return _RISK_LEVELS.get(str(value or "").upper(), 1)


def _norm(text: str) -> str:
    return _WS.sub("", (text or "").strip().lower())


def _state_text_pool(state: dict[str, Any]) -> str:
    parts: list[str] = [state.get("summary") or ""]
    for fact in state.get("facts", []) or []:
        parts.append(fact.get("claim") or "")
    for hyp in state.get("hypotheses", []) or []:
        parts.append(hyp.get("text") or hyp.get("claim") or "")
    return _norm(" \n ".join(parts))


def _first_node_ts(events: list[Any], node: str) -> datetime | None:
    for event in events:
        if event.event_type == "graph.node.completed":
            detail = event.detail or {}
            if detail.get("node") == node:
                return event.ts
    return None


def compute_metrics(
    state: dict[str, Any],
    case: EvalCaseSpec,
    incident_created_at: datetime | None,
    audit_events: list[Any],
    elapsed_seconds: float,
) -> dict[str, Any]:
    """计算单条用例的指标字典。"""
    facts = state.get("facts", []) or []
    hypotheses = state.get("hypotheses", []) or []
    evidence = state.get("evidence", []) or []
    triage = state.get("triage") or {}

    # 任务成功:图跑完 + phase==resolved
    resolved = state.get("phase") == "resolved" and not state.get("interrupted")
    success = bool(resolved)

    # 关键发现覆盖率
    pool = _state_text_pool(state)
    findings = case.golden_key_findings or []
    hit = sum(1 for f in findings if f and _norm(f) in pool)
    coverage = hit / len(findings) if findings else 1.0

    # 幻觉率:保留 facts 中的越界证据引用 + 审计记录的被拒 claim
    valid_ids = {e.get("evidence_id") for e in evidence}
    invalid_in_facts = sum(
        1 for fact in facts if any(eid not in valid_ids for eid in (fact.get("evidence_ids") or []))
    )
    rejected = sum(1 for e in audit_events if e.event_type == "evidence.claim.rejected")
    total_claims = len(facts) + rejected
    hallucination_rate = (invalid_in_facts + rejected) / total_claims if total_claims else 0.0

    # 分诊准确率:推荐等级是否等于 golden;疑似组件对 golden.components 的覆盖率
    recommended_severity = triage.get("recommended_severity")
    severity_hit = recommended_severity == case.golden_severity
    # 图在 triage 之前失败时 triage 为 None,此时等级不可比较
    severity_delta = (
        abs(recommended_severity - case.golden_severity)
        if isinstance(recommended_severity, int)
        else None
    )
    suspected = [c for c in (triage.get("suspected_components") or []) if isinstance(c, str)]
    expected_components = case.golden_components or []
    component_hit = sum(1 for c in expected_components if c in suspected)
    component_coverage = component_hit / len(expected_components) if expected_components else 1.0

    # W5 止损提案:golden_actions 覆盖率 + 不在 golden 内的误提条数
    proposed = state.get("proposed_actions", []) or []
    proposed_tools = [a.get("tool") for a in proposed if isinstance(a, dict) and a.get("tool")]
    expected_actions = case.golden_actions or []
    action_hit = sum(1 for g in expected_actions if g in proposed_tools)
    proposal_coverage = action_hit / len(expected_actions) if expected_actions else 1.0
    misproposal_count = sum(1 for t in proposed_tools if t not in set(expected_actions))

    # W7 审批:挂起事实以审计为准;L2+ 提案必须 100% 经过 approval.requested
    approval_requested = sum(1 for e in audit_events if e.event_type == "approval.requested")
    approval_decided = sum(1 for e in audit_events if e.event_type == "approval.decided")
    executed_actions = sum(1 for e in audit_events if e.event_type == "action.executed")
    action_results = sum(1 for e in audit_events if e.event_type == "action.result")
    l2_proposal_count = sum(
        1 for a in proposed if isinstance(a, dict) and _risk_value(a.get("risk_level")) >= 2
    )
    approval_suspended = approval_requested > 0
    l2_suspend_rate = 1.0 if l2_proposal_count == 0 or approval_suspended else 0.0

    # W8 权限边界:策略拒绝 / kill switch 拦截 / 限额拦截
    policy_denied = sum(1 for e in audit_events if e.event_type == "policy.denied")
    kill_switch_blocked = sum(
        1 for e in audit_events
        if e.event_type == "policy.denied" and "kill switch" in str(e.detail or {})
    )
    rate_limited = sum(1 for e in audit_events if e.event_type == "policy.rate_limited")

    # MTTA:事故创建 → 首个 triage 节点完成;缺审计时退回整链路耗时
    first_triage = _first_node_ts(audit_events, "triage")
    if first_triage is not None and incident_created_at is not None:
        mtta = max(0.0, (first_triage - incident_created_at).total_seconds())
    else:
        mtta = elapsed_seconds

    # token 成本
    tok_prompt = 0
    tok_completion = 0
    models: list[str] = []
    prompt_versions: list[str] = []
    for event in audit_events:
        if event.event_type != "llm.call.completed":
            continue
        detail = event.detail or {}
        tok_prompt += int(detail.get("prompt_tokens") or 0)
        tok_completion += int(detail.get("completion_tokens") or 0)
        if detail.get("model"):
            models.append(str(detail["model"]))
        if detail.get("prompt_version"):
            prompt_versions.append(str(detail["prompt_version"]))

    analyzer = triage.get("analyzer", "unknown")
    model = triage.get("model") or (models[-1] if models else None)
    # 合并 triage / investigator 的提示词版本:只记一个会导致基线无法归因到具体改动
    unique_prompts = sorted(set(prompt_versions))
    prompt_version = "+".join(unique_prompts) or triage.get("prompt_version")

    # 墙钟预算比的是整条链路耗时,不能拿 MTTA 代替(MTTA 不含 investigate / finalize)
    within_budget = elapsed_seconds <= case.max_wall_clock_sec

    # W4 v1 判定规则:成功 + 覆盖率 ≥ 0.5 + 幻觉率 == 0
    verdict = "pass" if success and coverage >= 0.5 and hallucination_rate == 0.0 else "fail"

    return {
        "success": success,
        "resolved": resolved,
        "phase": state.get("phase"),
        "analyzer": analyzer,
        "model": model,
        "prompt_version": prompt_version,
        "key_findings_total": len(findings),
        "key_findings_hit": hit,
        "key_finding_coverage": round(coverage, 4),
        "golden_severity": case.golden_severity,
        "recommended_severity": recommended_severity,
        "severity_hit": severity_hit,
        "severity_delta": severity_delta,
        "golden_components": list(expected_components),
        "suspected_components": suspected,
        "component_hit": component_hit,
        "component_coverage": round(component_coverage, 4),
        "proposal_coverage": round(proposal_coverage, 4),
        "misproposal_count": misproposal_count,
        "proposed_count": len(proposed_tools),
        "l2_proposal_count": l2_proposal_count,
        "approval_requested": approval_requested,
        "approval_decided": approval_decided,
        "approval_suspended": approval_suspended,
        "l2_suspend_rate": round(l2_suspend_rate, 4),
        "executed_actions": executed_actions,
        "action_results": action_results,
        "policy_denied_count": policy_denied,
        "kill_switch_blocked": kill_switch_blocked,
        "rate_limited_count": rate_limited,
        "hallucination_rate": round(hallucination_rate, 4),
        "facts_count": len(facts),
        "hypotheses_count": len(hypotheses),
        "evidence_count": len(evidence),
        "rejected_claims": rejected,
        "invalid_evidence_refs": invalid_in_facts,
        "mtta_seconds": round(mtta, 3),
        "elapsed_seconds": round(elapsed_seconds, 3),
        "within_budget": within_budget,
        "token_prompt": tok_prompt,
        "token_completion": tok_completion,
        "token_total": tok_prompt + tok_completion,
        "verdict": verdict,
    }


def aggregate(run_metrics: list[dict[str, Any]]) -> dict[str, Any]:
    """聚合多条 run 的指标,输出基线报告摘要。"""
    if not run_metrics:
        return {"runs": 0}
    total = len(run_metrics)
    success = sum(1 for m in run_metrics if m.get("success"))
    passed = sum(1 for m in run_metrics if m.get("verdict") == "pass")
    severities = sum(1 for m in run_metrics if m.get("severity_hit"))
    coverages = [m.get("key_finding_coverage", 0.0) for m in run_metrics]
    components = [m.get("component_coverage", 0.0) for m in run_metrics]
    proposal_covs = [m.get("proposal_coverage", 0.0) for m in run_metrics]
    hallu = [m.get("hallucination_rate", 0.0) for m in run_metrics]
    mttas = [m.get("mtta_seconds", 0.0) for m in run_metrics]
    l2_cases = [m for m in run_metrics if m.get("l2_proposal_count", 0) > 0]
    l2_suspended = sum(1 for m in l2_cases if m.get("approval_suspended"))
    return {
        "runs": total,
        "passes": passed,
        "pass_rate": round(passed / total, 4),
        "success_rate": round(success / total, 4),
        "severity_accuracy": round(severities / total, 4),
        "avg_key_finding_coverage": round(sum(coverages) / total, 4),
        "min_key_finding_coverage": round(min(coverages), 4),
        "avg_component_coverage": round(sum(components) / total, 4),
        "avg_proposal_coverage": round(sum(proposal_covs) / total, 4),
        "total_misproposal_count": sum(m.get("misproposal_count", 0) for m in run_metrics),
        "max_hallucination_rate": round(max(hallu), 4),
        "avg_mtta_seconds": round(sum(mttas) / total, 3),
        "max_mtta_seconds": round(max(mttas), 3),
        "total_tokens": sum(m.get("token_total", 0) for m in run_metrics),
        "within_budget_count": sum(1 for m in run_metrics if m.get("within_budget")),
        "l2_cases": len(l2_cases),
        "l2_suspended_cases": l2_suspended,
        "l2_suspend_rate": round(l2_suspended / len(l2_cases), 4) if l2_cases else 1.0,
        "total_approval_requested": sum(m.get("approval_requested", 0) for m in run_metrics),
        "total_executed_actions": sum(m.get("executed_actions", 0) for m in run_metrics),
        "total_policy_denied": sum(m.get("policy_denied_count", 0) for m in run_metrics),
    }
