"""W8 kill switch 与动作限额:DB 持久化的全局控制。

kill switch 激活后所有非 L0 动作(提案 / 审批 / 执行)一律拒绝;
限额按滑动窗口(1 小时)计数,超限拒绝。
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.db.audit import write_audit
from src.db.models import ActionRateLimit, PolicyControl

KILL_SWITCH_EVENT = "policy.kill_switch"
RATE_LIMITED_EVENT = "policy.rate_limited"


async def is_killed(session: AsyncSession) -> bool:
    """查询 kill switch 当前状态。"""
    row = (
        await session.execute(select(PolicyControl).where(PolicyControl.id == 1))
    ).scalar_one_or_none()
    return bool(row and row.kill_switch)


async def lock_policy_control(session: AsyncSession) -> bool:
    """锁定全局控制行并返回 kill 状态,调用方须在同一事务提交动作。

    kill/unkill 与提案/执行都锁同一行:动作先取得锁则先提交,kill 随后生效;
    kill 先提交则等待中的动作读到 True 并拒绝,避免检查后再激活的窗口。
    """
    row = (
        await session.execute(
            select(PolicyControl).where(PolicyControl.id == 1).with_for_update()
        )
    ).scalar_one_or_none()
    return bool(row and row.kill_switch)


async def kill(
    session: AsyncSession, *, reason: str = "手动激活", killed_by: str = "operator"
) -> None:
    """激活 kill switch:停止所有非只读动作。"""
    await lock_policy_control(session)
    now = datetime.now(UTC)
    await session.execute(
        update(PolicyControl)
        .where(PolicyControl.id == 1)
        .values(
            kill_switch=True, kill_reason=reason, killed_at=now, killed_by=killed_by, updated_at=now
        )
    )
    await write_audit(
        session,
        actor=f"policy:{killed_by}",
        event_type=KILL_SWITCH_EVENT,
        incident_id=None,
        detail={"action": "kill", "reason": reason, "killed_by": killed_by},
    )


async def unkill(session: AsyncSession, *, unkill_by: str = "operator") -> None:
    """解除 kill switch。"""
    await lock_policy_control(session)
    now = datetime.now(UTC)
    await session.execute(
        update(PolicyControl)
        .where(PolicyControl.id == 1)
        .values(kill_switch=False, kill_reason=None, killed_at=None, killed_by=None, updated_at=now)
    )
    await write_audit(
        session,
        actor=f"policy:{unkill_by}",
        event_type=KILL_SWITCH_EVENT,
        incident_id=None,
        detail={"action": "unkill", "unkill_by": unkill_by},
    )


async def check_rate_limit(
    session: AsyncSession,
    incident_id: UUID | str | None,
    *,
    max_per_incident: int = 20,
    max_global: int = 100,
    window_hours: int = 1,
) -> dict[str, Any]:
    """滑动窗口限额检查。

    Returns:
        {"allowed": bool, "incident_count": int, "global_count": int,
         "incident_limit": int, "global_limit": int}
    """
    since = datetime.now(UTC) - timedelta(hours=window_hours)

    # 全局计数
    global_count = (
        await session.execute(
            select(func.count())
            .select_from(ActionRateLimit)
            .where(ActionRateLimit.created_at >= since)
        )
    ).scalar_one()

    # 事故级计数
    incident_count = 0
    if incident_id is not None:
        incident_count = (
            await session.execute(
                select(func.count())
                .select_from(ActionRateLimit)
                .where(
                    ActionRateLimit.incident_id == UUID(str(incident_id)),
                    ActionRateLimit.created_at >= since,
                )
            )
        ).scalar_one()

    allowed = incident_count < max_per_incident and global_count < max_global
    return {
        "allowed": allowed,
        "incident_count": incident_count,
        "global_count": global_count,
        "incident_limit": max_per_incident,
        "global_limit": max_global,
    }


async def record_action(
    session: AsyncSession,
    incident_id: UUID | str | None,
    *,
    tool: str,
    risk_level: int = 1,
) -> None:
    """记录一次非只读动作到限额表。"""
    row = ActionRateLimit(
        incident_id=UUID(str(incident_id)) if incident_id else None,
        tool=tool,
        risk_level=risk_level,
    )
    session.add(row)


async def audit_rate_limited(
    session: AsyncSession,
    incident_id: UUID | str | None,
    *,
    tool: str,
    incident_count: int,
    global_count: int,
) -> None:
    """限额拒绝时写审计。"""
    await write_audit(
        session,
        actor="policy:rate_limiter",
        event_type=RATE_LIMITED_EVENT,
        incident_id=UUID(str(incident_id)) if incident_id else None,
        detail={
            "tool": tool,
            "incident_count": incident_count,
            "global_count": global_count,
        },
    )
