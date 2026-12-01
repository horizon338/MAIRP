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
    incident_id: str | UUID,
    detail: dict[str, Any] | None = None,
) -> None:
    session.add(
        AuditLog(
            actor=actor,
            event_type=event_type,
            incident_id=UUID(str(incident_id)),
            detail=detail or {},
        )
    )
