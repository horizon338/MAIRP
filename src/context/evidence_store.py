"""上下文治理:证据库最小实现(W3)。

原则(README §5.2):
- 工具原始输出不直接进 Agent 上下文,落 artifacts 表并计算 sha256;
- 上下文只保留 evidence_id + 摘要;
- 任何 claim 必须挂至少一个真实存在的 evidence_id,校验不过的不进 facts。
"""

import hashlib
from dataclasses import asdict, dataclass
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.context.redactor import redact_text
from src.db.models import Artifact


@dataclass(frozen=True)
class Evidence:
    evidence_id: str
    kind: str
    source: str
    summary: str
    sha256: str

    def as_dict(self) -> dict[str, str]:
        return asdict(self)


def sha256_text(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def record_artifact(
    session: AsyncSession,
    *,
    incident_id: str | UUID,
    kind: str,
    source: str,
    raw: str,
    summary: str,
    created_by: str,
) -> Evidence:
    """写一条证据;content_ref 记录回放 URI + 摘要哈希,原文件存储留给真实工具接入。

    W3 使用固定回放数据,原始输出可随时用同一参数重放并重算 sha256;
    W8 接入真实只读工具后,content_ref 会替换为日志系统 / 对象存储地址。

    同一事故内 (source, sha256) 相同的证据复用已有记录:节点在 checkpoint
    落盘前崩溃时会被重跑,幂等写入避免证据链出现重复行。

    摘要进入上下文前统一脱敏;原始 raw 内容保留原样,便于溯源与重放。
    """
    digest = sha256_text(raw)
    safe_summary = redact_text(summary)
    incident_uuid = UUID(str(incident_id))
    existing = (
        await session.execute(
            select(Artifact)
            .where(
                Artifact.incident_id == incident_uuid,
                Artifact.sha256 == digest,
                Artifact.source == source,
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if existing is not None:
        return Evidence(
            evidence_id=str(existing.id),
            kind=existing.kind,
            source=existing.source or source,
            # 兼容 W6 之前写入的未脱敏摘要:幂等复用也要再脱敏一次
            summary=redact_text(existing.summary) if existing.summary else safe_summary,
            sha256=existing.sha256 or digest,
        )

    evidence_id = uuid4()
    session.add(
        Artifact(
            id=evidence_id,
            incident_id=incident_uuid,
            kind=kind,
            content_ref=f"mock://{source}#sha256={digest}",
            summary=safe_summary,
            source=source,
            sha256=digest,
            created_by=created_by,
        )
    )
    await session.flush()
    return Evidence(
        evidence_id=str(evidence_id),
        kind=kind,
        source=source,
        summary=safe_summary,
        sha256=digest,
    )


async def existing_evidence_ids(
    session: AsyncSession, incident_id: str | UUID, evidence_ids: list[str]
) -> set[str]:
    """返回该事故下真实存在的证据 id(非法 UUID 与非本事故证据都不算)。"""
    parsed: list[UUID] = []
    for raw_id in evidence_ids:
        try:
            parsed.append(UUID(str(raw_id)))
        except ValueError:
            continue
    if not parsed:
        return set()
    rows = await session.execute(
        select(Artifact.id).where(
            Artifact.incident_id == UUID(str(incident_id)),
            Artifact.id.in_(parsed),
        )
    )
    return {str(row) for row in rows.scalars()}


async def partition_claims(
    session: AsyncSession,
    incident_id: str | UUID,
    claims: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """按引用校验拆分 claim:evidence 必须非空且全部存在于本事故证据库。"""
    all_ids = sorted({str(eid) for claim in claims for eid in claim.get("evidence_ids") or []})
    valid = await existing_evidence_ids(session, incident_id, all_ids)

    kept: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    for claim in claims:
        evidence_ids = [str(eid) for eid in claim.get("evidence_ids") or []]
        if evidence_ids and all(eid in valid for eid in evidence_ids):
            kept.append(claim)
        else:
            dropped.append(claim)
    return kept, dropped
