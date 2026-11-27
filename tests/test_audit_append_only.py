"""audit_log 必须在数据库层拒绝任何改写。"""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from src.db.session import SessionFactory, engine


async def _insert_audit_row() -> int:
    async with SessionFactory() as session:
        row_id = (
            await session.execute(
                text(
                    "INSERT INTO audit_log (actor, event_type, detail) "
                    "VALUES ('pytest', 'test.append_only', '{}'::jsonb) RETURNING id"
                )
            )
        ).scalar_one()
        await session.commit()
        return row_id


async def test_audit_log_rejects_update() -> None:
    row_id = await _insert_audit_row()
    with pytest.raises(DBAPIError):
        async with SessionFactory() as session:
            await session.execute(
                text("UPDATE audit_log SET actor = 'hacked' WHERE id = :id"), {"id": row_id}
            )
            await session.commit()


async def test_audit_log_rejects_delete() -> None:
    row_id = await _insert_audit_row()
    with pytest.raises(DBAPIError):
        async with SessionFactory() as session:
            await session.execute(text("DELETE FROM audit_log WHERE id = :id"), {"id": row_id})
            await session.commit()


async def test_app_role_lacks_audit_write_privilege() -> None:
    async with engine.connect() as conn:
        current_user = await conn.scalar(text("SELECT current_user"))
        if not str(current_user).endswith("_app"):
            pytest.skip(f"当前连接非应用角色({current_user}),权限断言仅在应用角色下成立")
        for privilege in ("UPDATE", "DELETE", "TRUNCATE"):
            granted = await conn.scalar(
                text(f"SELECT has_table_privilege(current_user, 'audit_log', '{privilege}')")
            )
            assert granted is False, f"应用角色不应拥有 audit_log 的 {privilege} 权限"
        assert await conn.scalar(
            text("SELECT has_table_privilege(current_user, 'audit_log', 'INSERT')")
        )
