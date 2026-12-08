"""W5 Mitigator 单测:只提案不执行、落库去重、L2/L3 强制 rollback。"""

from uuid import UUID

from sqlalchemy import func, select

from src.agents.mitigator import _normalize_llm_actions, mitigate_incident
from src.db.models import AuditLog, ToolAction
from src.db.session import SessionFactory
from src.graph.nodes import mitigator_node

TOOL_EVENT = "tool.call.completed"
INCIDENT_ID = "00000000-0000-0000-0000-000000000001"


async def _create_incident(client, created_incidents: list) -> dict:
    resp = await client.post(
        "/api/v1/incidents",
        json={"title": "mitigator-test", "severity": 2},
    )
    assert resp.status_code == 201, resp.text
    incident = resp.json()
    created_incidents.append(incident["id"])
    return incident


def _state(incident_id: str, hypotheses: list, proposed_actions: list | None = None) -> dict:
    return {
        "incident_id": incident_id,
        "phase": "investigating",
        "summary": "事故摘要",
        "facts": [],
        "hypotheses": hypotheses,
        "evidence": [],
        "proposed_actions": proposed_actions or [],
        "comms": [],
        "triage": None,
    }


async def _count_actions(session, incident_id: str) -> int:
    return (
        await session.execute(
            select(func.count())
            .select_from(ToolAction)
            .where(ToolAction.incident_id == UUID(incident_id))
        )
    ).scalar_one()


async def test_proposes_persists_and_marks_proposed(client, created_incidents) -> None:
    incident = await _create_incident(client, created_incidents)
    hyps = [{"text": "数据库连接池耗尽,连接槽被占满", "confidence": 0.85, "evidence_ids": ["e1"]}]
    out = await mitigate_incident(_state(incident["id"], hyps))

    actions = out["proposed_actions"]
    assert len(actions) == 1
    assert actions[0]["tool"] == "scale_db_pool"
    assert actions[0]["status"] == "proposed"
    assert actions[0]["risk_level"] == "L2"
    assert actions[0]["rollback_plan"]  # L2 强制非空
    assert actions[0]["action_id"]

    async with SessionFactory() as session:
        assert await _count_actions(session, incident["id"]) == 1
        row = (
            await session.execute(
                select(ToolAction).where(ToolAction.incident_id == UUID(incident["id"]))
            )
        ).scalar_one()
        assert row.status == "proposed"
        assert row.agent == "agent:mitigator"
        assert row.risk_level == 2  # L2 → 2


async def test_repeated_generation_does_not_duplicate_row(client, created_incidents) -> None:
    incident = await _create_incident(client, created_incidents)
    hyps = [{"text": "入口流量突增导致 CPU 饱和", "confidence": 0.8, "evidence_ids": []}]
    first = await mitigate_incident(_state(incident["id"], hyps))
    action = first["proposed_actions"][0]
    assert first["duplicate_proposal"] is False

    # 第二次:state 已含该提案,应不再追加,tool_actions 不新增行
    second = await mitigate_incident(_state(incident["id"], hyps, proposed_actions=[action]))
    assert second["proposed_actions"] == []
    # 重复提案必须被标记,Supervisor 据此升级人工(否则该规则在图中不可达)
    assert second["duplicate_proposal"] is True
    async with SessionFactory() as session:
        assert await _count_actions(session, incident["id"]) == 1


async def test_mitigator_never_executes_tools(client, created_incidents) -> None:
    """审计中不得出现 tool.call.completed,证明只提案不执行。"""
    incident = await _create_incident(client, created_incidents)
    hyps = [{"text": "数据库连接池耗尽", "confidence": 0.8, "evidence_ids": []}]
    await mitigate_incident(_state(incident["id"], hyps))
    async with SessionFactory() as session:
        tool_calls = (
            await session.execute(
                select(func.count())
                .select_from(AuditLog)
                .where(
                    AuditLog.incident_id == UUID(incident["id"]),
                    AuditLog.event_type == TOOL_EVENT,
                )
            )
        ).scalar_one()
        assert tool_calls == 0
        # 也没有任何执行态的动作行
        executing = (
            await session.execute(
                select(func.count())
                .select_from(ToolAction)
                .where(
                    ToolAction.incident_id == UUID(incident["id"]),
                    ToolAction.status.in_(["approved", "executing", "succeeded", "failed"]),
                )
            )
        ).scalar_one()
        assert executing == 0


def test_normalize_accepts_string_rollback_plan() -> None:
    """模型常把回滚方案写成字符串;必须收敛为 steps 结构而不是整段丢弃。"""
    data = {
        "actions": [
            {
                "tool": "scale_db_pool",
                "args": {"increase": 20},
                "risk_level": "L2",
                "rollback_plan": "把连接池上限改回 100",
            }
        ]
    }
    actions = _normalize_llm_actions(data)
    assert actions[0]["rollback_plan"] == {"steps": ["把连接池上限改回 100"]}


async def test_mitigator_node_writes_duplicate_flag(client, created_incidents) -> None:
    """节点必须把重复提案标记回写 state,否则 Supervisor 的升级规则不可达。"""
    incident = await _create_incident(client, created_incidents)
    existing = {
        "action_id": "mitigator:x",
        "tool": "scale_db_pool",
        "args": {"increase": 20},
        "risk_level": "L2",
        "rollback_plan": {"steps": ["还原"]},
        "status": "proposed",
    }
    state = _state(
        incident["id"],
        [{"text": "数据库连接池耗尽", "confidence": 0.8, "evidence_ids": []}],
        proposed_actions=[existing],
    )
    outcome = await mitigator_node(state, {})
    assert outcome["duplicate_proposal"] is True
    assert outcome["proposed_actions"]  # 已含原提案,不应清空


def test_normalize_enforces_l2_l3_rollback_nonempty() -> None:
    data = {
        "actions": [
            {"tool": "scale_db_pool", "args": {"increase": 1}, "risk_level": "L2"},
            # 目录内的 L3,rollback 空对象 → 补默认
            {
                "tool": "isolate_slow_dependency",
                "args": {},
                "risk_level": "L3",
                "rollback_plan": {},
            },
            # 目录内的 L1,无 rollback → 保持空对象
            {"tool": "gather_more_signals", "args": {}, "risk_level": "L1"},
            # 目录外工具保留给 W8 策略拒绝审计,后续不会进入 tool_actions
            {"tool": "totally_fake_tool", "args": {}, "risk_level": "L2"},
        ]
    }
    actions = _normalize_llm_actions(data)
    assert len(actions) == 4
    by_tool = {a["tool"]: a for a in actions}
    assert by_tool["totally_fake_tool"]["risk_level"] == "L3"
    assert by_tool["scale_db_pool"]["rollback_plan"]  # L2 自动补默认
    assert by_tool["isolate_slow_dependency"]["rollback_plan"]  # L3 空对象被补默认
    # L1 允许空 rollback
    assert by_tool["gather_more_signals"]["rollback_plan"] == {}
