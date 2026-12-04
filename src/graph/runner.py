"""按 thread_id(事故 id)启动 / 续跑 / 注入审批结果。

并发约束:同一 thread 的启动/续跑在本进程内串行,避免两个请求同时推进同一张图。
跨进程(如服务与 CLI 同时操作)仍需上层去重,W10 引入动作幂等键后会补齐。
"""

import asyncio
from typing import Any
from uuid import UUID

from langgraph.types import Command, StateSnapshot

from src.db.models import Incident
from src.graph.state import SUMMARY_MAX, IncidentState
from src.tools.mock_mcp.fixtures import DEFAULT_SCENARIO

_thread_locks: dict[str, asyncio.Lock] = {}


class GraphNotStarted(Exception):
    """该事故尚无 checkpoint,不能 resume。"""


class NoPendingInterrupt(Exception):
    """当前没有等待注入的中断。"""


def _thread_lock(incident_id: UUID | str) -> asyncio.Lock:
    key = str(incident_id)
    lock = _thread_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _thread_locks[key] = lock
    return lock


def clear_thread_locks() -> None:
    """关闭运行时后重置;锁绑定事件循环,不能跨进程生命周期复用。"""
    _thread_locks.clear()


def thread_config(incident_id: UUID | str, *, node_delay_ms: int = 0) -> dict[str, Any]:
    """thread_id 与事故一一对应;仅放演示用延迟,控制流不依赖 config。"""
    return {
        "configurable": {
            "thread_id": str(incident_id),
            "node_delay_ms": node_delay_ms,
        }
    }


def initial_state(incident: Incident, *, require_approval: bool = False) -> IncidentState:
    payload = incident.payload or {}
    raw_scenario = payload.get("scenario")
    scenario = raw_scenario if isinstance(raw_scenario, str) and raw_scenario else DEFAULT_SCENARIO
    raw_services = payload.get("services")
    services = (
        [item for item in raw_services if isinstance(item, str)]
        if isinstance(raw_services, list)
        else []
    )
    return {
        "incident_id": str(incident.id),
        "severity": incident.severity,
        "phase": "triaging",
        "facts": [],
        "hypotheses": [],
        "proposed_actions": [],
        # 审批要求随状态一起 checkpoint:进程重启后仍会进入闸门
        "pending_approval": {"required": True} if require_approval else None,
        "comms": [],
        "summary": f"事故《{incident.title}》。"[:SUMMARY_MAX],
        "rounds": 0,
        "scenario": scenario,
        "services": list(services),
        "triage": None,
        "evidence": [],
        "escalation_reason": None,
        "supervisor_next": None,
        "duplicate_proposal": False,
        "investigation_exhausted": False,
    }


AUTO_APPROVER = "eval:auto-approver"
AUTO_APPROVE_COMMENT = "回放/测试自动批准(仍经过 interrupt 挂起)"


async def _auto_resume(graph, config: dict[str, Any], snapshot: StateSnapshot) -> StateSnapshot:
    """仅回放/测试使用:逐次挂起后自动批准,挂起事实仍留在审计里。"""
    for _ in range(10):
        if not snapshot.interrupts:
            return snapshot
        await graph.ainvoke(
            Command(
                resume={
                    "decision": "approve",
                    "approver": AUTO_APPROVER,
                    "comment": AUTO_APPROVE_COMMENT,
                }
            ),
            config=config,
        )
        snapshot = await graph.aget_state(config)
    return snapshot


async def advance(
    graph,
    incident: Incident,
    *,
    require_approval: bool = False,
    node_delay_ms: int = 0,
    auto_approve: bool = False,
) -> StateSnapshot:
    """启动或续跑;已完成/等待审批时直接返回当前快照,不重复执行节点。

    `auto_approve` 仅供回放与测试:审批挂起仍然发生,只是随后自动批准。
    """
    async with _thread_lock(incident.id):
        config = thread_config(incident.id, node_delay_ms=node_delay_ms)
        snapshot = await graph.aget_state(config)

        if snapshot.values:
            if snapshot.interrupts or not snapshot.next:
                return await _auto_resume(graph, config, snapshot) if auto_approve else snapshot
            # 进程被杀后恢复:输入为 None,从最近 checkpoint 继续
            await graph.ainvoke(None, config=config)
        else:
            await graph.ainvoke(
                initial_state(incident, require_approval=require_approval), config=config
            )

        snapshot = await graph.aget_state(config)
        return await _auto_resume(graph, config, snapshot) if auto_approve else snapshot


async def submit_resume(
    graph,
    incident_id: UUID | str,
    decision: dict[str, Any],
    *,
    node_delay_ms: int = 0,
) -> StateSnapshot:
    """Command(resume) 注入通道:审批结果从任意入口(API/Slack)回到图。"""
    async with _thread_lock(incident_id):
        config = thread_config(incident_id, node_delay_ms=node_delay_ms)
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
        "triage": values.get("triage"),
        "facts": values.get("facts", []),
        "hypotheses": values.get("hypotheses", []),
        "evidence": values.get("evidence", []),
        "proposed_actions": values.get("proposed_actions", []),
        "comms": values.get("comms", []),
        "escalation_reason": values.get("escalation_reason"),
    }
