"""远程模型接入:配置解析、JSON 提取、LLM 路径与规则兜底。"""

import re
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from src.agents.llm import (
    LLMConfigError,
    LLMError,
    LLMResponse,
    extract_json_object,
    get_llm_client,
)
from src.db.models import AuditLog
from src.db.session import SessionFactory
from src.settings import Settings


class FakeLLM:
    """返回固定构造的 JSON,用于覆盖 LLM 路径而不出网。"""

    def __init__(self, factory=None, *, error: str | None = None) -> None:
        self._factory = factory
        self._error = error

    async def complete_json(self, *, system: str, user: str) -> LLMResponse:
        if self._error:
            raise LLMError(self._error)
        assert self._factory is not None
        return LLMResponse(
            data=self._factory(user),
            model="fake-model",
            prompt_tokens=12,
            completion_tokens=8,
        )


async def _create_incident(client: AsyncClient, created: list) -> str:
    resp = await client.post(
        "/api/v1/incidents",
        json={
            "title": "LLM 分诊用例",
            "severity": 2,
            "payload": {"scenario": "db_pool_exhausted", "services": ["api", "db"]},
        },
    )
    assert resp.status_code == 201
    incident_id = resp.json()["id"]
    created.append(incident_id)
    return incident_id


async def _audit_events(incident_id: str, event_type: str) -> list[dict]:
    async with SessionFactory() as session:
        rows = (
            await session.execute(
                select(AuditLog.detail).where(
                    AuditLog.incident_id == UUID(incident_id),
                    AuditLog.event_type == event_type,
                )
            )
        ).scalars()
        return list(rows)


def test_extract_json_object_handles_common_model_output() -> None:
    assert extract_json_object('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json_object('先说明一下:{"a": {"b": 2}} 以上。') == {"a": {"b": 2}}
    with pytest.raises(LLMError):
        extract_json_object("没有 JSON")
    with pytest.raises(LLMError):
        extract_json_object('{"a": ')


def test_llm_client_config_resolution() -> None:
    assert get_llm_client(Settings(llm_mode="off")) is None

    with pytest.raises(LLMConfigError):
        get_llm_client(Settings(llm_mode="remote", llm_api_key=None, llm_model=None))

    client = get_llm_client(
        Settings(
            llm_mode="remote",
            llm_provider="zhipu",
            llm_api_key="test-key",
            llm_model="glm-test",
        )
    )
    assert client is not None
    assert client.base_url == "https://open.bigmodel.cn/api/paas/v4"

    deepseek = get_llm_client(
        Settings(
            llm_mode="remote",
            llm_provider="deepseek",
            llm_deepseek_api_key="ds-key",
            llm_model="deepseek-chat",
        )
    )
    assert deepseek is not None
    assert deepseek.base_url == "https://api.deepseek.com/v1"
    assert deepseek.api_key == "ds-key"

    custom = get_llm_client(
        Settings(
            llm_mode="remote",
            llm_provider="unknown",
            llm_base_url="https://example.com/v1",
            llm_api_key="test-key",
            llm_model="m",
        )
    )
    assert custom is not None
    assert custom.base_url == "https://example.com/v1"


async def test_triage_uses_llm_output_when_configured(
    client: AsyncClient, created_incidents: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    incident_id = await _create_incident(client, created_incidents)

    def factory(user: str) -> dict:
        ids = re.findall(r"evidence_id=([0-9a-f-]{36})", user)
        assert len(ids) == 2
        return {
            "recommended_severity": 1,
            "impact_scope": "LLM 影响面:api 大面积 5xx",
            "suspected_components": ["db"],
            "confidence": 0.88,
            "evidence_ids": ids,
            "reasoning": "连接池打满",
            "facts": [
                {
                    "claim": "LLM 事实:数据库连接池 100/100 已打满",
                    "evidence_ids": [ids[1]],
                    "confidence": 0.9,
                }
            ],
        }

    monkeypatch.setattr("src.agents.triage.get_llm_client", lambda: FakeLLM(factory))
    body = (await client.post(f"/api/v1/incidents/{incident_id}/analyze")).json()

    triage = body["triage"]
    assert triage["analyzer"] == "llm"
    assert triage["model"] == "fake-model"
    assert triage["prompt_version"] == "triage-v1"
    assert triage["suspected_components"] == ["db"]
    assert triage["impact_scope"] == "LLM 影响面:api 大面积 5xx"
    assert any(fact["claim"].startswith("LLM 事实") for fact in body["facts"])

    calls = await _audit_events(incident_id, "llm.call.completed")
    assert calls[0]["model"] == "fake-model"
    assert calls[0]["prompt_tokens"] == 12


async def test_triage_falls_back_when_llm_cites_unknown_evidence(
    client: AsyncClient, created_incidents: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    incident_id = await _create_incident(client, created_incidents)

    def factory(user: str) -> dict:
        return {
            "recommended_severity": 1,
            "impact_scope": "编造的影响面",
            "suspected_components": ["db"],
            "confidence": 0.99,
            "evidence_ids": ["00000000-0000-0000-0000-000000000000"],
            "facts": [
                {
                    "claim": "编造事实",
                    "evidence_ids": ["00000000-0000-0000-0000-000000000000"],
                    "confidence": 0.99,
                }
            ],
        }

    monkeypatch.setattr("src.agents.triage.get_llm_client", lambda: FakeLLM(factory))
    body = (await client.post(f"/api/v1/incidents/{incident_id}/analyze")).json()

    assert body["triage"]["analyzer"] == "rules-v1"
    assert body["triage"]["impact_scope"] != "编造的影响面"
    fallbacks = await _audit_events(incident_id, "llm.fallback")
    assert fallbacks
    assert fallbacks[0]["reason"] == "模型输出没有可溯源事实"


async def test_triage_falls_back_when_llm_raises(
    client: AsyncClient, created_incidents: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    incident_id = await _create_incident(client, created_incidents)

    monkeypatch.setattr(
        "src.agents.triage.get_llm_client",
        lambda: FakeLLM(error="upstream timeout"),
    )
    body = (await client.post(f"/api/v1/incidents/{incident_id}/analyze")).json()

    assert body["triage"]["analyzer"] == "rules-v1"
    fallbacks = await _audit_events(incident_id, "llm.fallback")
    assert "upstream timeout" in fallbacks[0]["reason"]


async def test_investigator_uses_llm_hypotheses_when_configured(
    client: AsyncClient, created_incidents: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    incident_id = await _create_incident(client, created_incidents)

    def factory(user: str) -> dict:
        ids = re.findall(r"evidence_id=([0-9a-f-]{36})", user)
        return {
            "facts": [
                {
                    "claim": "LLM 事实:日志显示连接槽耗尽",
                    "evidence_ids": [ids[0]],
                    "confidence": 0.9,
                }
            ],
            "hypotheses": [
                {
                    "text": "LLM 根因:数据库连接池耗尽",
                    "evidence_ids": [ids[0]],
                    "status": "supported",
                    "confidence": 0.86,
                }
            ],
        }

    monkeypatch.setattr("src.agents.investigator.get_llm_client", lambda: FakeLLM(factory))
    body = (await client.post(f"/api/v1/incidents/{incident_id}/analyze")).json()

    assert body["triage"]["analyzer"] == "rules-v1"
    assert body["hypotheses"][0]["text"] == "LLM 根因:数据库连接池耗尽"
    assert body["hypotheses"][0]["evidence_ids"]

    calls = await _audit_events(incident_id, "llm.call.completed")
    assert calls[0]["agent"] == "investigator"
    assert calls[0]["prompt_version"] == "investigator-v1"
