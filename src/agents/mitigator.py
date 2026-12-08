"""Mitigator v1:只提案不执行。

基于证据链与主导假设生成止损提案,写入:
  - `tool_actions` 表(status=proposed,同事故同签名去重,不重复插行);
  - 同步追加到 `state.proposed_actions`。

绝不调用写工具、不置 pending_approval、不置 executing。L2/L3 提案强制非空 rollback_plan。
两种分析器输出契约一致:`llm`(失败降级)/`rules-v1`(CI 确定性)。
"""

import hashlib
import json
from typing import Any
from uuid import UUID

from sqlalchemy import select

from src.agents.llm import LLMError, get_llm_client
from src.agents.prompts import (
    MITIGATION_TOOL_CATALOG,
    MITIGATOR_PROMPT_VERSION,
    MITIGATOR_SYSTEM,
    mitigator_user_prompt,
)
from src.agents.supervisor import _action_signature
from src.context.briefer import build_brief
from src.db.audit import write_audit
from src.db.models import ToolAction
from src.db.session import SessionFactory
from src.graph.state import SUMMARY_MAX, IncidentState
from src.policy import registry
from src.policy.controls import audit_rate_limited, check_rate_limit, lock_policy_control
from src.policy.engine import evaluate, get_policy
from src.settings import get_settings

POLICY_DENIED_EVENT = "policy.denied"
POLICY_RATE_LIMITED_EVENT = "policy.rate_limited"

AGENT = "agent:mitigator"
LLM_CALL_EVENT = "llm.call.completed"
LLM_FALLBACK_EVENT = "llm.fallback"
PROPOSED_EVENT = "action.proposed"
ANALYZER_RULES = "rules-v1"
ANALYZER_LLM = "llm"

RISK_LEVELS = {"L1": 1, "L2": 2, "L3": 3}
DEFAULT_ROLLBACK = {"steps": ["反向执行原动作以恢复服务"]}


def _risk_int(level: Any) -> int:
    if isinstance(level, int):
        return level
    return RISK_LEVELS.get(str(level or "").upper(), 1)


def _idem_key(incident_id: str, action: dict[str, Any]) -> str:
    """同事故 + 同工具 + 同参数 → 相同幂等键,保证 tool_actions 不重复插行。"""
    args_text = json.dumps(action.get("args") or {}, sort_keys=True, ensure_ascii=False)
    raw = f"{incident_id}:{action.get('tool')}:{args_text}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]
    return f"mitigator:{digest}"


def _with_action_id(incident_id: str, action: dict[str, Any]) -> dict[str, Any]:
    return {**action, "action_id": _idem_key(incident_id, action)}


def _rules_actions(state: IncidentState) -> list[dict[str, Any]]:
    """按主导假设确定性产出提案,覆盖两个 mock 场景。"""
    hypotheses = state.get("hypotheses") or []
    top = max(hypotheses, key=lambda h: float(h.get("confidence") or 0), default=None)
    text = (top.get("text", "") if top else "").lower()
    evidence_ids = list((top or {}).get("evidence_ids") or [])

    actions: list[dict[str, Any]] = []
    if any(k in text for k in ("连接池", "connection pool", "连接槽", "pool exhausted")):
        actions.append(
            {
                "tool": "scale_db_pool",
                "args": {"increase": 20},
                "risk_level": "L2",
                "rollback_plan": {"steps": ["将连接池上限恢复为扩容前原值"]},
                "confidence": 0.82,
                "evidence_ids": evidence_ids,
                "reasoning": "连接池耗尽,临时扩容上限以缓解请求排队",
            }
        )
    elif any(k in text for k in ("流量", "cpu", "throttl", "队列", "queue", "saturation")):
        actions.append(
            {
                "tool": "enable_rate_limit",
                "args": {"limit": 1000},
                "risk_level": "L2",
                "rollback_plan": {"steps": ["关闭限流,恢复原流量策略"]},
                "confidence": 0.78,
                "evidence_ids": evidence_ids,
                "reasoning": "入口流量超负载,启用限流保护实例",
            }
        )
    elif any(k in text for k in ("慢依赖", "超时", "timeout", "级联")):
        actions.append(
            {
                "tool": "isolate_slow_dependency",
                "args": {"timeout_ms": 500},
                "risk_level": "L3",
                "rollback_plan": {"steps": ["移除隔离,恢复对慢依赖的调用"]},
                "confidence": 0.7,
                "evidence_ids": evidence_ids,
                "reasoning": "慢依赖触发级联失败,临时隔离止损",
            }
        )
    else:
        # 证据不足:L1 提案,rollback 可缺省
        actions.append(
            {
                "tool": "gather_more_signals",
                "args": {},
                "risk_level": "L1",
                "rollback_plan": {},
                "confidence": 0.5,
                "evidence_ids": evidence_ids,
                "reasoning": "证据不足以定位根因,先补充信号再决策",
            }
        )
    return actions


def _normalize_llm_actions(data: dict[str, Any]) -> list[dict[str, Any]]:
    """收敛模型输出到契约;风险等级以注册表为权威来源,LLM 自报值仅作参考。

    目录外工具统一保留给策略引擎拒绝并写安全审计;最终仍不会进入提案。
    风险等级只信注册表,LLM 不能通过自报低等级绕过审批。
    """
    actions: list[dict[str, Any]] = []
    for row in data.get("actions") or []:
        if not isinstance(row, dict):
            continue
        tool = row.get("tool")
        if not isinstance(tool, str) or not tool.strip():
            continue
        tool = tool.strip()
        # 显式禁止与未注册工具都交给 evaluate() 拒绝,保留越权安全审计
        if tool not in MITIGATION_TOOL_CATALOG:
            actions.append(
                {
                    "tool": tool,
                    "args": row.get("args") if isinstance(row.get("args"), dict) else {},
                    "risk_level": "L3",
                    "rollback_plan": {},
                    "confidence": 0.0,
                    "evidence_ids": [],
                    "reasoning": "模型尝试越权(禁止或未注册工具)",
                }
            )
            continue
        # P0-1:风险等级以注册表为权威来源,LLM 自报值仅作参考
        reg_level = registry.risk_level(tool)
        if reg_level is not None:
            risk = f"L{reg_level}"
        else:
            risk = str(row.get("risk_level") or "L1").upper()
            if risk not in RISK_LEVELS:
                risk = "L1"
        rollback = row.get("rollback_plan")
        # 模型可能把回滚方案写成字符串;统一收敛为 {"steps": [...]},否则整段内容会被丢弃
        if isinstance(rollback, str):
            text = rollback.strip()
            rollback = {"steps": [text]} if text else {}
        elif not isinstance(rollback, dict):
            rollback = {}
        # L2/L3 强制非空 rollback;L1 允许空
        if risk in {"L2", "L3"} and not rollback:
            rollback = DEFAULT_ROLLBACK
        actions.append(
            {
                "tool": tool,
                "args": row.get("args") if isinstance(row.get("args"), dict) else {},
                "risk_level": risk,
                "rollback_plan": rollback,
                "confidence": _clamp01(row.get("confidence"), 0.6),
                "evidence_ids": [e for e in (row.get("evidence_ids") or []) if isinstance(e, str)],
                "reasoning": str(row.get("reasoning") or "模型提案").strip(),
            }
        )
    return actions


def _clamp01(value: Any, default: float) -> float:
    try:
        return min(1.0, max(0.0, float(value)))
    except (TypeError, ValueError):
        return default


async def _upsert_proposal(session, incident_id: str, action: dict[str, Any]) -> ToolAction:
    key = action["action_id"]
    existing = (
        await session.execute(select(ToolAction).where(ToolAction.idempotency_key == key))
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    row = ToolAction(
        incident_id=UUID(incident_id),
        agent=AGENT,
        tool=action["tool"],
        args=action.get("args") or {},
        risk_level=_risk_int(action.get("risk_level")),
        status="proposed",
        rollback_plan=action.get("rollback_plan") or {},
        idempotency_key=key,
        audit={
            "confidence": action.get("confidence"),
            "reasoning": action.get("reasoning"),
            "evidence_ids": action.get("evidence_ids"),
        },
    )
    session.add(row)
    return row


async def _audit_llm(incident_id: str, response=None, reason: str | None = None) -> None:
    async with SessionFactory() as session:
        if reason is not None:
            await write_audit(
                session,
                actor=AGENT,
                event_type=LLM_FALLBACK_EVENT,
                incident_id=incident_id,
                detail={"agent": "mitigator", "reason": reason},
            )
        else:
            await write_audit(
                session,
                actor=AGENT,
                event_type=LLM_CALL_EVENT,
                incident_id=incident_id,
                detail={
                    "agent": "mitigator",
                    "model": response.model,
                    "prompt_version": MITIGATOR_PROMPT_VERSION,
                    "prompt_tokens": response.prompt_tokens,
                    "completion_tokens": response.completion_tokens,
                },
            )
        await session.commit()


async def mitigate_incident(state: IncidentState) -> dict[str, Any]:
    """生成提案 → 落 tool_actions(proposed) → 追加 state;不执行任何动作。"""
    incident_id = state["incident_id"]
    candidates = _rules_actions(state)
    analyzer = ANALYZER_RULES
    model: str | None = None

    llm_client = get_llm_client()
    if llm_client is not None:
        response = None
        try:
            response = await llm_client.complete_json(
                system=MITIGATOR_SYSTEM,
                user=mitigator_user_prompt(
                    brief=build_brief(state, role="mitigator").text,
                    hypotheses=state.get("hypotheses", []) or [],
                    triage=state.get("triage"),
                ),
            )
        except LLMError as exc:
            await _audit_llm(incident_id, reason=str(exc))

        if response is not None:
            llm_actions = _normalize_llm_actions(response.data)
            await _audit_llm(incident_id, response=response)
            if llm_actions:
                candidates = llm_actions
                analyzer = ANALYZER_LLM
                model = response.model
            else:
                await _audit_llm(incident_id, reason="模型未产出合法提案,降级 rules")

    # 赋稳定 action_id,并过滤掉 state 中已有的同签名提案(避免重复追加)
    # 命中重复说明模型在原地打转,回写标记让 Supervisor 升级人工(AC3)
    existing_sigs = {_action_signature(a) for a in (state.get("proposed_actions") or [])}
    duplicate_detected = False
    new_actions: list[dict[str, Any]] = []
    for action in candidates:
        action = _with_action_id(incident_id, action)
        sig = _action_signature(action)
        if sig in existing_sigs:
            duplicate_detected = True
            continue
        existing_sigs.add(sig)
        new_actions.append(action)

    # W8 策略前置:禁止动作/kill switch/限额在提案阶段即拒绝,不进 tool_actions。
    # 控制行锁与提案、拒绝审计同事务提交,保证 kill 与动作落库具有明确先后关系。
    severity = state.get("severity") or 2
    policy = get_policy()
    sev_cfg = policy.severity_overrides.get(severity, {})
    max_inc = sev_cfg.get("max_actions_per_incident_hour", policy.max_actions_per_incident_hour)
    max_glb = sev_cfg.get("max_actions_global_hour", policy.max_actions_global_hour)
    environment = get_settings().policy_environment
    allowed_actions: list[dict[str, Any]] = []
    if new_actions:
        async with SessionFactory() as session:
            killed = await lock_policy_control(session)
            rate = await check_rate_limit(
                session, incident_id, max_per_incident=max_inc, max_global=max_glb
            )
            reserved = 0
            for action in new_actions:
                tool_name = action["tool"]
                # 同批动作逐个预留额度,避免 19/20 时两个动作一起放行到 21
                rate_exceeded = (
                    rate["incident_count"] + reserved >= max_inc
                    or rate["global_count"] + reserved >= max_glb
                )
                verdict = evaluate(
                    tool_name,
                    severity=severity,
                    environment=environment,
                    killed=killed,
                    rate_limit_exceeded=rate_exceeded,
                )
                if not verdict.allowed:
                    await write_audit(
                        session,
                        actor="policy:engine",
                        event_type=POLICY_DENIED_EVENT,
                        incident_id=incident_id,
                        detail={
                            "tool": tool_name,
                            "reason": verdict.reason,
                            "severity": severity,
                            "agent": AGENT,
                        },
                    )
                    if rate_exceeded and not killed and not registry.is_forbidden(tool_name):
                        await audit_rate_limited(
                            session,
                            incident_id,
                            tool=tool_name,
                            incident_count=rate["incident_count"] + reserved,
                            global_count=rate["global_count"] + reserved,
                        )
                    continue
                # 需要审批的动作 risk_level 至少为 L2,保证 W7 审批查询不可绕过
                if verdict.requires_approval:
                    action["risk_level"] = f"L{max(2, verdict.effective_risk_level)}"
                allowed_actions.append(action)
                if (registry.risk_level(tool_name) or 0) > 0:
                    reserved += 1

            for action in allowed_actions:
                await _upsert_proposal(session, incident_id, action)
            # W7 审计四段之一:提案(agent + prompt 版本 + 分析器),append-only
            for action in allowed_actions:
                await write_audit(
                    session,
                    actor=AGENT,
                    event_type=PROPOSED_EVENT,
                    incident_id=incident_id,
                    detail={
                        "action_id": action["action_id"],
                        "tool": action["tool"],
                        "args": action.get("args") or {},
                        "risk_level": action.get("risk_level", "L1"),
                        "rollback_plan": action.get("rollback_plan") or {},
                        "agent": AGENT,
                        "prompt_version": MITIGATOR_PROMPT_VERSION,
                        "analyzer": analyzer,
                        "model": model,
                    },
                )
            await session.commit()
    new_actions = allowed_actions

    proposed = [
        {
            "action_id": a["action_id"],
            "tool": a["tool"],
            "args": a.get("args") or {},
            "risk_level": a.get("risk_level", "L1"),
            "rollback_plan": a.get("rollback_plan") or {},
            "confidence": a.get("confidence", 0.5),
            "evidence_ids": a.get("evidence_ids") or [],
            "reasoning": a.get("reasoning", ""),
            "status": "proposed",
        }
        for a in new_actions
    ]
    summary = (
        f"{state.get('summary', '')}止损提案 {len(new_actions)} 条:"
        + "、".join(a["tool"] for a in new_actions)
        + "。"
        if new_actions
        else f"{state.get('summary', '')}无新增止损提案。"
    )
    return {
        "proposed_actions": proposed,
        "summary": summary[:SUMMARY_MAX],
        "duplicate_proposal": duplicate_detected,
    }
