"""LangGraph checkpoint 持久化(PostgreSQL,独立 schema)。

- 运行时用应用角色,只能读写 checkpoint 表;
- 建表(setup)只在 bootstrap 阶段用 owner 角色执行;
- Windows 上 psycopg 异步驱动要求 Selector 事件循环,见 src/server.py 与 tests/conftest.py。
"""

import re

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from src.settings import get_settings

_SCHEMA_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def _connect_kwargs(schema: str) -> dict:
    """让连接上的未限定表名都解析到 checkpoint schema。"""
    if not _SCHEMA_NAME.match(schema):
        raise ValueError(f"非法 checkpoint schema: {schema!r}")
    return {
        "autocommit": True,
        "prepare_threshold": 0,
        "row_factory": dict_row,
        "options": f"-c search_path={schema}",
    }


async def open_checkpointer(
    dsn: str | None = None, schema: str | None = None
) -> AsyncPostgresSaver:
    """为图运行创建连接池版 saver(调用方负责 close_checkpointer)。"""
    settings = get_settings()
    pool = AsyncConnectionPool(
        conninfo=dsn or settings.checkpoint_database_url,
        min_size=1,
        max_size=4,
        open=False,
        kwargs=_connect_kwargs(schema or settings.checkpoint_schema),
    )
    await pool.open(wait=True, timeout=15)
    return AsyncPostgresSaver(pool)


async def close_checkpointer(saver: AsyncPostgresSaver) -> None:
    conn = saver.conn
    if isinstance(conn, AsyncConnectionPool):
        await conn.close()


async def setup_checkpoint_tables(dsn: str | None = None, schema: str | None = None) -> None:
    """建表/升级 checkpoint schema。幂等;需 owner 角色(DDL 权限)。"""
    settings = get_settings()
    schema = schema or settings.checkpoint_schema
    async with await AsyncConnection.connect(
        dsn or settings.checkpoint_admin_database_url,
        connect_timeout=10,
        **_connect_kwargs(schema),
    ) as conn:
        await AsyncPostgresSaver(conn).setup()
