"""W3 验收:Mock MCP 只读工具、结构化分诊、可溯源证据链与引用校验。"""

import hashlib
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from src.context.evidence_store import partition_claims, record_artifact
from src.db.models import Artifact, Incident
from src.db.session import SessionFactory
from src.graph.runner import initial_state
from src.tools.client import MockMCPClient
from src.tools.mock_mcp.fixtures import DEFAULT_SCENARIO


async def _create_incident(
    client: AsyncClient,
    created: list,
    *,
    scenario: str,
    services: list[str],
    severity: int = 2,
    title: str = "W3 只读侦查用例",
) -> str:
    resp = await client.post(
        "/api/v1/incidents",
        json={
            "title": title,
            "severity": severity,
            "payload": {"scenario": scenario, "services": services},
        },
    )
    assert resp.status_code == 201
    incident_id = resp.json()["id"]
    created.append(incident_id)
    return incident_id


async def test_mock_mcp_exposes_only_readonly_tools() -> None:
    async with MockMCPClient() as client:
        assert await client.list_tools() == ["get_traces", "query_metrics", "search_logs"]

        metrics = await client.call(
            "query_metrics", {"service": "db", "scenario": "db_pool_exhausted"}
        )
        assert metrics.payload["metrics"]["connections_used"] == 100

        empty = await client.call(
            "query_metrics", {"service": "cache", "scenario": "db_pool_exhausted"}
        )
        assert empty.payload["error"] == "no_data"

        with pytest.raises(ValueError):
            await client.call("restart_service", {})


async def test_triage_and_investigator_build_traceable_evidence_chain(
    client: AsyncClient, created_incidents: list
) -> None:
    incident_id = await _create_incident(
        client,
        created_incidents,
        scenario="db_pool_exhausted",
        services=["api", "db"],
        title="API 大面积 5xx",
    )

    run = await client.post(f"/api/v1/incidents/{incident_id}/analyze")
    assert run.status_code == 200
    body = run.json()
    assert body["completed"] is True
    assert body["phase"] == "resolved"

    # 结构化分诊:推荐等级、影响面、疑似组件
    triage = body["triage"]
    assert triage["analyzer"] == "rules-v1"
    assert triage["recommended_severity"] == 1
    assert triage["suspected_components"][0] == "db"
    assert "错误率" in triage["impact_scope"]

    # 每个 fact / hypothesis 都必须挂真实存在的 evidence_id
    evidence_ids = {item["evidence_id"] for item in body["evidence"]}
    assert len(evidence_ids) == 5  # api/db 指标 + db/api 日志 + api 链路
    for fact in body["facts"]:
        assert "claim" in fact
        assert set(fact["evidence_ids"]) <= evidence_ids
    for hypothesis in body["hypotheses"]:
        assert set(hypothesis["evidence_ids"]) <= evidence_ids
        assert hypothesis["status"] in {"supported", "open"}
    assert any("连接池" in item["text"] for item in body["hypotheses"])

    # 证据落 PG,且 sha256 可由同一回放数据重算
    async with SessionFactory() as session:
        rows = (
            await session.execute(select(Artifact).where(Artifact.incident_id == UUID(incident_id)))
        ).scalars()
        artifacts = list(rows)
    assert {str(row.id) for row in artifacts} == evidence_ids
    assert all(row.sha256 and row.content_ref.startswith("mock://") for row in artifacts)

    async with MockMCPClient() as mcp:
        replay = await mcp.call("query_metrics", {"service": "db", "scenario": "db_pool_exhausted"})
    replay_digest = hashlib.sha256(replay.raw.encode("utf-8")).hexdigest()
    assert replay_digest in {row.sha256 for row in artifacts}

    # 证据链可通过 /state 复核
    state = await client.get(f"/api/v1/incidents/{incident_id}/state")
    assert state.json()["triage"]["suspected_components"] == ["db", "api"]

    # 幂等:再次 analyze 不会重复产证据
    again = await client.post(f"/api/v1/incidents/{incident_id}/analyze")
    assert again.json()["completed"] is True
    async with SessionFactory() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(Artifact)
            .where(Artifact.incident_id == UUID(incident_id))
        )
    assert count == len(evidence_ids)


async def test_unknown_evidence_claims_are_rejected(
    client: AsyncClient, created_incidents: list
) -> None:
    incident_id = await _create_incident(
        client, created_incidents, scenario="db_pool_exhausted", services=["api"]
    )

    async with SessionFactory() as session:
        kept, dropped = await partition_claims(
            session,
            incident_id,
            [
                {"claim": "引用不存在的证据", "evidence_ids": [str(uuid4())]},
                {"claim": "没有引用", "evidence_ids": []},
                {"claim": "非法 id", "evidence_ids": ["not-a-uuid"]},
            ],
        )

    assert kept == []
    assert len(dropped) == 3


async def test_rules_follow_fixture_signals_not_scenario_name(
    client: AsyncClient, created_incidents: list
) -> None:
    """换一个回放场景,分诊结论应由指标决定,而不是写死场景名。"""
    incident_id = await _create_incident(
        client,
        created_incidents,
        scenario="traffic_surge",
        services=["api", "db"],
        severity=3,
        title="搜索接口变慢",
    )

    body = (await client.post(f"/api/v1/incidents/{incident_id}/analyze")).json()
    assert body["triage"]["suspected_components"] == ["api"]
    assert body["triage"]["recommended_severity"] == 3
    assert any("CPU" in item["text"] for item in body["hypotheses"])
    assert not any("连接池" in item["text"] for item in body["hypotheses"])


async def test_same_artifact_is_idempotent(client: AsyncClient, created_incidents: list) -> None:
    """节点重跑或工具重放时,同一 (source, sha256) 只落一行。"""
    incident_id = await _create_incident(
        client, created_incidents, scenario="db_pool_exhausted", services=["api"]
    )
    raw = '{"tool": "query_metrics", "service": "api"}'

    async with SessionFactory() as session:
        first = await record_artifact(
            session,
            incident_id=incident_id,
            kind="metric",
            source="query_metrics/api",
            raw=raw,
            summary="第一次",
            created_by="agent:triage",
        )
        await session.commit()
    async with SessionFactory() as session:
        second = await record_artifact(
            session,
            incident_id=incident_id,
            kind="metric",
            source="query_metrics/api",
            raw=raw,
            summary="重跑",
            created_by="agent:triage",
        )
        await session.commit()

    assert second.evidence_id == first.evidence_id
    assert second.summary == "第一次"
    async with SessionFactory() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(Artifact)
            .where(Artifact.incident_id == UUID(incident_id))
        )
    assert count == 1


def test_initial_state_normalizes_malformed_payload() -> None:
    """payload 来自 webhook,非法类型不能把图初始化打挂。"""
    incident = Incident(
        id=uuid4(),
        title="非法载荷",
        severity=2,
        payload={"scenario": {"bad": 1}, "services": "api"},
    )
    state = initial_state(incident)

    assert state["scenario"] == DEFAULT_SCENARIO
    assert state["services"] == []
    assert state["triage"] is None
    assert state["evidence"] == []
