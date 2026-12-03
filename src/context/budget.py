"""token 预算:确定性估算 + 事故累计用量查询(W6)。

预算口径:
- 每 Agent 每轮:由 briefer 构造简报时按 `llm_round_token_budget` 压缩;
- 每事故全局:复用 `audit_log` 的 `llm.call.completed` 记账汇总,
  超限由 Supervisor 强制 escalate 并写审计,不依赖模型判断。
"""

import math
import re
from uuid import UUID

from sqlalchemy import Integer, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.db.models import AuditLog
from src.db.session import SessionFactory

LLM_CALL_EVENT = "llm.call.completed"
_CJK = re.compile(r"[\u4e00-\u9fff]")


def estimate_tokens(text: str) -> int:
    """确定性 token 估算:CJK 字符按 1 个 token,其余按 4 字符 1 个 token。"""
    if not text:
        return 0
    cjk = len(_CJK.findall(text))
    other = len(text) - cjk
    return cjk + max(1, math.ceil(other / 4)) if other else cjk


def over_incident_budget(used: int, budget: int) -> bool:
    """预算判定:达到或超过上限即视为超限(预算 <=0 时不启用)。"""
    if budget <= 0:
        return False
    return used >= budget


def fit_chars(text: str, max_tokens: int) -> str:
    """按 token 预算硬截断文本;CJK 最坏情况 1 字符 = 1 token。"""
    if max_tokens <= 0:
        return ""
    if estimate_tokens(text) <= max_tokens:
        return text
    suffix = "…(已压缩)"
    if max_tokens <= len(suffix) + 1:
        return text[:max_tokens]
    return text[: max_tokens - len(suffix)] + suffix


async def incident_token_usage(session: AsyncSession, incident_id: str | UUID) -> int:
    """汇总该事故所有 LLM 调用的 prompt + completion token。"""
    prompt_tokens = func.coalesce(cast(AuditLog.detail["prompt_tokens"].astext, Integer), 0)
    completion_tokens = func.coalesce(cast(AuditLog.detail["completion_tokens"].astext, Integer), 0)
    stmt = select(func.coalesce(func.sum(prompt_tokens + completion_tokens), 0)).where(
        AuditLog.incident_id == UUID(str(incident_id)),
        AuditLog.event_type == LLM_CALL_EVENT,
    )
    return int(await session.scalar(stmt) or 0)


async def usage_for_incident(incident_id: str | UUID) -> int:
    """便捷入口:独立会话查询事故累计 token,供 Supervisor 熔断判断。"""
    async with SessionFactory() as session:
        return await incident_token_usage(session, incident_id)
