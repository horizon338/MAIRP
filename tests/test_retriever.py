"""W6 pgvector 检索单测:确定性本地向量、幂等知识入库、top-k 带 provenance。"""

from src.context.knowledge import sync_knowledge
from src.context.retriever import (
    EMBEDDING_DIM,
    embed_text,
    render_retrieved,
    retrieve,
    similar,
    vector_literal,
)
from src.db.session import SessionFactory


def test_embedding_is_deterministic_and_normalized() -> None:
    first = embed_text("数据库连接池打满 too many connections")
    second = embed_text("数据库连接池打满 too many connections")
    assert first == second
    assert len(first) == EMBEDDING_DIM
    norm = sum(item * item for item in first) ** 0.5
    assert abs(norm - 1.0) < 1e-6
    assert first != embed_text("入口流量突增 CPU 饱和")


def test_embedding_handles_empty_text() -> None:
    vector = embed_text("")
    assert len(vector) == EMBEDDING_DIM
    assert vector[0] == 1.0
    assert vector_literal(vector).startswith("[1.000000,")


async def test_sync_knowledge_is_idempotent() -> None:
    async with SessionFactory() as session:
        await sync_knowledge(session)
        await session.commit()
    async with SessionFactory() as session:
        assert await sync_knowledge(session) == 0
        await session.commit()


async def test_similar_returns_top_k_with_provenance() -> None:
    async with SessionFactory() as session:
        await sync_knowledge(session)
        await session.commit()

    async with SessionFactory() as session:
        chunks = await similar(
            session,
            "数据库连接池打满 too many connections 连接槽耗尽",
            top_k=3,
        )

    assert 1 <= len(chunks) <= 3
    assert any("db-pool" in (chunk.source or "") for chunk in chunks)
    for chunk in chunks:
        assert chunk.provenance.get("source")
        assert chunk.score >= -1.0
    assert render_retrieved(chunks).startswith("- [")


async def test_similar_degrades_safely_for_empty_query() -> None:
    async with SessionFactory() as session:
        assert await similar(session, "   ", top_k=3) == []
        assert await similar(session, "任何内容", top_k=0) == []


async def test_retrieve_uses_own_session_and_returns_chunks() -> None:
    async with SessionFactory() as session:
        await sync_knowledge(session)
        await session.commit()
    chunks = await retrieve("入口流量突增 CPU 饱和 限流", top_k=2)
    assert isinstance(chunks, list)
    assert len(chunks) <= 2
