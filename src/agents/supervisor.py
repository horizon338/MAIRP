"""Supervisor v1:路由 + 收敛判断 + 滚动摘要 + 升级人工规则。

只决定"下一步做什么",不执行任何动作。两种分析器输出契约一致:
- `llm`:配置远程模型时使用,提示词版本见 prompts.SUPERVISOR_PROMPT_VERSION;
- `rules-v1`:未配置模型或模型调用/解析失败时兜底,保证 CI 确定性。

三条升级规则(硬覆盖,优先于模型判断):
  1. 轮次达上限 → escalate(rounds_exceeded)
  2. 出现重复提案 → escalate(duplicate_proposal)
  3. 轮次>=2 且置信度低于阈值 → escalate(low_confidence)
"""

import json
from dataclasses import dataclass, replace
from typing import Any

from src.agents.llm import LLMError, get_llm_client
from src.agents.prompts import (
    SUPERVISOR_PROMPT_VERSION,
    SUPERVISOR_SYSTEM,
    supervisor_user_prompt,
)
from src.context.budget import over_incident_budget, usage_for_incident
from src.db.audit import write_audit
from src.db.session import SessionFactory
from src.graph.state import SUMMARY_MAX, IncidentState
from src.settings import get_settings

AGENT = "agent:supervisor"
ANALYZER_RULES = "rules-v1"
ANALYZER_LLM = "llm"
LLM_CALL_EVENT = "llm.call.completed"
LLM_FALLBACK_EVENT = "llm.fallback"
BUDGET_EXCEEDED_EVENT = "token.budget.exceeded"

VALID_NEXT = {"investigate", "mitigator", "comms", "finalize", "escalate"}
PHASE_BY_NEXT = {
    "investigate": "investigating",
    "mitigator": "mitigating",
    "comms": "communicating",
    "finalize": "resolved",
    "escalate": "escalated",
}


@dataclass
class SupervisorDecision:
    next: str
    confidence: float
    reasoning: str
    summary: str
    analyzer: str
    escalation_reason: str | None = None
    model: str | None = None


def _action_signature(action: dict[str, Any]) -> str:
    """提案去重签名:工具名 + 排序后的参数。"""
    tool = str(action.get("tool") or "")
    try:
        args = json.dumps(action.get("args") or {}, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        args = str(action.get("args") or {})
    return f"{tool}|{args}"


def has_duplicate_proposal(proposed_actions: list[dict[str, Any]]) -> bool:
    """同事故内出现工具+参数完全相同的提案即视为重复。"""
    seen: set[str] = set()
    for action in proposed_actions or []:
        sig = _action_signature(action)
        if sig in seen:
            return True
        seen.add(sig)
    return False


def apply_escalation_overrides(
    decision: SupervisorDecision,
    *,
    rounds: int,
    max_rounds: int,
    has_duplicate: bool,
    threshold: float,
) -> SupervisorDecision:
    """三条升级规则硬覆盖;不触发则原样返回。"""
    if rounds >= max_rounds:
        return SupervisorDecision(
            next="escalate",
            confidence=decision.confidence,
            reasoning="轮次达上限,升级人工",
            summary=decision.summary,
            analyzer=decision.analyzer,
            escalation_reason="rounds_exceeded",
            model=decision.model,
        )
    if has_duplicate:
        return SupervisorDecision(
            next="escalate",
            confidence=decision.confidence,
            reasoning="出现重复提案,升级人工",
            summary=decision.summary,
            analyzer=decision.analyzer,
            escalation_reason="duplicate_proposal",
            model=decision.model,
        )
    if rounds >= 2 and decision.confidence < threshold:
        return SupervisorDecision(
            next="escalate",
            confidence=decision.confidence,
            reasoning="置信度不足,升级人工",
            summary=decision.summary,
            analyzer=decision.analyzer,
            escalation_reason="low_confidence",
            model=decision.model,
        )
    return decision


def _clamp01(value: Any, default: float) -> float:
    try:
        return min(1.0, max(0.0, float(value)))
    except (TypeError, ValueError):
        return default


def _rolling_summary(state: IncidentState, decision: SupervisorDecision, rounds: int) -> str:
    """有界滚动摘要:含阶段与关键计数,超过 SUMMARY_MAX 截断。"""
    phase = PHASE_BY_NEXT.get(decision.next, state.get("phase", "unknown"))
    counts = (
        f"事实 {len(state.get('facts') or [])} "
        f"假设 {len(state.get('hypotheses') or [])} "
        f"提案 {len(state.get('proposed_actions') or [])} "
        f"通告 {len(state.get('comms') or [])}"
    )
    text = (
        f"Supervisor 轮次 {rounds}:阶段 {phase};{counts};"
        f"下一步 {decision.next}({decision.reasoning})。"
    )
    return text[:SUMMARY_MAX]


def _investigation_converged(state: IncidentState) -> bool:
    """调查收敛谓词(spec §3):假设已确认(supported)或调查手段已穷尽。

    exhausted 只能由 Investigator 显式回写,Supervisor 不自行推断;
    手工构造的 open 假设没有该标记,因此不会被误判为可结案。
    """
    if state.get("investigation_exhausted"):
        return True
    return any(h.get("status") == "supported" for h in (state.get("hypotheses") or []))


def _rules_decide(state: IncidentState) -> SupervisorDecision:
    """确定性路由:调查未收敛→调查;无提案→止损;无通告→通告;否则收敛。"""
    proposed = state.get("proposed_actions") or []
    comms = state.get("comms") or []
    if not _investigation_converged(state):
        next_step = "investigate"
        reasoning = "调查未收敛(无 supported 假设且未穷尽),继续调查"
    elif not proposed:
        next_step = "mitigator"
        reasoning = "已有假设,生成止损提案"
    elif not comms:
        next_step = "comms"
        reasoning = "已有提案,起草通告草稿"
    else:
        next_step = "finalize"
        reasoning = "调查收敛且提案/通告齐备,收敛结案"
    return SupervisorDecision(
        next=next_step,
        confidence=0.9,
        reasoning=reasoning,
        summary="",
        analyzer=ANALYZER_RULES,
    )


def _normalize_llm_decision(data: dict[str, Any]) -> SupervisorDecision | None:
    """把模型输出收敛到契约;非法 next 返回 None,由调用方降级 rules。"""
    next_step = data.get("next")
    if not isinstance(next_step, str) or next_step not in VALID_NEXT:
        return None
    reasoning = data.get("reasoning")
    summary = data.get("summary")
    return SupervisorDecision(
        next=next_step,
        confidence=_clamp01(data.get("confidence"), 0.6),
        reasoning=reasoning.strip() if isinstance(reasoning, str) and reasoning else "模型路由",
        summary=summary.strip()[:SUMMARY_MAX] if isinstance(summary, str) and summary else "",
        analyzer=ANALYZER_LLM,
    )


def _inconsistent_route(next_step: str, state: IncidentState) -> str | None:
    """LLM 路由指向已完成的阶段时返回原因,由调用方降级 rules 避免空转。

    判定表已写进提示词,但模型仍可能重复选择已完成的 specialist,
    导致在上限前反复空转(实测曾在 comms 上连转 4 轮)。这里是终止性硬保障。
    调查已收敛后不应再 investigate;finalize 要求调查收敛且三者齐备,提前结案属于不一致。
    """
    if next_step == "investigate" and _investigation_converged(state):
        return "调查已收敛仍要求 investigate"
    if next_step == "mitigator" and state.get("proposed_actions"):
        return "已有提案仍要求 mitigator"
    if next_step == "comms" and state.get("comms"):
        return "已有通告仍要求 comms"
    if next_step == "finalize" and not (
        _investigation_converged(state) and state.get("proposed_actions") and state.get("comms")
    ):
        return "收敛条件未满足却要求 finalize"
    return None


async def _audit_llm_call(
    incident_id: str, response, fallback_reason: str | None, guard_reason: str | None = None
) -> None:
    async with SessionFactory() as session:
        if fallback_reason is not None:
            await write_audit(
                session,
                actor=AGENT,
                event_type=LLM_FALLBACK_EVENT,
                incident_id=incident_id,
                detail={"agent": "supervisor", "reason": fallback_reason},
            )
        else:
            detail = {
                "agent": "supervisor",
                "model": response.model,
                "prompt_version": SUPERVISOR_PROMPT_VERSION,
                "prompt_tokens": response.prompt_tokens,
                "completion_tokens": response.completion_tokens,
            }
            if guard_reason is not None:
                detail["route_guard"] = guard_reason
            await write_audit(
                session,
                actor=AGENT,
                event_type=LLM_CALL_EVENT,
                incident_id=incident_id,
                detail=detail,
            )
        await session.commit()


async def _audit_budget_exceeded(incident_id: str, used: int, budget: int) -> None:
    """全局 token 预算熔断:写审计,便于成本复盘与告警。"""
    async with SessionFactory() as session:
        await write_audit(
            session,
            actor=AGENT,
            event_type=BUDGET_EXCEEDED_EVENT,
            incident_id=incident_id,
            detail={"agent": "supervisor", "used_tokens": used, "budget_tokens": budget},
        )
        await session.commit()


async def decide_supervisor(state: IncidentState, *, rounds: int) -> SupervisorDecision:
    """产出路由决策(已应用升级规则覆盖)。rounds 为本次自增后的值。"""
    incident_id = state["incident_id"]
    settings = get_settings()
    max_rounds = settings.eval_max_rounds
    threshold = settings.supervisor_confidence_threshold
    incident_budget = settings.llm_incident_token_budget

    # 全局预算熔断优先于模型判断:超限直接转人工,不再发起新的 LLM 调用
    used = await usage_for_incident(incident_id)
    if over_incident_budget(used, incident_budget):
        await _audit_budget_exceeded(incident_id, used, incident_budget)
        escalate = SupervisorDecision(
            next="escalate",
            confidence=1.0,
            reasoning=f"事故 token 用量 {used} 达到全局预算 {incident_budget},转人工",
            summary="",
            analyzer=ANALYZER_RULES,
            escalation_reason="token_budget_exceeded",
        )
        escalate.summary = _rolling_summary(state, escalate, rounds)
        return escalate

    base = _rules_decide(state)

    llm_client = get_llm_client()
    if llm_client is not None:
        response = None
        try:
            response = await llm_client.complete_json(
                system=SUPERVISOR_SYSTEM,
                user=supervisor_user_prompt(
                    incident_summary=state.get("summary", ""),
                    phase=state.get("phase", ""),
                    rounds=rounds,
                    facts=state.get("facts", []) or [],
                    hypotheses=state.get("hypotheses", []) or [],
                    proposed_actions=state.get("proposed_actions", []) or [],
                    comms=state.get("comms", []) or [],
                    triage=state.get("triage"),
                    max_rounds=max_rounds,
                    confidence_threshold=threshold,
                ),
            )
        except LLMError as exc:
            await _audit_llm_call(incident_id, None, str(exc))

        if response is not None:
            candidate = _normalize_llm_decision(response.data)
            if candidate is not None:
                guard = _inconsistent_route(candidate.next, state)
                if guard is not None:
                    # 守卫只改路由方向,不掩盖模型置信度:
                    # 若直接换成 rules 的 0.9,低置信硬升级会被绕过(AC3)。
                    # 保留模型 confidence,apply_escalation_overrides 仍能判低置信。
                    candidate = replace(
                        base,
                        confidence=candidate.confidence,
                        analyzer=ANALYZER_LLM,
                        model=response.model,
                    )
                    # 保留 token 记账,同时把被拦截的路由写进审计便于归因
                    await _audit_llm_call(incident_id, response, None, guard_reason=guard)
                else:
                    candidate.model = response.model
                    await _audit_llm_call(incident_id, response, None)
                base = candidate
            else:
                await _audit_llm_call(incident_id, response, "模型输出 next 非法,降级 rules")

    # 模型可能给出自己的摘要;为空时用规则滚动摘要补齐
    if not base.summary:
        base.summary = _rolling_summary(state, base, rounds)

    return apply_escalation_overrides(
        base,
        rounds=rounds,
        max_rounds=max_rounds,
        # Mitigator 会先按签名去重,所以"模型重复提出同一动作"只能靠它回写的标记捕获
        has_duplicate=bool(state.get("duplicate_proposal"))
        or has_duplicate_proposal(state.get("proposed_actions") or []),
        threshold=threshold,
    )
