"""SSE 推送:基于 audit_log 增量轮询,天然跨进程、无需内存广播。

连接建立时记录审计游标,之后只推送新事件(审批请求/决定、执行、结果等);
空闲时按 `sse_heartbeat_sec` 发心跳。轮询实现简单可靠,适合 W7 单实例控制面。
"""

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, select

from src.db.models import AuditLog
from src.db.session import SessionFactory
from src.settings import get_settings

POLL_INTERVAL_SEC = 1.0
BATCH_LIMIT = 100


def format_event(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


async def _max_audit_id(incident_id: UUID) -> int:
    async with SessionFactory() as session:
        value = await session.scalar(
            select(func.max(AuditLog.id)).where(AuditLog.incident_id == incident_id)
        )
    return int(value or 0)


async def _events_after(incident_id: UUID, cursor: int) -> list[dict]:
    async with SessionFactory() as session:
        rows = (
            (
                await session.execute(
                    select(AuditLog)
                    .where(AuditLog.incident_id == incident_id, AuditLog.id > cursor)
                    .order_by(AuditLog.id.asc())
                    .limit(BATCH_LIMIT)
                )
            )
            .scalars()
            .all()
        )
    return [
        {
            "id": row.id,
            "ts": row.ts.astimezone(UTC).isoformat() if row.ts else None,
            "event": row.event_type,
            "actor": row.actor,
            "detail": row.detail or {},
        }
        for row in rows
    ]


async def incident_event_stream(incident_id: UUID) -> AsyncIterator[str]:
    loop = asyncio.get_running_loop()
    # 先定游标再发 connected:避免客户端在握手期间错过已经落库的审批事件
    cursor = await _max_audit_id(incident_id)
    yield format_event(
        "connected",
        {"incident_id": str(incident_id), "ts": datetime.now(UTC).isoformat()},
    )

    heartbeat = get_settings().sse_heartbeat_sec
    last_emit = loop.time()
    while True:
        events = await _events_after(incident_id, cursor)
        for event in events:
            cursor = event["id"]
            yield format_event(event["event"] or "audit", event)
            last_emit = loop.time()
        if not events:
            now = loop.time()
            if now - last_emit >= heartbeat:
                yield format_event("heartbeat", {"ts": datetime.now(UTC).isoformat()})
                last_emit = now
            await asyncio.sleep(POLL_INTERVAL_SEC)
