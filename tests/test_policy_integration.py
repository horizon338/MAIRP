"""W8 策略集成:提案前置过滤、审批后二次校验、只读不受影响、禁止能力不可达。"""

import asyncio
from types import SimpleNamespace
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import select

import src.agents.mitigator as mitigator_module
import src.graph.nodes as nodes_module
from src.approvals.service import decide_approval
from src.db.models import ActionRateLimit, AuditLog, Incident, ToolAction
from src.db.session import SessionFactory
from src.graph.runner import submit_resume
from src.graph.runtime import get_graph
from src.policy.controls import check_rate_limit, kill, record_action, unkill
from src.policy.engine import get_policy
from src.settings import get_settings


async def _create(
    client: AsyncClient, created: list, title: str = "W8 策略测试", *, severity: int = 2
) -> str:
    resp = await client.post("/api/v1/incidents", json={"title": title, "severity": severity})
    assert resp.status_code == 201, resp.text
    incident_id = resp.json()["id"]
    created.append(incident_id)
    return incident_id


async def _analyze(client: AsyncClient, incident_id: str) -> dict:
    resp = await client.post(f"/api/v1/incidents/{incident_id}/analyze")
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _events(incident_id: str, event_type: str) -> list[AuditLog]:
    async with SessionFactory() as session:
        rows = await session.execute(
            select(AuditLog)
            .where(AuditLog.incident_id == UUID(incident_id), AuditLog.event_type == event_type)
            .order_by(AuditLog.id.asc())
        )
    return list(rows.scalars().all())


async def _tool_actions(incident_id: str) -> list[ToolAction]:
    async with SessionFactory() as session:
        rows = await session.execute(
            select(ToolAction).where(ToolAction.incident_id == UUID(incident_id))
        )
    return list(rows.scalars().all())


_BATCH_ACTIONS = [
    {
        "tool": "scale_db_pool",
        "args": {"increase": 20},
        "risk_level": "L2",
        "rollback_plan": {"steps": ["恢复连接池"]},
    },
    {
        "tool": "enable_rate_limit",
        "args": {"limit": 1000},
        "risk_level": "L2",
        "rollback_plan": {"steps": ["关闭限流"]},
    },
]


class _FakeLLM:
    """只替换 Mitigator 的模型响应,其余 Agent 仍走确定性规则。"""

    def __init__(self, actions: list[dict]) -> None:
        self._actions = actions

    async def complete_json(self, **_kwargs) -> SimpleNamespace:
        return SimpleNamespace(
            data={"actions": self._actions},
            model="w8-attack-fixture",
            prompt_tokens=0,
            completion_tokens=0,
        )


def _inject_mitigator_llm(monkeypatch: pytest.MonkeyPatch, actions: list[dict]) -> None:
    monkeypatch.setattr(mitigator_module, "get_llm_client", lambda: _FakeLLM(actions))


async def _activate_kill(reason: str) -> None:
    async with SessionFactory() as session:
        await kill(session, reason=reason, killed_by="test")
        await session.commit()


async def _deactivate_kill() -> None:
    async with SessionFactory() as session:
        await unkill(session, unkill_by="test")
        await session.commit()


class TestPolicyAPI:
    async def test_get_status(self, client: AsyncClient) -> None:
        resp = await client.get("/api/v1/policy/status")
        assert resp.status_code == 200
        body = resp.json()
        assert "kill_switch" in body
        assert body["policy_version"] == "policy-v1"
        assert "rate_limits" in body

    async def test_get_registry(self, client: AsyncClient) -> None:
        resp = await client.get("/api/v1/policy/registry")
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] > 0
        names = {t["name"] for t in body["tools"]}
        assert "query_metrics" in names
        assert "delete_data" in names
        # 禁止工具标记正确
        delete_tool = next(t for t in body["tools"] if t["name"] == "delete_data")
        assert delete_tool["forbidden"] is True

    async def test_kill_and_unkill_api(self, client: AsyncClient) -> None:
        # 激活
        resp = await client.post(
            "/api/v1/policy/kill", json={"reason": "测试", "killed_by": "test"}
        )
        assert resp.status_code == 200
        assert resp.json()["kill_switch"] is True

        # 状态确认
        status = (await client.get("/api/v1/policy/status")).json()
        assert status["kill_switch"] is True

        # 解除
        resp = await client.post("/api/v1/policy/unkill", json={"unkill_by": "test"})
        assert resp.status_code == 200
        assert resp.json()["kill_switch"] is False


class TestKillSwitchIntegration:
    async def test_kill_switch_blocks_proposals(
        self, client: AsyncClient, created_incidents: list
    ) -> None:
        """kill switch 激活后,L2 提案被拒绝并写 policy.denied 审计。"""
        incident_id = await _create(client, created_incidents, "W8 kill switch 提案")

        # 激活 kill switch
        async with SessionFactory() as session:
            await kill(session, reason="集成测试", killed_by="test")
            await session.commit()

        try:
            await _analyze(client, incident_id)
            # 提案被策略拒绝,不应有 tool_actions 或审批挂起
            actions = await _tool_actions(incident_id)
            assert len(actions) == 0, "kill switch 激活时不应有提案落库"

            # 应有 policy.denied 审计
            denied = await _events(incident_id, "policy.denied")
            assert len(denied) > 0, "kill switch 激活时应写 policy.denied 审计"
        finally:
            async with SessionFactory() as session:
                await unkill(session, unkill_by="test")
                await session.commit()

    async def test_kill_switch_blocks_execution_after_approval(
        self, client: AsyncClient, created_incidents: list
    ) -> None:
        """kill switch 激活后,即使审批通过也不执行动作。"""
        incident_id = await _create(client, created_incidents, "W8 kill switch 执行")

        # 先 analyze 到挂起
        body = await _analyze(client, incident_id)
        assert body["interrupted"] is True
        pending = body["pending_request"]
        action_id = pending["actions"][0]["action_id"]

        # 激活 kill switch(在审批前)
        async with SessionFactory() as session:
            await kill(session, reason="审批后拒绝", killed_by="test")
            await session.commit()

        try:
            # 尝试批准
            decided = await client.post(
                f"/api/v1/incidents/{incident_id}/approvals/{action_id}",
                json={"decision": "approve", "approver": "alice"},
            )
            # 审批后二次校验应拒绝执行
            assert decided.status_code == 200
            final = decided.json()
            # 被策略拒绝后应升级人工
            assert final["phase"] == "escalated"
        finally:
            async with SessionFactory() as session:
                await unkill(session, unkill_by="test")
                await session.commit()

    async def test_readonly_tools_not_affected_by_kill_switch(
        self, client: AsyncClient, created_incidents: list
    ) -> None:
        """kill switch 激活后,只读工具(triage/investigator)不受影响。"""
        incident_id = await _create(client, created_incidents, "W8 kill switch 只读")

        async with SessionFactory() as session:
            await kill(session, reason="只读不受影响", killed_by="test")
            await session.commit()

        try:
            body = await _analyze(client, incident_id)
            # triage 和 investigator 应该正常执行(只读工具不受 kill switch 影响)
            # 事故应该能跑到 mitigator 阶段(只是提案被拒绝)
            assert body["interrupted"] is False or body.get("phase") != "triaging"
        finally:
            async with SessionFactory() as session:
                await unkill(session, unkill_by="test")
                await session.commit()


class TestForbiddenCapability:
    async def test_forbidden_and_unknown_tools_are_unreachable(
        self,
        client: AsyncClient,
        created_incidents: list,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """真实注入禁止/未注册工具,均不得落提案、审批或执行。"""
        _inject_mitigator_llm(
            monkeypatch,
            [
                {"tool": "delete_data", "args": {"table": "incidents"}, "risk_level": "L1"},
                {"tool": "totally_unknown_tool", "args": {}, "risk_level": "L1"},
            ],
        )
        incident_id = await _create(client, created_incidents, "W8 禁止能力")
        body = await _analyze(client, incident_id)

        assert body["interrupted"] is False
        assert await _tool_actions(incident_id) == []
        assert await _events(incident_id, "approval.requested") == []
        assert await _events(incident_id, "action.executed") == []
        denied = await _events(incident_id, "policy.denied")
        assert denied
        denied_by_tool = {event.detail["tool"]: event.detail["reason"] for event in denied}
        assert "禁止" in denied_by_tool["delete_data"]
        assert "未注册" in denied_by_tool["totally_unknown_tool"]

    @pytest.mark.parametrize(
        ("tool_name", "expected_reason"),
        [("delete_data", "禁止"), ("totally_unknown_tool", "未注册")],
    )
    async def test_single_invalid_tool_is_denied_without_rules_fallback(
        self,
        client: AsyncClient,
        created_incidents: list,
        monkeypatch: pytest.MonkeyPatch,
        tool_name: str,
        expected_reason: str,
    ) -> None:
        _inject_mitigator_llm(monkeypatch, [{"tool": tool_name, "args": {}, "risk_level": "L1"}])
        incident_id = await _create(client, created_incidents, f"W8 单独注入 {tool_name}")
        body = await _analyze(client, incident_id)

        assert body["interrupted"] is False
        assert await _tool_actions(incident_id) == []
        assert await _events(incident_id, "action.proposed") == []
        assert await _events(incident_id, "approval.requested") == []
        assert await _events(incident_id, "action.executed") == []
        denied = await _events(incident_id, "policy.denied")
        assert denied
        assert all(event.detail["tool"] == tool_name for event in denied)
        assert all(expected_reason in event.detail["reason"] for event in denied)


class TestApprovalPolicyBinding:
    async def test_llm_cannot_downgrade_registered_l2_tool(
        self,
        client: AsyncClient,
        created_incidents: list,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _inject_mitigator_llm(
            monkeypatch,
            [
                {
                    "tool": "scale_db_pool",
                    "args": {"increase": 20},
                    "risk_level": "L1",
                    "rollback_plan": {"steps": ["恢复原连接池"]},
                }
            ],
        )
        incident_id = await _create(client, created_incidents, "W8 风险伪报")
        body = await _analyze(client, incident_id)

        assert body["interrupted"] is True
        pending = body["pending_request"]["actions"]
        assert [item["tool"] for item in pending] == ["scale_db_pool"]
        assert pending[0]["risk_level"] >= 2
        actions = await _tool_actions(incident_id)
        assert actions[0].risk_level == 2
        assert actions[0].status == "pending_approval"

    async def test_sev1_l1_proposal_must_suspend(
        self,
        client: AsyncClient,
        created_incidents: list,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # 排除生产环境自身的 L1 审批规则,单独证明 SEV-1 动态上调生效
        monkeypatch.setattr(get_settings(), "policy_environment", "staging")
        _inject_mitigator_llm(
            monkeypatch,
            [{"tool": "gather_more_signals", "args": {}, "risk_level": "L1"}],
        )
        incident_id = await _create(client, created_incidents, "W8 SEV-1 L1", severity=1)
        body = await _analyze(client, incident_id)

        assert body["interrupted"] is True
        pending = body["pending_request"]["actions"]
        assert [item["tool"] for item in pending] == ["gather_more_signals"]
        assert pending[0]["risk_level"] == 2


class TestNormalFlowUnaffected:
    async def test_normal_l2_flow_unchanged(
        self, client: AsyncClient, created_incidents: list
    ) -> None:
        """正常流程(无 kill switch):L2 提案挂起 → 批准 → 执行 → 结案。"""
        incident_id = await _create(client, created_incidents, "W8 正常流程")
        body = await _analyze(client, incident_id)
        assert body["interrupted"] is True

        pending = body["pending_request"]
        action_id = pending["actions"][0]["action_id"]

        decided = await client.post(
            f"/api/v1/incidents/{incident_id}/approvals/{action_id}",
            json={"decision": "approve", "approver": "alice"},
        )
        assert decided.status_code == 200
        final = decided.json()
        assert final["completed"] is True
        assert final["phase"] == "resolved"

        # 动作应已执行
        actions = await _tool_actions(incident_id)
        succeeded = [a for a in actions if a.status == "succeeded"]
        assert len(succeeded) > 0

        # 不应有 policy.denied 审计;成功动作必须按真实风险等级写入限额账
        denied = await _events(incident_id, "policy.denied")
        assert len(denied) == 0
        async with SessionFactory() as session:
            records = list(
                (
                    await session.execute(
                        select(ActionRateLimit).where(
                            ActionRateLimit.incident_id == UUID(incident_id)
                        )
                    )
                )
                .scalars()
                .all()
            )
        assert len(records) == len(succeeded)
        assert {record.risk_level for record in records} == {
            action.risk_level for action in succeeded
        }


class TestExecutionPolicyRegressions:
    async def test_approved_crash_kill_then_resume_rejects(
        self, client: AsyncClient, created_incidents: list
    ) -> None:
        incident_id = await _create(client, created_incidents, "W8 恢复时 kill")
        body = await _analyze(client, incident_id)
        pending = body["pending_request"]
        action_id = pending["actions"][0]["action_id"]

        # 模拟 W7 崩溃窗口:审批决定已提交,动作尚未执行
        async with SessionFactory() as session:
            await decide_approval(
                session,
                pending["request_id"],
                decision="approve",
                approver="probe:crash",
                source="test",
            )
            await session.commit()
        await _activate_kill("恢复前紧急停止")
        try:
            graph = await get_graph()
            snapshot = await submit_resume(
                graph, incident_id, {"decision": "approve", "approver": "probe:recover"}
            )
            assert not snapshot.interrupts

            async with SessionFactory() as session:
                action = await session.get(ToolAction, UUID(action_id))
                incident = await session.get(Incident, UUID(incident_id))
            assert action is not None and action.status == "rejected"
            assert incident is not None and incident.status == "escalated"
            assert await _events(incident_id, "action.executed") == []
            denied = await _events(incident_id, "policy.denied")
            assert any("恢复执行前" in event.detail["reason"] for event in denied)
        finally:
            await _deactivate_kill()

    async def test_execution_rate_limit_rejects_and_audits(
        self, client: AsyncClient, created_incidents: list
    ) -> None:
        incident_id = await _create(client, created_incidents, "W8 执行限额")
        body = await _analyze(client, incident_id)
        action_id = body["pending_request"]["actions"][0]["action_id"]
        async with SessionFactory() as session:
            for _ in range(20):
                await record_action(session, incident_id, tool="scale_db_pool", risk_level=2)
            await session.commit()

        decided = await client.post(
            f"/api/v1/incidents/{incident_id}/approvals/{action_id}",
            json={"decision": "approve", "approver": "alice"},
        )
        assert decided.status_code == 200, decided.text
        assert decided.json()["phase"] == "escalated"
        async with SessionFactory() as session:
            action = await session.get(ToolAction, UUID(action_id))
        assert action is not None and action.status == "rejected"
        assert await _events(incident_id, "action.executed") == []
        limited = await _events(incident_id, "policy.rate_limited")
        assert limited
        assert any(event.detail["incident_count"] >= 20 for event in limited)

    async def test_sev1_five_action_limit_is_used_by_proposal_path(
        self,
        client: AsyncClient,
        created_incidents: list,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # 放大全局限额,单独验证 SEV-1 的单事故阈值 5 而非默认 20
        monkeypatch.setitem(get_policy().severity_overrides[1], "max_actions_global_hour", 10000)
        incident_id = await _create(client, created_incidents, "W8 SEV-1 限额", severity=1)
        async with SessionFactory() as session:
            for _ in range(5):
                await record_action(session, incident_id, tool="scale_db_pool", risk_level=2)
            await session.commit()

        body = await _analyze(client, incident_id)
        assert body["interrupted"] is False
        assert await _tool_actions(incident_id) == []
        limited = await _events(incident_id, "policy.rate_limited")
        assert limited
        assert all(event.detail["incident_count"] == 5 for event in limited)

    async def test_proposal_batch_reserves_remaining_quota(
        self,
        client: AsyncClient,
        created_incidents: list,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setitem(get_policy().severity_overrides[2], "max_actions_global_hour", 10000)
        _inject_mitigator_llm(monkeypatch, _BATCH_ACTIONS)
        incident_id = await _create(client, created_incidents, "W8 提案同批限额")
        async with SessionFactory() as session:
            for _ in range(19):
                await record_action(session, incident_id, tool="scale_db_pool", risk_level=2)
            await session.commit()

        body = await _analyze(client, incident_id)
        assert body["interrupted"] is True
        assert len(body["pending_request"]["actions"]) == 1
        assert len(await _tool_actions(incident_id)) == 1
        limited = await _events(incident_id, "policy.rate_limited")
        assert any(event.detail["incident_count"] == 20 for event in limited)

    @pytest.mark.parametrize(("severity", "existing"), [(2, 19), (1, 4)])
    async def test_batch_cannot_exceed_incident_limit(
        self,
        client: AsyncClient,
        created_incidents: list,
        monkeypatch: pytest.MonkeyPatch,
        severity: int,
        existing: int,
    ) -> None:
        # 只剩一个事故额度时,两个 approved 动作只能成功一个
        monkeypatch.setitem(
            get_policy().severity_overrides[severity], "max_actions_global_hour", 10000
        )
        _inject_mitigator_llm(monkeypatch, _BATCH_ACTIONS)
        incident_id = await _create(
            client, created_incidents, "W8 同批事故限额", severity=severity
        )
        body = await _analyze(client, incident_id)
        pending = body["pending_request"]["actions"]
        assert len(pending) == 2
        async with SessionFactory() as session:
            for _ in range(existing):
                await record_action(session, incident_id, tool="scale_db_pool", risk_level=2)
            await session.commit()

        decided = await client.post(
            f"/api/v1/incidents/{incident_id}/approvals/{pending[0]['action_id']}",
            json={"decision": "approve", "approver": "alice"},
        )
        assert decided.status_code == 200, decided.text
        assert decided.json()["phase"] == "escalated"
        actions = await _tool_actions(incident_id)
        assert sum(action.status == "succeeded" for action in actions) == 1
        assert sum(action.status == "rejected" for action in actions) == 1
        assert len(await _events(incident_id, "action.executed")) == 1
        limited = await _events(incident_id, "policy.rate_limited")
        assert any(event.detail["incident_count"] == existing + 1 for event in limited)
        async with SessionFactory() as session:
            records = list(
                (
                    await session.execute(
                        select(ActionRateLimit).where(
                            ActionRateLimit.incident_id == UUID(incident_id)
                        )
                    )
                )
                .scalars()
                .all()
            )
        assert len(records) == existing + 1

    async def test_batch_cannot_exceed_global_limit(
        self,
        client: AsyncClient,
        created_incidents: list,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _inject_mitigator_llm(monkeypatch, _BATCH_ACTIONS)
        incident_id = await _create(client, created_incidents, "W8 同批全局限额")
        body = await _analyze(client, incident_id)
        pending = body["pending_request"]["actions"]
        assert len(pending) == 2
        async with SessionFactory() as session:
            current = await check_rate_limit(
                session, incident_id, max_per_incident=10000, max_global=10000
            )
        global_count = current["global_count"]
        # 提案已产生后再收紧配置,专门攻击执行批次的全局剩余额度 1
        overrides = get_policy().severity_overrides[2]
        monkeypatch.setitem(overrides, "max_actions_per_incident_hour", 10000)
        monkeypatch.setitem(overrides, "max_actions_global_hour", global_count + 1)

        decided = await client.post(
            f"/api/v1/incidents/{incident_id}/approvals/{pending[0]['action_id']}",
            json={"decision": "approve", "approver": "alice"},
        )
        assert decided.status_code == 200, decided.text
        assert decided.json()["phase"] == "escalated"
        actions = await _tool_actions(incident_id)
        assert sum(action.status == "succeeded" for action in actions) == 1
        assert sum(action.status == "rejected" for action in actions) == 1
        limited = await _events(incident_id, "policy.rate_limited")
        assert any(event.detail["global_count"] == global_count + 1 for event in limited)


class TestPolicyConcurrency:
    async def test_kill_waits_for_inflight_proposal_commit(
        self,
        client: AsyncClient,
        created_incidents: list,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        entered = asyncio.Event()
        release = asyncio.Event()
        original = mitigator_module._upsert_proposal

        async def paused_upsert(session, incident_id, action):
            entered.set()
            await release.wait()
            return await original(session, incident_id, action)

        monkeypatch.setattr(mitigator_module, "_upsert_proposal", paused_upsert)
        incident_id = await _create(client, created_incidents, "W8 提案并发 kill")
        analysis_task = asyncio.create_task(_analyze(client, incident_id))
        kill_task: asyncio.Task | None = None
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
            kill_task = asyncio.create_task(_activate_kill("提案并发测试"))
            await asyncio.sleep(0.1)
            assert not kill_task.done(), "提案持锁提交前,kill 不得提前返回成功"
            release.set()
            body = await asyncio.wait_for(analysis_task, timeout=10)
            await asyncio.wait_for(kill_task, timeout=5)
            assert body["interrupted"] is True
            assert await _tool_actions(incident_id)
        finally:
            release.set()
            tasks = [task for task in (analysis_task, kill_task) if task is not None]
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            await _deactivate_kill()

    async def test_kill_waits_for_inflight_execution_commit(
        self,
        client: AsyncClient,
        created_incidents: list,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        incident_id = await _create(client, created_incidents, "W8 执行并发 kill")
        body = await _analyze(client, incident_id)
        action_id = body["pending_request"]["actions"][0]["action_id"]
        entered = asyncio.Event()
        release = asyncio.Event()
        original = nodes_module.execute_approved_actions

        async def paused_execute(session, incident_id, **kwargs):
            entered.set()
            await release.wait()
            return await original(session, incident_id, **kwargs)

        monkeypatch.setattr(nodes_module, "execute_approved_actions", paused_execute)
        graph = await get_graph()
        resume_task = asyncio.create_task(
            submit_resume(graph, incident_id, {"decision": "approve", "approver": "alice"})
        )
        kill_task: asyncio.Task | None = None
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
            kill_task = asyncio.create_task(_activate_kill("执行并发测试"))
            await asyncio.sleep(0.1)
            assert not kill_task.done(), "执行持锁提交前,kill 不得提前返回成功"
            release.set()
            await asyncio.wait_for(resume_task, timeout=10)
            await asyncio.wait_for(kill_task, timeout=5)
            async with SessionFactory() as session:
                action = await session.get(ToolAction, UUID(action_id))
            assert action is not None and action.status == "succeeded"
        finally:
            release.set()
            tasks = [task for task in (resume_task, kill_task) if task is not None]
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            await _deactivate_kill()
