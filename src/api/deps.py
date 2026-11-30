"""控制面路由共用依赖。"""

from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from src.db.models import Incident
from src.db.session import get_session

SessionDep = Annotated[AsyncSession, Depends(get_session)]


async def get_incident_or_404(session: AsyncSession, incident_id: UUID) -> Incident:
    incident = await session.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="事故不存在")
    return incident
