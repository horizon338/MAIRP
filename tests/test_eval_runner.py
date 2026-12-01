"""W4 集成测试:用例同步、单用例回放、指标落库、报告端点。

规则模式(conftest 强制 MAIRP_LLM_MODE=off),真实跑图但不出网。
只断言流程跑通 + 关键产物存在,不断言具体覆盖率(规则输出可能随用例措辞波动)。
"""

from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select, text

from src.db.models import Artifact, EvalCase, EvalRun, Incident
from src.db.session import SessionFactory
from src.eval.cases import CASES


async def _cleanup_eval_runs_since(cutoff: datetime) -> None:
    async with SessionFactory() as session:
        rows = await session.execute(select(EvalRun).where(EvalRun.created_at >= cutoff))
        runs = list(rows.scalars().all())
        incident_ids = [r.incident_id for r in runs if r.incident_id is not None]
        for run in runs:
            await session.delete(run)
        if incident_ids:
            await session.execute(delete(Artifact).where(Artifact.incident_id.in_(incident_ids)))
            await session.execute(delete(Incident).where(Incident.id.in_(incident_ids)))
            for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
                await session.execute(
                    text(f"DELETE FROM langgraph.{table} WHERE thread_id = ANY(:ids)"),
                    {"ids": [str(i) for i in incident_ids]},
                )
        await session.commit()


@pytest.mark.asyncio
async def test_eval_endpoints_and_single_case_run(client: AsyncClient) -> None:
    cutoff = datetime.now(UTC) - timedelta(seconds=5)

    # 用例列表
    resp = await client.get("/api/v1/eval/cases")
    assert resp.status_code == 200
    body = resp.json()
    slugs = {c["slug"] for c in body["cases"]}
    assert {c.slug for c in CASES}.issubset(slugs)

    # 单用例回放(规则模式)
    resp = await client.post("/api/v1/eval/run", json={"case_slugs": ["case-007-traffic-surge"]})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert len(data["per_case"]) == 1
    row = data["per_case"][0]
    metrics = row["metrics"]
    assert row["case_slug"] == "case-007-traffic-surge"
    assert row["verdict"] in ("pass", "fail")
    assert metrics["analyzer"].startswith("rules")  # conftest 强制关 LLM
    assert metrics["token_total"] == 0
    assert metrics["hallucination_rate"] == 0.0
    assert metrics["facts_count"] >= 1
    assert metrics["evidence_count"] >= 1

    # 落库校验:eval_cases 已同步、eval_runs 有一条新记录
    async with SessionFactory() as session:
        case_count = await session.execute(select(EvalCase))
        assert len(list(case_count.scalars().all())) >= len(CASES)
        rows = await session.execute(select(EvalRun).where(EvalRun.created_at >= cutoff))
        persisted = list(rows.scalars().all())
        assert len(persisted) == 1
        assert persisted[0].incident_id is not None
        assert persisted[0].verdict == row["verdict"]

    # 基线报告端点(从 DB 读,不重跑)
    resp = await client.get("/api/v1/eval/report")
    assert resp.status_code == 200
    assert "summary" in resp.json()

    await _cleanup_eval_runs_since(cutoff)


@pytest.mark.asyncio
async def test_eval_run_unknown_case_returns_400(client: AsyncClient) -> None:
    resp = await client.post("/api/v1/eval/run", json={"case_slugs": ["not-a-real-case"]})
    assert resp.status_code == 400
