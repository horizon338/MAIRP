"""审计写入(append-only):业务层唯一入口。"""

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from src.db.models import AuditLog


async def write_audit(
    session: AsyncSession,
    *,
    actor: str,
    event_type: str,
    incident_id: str | UUID | None,
    detail: dict[str, Any] | None = None,
) -> None:
    # W8:kill switch 等全局事件无事故 ID,允许 None
    session.add(
        AuditLog(
            actor=actor,
            event_type=event_type,
            incident_id=UUID(str(incident_id)) if incident_id is not None else None,
            detail=detail or {},
        )
    )
