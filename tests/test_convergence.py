"""W5 收敛/升级端到端:正常收敛回写 resolved;触发规则回写 escalated 且不写 resolved_at。"""

from uuid import UUID

from sqlalchemy import func, select

from src.db.models import Incident, ToolAction
from src.db.session import SessionFactory
from src.graph.build import build_incident_graph
from src.graph.checkpointer import close_checkpointer, open_checkpointer
from src.graph.runner import advance
from src.settings import get_settings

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


async def _create_incident(client, created_incidents: list) -> Incident:
    resp = await client.post(
        "/api/v1/incidents",
        json={"title": "conv-test", "severity": 2},
    )
    assert resp.status_code == 201, resp.text
    incident_id = resp.json()["id"]
    created_incidents.append(incident_id)
    return await _get_incident(incident_id)


async def _get_incident(incident_id: str) -> Incident:
    async with SessionFactory() as session:
        return await session.get(Incident, UUID(incident_id))


async def test_normal_run_converges_and_writes_resolved(client, created_incidents) -> None:
    incident = await _create_incident(client, created_incidents)
    saver = await open_checkpointer()
    try:
        res = await advance(build_incident_graph(saver), incident)
    finally:
        await close_checkpointer(saver)

    assert res.values["phase"] == "resolved"
    assert res.values["escalation_reason"] is None
    assert res.values["proposed_actions"]
    assert res.values["comms"]

    row = await _get_incident(str(incident.id))
    assert row.status == "resolved"
    assert row.resolved_at is not None

    async with SessionFactory() as session:
        proposed = (
            await session.execute(
                select(func.count())
                .select_from(ToolAction)
                .where(
                    ToolAction.incident_id == UUID(str(incident.id)),
                    ToolAction.status == "proposed",
                )
            )
        ).scalar_one()
        assert proposed >= 1


async def test_state_endpoint_exposes_w5_fields(client, created_incidents) -> None:
    """AC10:/state 必须真的返回提案与通告,而不是被 schema 静默丢弃。"""
    incident = await _create_incident(client, created_incidents)
    run = await client.post(f"/api/v1/incidents/{incident.id}/analyze")
    assert run.status_code == 200

    state = (await client.get(f"/api/v1/incidents/{incident.id}/state")).json()
    assert state["rounds"] == 4
    assert state["proposed_actions"]
    assert state["proposed_actions"][0]["status"] == "proposed"
    assert state["comms"]
    assert state["comms"][0]["channel"] == "mock"
    assert state["comms"][0]["status"] == "draft"
    assert state["escalation_reason"] is None


async def test_forced_rounds_limit_escalates_without_resolved_at(
    client, created_incidents, monkeypatch
) -> None:
    incident = await _create_incident(client, created_incidents)
    # 把轮次上限压到 2:supervisor 第 2 轮即触发 rounds_exceeded
    monkeypatch.setattr(get_settings(), "eval_max_rounds", 2)

    saver = await open_checkpointer()
    try:
        res = await advance(build_incident_graph(saver), incident)
    finally:
        await close_checkpointer(saver)

    assert res.values["phase"] == "escalated"
    assert res.values["escalation_reason"] == "rounds_exceeded"

    row = await _get_incident(str(incident.id))
    assert row.status == "escalated"
    # 升级不结案:resolved_at 保持空
    assert row.resolved_at is None
