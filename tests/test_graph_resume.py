"""W2 验收:checkpoint 持久化、kill 后续跑、Command(resume) 注入。"""

import asyncio
from uuid import UUID

import pytest
from helpers import analyze_and_approve
from httpx import AsyncClient
from sqlalchemy import select

from src.db.models import AuditLog, Incident
from src.db.session import SessionFactory
from src.graph.build import build_incident_graph
from src.graph.checkpointer import _connect_kwargs, close_checkpointer, open_checkpointer
from src.graph.runner import advance, submit_resume, thread_config

# W5 拓扑:Supervisor 循环正常收敛路径的完整节点执行序列
EXPECTED_SEQUENCE = [
    "triage",
    "supervisor",
    "investigate",
    "supervisor",
    "mitigator",
    "approval_gate",
    "supervisor",
    "comms",
    "supervisor",
    "finalize",
]


async def _node_events(incident_id: str) -> list[dict]:
    async with SessionFactory() as session:
        details = (
            await session.execute(
                select(AuditLog.detail)
                .where(
                    AuditLog.incident_id == UUID(incident_id),
                    AuditLog.event_type == "graph.node.completed",
                )
                .order_by(AuditLog.id)
            )
        ).scalars()
        return list(details)


async def _create_incident(client: AsyncClient, created: list, title: str = "W2 编排用例") -> str:
    resp = await client.post("/api/v1/incidents", json={"title": title, "severity": 2})
    assert resp.status_code == 201
    incident_id = resp.json()["id"]
    created.append(incident_id)
    return incident_id


async def _load(incident_id: str) -> Incident:
    async with SessionFactory() as session:
        incident = await session.get(Incident, UUID(incident_id))
    assert incident is not None
    return incident


async def test_analyze_runs_all_nodes_once(client: AsyncClient, created_incidents: list) -> None:
    incident_id = await _create_incident(client, created_incidents)

    body = await analyze_and_approve(client, incident_id)
    assert body["completed"] is True
    assert body["phase"] == "resolved"
    assert body["rounds"] == 4
    assert body["next"] == []

    events = [row["node"] for row in await _node_events(incident_id)]
    assert events == EXPECTED_SEQUENCE

    # 幂等:已完成的事故再次 analyze 不重复执行节点
    again = await analyze_and_approve(client, incident_id)
    assert again["completed"] is True
    assert [row["node"] for row in await _node_events(incident_id)] == events


async def test_interrupt_then_resume_via_api(client: AsyncClient, created_incidents: list) -> None:
    incident_id = await _create_incident(client, created_incidents, "W2 审批闸门")

    run = await client.post(
        f"/api/v1/incidents/{incident_id}/analyze", params={"require_approval": True}
    )
    assert run.status_code == 200
    body = run.json()
    assert body["interrupted"] is True
    assert body["completed"] is False
    assert body["next"] == ["approval_gate"]
    assert body["pending_request"]["type"] == "approval_request"

    state = await client.get(f"/api/v1/incidents/{incident_id}/state")
    assert state.json()["interrupted"] is True

    resumed = await client.post(
        f"/api/v1/incidents/{incident_id}/resume",
        json={"decision": "approve", "approver": "tester"},
    )
    assert resumed.status_code == 200
    resumed_body = resumed.json()
    assert resumed_body["completed"] is True
    assert resumed_body["phase"] == "resolved"

    details = await _node_events(incident_id)
    nodes = [row["node"] for row in details]
    assert nodes == EXPECTED_SEQUENCE
    gate = next(row for row in details if row["node"] == "approval_gate")
    assert gate["decision"]["decision"] == "approve"
    assert gate["decision"]["approver"] == "tester"


async def test_resume_without_interrupt_returns_conflict(
    client: AsyncClient, created_incidents: list
) -> None:
    incident_id = await _create_incident(client, created_incidents, "W2 无中断")

    # 未启动时没有 checkpoint,不能 resume
    resp = await client.post(
        f"/api/v1/incidents/{incident_id}/resume", json={"decision": "approve"}
    )
    assert resp.status_code == 409

    # W7:L2 提案会挂起,首次 resume 成功
    await client.post(f"/api/v1/incidents/{incident_id}/analyze")
    resumed = await client.post(
        f"/api/v1/incidents/{incident_id}/resume", json={"decision": "approve"}
    )
    assert resumed.status_code == 200

    # 已完成后再 resume 没有待注入中断,返回 409
    again = await client.post(
        f"/api/v1/incidents/{incident_id}/resume", json={"decision": "approve"}
    )
    assert again.status_code == 409


async def test_resume_with_new_checkpointer_does_not_redo_nodes(
    client: AsyncClient, created_incidents: list
) -> None:
    """模拟进程重启:新连接池按同一 thread_id 恢复,已完成节点不再执行。"""
    incident_id = await _create_incident(client, created_incidents, "W2 重启恢复")
    incident = await _load(incident_id)

    saver = await open_checkpointer()
    try:
        snapshot = await advance(build_incident_graph(saver), incident, require_approval=True)
        assert snapshot.interrupts
    finally:
        await close_checkpointer(saver)

    before = [row["node"] for row in await _node_events(incident_id)]
    # 中断停在 approval_gate 之前:triage→supervisor→investigate→supervisor→mitigator
    assert before == ["triage", "supervisor", "investigate", "supervisor", "mitigator"]

    saver = await open_checkpointer()
    try:
        snapshot = await submit_resume(
            build_incident_graph(saver), incident_id, {"decision": "approve", "approver": "restart"}
        )
        assert not snapshot.next
        assert snapshot.values["phase"] == "resolved"
    finally:
        await close_checkpointer(saver)

    after = [row["node"] for row in await _node_events(incident_id)]
    assert after.count("triage") == 1
    assert after.count("investigate") == 1
    assert after.count("approval_gate") == 1
    assert after.count("finalize") == 1


async def test_cancelled_run_resumes_from_checkpoint(
    client: AsyncClient, created_incidents: list
) -> None:
    """模拟节点执行中被 kill:取消任务后由新连接池续跑,不重做已完成节点。"""
    incident_id = await _create_incident(client, created_incidents, "W2 kill 续跑")
    incident = await _load(incident_id)

    saver = await open_checkpointer()
    graph = build_incident_graph(saver)
    task = asyncio.create_task(advance(graph, incident, node_delay_ms=3000))
    await asyncio.sleep(0.8)  # triage 已完成,investigate 正在执行
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    snapshot = await graph.aget_state(thread_config(incident_id))
    assert list(snapshot.next) == ["investigate"]
    # triage 与首个 supervisor 已完成,investigate 执行中被 kill
    assert [row["node"] for row in await _node_events(incident_id)] == [
        "triage",
        "supervisor",
    ]
    await close_checkpointer(saver)

    saver = await open_checkpointer()
    try:
        resumed = await advance(build_incident_graph(saver), incident, auto_approve=True)
        assert not resumed.next
        assert resumed.values["phase"] == "resolved"
    finally:
        await close_checkpointer(saver)

    events = [row["node"] for row in await _node_events(incident_id)]
    assert events == EXPECTED_SEQUENCE


async def test_concurrent_analyze_executes_nodes_once(
    client: AsyncClient, created_incidents: list
) -> None:
    """同一事故并发 analyze:进程内按 thread 串行,节点只执行一次。"""
    incident_id = await _create_incident(client, created_incidents, "W2 并发")

    responses = await asyncio.gather(
        client.post(f"/api/v1/incidents/{incident_id}/analyze"),
        client.post(f"/api/v1/incidents/{incident_id}/analyze"),
    )
    assert [resp.status_code for resp in responses] == [200, 200]
    # W7:两次 analyze 都停在审批闸门,节点只执行一次
    assert all(resp.json()["interrupted"] for resp in responses)

    resumed = await client.post(
        f"/api/v1/incidents/{incident_id}/resume",
        json={"decision": "approve", "approver": "tester"},
    )
    assert resumed.json()["completed"] is True

    events = [row["node"] for row in await _node_events(incident_id)]
    assert events == EXPECTED_SEQUENCE


async def test_crashed_run_keeps_approval_requirement(
    client: AsyncClient, created_incidents: list
) -> None:
    """审批要求随状态持久化:重启续跑时无需再传 require_approval 也会进入闸门。"""
    incident_id = await _create_incident(client, created_incidents, "W2 重启保留审批")
    incident = await _load(incident_id)

    saver = await open_checkpointer()
    graph = build_incident_graph(saver)
    task = asyncio.create_task(advance(graph, incident, require_approval=True, node_delay_ms=3000))
    await asyncio.sleep(0.8)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    snapshot = await graph.aget_state(thread_config(incident_id))
    assert list(snapshot.next) == ["investigate"]
    await close_checkpointer(saver)

    saver = await open_checkpointer()
    graph = build_incident_graph(saver)
    try:
        resumed = await advance(graph, incident)
        assert resumed.interrupts
        assert list(resumed.next) == ["approval_gate"]

        final = await submit_resume(
            graph,
            incident_id,
            {"decision": "approve", "approver": "restart"},
        )
        assert not final.next
    finally:
        await close_checkpointer(saver)

    nodes = [row["node"] for row in await _node_events(incident_id)]
    assert nodes == EXPECTED_SEQUENCE


def test_invalid_checkpoint_schema_rejected() -> None:
    with pytest.raises(ValueError):
        _connect_kwargs("public; DROP SCHEMA public CASCADE")
