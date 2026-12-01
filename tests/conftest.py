"""测试公共夹具:直连 ASGI 应用(需先 alembic upgrade + 应用角色初始化)。"""

import asyncio
import os
import sys
from collections.abc import AsyncIterator

# 测试禁止访问远程模型:即使本地 .env 配置了 LLM,也强制走确定性规则
os.environ["MAIRP_LLM_MODE"] = "off"

# psycopg 异步驱动在 Windows 上不支持 ProactorEventLoop,必须先于 pytest-asyncio 建循环切换
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

import pytest  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy import delete, text  # noqa: E402

from src.api.main import app  # noqa: E402
from src.db.models import Artifact, Incident  # noqa: E402
from src.db.session import SessionFactory  # noqa: E402
from src.graph.runtime import dispose_graph  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
async def _dispose_graph_pool() -> AsyncIterator[None]:
    yield
    await dispose_graph()


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture
async def created_incidents() -> AsyncIterator[list]:
    """收集用例创建的事故 id,结束后清理(审计日志按设计保留)。"""
    ids: list = []
    yield ids
    if ids:
        async with SessionFactory() as session:
            await session.execute(delete(Artifact).where(Artifact.incident_id.in_(ids)))
            await session.execute(delete(Incident).where(Incident.id.in_(ids)))
            for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
                await session.execute(
                    text(f"DELETE FROM langgraph.{table} WHERE thread_id = ANY(:ids)"),
                    {"ids": [str(i) for i in ids]},
                )
            await session.commit()
