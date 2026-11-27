"""SSE 推送(W1 为 stub:仅连接确认 + 心跳,后续接实时 Agent 进展)。"""

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import UUID

from src.settings import get_settings


def format_event(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


async def incident_event_stream(incident_id: UUID) -> AsyncIterator[str]:
    yield format_event(
        "connected",
        {"incident_id": str(incident_id), "ts": datetime.now(UTC).isoformat()},
    )
    heartbeat = get_settings().sse_heartbeat_sec
    while True:
        await asyncio.sleep(heartbeat)
        yield format_event("heartbeat", {"ts": datetime.now(UTC).isoformat()})
