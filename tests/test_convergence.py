"""W5 收敛/升级端到端:正常收敛回写 resolved;触发规则回写 escalated 且不写 resolved_at。"""

from uuid import UUID

from helpers import analyze_and_approve
from sqlalchemy import func, select

from src.db.models import AuditLog, Incident, ToolAction
from src.db.session import SessionFactory
from src.graph.build import build_incident_graph
from src.graph.checkpointer import close_checkpointer, open_checkpointer
from src.graph.runner import advance
from src.graph.state import SUMMARY_MAX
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
        # W7:L2 提案会真实挂起,自动批准仍经过 interrupt,节点序列不变
        res = await advance(build_incident_graph(saver), incident, auto_approve=True)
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
                    ToolAction.status == "succeeded",
                )
            )
        ).scalar_one()
        # W7:审批通过后 mock 执行器把动作推进到 succeeded
        assert proposed >= 1

        # AC1:节点序列必须符合拓扑(启用 EXPECTED_SEQUENCE,不再做死常量)
        nodes = (
            (
                await session.execute(
                    select(AuditLog.detail["node"].astext)
                    .where(
                        AuditLog.incident_id == UUID(str(incident.id)),
                        AuditLog.event_type == "graph.node.completed",
                    )
                    .order_by(AuditLog.id)
                )
            )
            .scalars()
            .all()
        )
        assert list(nodes) == EXPECTED_SEQUENCE
        # 摘要长度上限覆盖所有写入点
        assert len(res.values["summary"]) <= SUMMARY_MAX


async def test_long_title_summary_is_bounded(client, created_incidents) -> None:
    """P1-3:500 字标题时初始摘要也必须 ≤200,不能只在 supervisor 截断。"""
    resp = await client.post(
        "/api/v1/incidents",
        json={"title": "长" * 500, "severity": 2},
    )
    assert resp.status_code == 201, resp.text
    incident_id = resp.json()["id"]
    created_incidents.append(incident_id)
    incident = await _get_incident(incident_id)

    saver = await open_checkpointer()
    try:
        res = await advance(build_incident_graph(saver), incident)
    finally:
        await close_checkpointer(saver)

    assert len(res.values["summary"]) <= SUMMARY_MAX


async def test_state_endpoint_exposes_w5_fields(client, created_incidents) -> None:
    """AC10:/state 必须真的返回提案与通告,而不是被 schema 静默丢弃。"""
    incident = await _create_incident(client, created_incidents)
    run = await analyze_and_approve(client, incident.id)
    assert run["completed"] is True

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


async def test_investigate_node_propagates_exhausted(
    client, created_incidents, monkeypatch
) -> None:
    """AC7:investigate_node 必须透传 investigation_exhausted,否则穷尽路径误升级。

    复现审查探针:Agent 产出 exhausted=True 但被节点丢弃时,合并后谓词为 False,
    真实图会误走 rounds_exceeded 而非 resolved。
    """
    from src.agents.supervisor import _investigation_converged
    from src.graph import nodes as graph_nodes

    incident = await _create_incident(client, created_incidents)

    async def _fake_investigate(state):
        return {
            "facts": [],
            "hypotheses": [{"text": "未证实", "status": "open", "confidence": 0.2}],
            "evidence": [],
            "summary": "调查完成。",
            "investigation_exhausted": True,
        }

    monkeypatch.setattr(graph_nodes, "investigate_incident", _fake_investigate)

    async def _noop_audit(*args, **kwargs):
        return None

    monkeypatch.setattr(graph_nodes, "_audit", _noop_audit)

    state = {
        "incident_id": str(incident.id),
        "phase": "investigating",
        "summary": "测试。",
        "facts": [],
        "hypotheses": [],
        "evidence": [],
    }
    outcome = await graph_nodes.investigate_node(state, {})
    assert outcome["investigation_exhausted"] is True
    # 合并进 state 后,Supervisor 的收敛谓词应判定为已收敛(穷尽路径)
    merged = {**state, **outcome}
    assert _investigation_converged(merged) is True
