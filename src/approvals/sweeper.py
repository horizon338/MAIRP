"""W7 审批超时升级:过期未审 → 原子驳回 → 通知值班人 → 回注 reject。

sweeper 由 FastAPI lifespan 周期启动;测试可绕过后台任务直接调用
`sweep_expired_approvals`,避免时间抖动。
"""

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select

from src.approvals.notifier import notify_oncall
from src.approvals.service import DECISION_REJECT, ApprovalError, decide_approval
from src.db.models import Approval, Incident
from src.db.session import SessionFactory
from src.graph.runner import GraphNotStarted, NoPendingInterrupt, submit_resume
from src.settings import get_settings

logger = logging.getLogger(__name__)

TIMEOUT_APPROVER = "system:timeout"
TIMEOUT_REASON = "approval_timeout"
TIMEOUT_COMMENT = "审批超时自动驳回"


async def _expired_request_ids(now: datetime) -> list[UUID]:
    async with SessionFactory() as session:
        rows = await session.execute(
            select(Approval.request_id)
            .where(
                Approval.status == "pending",
                Approval.request_id.is_not(None),
                Approval.expires_at.is_not(None),
                Approval.expires_at <= now,
            )
            .distinct()
        )
        return [row[0] for row in rows]


async def sweep_expired_approvals(graph: Any = None, *, now: datetime | None = None) -> list[dict]:
    """扫描并处理全部过期审批;返回本次实际处理的结果。"""
    moment = now or datetime.now(UTC)
    results: list[dict] = []
    for request_id in await _expired_request_ids(moment):
        async with SessionFactory() as session:
            try:
                outcome = await decide_approval(
                    session,
                    request_id,
                    decision=DECISION_REJECT,
                    approver=TIMEOUT_APPROVER,
                    comment=TIMEOUT_COMMENT,
                    source="timeout",
                )
            except ApprovalError:
                # 并发下已被人工决定,交给正常 resume 链路
                continue
            if not outcome["applied"] or not outcome["incident_id"]:
                continue

            incident_id = outcome["incident_id"]
            incident = await session.get(Incident, UUID(incident_id))
            title = incident.title if incident else incident_id
            await notify_oncall(
                session,
                incident_id=incident_id,
                subject=f"审批超时已自动驳回:{title}",
                body=(
                    f"事故 {incident_id} 的审批请求 {request_id} 超过时限未处理,"
                    f"已自动驳回并转人工。动作:{outcome['action_ids']}"
                ),
                reason=TIMEOUT_REASON,
                actor=TIMEOUT_APPROVER,
            )
            await session.commit()

        if graph is not None:
            try:
                await submit_resume(
                    graph,
                    incident_id,
                    {
                        "decision": DECISION_REJECT,
                        "approver": TIMEOUT_APPROVER,
                        "comment": TIMEOUT_COMMENT,
                        "request_id": str(request_id),
                    },
                )
            except (GraphNotStarted, NoPendingInterrupt):
                # 图已不在等待态:审批单状态仍以数据库为准
                pass
            except Exception:  # noqa: BLE001 - 后台任务不能因单次恢复失败退出
                logger.exception("审批超时后恢复图失败: incident=%s", incident_id)
        results.append(outcome)
    return results


async def approval_sweeper_loop(stop_event: asyncio.Event) -> None:
    """周期扫描;单轮异常只记录,不终止后台任务。"""
    settings = get_settings()
    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=settings.approval_sweep_interval_sec)
            break
        except TimeoutError:
            pass
        try:
            from src.graph.runtime import get_graph

            await sweep_expired_approvals(await get_graph())
        except Exception:  # noqa: BLE001 - 后台任务保活
            logger.exception("审批超时扫描失败")
