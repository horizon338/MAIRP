"""控制面 API 契约。"""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class IncidentCreate(BaseModel):
    title: str = Field(min_length=1, max_length=500)
    severity: int = Field(ge=1, le=3, description="1=SEV-1,2=SEV-2,3=SEV-3")
    source: str = "manual"
    payload: dict[str, Any] | None = None
    slack_channel: str | None = None


class IncidentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    severity: int
    status: str
    source: str | None
    slack_channel: str | None
    created_at: datetime
    resolved_at: datetime | None
