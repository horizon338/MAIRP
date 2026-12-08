"""W7 mock 执行器:只执行已批准动作,真实副作用留到 W10 沙箱。

状态机:`approved → executing → succeeded`,每一步写审计;
没有 approved 状态的动作一律不执行(审批是唯一放行条件)。
W8 增加注册表兜底:禁止工具即使意外进入 approved 状态也拒绝执行。
"""

from typing import Any
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.db.audit import write_audit
from src.db.models import ToolAction
from src.policy import registry

EXECUTED_EVENT = "action.executed"
RESULT_EVENT = "action.result"
DEFAULT_EXECUTOR = "executor:mock"

_MOCK_RESULTS = {
    "scale_db_pool": "连接池上限已提升(mock)",
    "enable_rate_limit": "入口限流已生效(mock)",
    "isolate_slow_dependency": "慢依赖已隔离(mock)",
    "gather_more_signals": "补充信号动作已执行(mock)",
}


def _mock_result(tool: str | None) -> str:
    return _MOCK_RESULTS.get(str(tool or ""), "动作已执行(mock)")


async def execute_action(
    session: AsyncSession,
    action: ToolAction,
    *,
    executor: str = DEFAULT_EXECUTOR,
) -> dict[str, Any]:
    action_id = str(action.id)
    # W8 注册表兜底:禁止工具即使意外进入 approved 状态也拒绝执行
    if registry.is_forbidden(action.tool or ""):
        await session.execute(
            update(ToolAction).where(ToolAction.id == action.id).values(status="rejected")
        )
        await write_audit(
            session,
            actor="policy:executor_guard",
            event_type="policy.denied",
            incident_id=action.incident_id,
            detail={
                "action_id": action_id,
                "tool": action.tool,
                "reason": "执行器注册表兜底:禁止工具不可执行",
            },
        )
        return {
            "action_id": action_id,
            "tool": action.tool,
            "risk_level": action.risk_level,
            "status": "rejected",
        }
    await session.execute(
        update(ToolAction).where(ToolAction.id == action.id).values(status="executing")
    )
    await write_audit(
        session,
        actor=executor,
        event_type=EXECUTED_EVENT,
        incident_id=action.incident_id,
        detail={
            "action_id": action_id,
            "tool": action.tool,
            "args": action.args or {},
            "risk_level": action.risk_level,
            "executor": executor,
            "sandbox": "mock",
        },
    )

    result = _mock_result(action.tool)
    await session.execute(
        update(ToolAction)
        .where(ToolAction.id == action.id)
        .values(status="succeeded", executed_by=executor)
    )
    await write_audit(
        session,
        actor=executor,
        event_type=RESULT_EVENT,
        incident_id=action.incident_id,
        detail={
            "action_id": action_id,
            "tool": action.tool,
            "status": "succeeded",
            "result": result,
            "idempotency_key": action.idempotency_key,
        },
    )
    return {
        "action_id": action_id,
        "tool": action.tool,
        "risk_level": action.risk_level,
        "status": "succeeded",
        "result": result,
    }


async def execute_approved_actions(
    session: AsyncSession,
    incident_id: UUID | str,
    *,
    executor: str = DEFAULT_EXECUTOR,
) -> list[dict[str, Any]]:
    """执行该事故所有 approved 动作;非 approved 动作不会被选中。"""
    rows = (
        (
            await session.execute(
                select(ToolAction)
                .where(
                    ToolAction.incident_id == UUID(str(incident_id)),
                    ToolAction.status == "approved",
                )
                .order_by(ToolAction.tool, ToolAction.id)
            )
        )
        .scalars()
        .all()
    )
    return [await execute_action(session, row, executor=executor) for row in rows]
