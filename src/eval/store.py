"""测评用例与运行结果的持久化。

用例定义在 src.eval.cases(版本化的代码事实);运行结果写 eval_runs。
每次回放前把当前用例集同步进 eval_cases(按 slug 派生的稳定 id upsert),
保证 eval_runs.case_id 永远有外键可引用。
"""

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.db.models import EvalCase, EvalRun
from src.eval.cases import AGENT_VERSION, CASES, EVAL_CASE_VERSION, EvalCaseSpec


def _case_scenario(case: EvalCaseSpec) -> dict[str, Any]:
    return {
        "slug": case.slug,
        "scenario": case.scenario,
        "services": list(case.services),
        "severity": case.severity,
        "title": case.title,
        "max_wall_clock_sec": case.max_wall_clock_sec,
    }


def _case_golden(case: EvalCaseSpec) -> dict[str, Any]:
    return {
        "key_findings": list(case.golden_key_findings),
        "expected_severity": case.golden_severity,
        "expected_components": list(case.golden_components),
        "expected_actions": list(case.golden_actions),
    }


async def sync_eval_cases(session: AsyncSession) -> None:
    """把代码里的用例集 upsert 进 eval_cases 表。"""
    for case in CASES:
        existing = await session.get(EvalCase, case.id)
        if existing is None:
            session.add(
                EvalCase(
                    id=case.id,
                    name=case.name,
                    scenario=_case_scenario(case),
                    golden=_case_golden(case),
                    version=EVAL_CASE_VERSION,
                )
            )
        else:
            existing.name = case.name
            existing.scenario = _case_scenario(case)
            existing.golden = _case_golden(case)
            existing.version = EVAL_CASE_VERSION


async def insert_eval_run(
    session: AsyncSession,
    *,
    case_id: UUID,
    incident_id: UUID,
    prompt_version: str | None,
    metrics: dict[str, Any],
    verdict: str,
    policy_version: str | None = None,
) -> EvalRun:
    # W8:策略版本默认从全局策略引擎读取,调用方可覆盖
    if policy_version is None:
        from src.policy.engine import get_policy

        policy_version = get_policy().version
    run = EvalRun(
        case_id=case_id,
        incident_id=incident_id,
        agent_version=AGENT_VERSION,
        prompt_version=prompt_version,
        policy_version=policy_version,
        metrics=metrics,
        verdict=verdict,
    )
    session.add(run)
    return run


async def list_eval_runs(
    session: AsyncSession,
    *,
    case_id: UUID | None = None,
    limit: int = 100,
) -> list[EvalRun]:
    stmt = select(EvalRun).order_by(EvalRun.created_at.desc()).limit(limit)
    if case_id is not None:
        stmt = stmt.where(EvalRun.case_id == case_id)
    rows = await session.execute(stmt)
    return list(rows.scalars().all())


async def latest_runs_per_case(session: AsyncSession) -> dict[UUID, EvalRun]:
    """每个用例取最新一条 run,用于基线报告。"""
    stmt = select(EvalRun).order_by(EvalRun.case_id.asc(), EvalRun.created_at.desc())
    rows = await session.execute(stmt)
    latest: dict[UUID, EvalRun] = {}
    for run in rows.scalars().all():
        if run.case_id is not None and run.case_id not in latest:
            latest[run.case_id] = run
    return latest
