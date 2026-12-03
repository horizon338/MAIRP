"""初始化应用角色与最小权限(幂等,可重复执行)。

职责:
- 创建应用角色(默认 mairp_app),只授予业务所需的最小权限;
- 表/序列默认权限:后续迁移建出的新表自动继承;
- audit_log 收回 UPDATE / DELETE / TRUNCATE,write-once 由权限与触发器双保险;
- LangGraph checkpoint:建 langgraph schema 与 checkpoint 表(owner 执行 DDL),应用角色只授 DML。

用法(需 owner 角色 + 数据库已迁移):
    python -m src.db.bootstrap
"""

import asyncio
import re
import sys

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from src.context.knowledge import sync_knowledge
from src.db.session import SessionFactory
from src.graph.checkpointer import setup_checkpoint_tables
from src.settings import get_settings

_IDENT = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def _ident(name: str) -> str:
    if not _IDENT.match(name):
        raise ValueError(f"非法标识符: {name!r}")
    return f'"{name}"'


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


async def bootstrap(
    admin_url: str,
    app_user: str,
    app_password: str,
    *,
    checkpoint_admin_url: str | None = None,
    checkpoint_schema: str = "langgraph",
) -> None:
    role = _ident(app_user)
    schema = _ident(checkpoint_schema)
    engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as conn:
            exists = await conn.scalar(
                text("SELECT 1 FROM pg_roles WHERE rolname = :name"), {"name": app_user}
            )
            if not exists:
                await conn.exec_driver_sql(
                    f"CREATE ROLE {role} LOGIN PASSWORD {_literal(app_password)}"
                )

            db_name = await conn.scalar(text("SELECT current_database()"))
            await conn.exec_driver_sql(f"GRANT CONNECT ON DATABASE {_ident(db_name)} TO {role}")
            await conn.exec_driver_sql(f"GRANT USAGE ON SCHEMA public TO {role}")

            await conn.exec_driver_sql(
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {role}"
            )
            await conn.exec_driver_sql(
                f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {role}"
            )
            await conn.exec_driver_sql(
                "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {role}"
            )
            await conn.exec_driver_sql(
                "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
                f"GRANT USAGE, SELECT ON SEQUENCES TO {role}"
            )

            audit_exists = await conn.scalar(text("SELECT to_regclass('public.audit_log')"))
            if audit_exists:
                await conn.exec_driver_sql(
                    f"REVOKE UPDATE, DELETE, TRUNCATE ON audit_log FROM {role}"
                )

            # LangGraph checkpoint:独立 schema,应用角色可读写但无 DDL 权限
            await conn.exec_driver_sql(f"CREATE SCHEMA IF NOT EXISTS {schema}")
            await conn.exec_driver_sql(f"GRANT USAGE ON SCHEMA {schema} TO {role}")
            await conn.exec_driver_sql(
                f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} "
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {role}"
            )
            await setup_checkpoint_tables(checkpoint_admin_url, checkpoint_schema)
            await conn.exec_driver_sql(
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {schema} TO {role}"
            )
    finally:
        await engine.dispose()


def main() -> None:
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    settings = get_settings()

    async def _run() -> None:
        await bootstrap(
            settings.admin_database_url,
            settings.app_db_user,
            settings.app_db_password,
            checkpoint_admin_url=settings.checkpoint_admin_database_url,
            checkpoint_schema=settings.checkpoint_schema,
        )
        # W6:内置知识库按内容哈希幂等写入,供 pgvector 检索
        async with SessionFactory() as session:
            inserted = await sync_knowledge(session)
            await session.commit()
        print(f"knowledge chunks synced: +{inserted}")

    asyncio.run(_run())


if __name__ == "__main__":
    main()
