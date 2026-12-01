"""工具结果落地:一次工具调用 = 一条 artifacts + 一条审计。"""

from sqlalchemy.ext.asyncio import AsyncSession

from src.context.evidence_store import Evidence, record_artifact
from src.db.audit import write_audit
from src.tools.client import ToolResult

TOOL_EVENT = "tool.call.completed"


async def capture_tool_result(
    session: AsyncSession,
    *,
    incident_id: str,
    agent: str,
    result: ToolResult,
    kind: str,
    summary: str,
) -> Evidence:
    """原始输出进 artifacts,上下文只保留 evidence_id + 摘要。"""
    evidence = await record_artifact(
        session,
        incident_id=incident_id,
        kind=kind,
        source=f"{result.payload.get('tool', result.name)}/{result.payload.get('service', '')}",
        raw=result.raw,
        summary=summary,
        created_by=agent,
    )
    await write_audit(
        session,
        actor=agent,
        event_type=TOOL_EVENT,
        incident_id=incident_id,
        detail={
            "tool": result.name,
            "args": result.args,
            "evidence_id": evidence.evidence_id,
            "sha256": evidence.sha256,
        },
    )
    return evidence
