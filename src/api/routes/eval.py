"""测评控制面:触发回放、查看用例与运行结果、拉基线报告。"""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from src.api.deps import SessionDep
from src.eval.cases import CASES, EVAL_CASE_VERSION
from src.eval.report import build_report
from src.eval.runner import load_latest_results, run_all
from src.eval.store import list_eval_runs, sync_eval_cases
from src.graph.runtime import get_graph

router = APIRouter(prefix="/eval", tags=["eval"])


class EvalRunRequest(BaseModel):
    case_slugs: list[str] | None = None


@router.get("/cases")
async def list_cases() -> dict[str, Any]:
    return {
        "version": EVAL_CASE_VERSION,
        "cases": [
            {
                "slug": c.slug,
                "name": c.name,
                "scenario": c.scenario,
                "services": c.services,
                "severity": c.severity,
                "golden_key_findings": c.golden_key_findings,
                "max_wall_clock_sec": c.max_wall_clock_sec,
            }
            for c in CASES
        ],
    }


@router.post("/run")
async def run_eval(payload: EvalRunRequest, session: SessionDep) -> dict[str, Any]:
    """执行回放用例并返回报告。真实 LLM 基线会出网,调用方需预期 ~10s/用例。"""
    if payload.case_slugs is not None and not payload.case_slugs:
        raise HTTPException(
            status_code=400, detail="case_slugs 不能为空数组;不传该字段表示执行全部用例"
        )
    await sync_eval_cases(session)
    await session.commit()
    graph = await get_graph()
    try:
        results = await run_all(graph, slugs=payload.case_slugs)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return build_report(results)


@router.get("/runs")
async def get_eval_runs(
    session: SessionDep, case_id: str | None = None, limit: int = 100
) -> dict[str, Any]:
    cid: UUID | None = None
    if case_id:
        try:
            cid = UUID(case_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="case_id 必须是合法 UUID") from exc
    runs = await list_eval_runs(session, case_id=cid, limit=limit)
    return {
        "runs": [
            {
                "id": str(r.id),
                "case_id": str(r.case_id) if r.case_id else None,
                "incident_id": str(r.incident_id) if r.incident_id else None,
                "agent_version": r.agent_version,
                "prompt_version": r.prompt_version,
                "verdict": r.verdict,
                "metrics": r.metrics,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in runs
        ]
    }


@router.get("/report")
async def get_baseline_report() -> dict[str, Any]:
    """每个用例取最新一条 run 聚合的基线报告(不触发新执行)。"""
    results = await load_latest_results()
    return build_report(results)
