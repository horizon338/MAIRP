"""W2 骨架节点:仅验证编排、checkpoint 与恢复,不含 LLM 逻辑。"""

import asyncio
from typing import Any
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from langgraph.types import interrupt

from src.db.models import AuditLog
from src.db.session import SessionFactory
from src.graph.state import IncidentState

NODE_EVENT = "graph.node.completed"


async def _audit(incident_id: str, node: str, detail: dict[str, Any] | None = None) -> None:
    """每个节点完成即写一条审计;恢复后重复执行会产生重复行,可据此验收。"""
    async with SessionFactory() as session:
        session.add(
            AuditLog(
                actor=f"graph:{node}",
                event_type=NODE_EVENT,
                incident_id=UUID(incident_id),
                detail={"node": node, **(detail or {})},
            )
        )
        await session.commit()


def _delay_sec(config: RunnableConfig) -> float:
    """人为延迟只作用于 investigate,便于在固定位置 kill 进程做恢复演练。"""
    return float(config.get("configurable", {}).get("node_delay_ms", 0)) / 1000


async def triage_stub(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    await _audit(state["incident_id"], "triage", {"phase": "investigating"})
    return {
        "phase": "investigating",
        "rounds": state["rounds"] + 1,
        "summary": "分诊完成(W2 stub):已提取事故基本信息,待调查。",
    }


async def investigate_stub(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    await asyncio.sleep(_delay_sec(config))
    await _audit(state["incident_id"], "investigate", {"phase": "mitigating"})
    return {
        "phase": "mitigating",
        "rounds": state["rounds"] + 1,
        "summary": f"{state['summary']} 调查完成(W2 stub):暂无证据链,待 W3 接入只读工具。",
    }


async def approval_gate(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    """Command(resume) 的注入点;require_approval 关闭时直接放行。"""
    configurable = config.get("configurable", {})
    if configurable.get("require_approval"):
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


async def finalize_stub(state: IncidentState, config: RunnableConfig) -> dict[str, Any]:
    await _audit(state["incident_id"], "finalize", {"phase": "resolved"})
    return {
        "phase": "resolved",
        "rounds": state["rounds"] + 1,
        "summary": f"{state['summary']} 结案(W2 stub)。",
    }
