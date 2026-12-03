"""pgvector 检索:确定性本地向量 + 带 provenance 的 top-k 结果。

- embedding 走可插拔的 `embed_text`:测试与回放使用确定性本地向量,不出网;
- 真实模型 embedding 只需替换 `embed_text` 的实现,`similar` / `retrieve` 契约不变;
- `provenance` 记录来源与抓取时间,检索结果可溯源,不会变成无出处的"记忆"。
"""

import hashlib
import math
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from src.context.redactor import redact_text
from src.db.session import SessionFactory

EMBEDDING_DIM = 256
DEFAULT_TOP_K = 3
_WORD = re.compile(r"[a-z0-9_]+")
_CJK = re.compile(r"[\u4e00-\u9fff]")


@dataclass(frozen=True)
class RetrievedChunk:
    chunk_id: str
    kind: str
    title: str
    summary: str
    source: str | None
    provenance: dict[str, Any] = field(default_factory=dict)
    score: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _tokens(text: str) -> list[str]:
    """ASCII 单词 + 中文单字与双字,兼顾中英文语料。"""
    lowered = (text or "").lower()
    tokens = list(_WORD.findall(lowered))
    chars = _CJK.findall(lowered)
    tokens.extend(chars)
    tokens.extend(chars[index] + chars[index + 1] for index in range(len(chars) - 1))
    return tokens


def embed_text(text: str, *, dim: int = EMBEDDING_DIM) -> list[float]:
    """基于 token 哈希的确定性向量:L2 归一化,同输入永远同向量。"""
    vector = [0.0] * dim
    for token in _tokens(text):
        digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
        value = int.from_bytes(digest, "big")
        index = value % dim
        vector[index] += 1.0 if value & 1 else -1.0
    norm = math.sqrt(sum(item * item for item in vector))
    if norm == 0.0:
        vector[0] = 1.0
        return vector
    return [item / norm for item in vector]


def vector_literal(vector: list[float]) -> str:
    """pgvector 的文本字面量,避免额外绑定参数类型。"""
    return "[" + ",".join(f"{item:.6f}" for item in vector) + "]"


async def similar(session, query_text: str, *, top_k: int = DEFAULT_TOP_K) -> list[RetrievedChunk]:
    """按余弦距离返回 top-k 知识块;无结果或空查询返回空列表。"""
    if top_k <= 0 or not (query_text or "").strip():
        return []
    literal = vector_literal(embed_text(query_text))
    rows = await session.execute(
        text(
            """
            SELECT id, kind, title, summary, source, provenance,
                   1 - (embedding <=> CAST(:vec AS vector)) AS score
            FROM knowledge_chunks
            ORDER BY embedding <=> CAST(:vec AS vector)
            LIMIT :top_k
            """
        ),
        {"vec": literal, "top_k": top_k},
    )
    return [
        RetrievedChunk(
            chunk_id=str(row.id),
            kind=row.kind,
            title=row.title,
            summary=row.summary,
            source=row.source,
            provenance=row.provenance or {},
            score=round(float(row.score or 0.0), 6),
        )
        for row in rows
    ]


async def retrieve(query_text: str, *, top_k: int = DEFAULT_TOP_K) -> list[RetrievedChunk]:
    """只读检索入口:检索层不可用时安全降级为空,不阻塞主调查流程。"""
    try:
        async with SessionFactory() as session:
            return await similar(session, query_text, top_k=top_k)
    except SQLAlchemyError:
        return []


def render_retrieved(chunks: list[RetrievedChunk]) -> str:
    """检索结果渲染:带 source / provenance,便于模型与审计对照。

    知识库文本同样属于"进入上下文"的内容,统一过 redactor,
    避免历史事故记录里残留的手机号/凭据被带进新事故上下文。
    """
    if not chunks:
        return "- 无相似历史"
    lines = []
    for chunk in chunks:
        source = (chunk.provenance or {}).get("source") or chunk.source or "unknown"
        fetched_at = (chunk.provenance or {}).get("fetched_at") or "unknown"
        title = redact_text(chunk.title)
        summary = redact_text(chunk.summary)
        lines.append(
            f"- [{chunk.kind}] {title}(source={source}, fetched_at={fetched_at}, "
            f"score={chunk.score:.3f}):{summary}"
        )
    return "\n".join(lines)
