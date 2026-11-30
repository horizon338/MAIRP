"""编排图控制:启动/续跑、审批注入、状态查询。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, status

from src.api.deps import SessionDep, get_incident_or_404
from src.api.schemas import ResumeRequest, RunState
from src.graph.runner import (
    GraphNotStarted,
    NoPendingInterrupt,
    advance,
    state_summary,
    submit_resume,
    thread_config,
)
from src.graph.runtime import get_graph

router = APIRouter(prefix="/incidents/{incident_id}", tags=["runs"])

DelayQuery = Annotated[
    int, Query(ge=0, le=60000, description="节点人为延迟(毫秒),用于验证 kill 后恢复")
]


@router.post("/analyze", response_model=RunState)
async def analyze_incident(
    incident_id: UUID,
    session: SessionDep,
    require_approval: bool = Query(False, description="true 时在审批闸门 interrupt,等待 resume"),
    node_delay_ms: DelayQuery = 0,
) -> RunState:
    """启动或续跑编排;已完成/等待审批时幂等返回当前状态。"""
    incident = await get_incident_or_404(session, incident_id)
    graph = await get_graph()
    snapshot = await advance(
        graph,
        incident,
        require_approval=require_approval,
        node_delay_ms=node_delay_ms,
    )
    return RunState(**state_summary(incident_id, snapshot))


@router.post("/resume", response_model=RunState)
async def resume_incident(
    incident_id: UUID,
    payload: ResumeRequest,
    session: SessionDep,
    node_delay_ms: DelayQuery = 0,
) -> RunState:
    """Command(resume) 注入通道:把审批结果送回等待中的图。"""
    await get_incident_or_404(session, incident_id)
    graph = await get_graph()
    try:
        snapshot = await submit_resume(
            graph,
            incident_id,
            payload.model_dump(exclude_none=True),
            node_delay_ms=node_delay_ms,
        )
    except (GraphNotStarted, NoPendingInterrupt) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=f"当前无法 resume:{exc}"
        ) from exc
    return RunState(**state_summary(incident_id, snapshot))


@router.get("/state", response_model=RunState)
async def get_run_state(
    incident_id: UUID,
    session: SessionDep,
) -> RunState:
    """只读查询图状态;未启动时 phase=new。"""
    await get_incident_or_404(session, incident_id)
    graph = await get_graph()
    snapshot = await graph.aget_state(thread_config(incident_id))
    return RunState(**state_summary(incident_id, snapshot))
