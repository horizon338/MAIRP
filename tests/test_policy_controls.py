"""W8 kill switch 与动作限额:DB 持久化的全局控制。"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from src.db.models import ActionRateLimit, Incident
from src.db.session import SessionFactory
from src.policy.controls import (
    check_rate_limit,
    is_killed,
    kill,
    record_action,
    unkill,
)


async def _create_incident() -> str:
    async with SessionFactory() as session:
        incident = Incident(title="W8 限额测试", severity=2)
        session.add(incident)
        await session.commit()
        await session.refresh(incident)
        return str(incident.id)


async def _cleanup_incident(incident_id: str) -> None:
    from sqlalchemy import delete

    from src.db.models import Artifact

    async with SessionFactory() as session:
        await session.execute(delete(Artifact).where(Artifact.incident_id == incident_id))
        await session.execute(delete(Incident).where(Incident.id == incident_id))
        await session.commit()


class TestKillSwitch:
    async def test_default_not_killed(self) -> None:
        async with SessionFactory() as session:
            assert not await is_killed(session)

    async def test_kill_and_unkill(self) -> None:
        async with SessionFactory() as session:
            await kill(session, reason="测试激活", killed_by="test")
            await session.commit()
            assert await is_killed(session)

            await unkill(session, unkill_by="test")
            await session.commit()
            assert not await is_killed(session)

    async def test_kill_writes_audit(self) -> None:
        from sqlalchemy import select

        from src.db.models import AuditLog

        async with SessionFactory() as session:
            await kill(session, reason="审计测试", killed_by="test")
            await session.commit()
            rows = await session.execute(
                select(AuditLog).where(AuditLog.event_type == "policy.kill_switch")
            )
            events = list(rows.scalars().all())
            assert any(e.detail.get("action") == "kill" for e in events)

            await unkill(session, unkill_by="test")
            await session.commit()


class TestRateLimit:
    async def test_empty_window_allows(self) -> None:
        incident_id = await _create_incident()
        try:
            async with SessionFactory() as session:
                result = await check_rate_limit(session, incident_id)
                assert result["allowed"]
                assert result["incident_count"] == 0
        finally:
            await _cleanup_incident(incident_id)

    async def test_incident_limit_exceeded(self) -> None:
        incident_id = await _create_incident()
        try:
            async with SessionFactory() as session:
                # 写入 20 条记录(默认限额 20)
                for _ in range(20):
                    await record_action(session, incident_id, tool="scale_db_pool", risk_level=2)
                await session.commit()

                result = await check_rate_limit(session, incident_id, max_per_incident=20)
                assert not result["allowed"]
                assert result["incident_count"] == 20
        finally:
            await _cleanup_incident(incident_id)

    async def test_global_limit_exceeded(self) -> None:
        incident_id = await _create_incident()
        try:
            async with SessionFactory() as session:
                before = await check_rate_limit(
                    session, incident_id, max_per_incident=200, max_global=10000
                )
                # 真实基线的全局记账会保留,断言相对增量而非写死总数
                for _ in range(100):
                    await record_action(session, incident_id, tool="scale_db_pool", risk_level=2)
                await session.commit()

                result = await check_rate_limit(
                    session, incident_id, max_per_incident=200, max_global=100
                )
                assert not result["allowed"]
                assert result["global_count"] == before["global_count"] + 100
        finally:
            await _cleanup_incident(incident_id)

    async def test_record_action_persists(self) -> None:
        incident_id = await _create_incident()
        try:
            async with SessionFactory() as session:
                await record_action(session, incident_id, tool="scale_db_pool", risk_level=2)
                await session.commit()

                from sqlalchemy import select

                rows = await session.execute(
                    select(ActionRateLimit).where(ActionRateLimit.incident_id == incident_id)
                )
                records = list(rows.scalars().all())
                assert len(records) == 1
                assert records[0].tool == "scale_db_pool"
                assert records[0].risk_level == 2
        finally:
            await _cleanup_incident(incident_id)

    async def test_old_records_leave_sliding_window(self) -> None:
        incident_id = await _create_incident()
        try:
            async with SessionFactory() as session:
                old = datetime.now(UTC) - timedelta(hours=2)
                for _ in range(20):
                    session.add(
                        ActionRateLimit(
                            incident_id=UUID(incident_id),
                            tool="scale_db_pool",
                            risk_level=2,
                            created_at=old,
                        )
                    )
                await session.commit()

                result = await check_rate_limit(session, incident_id, max_per_incident=20)
                assert result["allowed"]
                assert result["incident_count"] == 0

                await record_action(session, incident_id, tool="scale_db_pool", risk_level=2)
                await session.commit()
                current = await check_rate_limit(session, incident_id, max_per_incident=20)
                assert current["incident_count"] == 1
        finally:
            await _cleanup_incident(incident_id)

    async def test_no_incident_id_global_only(self) -> None:
        async with SessionFactory() as session:
            result = await check_rate_limit(session, None)
            assert result["allowed"]
            assert result["incident_count"] == 0
