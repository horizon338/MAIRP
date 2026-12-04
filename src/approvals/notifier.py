"""W7 通知:mock IM 留痕 + 审计。

W7 不接真实 IM,只把「通知谁、通知什么、何时」落到 notifications 表与审计,
W11 接 Slack 时替换投递实现即可。
"""

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from src.db.audit import write_audit
from src.db.models import Notification
from src.settings import get_settings

NOTIFIED_EVENT = "notification.sent"
DEFAULT_CHANNEL = "mock_im"


async def notify_oncall(
    session: AsyncSession,
    *,
    incident_id: UUID | str,
    subject: str,
    body: str,
    reason: str,
    actor: str = "notifier",
) -> dict[str, Any]:
    """通知值班人;channel 固定 mock_im,status=sent 表示已投递到本地留痕。"""
    settings = get_settings()
    recipient = settings.oncall_recipient
    row = Notification(
        incident_id=UUID(str(incident_id)),
        channel=DEFAULT_CHANNEL,
        recipient=recipient,
        subject=subject,
        body=body,
        status="sent",
    )
    session.add(row)
    await session.flush()
    detail = {
        "notification_id": str(row.id),
        "channel": DEFAULT_CHANNEL,
        "recipient": recipient,
        "subject": subject,
        "reason": reason,
    }
    await write_audit(
        session,
        actor=actor,
        event_type=NOTIFIED_EVENT,
        incident_id=incident_id,
        detail=detail,
    )
    return detail
