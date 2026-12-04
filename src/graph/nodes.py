"""编排节点:W5 起为 Supervisor 循环(Specialist ⇄ Supervisor → 收敛/升级)。

rounds 仅在 supervisor_node 自增,表示 Supervisor 循环迭代次数;
finalize/escalate 回写 incidents 状态(收敛 resolved、升级 escalated 不写 resolved_at)。
"""

import asyncio
from typing import Any
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from langgraph.types import interrupt
from sqlalchemy import func, update

from src.agents.comms import draft_comms
from src.agents.investigator import investigate_incident
from src.agents.mitigator import mitigate_incident
from src.agents.supervisor import PHASE_BY_NEXT, decide_supervisor
from src.agents.triage import triage_incident
from src.approvals.executor import execute_approved_actions
from src.approvals.service import (
    DECISION_APPROVE,
    DECISION_EDIT,
    DECISION_REJECT,
    DECISION_TERMINATE,
    ApprovalError,
    decide_approval,
    latest_request,
    pending_l2_actions,
    request_approval,
)
from src.db.audit import write_audit
from src.db.models import Incident
from src.db.session import SessionFactory
from src.graph.state import SUMMARY_MAX, IncidentState

NODE_EVENT = "graph.node.completed"


async def _audit(incident_id: str, node: str, detail: dict[str, Any] | None = None) -> None:
    """每个节点完成即写一条审计;恢复后重复执行会产生重复行,可据此验收。"""
    async with SessionFactory() as session:
        await write_audit(
            session,
            actor=f"graph:{node}",
            event_type=NODE_EVENT,
            incident_id=UUID(incident_id),
            detail={"node": node, **(detail or {})},
        )
        await session.commit()


def _delay_sec(config: RunnableConfig) -> float:
    """人为延迟只作用于 investigate,便于在固定位置 kill 进程做恢复演练。"""
    return float(config.get("configurable", {}).get("node_delay_ms", 0)) / 1000


async def _set_incident_status(incident_id: str, status: str, *, resolved: bool = False) -> None:
    """回写事故状态;收敛时写 resolved_at,升级时不写。"""
    async with SessionFactory() as session:
        values: dict[str, Any] = {"status": status}
        if resolved:
            values["resolved_at"] = func.now()
        await session.execute(
            update(Incident).where(Incident.id == UUID(incident_id)).values(**values)
        )
        await session.commit()


async def triage_node(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    outcome = await triage_incident(state)
    triage = outcome["triage"]
    await _audit(
        state["incident_id"],
        "triage",
        {
            "phase": "investigating",
            "recommended_severity": triage["recommended_severity"],
            "suspected_components": triage["suspected_components"],
            "evidence_ids": triage["evidence_ids"],
        },
    )
    return {
        "phase": "investigating",
        "triage": triage,
        "facts": [*state.get("facts", []), *outcome["facts"]],
        "evidence": [*state.get("evidence", []), *outcome["evidence"]],
        "summary": outcome["summary"],
    }


async def investigate_node(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    await asyncio.sleep(_delay_sec(config))
    outcome = await investigate_incident(state)
    await _audit(
        state["incident_id"],
        "investigate",
        {
            "phase": "mitigating",
            "evidence_added": len(outcome["evidence"]),
            "hypotheses": [item["text"] for item in outcome["hypotheses"]],
        },
    )
    return {
        "phase": "mitigating",
        "facts": [*state.get("facts", []), *outcome["facts"]],
        "hypotheses": [*state.get("hypotheses", []), *outcome["hypotheses"]],
        "evidence": [*state.get("evidence", []), *outcome["evidence"]],
        "summary": outcome["summary"],
        # 必须透传调查穷尽标记:Supervisor 的收敛谓词依赖它,
        # 丢失会导致"调查已穷尽"路径无法 finalize,误走 rounds_exceeded(AC7)
        "investigation_exhausted": outcome.get("investigation_exhausted", False),
    }


async def supervisor_node(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    """自增 rounds → 决策(含升级规则覆盖)→ 写路由供条件边消费。"""
    rounds = state.get("rounds", 0) + 1
    decision = await decide_supervisor(state, rounds=rounds)
    await _audit(
        state["incident_id"],
        "supervisor",
        {
            "rounds": rounds,
            "next": decision.next,
            "confidence": decision.confidence,
            "analyzer": decision.analyzer,
            "escalation_reason": decision.escalation_reason,
        },
    )
    return {
        "rounds": rounds,
        "supervisor_next": decision.next,
        "escalation_reason": decision.escalation_reason,
        "phase": PHASE_BY_NEXT.get(decision.next, state.get("phase", "investigating")),
        "summary": decision.summary,
    }


async def mitigator_node(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    outcome = await mitigate_incident(state)
    await _audit(
        state["incident_id"],
        "mitigator",
        {"proposed_count": len(outcome["proposed_actions"])},
    )
    return {
        "phase": "mitigating",
        "proposed_actions": [
            *state.get("proposed_actions", []),
            *outcome["proposed_actions"],
        ],
        "summary": outcome["summary"],
        # 必须回写:Supervisor 只从 state 读该标记来判断"模型在原地重复提案"
        "duplicate_proposal": outcome.get("duplicate_proposal", False),
    }


_STATUS_DECISION = {
    "approved": DECISION_APPROVE,
    "rejected": DECISION_REJECT,
    "terminated": DECISION_TERMINATE,
}


async def approval_gate(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    """W7 真实 HITL 闸门:待审 L2+ 动作必须挂起,直到审批结果从任一通道回注。

    重入安全:所有判断基于数据库状态而非内存,进程崩溃后从断点恢复时:
    - 仍 pending 的请求 → 复用同一 request_id 再次 interrupt,取回 resume 值;
    - 已决定但未执行的请求 → 不再 interrupt(resume 值可安全丢弃),
      直接补执行 approved 动作,避免"批准后崩溃丢失执行";
    - 已决定且已执行 → 跳过,不产生虚假重挂。
    decide 与 execute 在同一事务提交,消除两者之间的崩溃窗口;执行失败则审批不
    最终化(整笔回滚),下次 resume 重新挂起,保证 fail-closed。
    """
    incident_id = state["incident_id"]
    forced = bool(state.get("pending_approval"))

    async with SessionFactory() as session:
        proposed = await pending_l2_actions(session, incident_id)
        latest = await latest_request(session, incident_id)

    # 仅 status=pending 的请求才是"仍在等审批";已决定的请求不能复用,否则会虚假重挂
    pending_request = latest if latest and latest["status"] == "pending" else None

    request: dict[str, Any] | None = None
    if proposed and pending_request is None:
        # 新一批 L2+ 提案且当前无待审请求:创建新的审批请求
        async with SessionFactory() as session:
            request = await request_approval(session, incident_id, proposed)
            await session.commit()
        pending_request = request
    elif pending_request is not None:
        # 恢复重入:复用挂起前创建的请求,保证 interrupt 能取回 resume 值
        request = pending_request
    elif forced and latest is None:
        # 强制演示挂起:仅在该事故无任何历史审批单时建空单,
        # 避免复用已决定的旧请求造成"二次挂起"
        async with SessionFactory() as session:
            request = await request_approval(session, incident_id, [])
            await session.commit()
        pending_request = request

    if pending_request is not None:
        assert request is not None
        return await _suspend_and_resolve(state, incident_id, request)

    # ---- 无待审请求:崩溃恢复补执行 approved 动作,或正常跳过 ----
    async with SessionFactory() as session:
        executed = await execute_approved_actions(session, incident_id)
        await session.commit()

    if latest is None:
        await _audit(incident_id, "approval_gate", {"decision": "skipped"})
        return {"phase": "communicating"}

    effective = latest.get("decision") or _STATUS_DECISION.get(latest["status"], DECISION_REJECT)
    await _audit(
        incident_id,
        "approval_gate",
        {
            "decision": "recovered",
            "request_id": latest["request_id"],
            "effective_decision": effective,
            "executed_count": len(executed),
            "recovered": True,
        },
    )
    return _route_after_gate(state, effective, executed)


async def _suspend_and_resolve(
    state: IncidentState, incident_id: str, request: dict[str, Any]
) -> dict[str, Any]:
    """挂起等审批,取回 resume 值后在同一事务内完成 decide + execute。"""
    payload = {
        "type": "approval_request",
        "incident_id": incident_id,
        "phase": state["phase"],
        "summary": state["summary"],
        "request_id": request["request_id"],
        "requested_by": request["requested_by"],
        "expires_at": request["expires_at"],
        "actions": request["actions"],
    }
    raw = interrupt(payload)
    decision = raw if isinstance(raw, dict) else {"decision": str(raw)}
    chosen = str(decision.get("decision") or "").strip().lower()

    outcome: dict[str, Any] | None = None
    error: str | None = None
    executed: list[dict[str, Any]] = []
    async with SessionFactory() as session:
        try:
            outcome = await decide_approval(
                session,
                request["request_id"],
                decision=chosen,
                approver=str(decision.get("approver") or "unknown"),
                comment=decision.get("comment"),
                edited=decision.get("edited"),
                source="graph",
            )
            # 执行不以 outcome.applied 为门控:即使幂等重入(如 sweeper 已先处理),
            # 也按 DB 当前状态补执行所有 approved 动作,保证"批准必执行"
            executed = await execute_approved_actions(session, incident_id)
            await session.commit()
        except ApprovalError as exc:
            # 非法决策或审批单已不可迁移:fail-closed 按驳回升级,整笔回滚不最终化
            error = str(exc)
            await session.rollback()

    effective = (outcome or {}).get("decision") or chosen
    if error is not None or effective not in {
        DECISION_APPROVE,
        DECISION_EDIT,
        DECISION_REJECT,
        DECISION_TERMINATE,
    }:
        effective = DECISION_REJECT

    await _audit(
        incident_id,
        "approval_gate",
        {
            "decision": decision,
            "request_id": request["request_id"],
            "effective_decision": effective,
            "executed_count": len(executed),
            "error": error,
        },
    )
    return _route_after_gate(state, effective, executed)


def _route_after_gate(
    state: IncidentState, effective: str, executed: list[dict[str, Any]]
) -> dict[str, Any]:
    """审批后的统一路由:驳回/终止转人工,否则继续沟通。"""
    if effective in {DECISION_REJECT, DECISION_TERMINATE}:
        reason = "approval_terminated" if effective == DECISION_TERMINATE else "approval_rejected"
        return {
            "phase": "escalated",
            "pending_approval": None,
            "escalation_reason": reason,
            "summary": f"{state['summary']}审批结果:{effective},转人工。"[:SUMMARY_MAX],
        }

    executed_text = "、".join(str(item["tool"]) for item in executed) or "无需执行"
    return {
        "phase": "communicating",
        "pending_approval": None,
        "summary": f"{state['summary']}审批通过,已执行:{executed_text}。"[:SUMMARY_MAX],
    }


async def comms_node(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    outcome = await draft_comms(state)
    await _audit(
        state["incident_id"],
        "comms",
        {"comms_count": len(outcome["comms"])},
    )
    return {
        "phase": "communicating",
        "comms": [*state.get("comms", []), *outcome["comms"]],
        "summary": outcome["summary"],
    }


async def finalize_node(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    evidence_count = len(state.get("evidence", []))
    proposed_count = len(state.get("proposed_actions", []))
    comms_count = len(state.get("comms", []))
    await _set_incident_status(state["incident_id"], "resolved", resolved=True)
    await _audit(
        state["incident_id"],
        "finalize",
        {
            "phase": "resolved",
            "evidence_count": evidence_count,
            "proposed_count": proposed_count,
            "comms_count": comms_count,
        },
    )
    return {
        "phase": "resolved",
        "summary": (
            f"{state.get('summary', '')}结案:证据链 {evidence_count} 条,"
            f"止损提案 {proposed_count} 条,通告 {comms_count} 条。"
        )[:SUMMARY_MAX],
    }


async def escalate_node(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    reason = state.get("escalation_reason") or "unknown"
    await _set_incident_status(state["incident_id"], "escalated", resolved=False)
    await _audit(state["incident_id"], "escalate", {"reason": reason})
    return {
        "phase": "escalated",
        "summary": f"{state.get('summary', '')}已升级人工:{reason}。"[:SUMMARY_MAX],
    }
