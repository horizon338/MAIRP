"""W4 集成测试:用例同步、单用例回放、指标落库、报告端点。

规则模式(conftest 强制 MAIRP_LLM_MODE=off),真实跑图但不出网。
只断言流程跑通 + 关键产物存在,不断言具体覆盖率(规则输出可能随用例措辞波动)。
"""

from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, func, select, text

from src.db.models import Artifact, EvalCase, EvalRun, Incident, ToolAction
from src.db.session import SessionFactory
from src.eval.cases import CASES, case_uuid


async def _cleanup_eval_artifact(run_id: str | None, incident_id: str | None) -> None:
    """按 id 精确清理本次用例产生的数据,避免时间窗误伤同期真实基线。"""
    if run_id is None and incident_id is None:
        return
    async with SessionFactory() as session:
        if run_id is not None:
            await session.execute(delete(EvalRun).where(EvalRun.id == UUID(run_id)))
        if incident_id is not None:
            iid = UUID(incident_id)
            await session.execute(delete(Artifact).where(Artifact.incident_id == iid))
            await session.execute(delete(Incident).where(Incident.id == iid))
            for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
                await session.execute(
                    text(f"DELETE FROM langgraph.{table} WHERE thread_id = :tid"),
                    {"tid": str(iid)},
                )
        await session.commit()


@pytest.mark.asyncio
async def test_eval_endpoints_and_single_case_run(client: AsyncClient) -> None:
    run_id: str | None = None
    incident_id: str | None = None
    # 断言失败也必须清理,否则失败路径会在库里留下 eval 事故与 eval_runs
    try:
        # 用例列表
        resp = await client.get("/api/v1/eval/cases")
        assert resp.status_code == 200
        body = resp.json()
        slugs = {c["slug"] for c in body["cases"]}
        assert {c.slug for c in CASES}.issubset(slugs)

        # 单用例回放(规则模式)
        resp = await client.post(
            "/api/v1/eval/run",
            json={"case_slugs": ["case-007-traffic-surge"]},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert len(data["per_case"]) == 1
        row = data["per_case"][0]
        metrics = row["metrics"]
        # 先记下 id,后续断言即使失败也能精确清理
        run_id = row["eval_run_id"]
        incident_id = row["incident_id"]
        assert row["case_slug"] == "case-007-traffic-surge"
        assert row["verdict"] in ("pass", "fail")
        assert metrics["analyzer"].startswith("rules")  # conftest 强制关 LLM
        assert metrics["token_total"] == 0
        assert metrics["hallucination_rate"] == 0.0
        assert metrics["facts_count"] >= 1
        assert metrics["evidence_count"] >= 1
        # golden 的等级/组件确实进入了指标(缺陷:声明了却从不打分)
        assert metrics["golden_severity"] == 2
        assert metrics["golden_components"] == ["api"]
        assert isinstance(metrics["severity_hit"], bool)
        assert 0.0 <= metrics["component_coverage"] <= 1.0
        # 墙钟预算比的是整条链路耗时
        assert metrics["within_budget"] is (metrics["elapsed_seconds"] <= 120)
        # W5 误提率字段存在且口径合法
        assert "proposal_coverage" in metrics
        assert 0.0 <= metrics["proposal_coverage"] <= 1.0
        assert isinstance(metrics["misproposal_count"], int)
        assert metrics["misproposal_count"] >= 0
        assert "proposed_count" in metrics
        # W7:回放中 L2 提案必须真实挂起,自动批准后才有执行
        assert metrics["l2_proposal_count"] >= 1
        assert metrics["approval_requested"] >= 1
        assert metrics["approval_suspended"] is True
        assert metrics["l2_suspend_rate"] == 1.0
        assert metrics["executed_actions"] >= 1

        # 落库校验:eval_cases 已同步、eval_runs 有一条新记录
        async with SessionFactory() as session:
            case_count = await session.execute(select(EvalCase))
            assert len(list(case_count.scalars().all())) == len(CASES)
            persisted = await session.get(EvalRun, UUID(run_id))
            assert persisted is not None
            assert persisted.incident_id is not None
            assert str(persisted.incident_id) == incident_id
            assert persisted.verdict == row["verdict"]
            # agent_version 由提示词版本派生,提示词升版必须能反映出来
            assert "triage-v2" in persisted.agent_version

            # eval 事故必须回写结案状态,不能长期以 open 状态堆在事故表里
            incident = await session.get(Incident, UUID(incident_id))
            assert incident is not None
            assert incident.status == "resolved"
            assert incident.resolved_at is not None

            # W5:Mitigator 在回放链路里确实落了提案行;W7 自动批准后推进到 succeeded
            proposed = (
                await session.execute(
                    select(func.count())
                    .select_from(ToolAction)
                    .where(
                        ToolAction.incident_id == UUID(incident_id),
                        ToolAction.status == "succeeded",
                    )
                )
            ).scalar_one()
            assert proposed >= 1

            # W5:golden_actions 已随用例同步进 eval_cases(版本升 2,原地更新不重复)
            case_row = await session.get(EvalCase, case_uuid("case-007-traffic-surge"))
            assert case_row is not None
            assert case_row.version == 2
            assert "enable_rate_limit" in (case_row.golden or {}).get("expected_actions", [])

        # 基线报告端点(从 DB 读,不重跑)
        resp = await client.get("/api/v1/eval/report")
        assert resp.status_code == 200
        assert "summary" in resp.json()
    finally:
        await _cleanup_eval_artifact(run_id, incident_id)


@pytest.mark.asyncio
async def test_eval_run_unknown_case_returns_400(client: AsyncClient) -> None:
    resp = await client.post("/api/v1/eval/run", json={"case_slugs": ["not-a-real-case"]})
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_eval_run_empty_case_list_returns_400(client: AsyncClient) -> None:
    """空数组不能退化成"跑全部用例",否则误触发全量回放会真实消耗 token。"""
    resp = await client.post("/api/v1/eval/run", json={"case_slugs": []})
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_eval_runs_invalid_case_id_returns_400(client: AsyncClient) -> None:
    resp = await client.get("/api/v1/eval/runs", params={"case_id": "not-a-uuid"})
    assert resp.status_code == 400
