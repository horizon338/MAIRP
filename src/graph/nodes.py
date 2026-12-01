"""编排节点:W3 起 Triage / Investigator 走真实只读工具与证据库。"""

import asyncio
from typing import Any
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from langgraph.types import interrupt

from src.agents.investigator import investigate_incident
from src.agents.triage import triage_incident
from src.db.audit import write_audit
from src.db.session import SessionFactory
from src.graph.state import IncidentState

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
        "rounds": state.get("rounds", 0) + 1,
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
        "rounds": state.get("rounds", 0) + 1,
        "facts": [*state.get("facts", []), *outcome["facts"]],
        "hypotheses": [*state.get("hypotheses", []), *outcome["hypotheses"]],
        "evidence": [*state.get("evidence", []), *outcome["evidence"]],
        "summary": outcome["summary"],
    }


async def approval_gate(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    """Command(resume) 的注入点;审批要求来自状态,重启续跑不会丢失。"""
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
            "summary": f"{state['summary']} 人工决策:{decision}",
        }

    await _audit(state["incident_id"], "approval_gate", {"decision": "skipped"})
    return {"phase": "communicating"}


async def finalize_node(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    evidence_count = len(state.get("evidence", []))
    await _audit(
        state["incident_id"],
        "finalize",
        {"phase": "resolved", "evidence_count": evidence_count},
    )
    return {
        "phase": "resolved",
        "rounds": state.get("rounds", 0) + 1,
        "summary": f"{state.get('summary', '')}结案:证据链共 {evidence_count} 条。",
    }
