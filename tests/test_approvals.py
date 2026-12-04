"""W7 验收:审批挂起、三路决策、mock 执行与四段审计链。"""

from uuid import UUID

from httpx import AsyncClient
from sqlalchemy import select

from src.approvals.service import decide_approval
from src.db.models import Approval, AuditLog, Incident, ToolAction
from src.db.session import SessionFactory
from src.graph.runner import submit_resume
from src.graph.runtime import get_graph


async def _create(client: AsyncClient, created: list, title: str = "W7 审批用例") -> str:
    resp = await client.post("/api/v1/incidents", json={"title": title, "severity": 2})
    assert resp.status_code == 201, resp.text
    incident_id = resp.json()["id"]
    created.append(incident_id)
    return incident_id


async def _analyze(client: AsyncClient, incident_id: str) -> dict:
    resp = await client.post(f"/api/v1/incidents/{incident_id}/analyze")
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _events(incident_id: str, event_type: str | None = None) -> list[AuditLog]:
    async with SessionFactory() as session:
        stmt = select(AuditLog).where(AuditLog.incident_id == UUID(incident_id))
        if event_type:
            stmt = stmt.where(AuditLog.event_type == event_type)
        rows = await session.execute(stmt.order_by(AuditLog.id.asc()))
    return list(rows.scalars().all())


async def _action(incident_id: str, action_id: str) -> ToolAction:
    async with SessionFactory() as session:
        row = await session.get(ToolAction, UUID(action_id))
    assert row is not None and str(row.incident_id) == incident_id
    return row


async def _incident(incident_id: str) -> Incident:
    async with SessionFactory() as session:
        row = await session.get(Incident, UUID(incident_id))
    assert row is not None
    return row


async def test_l2_proposal_suspends_and_approve_executes(
    client: AsyncClient, created_incidents: list
) -> None:
    incident_id = await _create(client, created_incidents)
    body = await _analyze(client, incident_id)

    assert body["interrupted"] is True
    assert body["completed"] is False
    assert body["next"] == ["approval_gate"]
    pending = body["pending_request"]
    assert pending["type"] == "approval_request"
    assert pending["request_id"]
    assert pending["actions"]
    assert all(int(action["risk_level"]) >= 2 for action in pending["actions"])

    approvals = (await client.get(f"/api/v1/incidents/{incident_id}/approvals")).json()
    assert approvals and approvals[0]["status"] == "pending"

    action_id = pending["actions"][0]["action_id"]
    decided = await client.post(
        f"/api/v1/incidents/{incident_id}/approvals/{action_id}",
        json={"decision": "approve", "approver": "alice"},
    )
    assert decided.status_code == 200, decided.text
    final = decided.json()
    assert final["completed"] is True
    assert final["phase"] == "resolved"

    action = await _action(incident_id, action_id)
    assert action.status == "succeeded"
    assert action.executed_by == "executor:mock"

    # 四段审计链:提案 → 审批请求 → 审批决定 → 执行 → 结果
    types = [event.event_type for event in await _events(incident_id)]
    order = [
        "action.proposed",
        "approval.requested",
        "approval.decided",
        "action.executed",
        "action.result",
    ]
    positions = [types.index(name) for name in order]
    assert positions == sorted(positions)

    proposed = await _events(incident_id, "action.proposed")
    assert proposed[0].detail["prompt_version"] == "mitigator-v4"
    assert proposed[0].detail["agent"] == "agent:mitigator"
    decided_event = (await _events(incident_id, "approval.decided"))[0]
    assert decided_event.detail["approver"] == "alice"
    assert decided_event.detail["decision"] == "approve"


async def test_edit_decision_persists_args_before_execution(
    client: AsyncClient, created_incidents: list
) -> None:
    incident_id = await _create(client, created_incidents, "W7 编辑审批")
    body = await _analyze(client, incident_id)
    action = body["pending_request"]["actions"][0]
    edited_args = {"increase": 99}

    decided = await client.post(
        f"/api/v1/incidents/{incident_id}/approvals/{action['action_id']}",
        json={
            "decision": "edit",
            "approver": "bob",
            "comment": "降低扩容幅度",
            "edited": {"args": edited_args},
        },
    )
    assert decided.status_code == 200, decided.text
    assert decided.json()["completed"] is True

    row = await _action(incident_id, action["action_id"])
    assert row.status == "succeeded"
    assert row.args == edited_args

    decided_event = (await _events(incident_id, "approval.decided"))[0]
    assert decided_event.detail["decision"] == "edit"
    assert decided_event.detail["edited"] == {"args": edited_args}

    async with SessionFactory() as session:
        approval = (
            await session.execute(
                select(Approval).where(Approval.action_id == UUID(action["action_id"]))
            )
        ).scalar_one()
        assert approval.status == "approved"
        assert approval.edited_payload == {"args": edited_args}


async def test_reject_escalates_without_execution(
    client: AsyncClient, created_incidents: list
) -> None:
    incident_id = await _create(client, created_incidents, "W7 驳回")
    body = await _analyze(client, incident_id)
    action_id = body["pending_request"]["actions"][0]["action_id"]

    decided = await client.post(
        f"/api/v1/incidents/{incident_id}/approvals/{action_id}",
        json={"decision": "reject", "approver": "carol", "comment": "风险过高"},
    )
    assert decided.status_code == 200, decided.text
    final = decided.json()
    assert final["phase"] == "escalated"
    assert final["escalation_reason"] == "approval_rejected"

    row = await _action(incident_id, action_id)
    assert row.status == "rejected"
    assert not await _events(incident_id, "action.executed")

    incident = await _incident(incident_id)
    assert incident.status == "escalated"
    assert incident.resolved_at is None


async def test_terminate_escalates_and_rejects_action(
    client: AsyncClient, created_incidents: list
) -> None:
    incident_id = await _create(client, created_incidents, "W7 终止")
    body = await _analyze(client, incident_id)
    action_id = body["pending_request"]["actions"][0]["action_id"]

    terminated = await client.post(f"/api/v1/incidents/{incident_id}/terminate")
    assert terminated.status_code == 200, terminated.text
    final = terminated.json()
    assert final["phase"] == "escalated"
    assert final["escalation_reason"] == "approval_terminated"

    assert (await _action(incident_id, action_id)).status == "rejected"
    assert not await _events(incident_id, "action.executed")


async def test_pause_only_at_approval_safe_point(
    client: AsyncClient, created_incidents: list
) -> None:
    incident_id = await _create(client, created_incidents, "W7 暂停")

    early = await client.post(f"/api/v1/incidents/{incident_id}/pause")
    assert early.status_code == 409

    await _analyze(client, incident_id)
    paused = await client.post(f"/api/v1/incidents/{incident_id}/pause")
    assert paused.status_code == 200
    assert paused.json()["interrupted"] is True

    # 已挂起时重复 pause 幂等
    again = await client.post(f"/api/v1/incidents/{incident_id}/pause")
    assert again.status_code == 200
    assert again.json()["interrupted"] is True


async def test_decision_validation(client: AsyncClient, created_incidents: list) -> None:
    incident_id = await _create(client, created_incidents, "W7 参数校验")
    await _analyze(client, incident_id)

    invalid = await client.post(
        f"/api/v1/incidents/{incident_id}/resume", json={"decision": "unknown"}
    )
    assert invalid.status_code == 422

    missing_edit = await client.post(
        f"/api/v1/incidents/{incident_id}/resume", json={"decision": "edit"}
    )
    assert missing_edit.status_code == 422


async def test_approve_crash_then_recover_executes_action(
    client: AsyncClient, created_incidents: list
) -> None:
    """崩溃恢复回归:P1-2。approve 的 decide 已提交但 execute 未提交时进程被杀,
    恢复后 resume 必须补执行 approved 动作,且不重复执行、不虚假重挂。"""
    incident_id = await _create(client, created_incidents, "W7 崩溃恢复")
    body = await _analyze(client, incident_id)
    pending = body["pending_request"]
    request_id = pending["request_id"]
    action_id = pending["actions"][0]["action_id"]

    # 模拟崩溃窗口:只提交 decide(approve),不执行 execute
    async with SessionFactory() as session:
        await decide_approval(
            session, request_id, decision="approve", approver="probe:crash", source="test"
        )
        await session.commit()

    crashed = await _action(incident_id, action_id)
    assert crashed.status == "approved"
    assert not await _events(incident_id, "action.executed")

    # 恢复:再次 resume(进程重启后人工/系统触发)
    graph = await get_graph()
    snap = await submit_resume(
        graph, incident_id, {"decision": "approve", "approver": "probe:recover"}
    )
    assert not snap.interrupts, "恢复后不应再次挂起"

    recovered = await _action(incident_id, action_id)
    assert recovered.status == "succeeded"
    assert recovered.executed_by == "executor:mock"

    executed_events = await _events(incident_id, "action.executed")
    assert len(executed_events) == 1, "恢复补执行必须幂等,恰好一条执行审计"
    assert await _events(incident_id, "action.result")

    incident = await _incident(incident_id)
    assert incident.status == "resolved"

    # 审计链仍可按序还原(崩溃未打断四段链)
    types = [event.event_type for event in await _events(incident_id)]
    for name in ("action.proposed", "approval.requested", "approval.decided", "action.executed"):
        assert name in types
