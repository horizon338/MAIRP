"""事故控制面:创建 / 查询 / SSE stub。"""

from uuid import UUID

from fastapi import APIRouter, status
from fastapi.responses import StreamingResponse

from src.api.deps import SessionDep, get_incident_or_404
from src.api.schemas import IncidentCreate, IncidentRead
from src.api.sse import incident_event_stream
from src.db.models import AuditLog, Incident

router = APIRouter(prefix="/incidents", tags=["incidents"])


@router.post("", response_model=IncidentRead, status_code=status.HTTP_201_CREATED)
async def create_incident(payload: IncidentCreate, session: SessionDep) -> Incident:
    incident = Incident(
        title=payload.title,
        severity=payload.severity,
        status="open",
        source=payload.source,
        payload=payload.payload,
        slack_channel=payload.slack_channel,
    )
    session.add(incident)
    await session.flush()
    session.add(
        AuditLog(
            actor="api",
            event_type="incident.created",
            incident_id=incident.id,
            detail={
                "title": incident.title,
                "severity": incident.severity,
                "source": incident.source,
            },
        )
    )
    await session.commit()
    await session.refresh(incident)
    return incident


@router.get("/{incident_id}", response_model=IncidentRead)
async def get_incident(incident_id: UUID, session: SessionDep) -> Incident:
    return await get_incident_or_404(session, incident_id)


@router.get("/{incident_id}/stream")
async def stream_incident(incident_id: UUID, session: SessionDep) -> StreamingResponse:
    await get_incident_or_404(session, incident_id)
    return StreamingResponse(
        incident_event_stream(incident_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
