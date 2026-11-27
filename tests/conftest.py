"""测试公共夹具:直连 ASGI 应用(需先 alembic upgrade + 应用角色初始化)。"""

from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete

from src.api.main import app
from src.db.models import Incident
from src.db.session import SessionFactory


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
            await session.execute(delete(Incident).where(Incident.id.in_(ids)))
            await session.commit()
