"""按 thread_id(事故 id)启动 / 续跑 / 注入审批结果。"""

from typing import Any
from uuid import UUID

from langgraph.types import Command, StateSnapshot

from src.db.models import Incident
from src.graph.state import IncidentState


class GraphNotStarted(Exception):
    """该事故尚无 checkpoint,不能 resume。"""


class NoPendingInterrupt(Exception):
    """当前没有等待注入的中断。"""


def thread_config(
    incident_id: UUID | str,
    *,
    require_approval: bool = False,
    node_delay_ms: int = 0,
) -> dict[str, Any]:
    """thread_id 与事故一一对应;其余配置在 resume 时必须保持一致。"""
    return {
        "configurable": {
            "thread_id": str(incident_id),
            "require_approval": require_approval,
            "node_delay_ms": node_delay_ms,
        }
    }


def initial_state(incident: Incident) -> IncidentState:
    return {
        "incident_id": str(incident.id),
        "severity": incident.severity,
        "phase": "triaging",
        "facts": [],
        "hypotheses": [],
        "proposed_actions": [],
        "pending_approval": None,
        "comms": [],
        "summary": f"事故《{incident.title}》。",
        "rounds": 0,
    }


async def advance(
    graph,
    incident: Incident,
    *,
    require_approval: bool = False,
    node_delay_ms: int = 0,
) -> StateSnapshot:
    """启动或续跑;已完成/等待审批时直接返回当前快照,不重复执行节点。"""
    config = thread_config(
        incident.id, require_approval=require_approval, node_delay_ms=node_delay_ms
    )
    snapshot = await graph.aget_state(config)

    if snapshot.values:
        if snapshot.interrupts or not snapshot.next:
            return snapshot
        # 进程被杀后恢复:输入为 None,从最近 checkpoint 继续
        await graph.ainvoke(None, config=config)
    else:
        await graph.ainvoke(initial_state(incident), config=config)

    return await graph.aget_state(config)


async def submit_resume(
    graph,
    incident_id: UUID | str,
    decision: dict[str, Any],
    *,
    node_delay_ms: int = 0,
) -> StateSnapshot:
    """Command(resume) 注入通道:审批结果从任意入口(API/Slack)回到图。"""
    config = thread_config(incident_id, require_approval=True, node_delay_ms=node_delay_ms)
    snapshot = await graph.aget_state(config)
    if not snapshot.values:
        raise GraphNotStarted(str(incident_id))
    if not snapshot.interrupts:
        raise NoPendingInterrupt(str(incident_id))

    await graph.ainvoke(Command(resume=decision), config=config)
    return await graph.aget_state(config)


def state_summary(incident_id: UUID | str, snapshot: StateSnapshot) -> dict[str, Any]:
    values = snapshot.values or {}
    pending = snapshot.interrupts[0].value if snapshot.interrupts else None
    return {
        "incident_id": str(incident_id),
        "phase": values.get("phase", "new"),
        "rounds": values.get("rounds", 0),
        "summary": values.get("summary", ""),
        "next": list(snapshot.next),
        "interrupted": bool(snapshot.interrupts),
        "completed": bool(values) and not snapshot.next,
        "pending_request": pending,
    }
