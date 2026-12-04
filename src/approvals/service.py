"""W7 审批服务:挂起、三路决策与审批单查询。

所有状态迁移都在数据库事务内完成:
- `request_approval` 把待审动作置 `pending_approval`,一次挂起对应一个 request_id;
- `decide_approval` 用行锁保证同一审批单只被决定一次,重复决策幂等返回既有结果;
- 审批与动作状态变更同步写 append-only 审计。
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.db.audit import write_audit
from src.db.models import Approval, ToolAction
from src.settings import get_settings

DECISION_APPROVE = "approve"
DECISION_REJECT = "reject"
DECISION_EDIT = "edit"
DECISION_TERMINATE = "terminate"
VALID_DECISIONS = {DECISION_APPROVE, DECISION_REJECT, DECISION_EDIT, DECISION_TERMINATE}
APPROVABLE_DECISIONS = {DECISION_APPROVE, DECISION_EDIT}

# L2 及以上动作必须人工审批;L1 由 W8 策略引擎决定是否自动执行
REQUIRED_RISK = 2
REQUESTED_EVENT = "approval.requested"
DECIDED_EVENT = "approval.decided"
DEFAULT_REQUESTED_BY = "agent:mitigator"


class ApprovalError(Exception):
    """审批单不存在/状态非法。"""


class InvalidDecision(ApprovalError):
    """决策不在三路 + terminate 白名单内。"""


class ApprovalNotFound(ApprovalError):
    """审批单或待审动作不存在。"""


def _action_payload(action: ToolAction) -> dict[str, Any]:
    return {
        "action_id": str(action.id),
        "tool": action.tool,
        "args": action.args or {},
        "risk_level": action.risk_level,
        "rollback_plan": action.rollback_plan or {},
    }


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value else None


async def pending_l2_actions(
    session: AsyncSession, incident_id: UUID | str
) -> list[dict[str, Any]]:
    """该事故所有等待审批的 L2+ 提案(按工具名稳定排序,便于断言)。"""
    rows = (
        (
            await session.execute(
                select(ToolAction)
                .where(
                    ToolAction.incident_id == UUID(str(incident_id)),
                    ToolAction.status == "proposed",
                    ToolAction.risk_level >= REQUIRED_RISK,
                )
                .order_by(ToolAction.tool, ToolAction.id)
            )
        )
        .scalars()
        .all()
    )
    return [_action_payload(row) for row in rows]


async def request_approval(
    session: AsyncSession,
    incident_id: UUID | str,
    actions: list[dict[str, Any]],
    *,
    requested_by: str = DEFAULT_REQUESTED_BY,
    timeout_sec: float | None = None,
) -> dict[str, Any]:
    """创建一次审批请求;actions 为空时创建强制审批单(演示/手工暂停用)。"""
    settings = get_settings()
    timeout = settings.approval_timeout_sec if timeout_sec is None else timeout_sec
    now = datetime.now(UTC)
    expires_at = now + timedelta(seconds=timeout)
    request_id = uuid4()
    incident_uuid = UUID(str(incident_id))

    approval_ids: list[str] = []
    if actions:
        for action in actions:
            action_id = UUID(str(action["action_id"]))
            row = Approval(
                incident_id=incident_uuid,
                action_id=action_id,
                request_id=request_id,
                requested_by=requested_by,
                requested_at=now,
                expires_at=expires_at,
                status="pending",
            )
            session.add(row)
            approval_ids.append(str(row.id))
            await session.execute(
                update(ToolAction)
                .where(ToolAction.id == action_id)
                .values(status="pending_approval")
            )
    else:
        # 强制审批没有对应动作,仍落一条审批单,保证 SSE/审计/超时链路一致
        row = Approval(
            incident_id=incident_uuid,
            request_id=request_id,
            requested_by=requested_by,
            requested_at=now,
            expires_at=expires_at,
            status="pending",
        )
        session.add(row)
        approval_ids.append(str(row.id))

    await session.flush()
    detail = {
        "request_id": str(request_id),
        "requested_by": requested_by,
        "expires_at": _iso(expires_at),
        "approval_ids": approval_ids,
        "actions": actions,
    }
    await write_audit(
        session,
        actor=requested_by,
        event_type=REQUESTED_EVENT,
        incident_id=incident_uuid,
        detail=detail,
    )
    return detail


def _edited_args(edited: dict[str, Any] | None, action: ToolAction) -> dict[str, Any] | None:
    """解析编辑内容:支持按 action_id 精确覆盖,单动作时允许直接给 args。"""
    if not isinstance(edited, dict):
        return None
    entries = edited.get("actions")
    if isinstance(entries, list):
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            if str(entry.get("action_id")) != str(action.id):
                continue
            args = entry.get("args")
            return args if isinstance(args, dict) else None
    args = edited.get("args")
    return args if isinstance(args, dict) else None


async def _apply_action_decision(
    session: AsyncSession,
    approval: Approval,
    *,
    decision: str,
    edited: dict[str, Any] | None,
) -> None:
    action = await session.get(ToolAction, approval.action_id)
    if action is None:
        return
    if decision in APPROVABLE_DECISIONS:
        values: dict[str, Any] = {"status": "approved"}
        merged = _edited_args(edited, action) if decision == DECISION_EDIT else None
        if merged is not None:
            values["args"] = merged
        await session.execute(update(ToolAction).where(ToolAction.id == action.id).values(**values))
    else:
        await session.execute(
            update(ToolAction).where(ToolAction.id == action.id).values(status="rejected")
        )


async def decide_approval(
    session: AsyncSession,
    request_id: UUID | str,
    *,
    decision: str,
    approver: str | None,
    comment: str | None = None,
    edited: dict[str, Any] | None = None,
    source: str = "api",
) -> dict[str, Any]:
    """对一次审批请求整组决策;仅 pending 行可迁移,重复调用幂等返回。"""
    if decision not in VALID_DECISIONS:
        raise InvalidDecision(f"非法决策:{decision}")

    rows = list(
        (
            await session.execute(
                select(Approval)
                .where(Approval.request_id == UUID(str(request_id)))
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        raise ApprovalNotFound(f"审批请求不存在:{request_id}")

    now = datetime.now(UTC)
    pending = [row for row in rows if row.status == "pending"]
    if not pending:
        first = rows[0]
        return {
            "request_id": str(request_id),
            "incident_id": str(first.incident_id) if first.incident_id else None,
            "decision": first.decision,
            "approver": first.decided_by,
            "comment": first.reason,
            "edited": first.edited_payload,
            "status": first.status,
            "action_ids": [str(row.action_id) for row in rows if row.action_id],
            "applied": False,
            "idempotent": True,
        }

    target = {
        DECISION_APPROVE: "approved",
        DECISION_EDIT: "approved",
        DECISION_REJECT: "rejected",
        DECISION_TERMINATE: "terminated",
    }[decision]
    action_ids: list[str] = []
    for row in pending:
        row.status = target
        row.decision = decision
        row.decided_by = approver
        row.reason = comment
        row.edited_payload = edited
        row.decided_at = now
        if row.action_id:
            action_ids.append(str(row.action_id))
            await _apply_action_decision(session, row, decision=decision, edited=edited)

    await write_audit(
        session,
        actor=approver or "unknown",
        event_type=DECIDED_EVENT,
        incident_id=rows[0].incident_id,
        detail={
            "request_id": str(request_id),
            "decision": decision,
            "approver": approver,
            "comment": comment,
            "edited": edited,
            "action_ids": action_ids,
            "status": target,
            "source": source,
            "decided_at": _iso(now),
        },
    )
    return {
        "request_id": str(request_id),
        "incident_id": str(rows[0].incident_id) if rows[0].incident_id else None,
        "decision": decision,
        "approver": approver,
        "comment": comment,
        "edited": edited,
        "status": target,
        "action_ids": action_ids,
        "applied": True,
        "idempotent": False,
    }


async def latest_request(session: AsyncSession, incident_id: UUID | str) -> dict[str, Any] | None:
    """该事故最近一次审批请求(不论状态),用于 interrupt 重入时复用同一 request_id。

    LangGraph 恢复时会从节点开头重新执行;挂起前创建的审批单必须能被再次找到,
    否则会生成第二份审批单并错过 resume 值。
    """
    rows = (
        (
            await session.execute(
                select(Approval)
                .where(
                    Approval.incident_id == UUID(str(incident_id)),
                    Approval.request_id.is_not(None),
                )
                .order_by(Approval.requested_at.desc(), Approval.id.desc())
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return None
    request_id = rows[0].request_id
    group = [row for row in rows if row.request_id == request_id]
    actions: list[dict[str, Any]] = []
    for row in group:
        if row.action_id is None:
            continue
        action = await session.get(ToolAction, row.action_id)
        if action is not None:
            actions.append(_action_payload(action))
    return {
        "request_id": str(request_id),
        "requested_by": group[0].requested_by,
        "expires_at": _iso(group[0].expires_at),
        "approval_ids": [str(row.id) for row in group],
        "actions": actions,
        "status": group[0].status,
        "decision": group[0].decision,
        "decided_by": group[0].decided_by,
        "reason": group[0].reason,
    }


async def find_pending_by_action(
    session: AsyncSession, incident_id: UUID | str, action_id: UUID | str
) -> Approval | None:
    """按动作 id 定位最近一条待审审批单(对应 README 的 approvals/{action_id} 路由)。"""
    return (
        await session.execute(
            select(Approval)
            .where(
                Approval.incident_id == UUID(str(incident_id)),
                Approval.action_id == UUID(str(action_id)),
                Approval.status == "pending",
            )
            .order_by(Approval.requested_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def list_approvals(session: AsyncSession, incident_id: UUID | str) -> list[dict[str, Any]]:
    rows = (
        (
            await session.execute(
                select(Approval)
                .where(Approval.incident_id == UUID(str(incident_id)))
                .order_by(Approval.requested_at.asc(), Approval.id.asc())
            )
        )
        .scalars()
        .all()
    )
    return [
        {
            "id": str(row.id),
            "request_id": str(row.request_id) if row.request_id else None,
            "action_id": str(row.action_id) if row.action_id else None,
            "status": row.status,
            "requested_by": row.requested_by,
            "requested_at": _iso(row.requested_at),
            "expires_at": _iso(row.expires_at),
            "decided_by": row.decided_by,
            "decision": row.decision,
            "edited_payload": row.edited_payload,
            "reason": row.reason,
            "decided_at": _iso(row.decided_at),
        }
        for row in rows
    ]
