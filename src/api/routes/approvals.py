"""W7 审批 API:按动作 id 提交批准 / 驳回 / 编辑,并查询审批单。"""

from uuid import UUID

from fastapi import APIRouter, HTTPException, status

from src.api.deps import SessionDep, get_incident_or_404
from src.api.schemas import ApprovalDecision, ApprovalRead, RunState
from src.approvals.service import find_pending_by_action, list_approvals
from src.graph.runner import (
    GraphNotStarted,
    NoPendingInterrupt,
    state_summary,
    submit_resume,
    thread_config,
)
from src.graph.runtime import get_graph

router = APIRouter(prefix="/incidents/{incident_id}/approvals", tags=["approvals"])


@router.get("", response_model=list[ApprovalRead])
async def get_approvals(incident_id: UUID, session: SessionDep) -> list[dict]:
    """列出该事故全部审批单(按请求时间排序)。"""
    await get_incident_or_404(session, incident_id)
    return await list_approvals(session, incident_id)


@router.post("/{action_id}", response_model=RunState)
async def decide_action(
    incident_id: UUID,
    action_id: UUID,
    payload: ApprovalDecision,
    session: SessionDep,
) -> RunState:
    """按动作 id 审批:先校验该动作确实在等待审批,再走统一 resume 通道。"""
    await get_incident_or_404(session, incident_id)
    approval = await find_pending_by_action(session, incident_id, action_id)
    if approval is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="该动作没有等待中的审批请求"
        )

    graph = await get_graph()
    snapshot = await graph.aget_state(thread_config(incident_id))
    pending = snapshot.interrupts[0].value if snapshot.interrupts else None
    if not isinstance(pending, dict) or pending.get("request_id") != str(approval.request_id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="审批请求已失效或图不在等待态"
        )

    try:
        snapshot = await submit_resume(graph, incident_id, payload.model_dump(exclude_none=True))
    except (GraphNotStarted, NoPendingInterrupt) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=f"当前无法 resume:{exc}"
        ) from exc
    return RunState(**state_summary(incident_id, snapshot))
