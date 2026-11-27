"""告警 webhook 入口(W1 stub:直接建事故;后续接 PagerDuty 签名校验与事件解析)。"""

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.schemas import IncidentRead
from src.db.models import AuditLog, Incident
from src.db.session import get_session

router = APIRouter(prefix="/webhooks", tags=["webhooks"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]

_SEVERITY_BY_NAME = {"critical": 1, "error": 2, "warning": 3, "info": 3}


def _coerce_severity(raw: Any) -> int:
    if isinstance(raw, bool):
        return 3
    if isinstance(raw, int):
        return min(max(raw, 1), 3)
    return _SEVERITY_BY_NAME.get(str(raw).lower(), 3)


@router.post("/alerts", response_model=IncidentRead, status_code=status.HTTP_201_CREATED)
async def receive_alert(
    body: Annotated[dict[str, Any], Body(description="告警原始载荷(结构待接入方确定)")],
    session: SessionDep,
) -> Incident:
    incident = Incident(
        title=str(body.get("title") or body.get("summary") or "未命名告警"),
        severity=_coerce_severity(body.get("severity")),
        status="open",
        source="webhook",
        payload=body,
    )
    session.add(incident)
    await session.flush()
    session.add(
        AuditLog(
            actor="webhook",
            event_type="incident.created",
            incident_id=incident.id,
            detail={"source": "webhook", "severity": incident.severity},
        )
    )
    await session.commit()
    await session.refresh(incident)
    return incident
