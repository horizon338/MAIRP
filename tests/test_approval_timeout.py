"""W7 验收:审批超时自动驳回、通知值班人并转人工。"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from httpx import AsyncClient
from sqlalchemy import select, update

from src.approvals.sweeper import TIMEOUT_APPROVER, sweep_expired_approvals
from src.db.models import Approval, AuditLog, Incident, Notification, ToolAction
from src.db.session import SessionFactory
from src.graph.runtime import get_graph


async def _create(client: AsyncClient, created: list) -> str:
    resp = await client.post("/api/v1/incidents", json={"title": "W7 超时", "severity": 2})
    assert resp.status_code == 201
    incident_id = resp.json()["id"]
    created.append(incident_id)
    return incident_id


async def _expire(incident_id: str) -> None:
    async with SessionFactory() as session:
        await session.execute(
            update(Approval)
            .where(Approval.incident_id == UUID(incident_id), Approval.status == "pending")
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()


async def test_expired_approval_is_rejected_notified_and_escalated(
    client: AsyncClient, created_incidents: list
) -> None:
    incident_id = await _create(client, created_incidents)
    body = (await client.post(f"/api/v1/incidents/{incident_id}/analyze")).json()
    assert body["interrupted"] is True
    action_id = body["pending_request"]["actions"][0]["action_id"]

    await _expire(incident_id)
    results = await sweep_expired_approvals(await get_graph())
    assert len(results) == 1
    assert results[0]["decision"] == "reject"
    assert results[0]["applied"] is True

    state = (await client.get(f"/api/v1/incidents/{incident_id}/state")).json()
    assert state["phase"] == "escalated"
    assert state["escalation_reason"] == "approval_rejected"

    async with SessionFactory() as session:
        approval = (
            await session.execute(select(Approval).where(Approval.action_id == UUID(action_id)))
        ).scalar_one()
        assert approval.status == "rejected"
        assert approval.decided_by == TIMEOUT_APPROVER

        action = await session.get(ToolAction, UUID(action_id))
        assert action is not None and action.status == "rejected"

        notifications = list(
            (
                await session.execute(
                    select(Notification).where(Notification.incident_id == UUID(incident_id))
                )
            )
            .scalars()
            .all()
        )
        assert len(notifications) == 1
        assert notifications[0].recipient == "oncall"
        assert notifications[0].status == "sent"

        incident = await session.get(Incident, UUID(incident_id))
        assert incident is not None and incident.status == "escalated"
        assert incident.resolved_at is None

        events = list(
            (
                await session.execute(
                    select(AuditLog)
                    .where(AuditLog.incident_id == UUID(incident_id))
                    .order_by(AuditLog.id.asc())
                )
            )
            .scalars()
            .all()
        )
        types = [event.event_type for event in events]
        assert "approval.decided" in types
        assert "notification.sent" in types
        decided = next(event for event in events if event.event_type == "approval.decided")
        assert decided.detail["approver"] == TIMEOUT_APPROVER
        assert decided.detail["source"] == "timeout"


async def test_not_expired_approval_is_not_swept(
    client: AsyncClient, created_incidents: list
) -> None:
    incident_id = await _create(client, created_incidents)
    body = (await client.post(f"/api/v1/incidents/{incident_id}/analyze")).json()
    assert body["interrupted"] is True

    results = await sweep_expired_approvals(await get_graph())
    assert results == []

    state = (await client.get(f"/api/v1/incidents/{incident_id}/state")).json()
    assert state["interrupted"] is True
