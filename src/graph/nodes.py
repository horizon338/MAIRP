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


async def approval_gate(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    """Command(resume) 的注入点;审批要求来自状态,重启续跑不会丢失。

    W5:Mitigator 不置 pending_approval,正常路径直通;require_approval 初始化
    时仍会在此中断,保留 W7 审批钩子与中断续跑契约。
    """
    if state.get("pending_approval"):
        decision = interrupt(
            {
                "type": "approval_request",
                "incident_id": state["incident_id"],
                "phase": state["phase"],
                "summary": state["summary"],
            }
        )
        await _audit(state["incident_id"], "approval_gate", {"decision": decision})
        return {
            "phase": "communicating",
            "pending_approval": None,
            "summary": f"{state['summary']} 人工决策:{decision}"[:SUMMARY_MAX],
        }

    await _audit(state["incident_id"], "approval_gate", {"decision": "skipped"})
    return {"phase": "communicating"}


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
