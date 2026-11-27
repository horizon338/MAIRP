"""初始化应用角色与最小权限(幂等,可重复执行)。

职责:
- 创建应用角色(默认 mairp_app),只授予业务所需的最小权限;
- 表/序列默认权限:后续迁移建出的新表自动继承;
- audit_log 收回 UPDATE / DELETE / TRUNCATE,write-once 由权限与触发器双保险。

用法(需 owner 角色 + 数据库已迁移):
    python -m src.db.bootstrap
"""

import asyncio
import re

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from src.settings import get_settings

_IDENT = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def _ident(name: str) -> str:
    if not _IDENT.match(name):
        raise ValueError(f"非法标识符: {name!r}")
    return f'"{name}"'


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


async def bootstrap(admin_url: str, app_user: str, app_password: str) -> None:
    role = _ident(app_user)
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
    finally:
        await engine.dispose()


def main() -> None:
    settings = get_settings()
    asyncio.run(
        bootstrap(settings.admin_database_url, settings.app_db_user, settings.app_db_password)
    )


if __name__ == "__main__":
    main()
