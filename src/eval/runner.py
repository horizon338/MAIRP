"""测评执行器:为每个用例创建事故 → 跑图 → 算指标 → 落库。

与 API 的区别:不经过 HTTP,直接驱动 graph.advance;用例事故打上 source=eval 标记,
便于后续清理。真实 LLM 基线时本进程会真实出网(由 .env 控制),测试用 conftest 强制 off。
"""

import time
from typing import Any

from sqlalchemy import func, select, update

from src.db.models import AuditLog, Incident
from src.db.session import SessionFactory
from src.eval.cases import CASES, EvalCaseSpec, get_case, list_cases
from src.eval.metrics import compute_metrics
from src.eval.store import insert_eval_run, sync_eval_cases
from src.graph.runner import advance, state_summary


async def run_case(graph, case: EvalCaseSpec) -> dict[str, Any]:
    """执行单个用例,返回 {case_slug, incident_id, verdict, metrics}。"""
    async with SessionFactory() as session:
        await sync_eval_cases(session)
        await session.commit()

        incident = Incident(
            title=case.title,
            severity=case.severity,
            status="open",
            source="eval",
            payload=case.to_payload(),
        )
        session.add(incident)
        await session.commit()
        await session.refresh(incident)
        incident_id = incident.id
        incident_created_at = incident.created_at

    started = time.monotonic()
    # W7:审批挂起必须真实发生;回放由 eval 自动批准,否则基线会停在等待态
    snapshot = await advance(graph, incident, auto_approve=True)
    elapsed = time.monotonic() - started
    state = state_summary(incident_id, snapshot)

    async with SessionFactory() as session:
        rows = await session.execute(
            select(AuditLog).where(AuditLog.incident_id == incident_id).order_by(AuditLog.ts.asc())
        )
        events = list(rows.scalars().all())

    metrics = compute_metrics(state, case, incident_created_at, events, elapsed)

    # eval 事故回写结案状态:否则每次回放都会在生产事故表里留下永远 open 的假事故
    if metrics["resolved"]:
        async with SessionFactory() as session:
            await session.execute(
                update(Incident)
                .where(Incident.id == incident_id)
                .values(status="resolved", resolved_at=func.now())
            )
            await session.commit()

    async with SessionFactory() as session:
        run = await insert_eval_run(
            session,
            case_id=case.id,
            incident_id=incident_id,
            prompt_version=metrics.get("prompt_version"),
            metrics=metrics,
            verdict=metrics["verdict"],
        )
        await session.commit()
        await session.refresh(run)

    return {
        "case_slug": case.slug,
        "case_name": case.name,
        "incident_id": str(incident_id),
        "eval_run_id": str(run.id),
        "verdict": metrics["verdict"],
        "metrics": metrics,
    }


def _pick_cases(slugs: list[str] | None) -> list[EvalCaseSpec]:
    """None 表示全部用例;显式空列表表示一个都不跑(与"未指定"区分开)。"""
    if slugs is None:
        return list_cases()
    picked: list[EvalCaseSpec] = []
    for slug in slugs:
        case = get_case(slug)
        if case is None:
            raise ValueError(f"未知用例:{slug};可用:{[c.slug for c in CASES]}")
        picked.append(case)
    return picked


async def run_all(graph, slugs: list[str] | None = None) -> list[dict[str, Any]]:
    """顺序执行选定用例(默认全部)。顺序执行避免 DeepSeek 限流与线程锁竞争。"""
    cases = _pick_cases(slugs)
    results: list[dict[str, Any]] = []
    for case in cases:
        results.append(await run_case(graph, case))
    return results


async def load_latest_results() -> list[dict[str, Any]]:
    """从 DB 读取每个用例最新一条 run 的结果(用于 --report-only,不重跑)。"""
    from src.eval.store import latest_runs_per_case

    async with SessionFactory() as session:
        runs = await latest_runs_per_case(session)
    slug_by_id = {c.id: c for c in CASES}
    results: list[dict[str, Any]] = []
    for case_id, run in runs.items():
        case = slug_by_id.get(case_id)
        if case is None:
            continue
        results.append(
            {
                "case_slug": case.slug,
                "case_name": case.name,
                "incident_id": str(run.incident_id) if run.incident_id else None,
                "eval_run_id": str(run.id),
                "verdict": run.verdict,
                "metrics": run.metrics or {},
            }
        )
    results.sort(key=lambda r: r["case_slug"])
    return results
