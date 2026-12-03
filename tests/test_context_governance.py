"""W6 上下文治理单测:脱敏、角色简报、token 预算、引用校验边界(conftest 强制 LLM off)。"""

from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from src.agents.supervisor import decide_supervisor
from src.context.briefer import SUMMARY_CHARS, build_brief, render_evidence, select_evidence
from src.context.budget import (
    estimate_tokens,
    fit_chars,
    incident_token_usage,
    over_incident_budget,
)
from src.context.evidence_store import partition_claims, record_artifact, sha256_text
from src.context.redactor import redact_text, redact_value
from src.db.audit import write_audit
from src.db.models import Artifact, AuditLog
from src.db.session import SessionFactory
from src.settings import get_settings

INCIDENT_ID = "00000000-0000-0000-0000-000000000001"


async def _create_incident(client: AsyncClient, created: list) -> str:
    resp = await client.post(
        "/api/v1/incidents",
        json={
            "title": "上下文治理用例",
            "severity": 2,
            "payload": {"scenario": "db_pool_exhausted", "services": ["api", "db"]},
        },
    )
    assert resp.status_code == 201, resp.text
    incident_id = resp.json()["id"]
    created.append(incident_id)
    return incident_id


# ---------------- redactor ----------------


def test_redact_text_covers_pii_and_credentials() -> None:
    raw = (
        "联系 13800138000 或 ops@example.com;身份证 11010519491231002X;"
        "卡号 6222021234567890123;password=Sup3rSecret;"
        "Authorization: Bearer abcdefghijklmnop;token=sk-abcdefgh;"
        "jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijklmnop"
    )
    redacted = redact_text(raw)

    for secret in (
        "13800138000",
        "ops@example.com",
        "11010519491231002X",
        "6222021234567890123",
        "Sup3rSecret",
        "abcdefghijklmnop",
        "sk-abcdefgh",
    ):
        assert secret not in redacted
    for kind in ("手机号", "邮箱", "身份证", "银行卡", "凭据", "Bearer", "JWT"):
        assert f"[REDACTED:{kind}]" in redacted


def test_redact_text_keeps_normal_evidence() -> None:
    text = "api 连接池 100/100 已打满,P99 4200ms,错误率 38.2%"
    assert redact_text(text) == text


def test_redact_text_is_deterministic() -> None:
    raw = "phone=13800138000 email=a@b.com"
    assert redact_text(raw) == redact_text(raw)


def test_redact_value_recurses_containers() -> None:
    value = {"phone": "13800138000", "items": ["a@b.com", {"token": "secret-token-123"}]}
    redacted = redact_value(value)
    assert redacted["phone"] == "[REDACTED:手机号]"
    assert redacted["items"][0] == "[REDACTED:邮箱]"
    assert "secret-token-123" not in str(redacted)


def test_redact_text_matches_prefixed_credential_keys() -> None:
    """访问令牌/客户端密钥常带前缀,不能因为 `_` 是词字符而漏脱敏。"""
    raw = "access_token=abc123 refresh_token: zzz-999 client_secret=topsecret db_password=p@ss"
    redacted = redact_text(raw)
    for secret in ("abc123", "zzz-999", "topsecret", "p@ss"):
        assert secret not in redacted
    assert redacted.count("[REDACTED:凭据]") == 4


def test_redact_text_matches_suffixed_and_camel_keys() -> None:
    """关键字+后缀/驼峰(secret_key / secretKey / private_key)同样必须脱敏。"""
    raw = (
        "SECRET_KEY='dev-secret-123' secret_key=abc123 "
        "secretKey=abc123 client_secret_key=xyz private_key=MII"
    )
    redacted = redact_text(raw)
    for secret in ("dev-secret-123", "abc123", "xyz", "MII"):
        assert secret not in redacted
    assert redacted.count("[REDACTED:凭据]") == 5


def test_redact_text_does_not_treat_tokenizer_as_secret() -> None:
    """后缀保持大小写敏感,避免把 tokenizer 这类普通单词误判为凭据。"""
    assert redact_text("tokenizer=bert-base") == "tokenizer=bert-base"


def test_redact_value_sensitive_keys_with_prefix() -> None:
    redacted = redact_value(
        {
            "access_token": "abc",
            "client_secret": "xyz",
            "secretKey": "camel",
            "private_key": "MII",
            "normal": "ok",
        }
    )
    assert redacted["access_token"] == "[REDACTED:凭据]"
    assert redacted["client_secret"] == "[REDACTED:凭据]"
    assert redacted["secretKey"] == "[REDACTED:凭据]"
    assert redacted["private_key"] == "[REDACTED:凭据]"
    assert redacted["normal"] == "ok"


def test_redact_text_matches_quoted_values_with_spaces() -> None:
    raw = "password=\"my secret phrase\" token='abc def'"
    redacted = redact_text(raw)
    assert "my secret phrase" not in redacted
    assert "abc def" not in redacted
    assert redacted.count("[REDACTED:凭据]") == 2


def test_redact_text_matches_json_and_chinese_keys() -> None:
    raw = '{"access_token": "abc123", "密码": "p@ss", "数量": 3}'
    redacted = redact_text(raw)
    assert "abc123" not in redacted
    assert "p@ss" not in redacted
    assert redacted.count("[REDACTED:凭据]") == 2
    assert '"数量": 3' in redacted


def test_redact_text_truncates_unclosed_private_key() -> None:
    raw = "before -----BEGIN PRIVATE KEY-----\nSECRETMATERIAL\nno end"
    redacted = redact_text(raw)
    assert "SECRETMATERIAL" not in redacted
    assert "[REDACTED:私钥]" in redacted


# ---------------- briefer ----------------


def _history_state() -> dict:
    evidence = [
        {
            "evidence_id": f"00000000-0000-0000-0000-00000000{index:04d}",
            "kind": "log",
            "source": "api",
            "summary": ("连接池打满,请求排队;" * 30) + f"marker-{index}",
        }
        for index in range(40)
    ]
    return {
        "incident_id": INCIDENT_ID,
        "summary": "事故摘要:api 5xx 突增",
        "triage": {"suspected_components": ["db", "api"]},
        "hypotheses": [{"text": "数据库连接池耗尽", "confidence": 0.8}],
        "facts": [{"claim": "FULL_TRANSCRIPT_MARKER 全量历史"}],
        "evidence": evidence,
        "proposed_actions": [{"tool": "scale_db_pool"}],
    }


def test_brief_is_bounded_and_excludes_transcript() -> None:
    state = _history_state()
    brief = build_brief(state, role="mitigator")

    assert "FULL_TRANSCRIPT_MARKER" not in brief.text
    assert brief.text.count("evidence_id=") == 4  # mitigator 默认 top-k=4
    assert estimate_tokens(brief.text) <= get_settings().llm_round_token_budget
    assert brief.compressed is False


def test_brief_compresses_under_round_budget() -> None:
    state = _history_state()
    brief = build_brief(state, role="investigator", max_tokens=60)

    assert brief.compressed is True
    assert estimate_tokens(brief.text) <= 60


def test_brief_redacts_sensitive_evidence_summary() -> None:
    state = {
        "incident_id": INCIDENT_ID,
        "summary": "排查中",
        "triage": {"suspected_components": ["api"]},
        "evidence": [
            {
                "evidence_id": "00000000-0000-0000-0000-0000000000aa",
                "kind": "log",
                "source": "api",
                "summary": "登录失败 password=abc12345 phone=13800138000",
            }
        ],
    }
    brief = build_brief(state, role="investigator")
    assert "abc12345" not in brief.text
    assert "13800138000" not in brief.text
    assert "[REDACTED:凭据]" in brief.text


def test_summary_is_truncated_in_brief() -> None:
    state = {"incident_id": INCIDENT_ID, "summary": "长" * 500, "evidence": []}
    brief = build_brief(state, role="comms")
    assert len(brief.text) <= SUMMARY_CHARS + 40


def test_select_evidence_respects_role_top_k() -> None:
    state = _history_state()
    assert len(select_evidence(state, role="supervisor")) == 0
    assert len(select_evidence(state, role="comms")) == 2
    assert len(select_evidence(state, role="investigator", top_k=3)) == 3


def test_render_evidence_keeps_evidence_contract() -> None:
    text = render_evidence(
        [{"evidence_id": "e-1", "kind": "log", "source": "api", "summary": "摘要"}]
    )
    assert text.startswith("- evidence_id=e-1 kind=log source=api:")


# ---------------- token 预算 ----------------


def test_estimate_tokens_is_deterministic() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("连接池") == 3
    assert estimate_tokens("abc连接") == 3


def test_over_incident_budget_boundaries() -> None:
    assert not over_incident_budget(7999, 8000)
    assert over_incident_budget(8000, 8000)
    assert not over_incident_budget(999999, 0)  # 预算 <=0 视为不启用


def test_fit_chars_never_exceeds_budget() -> None:
    for budget in (1, 5, 20, 100):
        fitted = fit_chars("连" * 500, budget)
        assert estimate_tokens(fitted) <= budget


async def test_incident_token_usage_sums_audit(
    client: AsyncClient, created_incidents: list
) -> None:
    incident_id = await _create_incident(client, created_incidents)
    async with SessionFactory() as session:
        await write_audit(
            session,
            actor="agent:triage",
            event_type="llm.call.completed",
            incident_id=incident_id,
            detail={"prompt_tokens": 10, "completion_tokens": 5},
        )
        await write_audit(
            session,
            actor="agent:mitigator",
            event_type="llm.call.completed",
            incident_id=incident_id,
            detail={"prompt_tokens": 20, "completion_tokens": 15},
        )
        # 非 LLM 事件不应计入
        await write_audit(
            session,
            actor="agent:triage",
            event_type="llm.fallback",
            incident_id=incident_id,
            detail={"prompt_tokens": 999},
        )
        await session.commit()
        used = await incident_token_usage(session, incident_id)
    assert used == 50


async def test_supervisor_escalates_when_incident_budget_exceeded(
    client: AsyncClient, created_incidents: list, monkeypatch
) -> None:
    from src.agents import supervisor as sup

    incident_id = await _create_incident(client, created_incidents)

    async def _fake_usage(_incident_id) -> int:
        return 90000

    monkeypatch.setattr(sup, "usage_for_incident", _fake_usage)
    monkeypatch.setattr(get_settings(), "llm_incident_token_budget", 80000)

    decision = await decide_supervisor(
        {
            "incident_id": incident_id,
            "phase": "investigating",
            "summary": "排查中",
            "rounds": 2,
            "hypotheses": [],
            "proposed_actions": [],
            "comms": [],
        },
        rounds=3,
    )
    assert decision.next == "escalate"
    assert decision.escalation_reason == "token_budget_exceeded"
    assert "90000" in decision.reasoning

    # AC4:熔断必须真的落审计,而不是只在内存里返回升级决策
    async with SessionFactory() as session:
        rows = (
            await session.execute(
                select(AuditLog.detail).where(
                    AuditLog.incident_id == UUID(incident_id),
                    AuditLog.event_type == "token.budget.exceeded",
                )
            )
        ).scalars()
        details = list(rows)
    assert details
    assert details[0]["used_tokens"] == 90000
    assert details[0]["budget_tokens"] == 80000


async def test_supervisor_not_affected_below_budget(monkeypatch) -> None:
    from src.agents import supervisor as sup

    async def _fake_usage(_incident_id) -> int:
        return 100

    monkeypatch.setattr(sup, "usage_for_incident", _fake_usage)
    monkeypatch.setattr(get_settings(), "llm_incident_token_budget", 80000)

    decision = await decide_supervisor(
        {
            "incident_id": INCIDENT_ID,
            "phase": "investigating",
            "summary": "",
            "rounds": 0,
            "hypotheses": [],
            "proposed_actions": [],
            "comms": [],
        },
        rounds=1,
    )
    assert decision.next == "investigate"
    assert decision.escalation_reason is None


# ---------------- 引用校验边界 ----------------


async def test_record_artifact_redacts_summary(
    client: AsyncClient, created_incidents: list
) -> None:
    incident_id = await _create_incident(client, created_incidents)
    async with SessionFactory() as session:
        evidence = await record_artifact(
            session,
            incident_id=incident_id,
            kind="log",
            source="api",
            raw="password=abc12345 phone=13800138000",
            summary="登录失败 password=abc12345 phone=13800138000",
            created_by="test",
        )
        await session.commit()

        # 幂等重放时返回的也是已脱敏摘要
        again = await record_artifact(
            session,
            incident_id=incident_id,
            kind="log",
            source="api",
            raw="password=abc12345 phone=13800138000",
            summary="登录失败 password=abc12345 phone=13800138000",
            created_by="test",
        )
        await session.commit()

    assert "abc12345" not in evidence.summary
    assert "13800138000" not in evidence.summary
    assert again.summary == evidence.summary


async def test_record_artifact_reracts_legacy_summary(
    client: AsyncClient, created_incidents: list
) -> None:
    """W6 之前写入的未脱敏摘要,在幂等复用路径上也要再脱敏一次。"""
    incident_id = await _create_incident(client, created_incidents)
    raw = "legacy-raw"
    async with SessionFactory() as session:
        session.add(
            Artifact(
                id=uuid4(),
                incident_id=UUID(incident_id),
                kind="log",
                content_ref="mock://api#legacy",
                summary="旧摘要 password=abc12345",
                source="api",
                sha256=sha256_text(raw),
                created_by="legacy",
            )
        )
        await session.commit()

        evidence = await record_artifact(
            session,
            incident_id=incident_id,
            kind="log",
            source="api",
            raw=raw,
            summary="新摘要",
            created_by="test",
        )
        await session.commit()

    assert "abc12345" not in evidence.summary
    assert "[REDACTED:凭据]" in evidence.summary


async def test_partition_claims_boundaries(client: AsyncClient, created_incidents: list) -> None:
    incident_a = await _create_incident(client, created_incidents)
    incident_b = await _create_incident(client, created_incidents)

    async with SessionFactory() as session:
        evidence = await record_artifact(
            session,
            incident_id=incident_a,
            kind="log",
            source="api",
            raw="raw-a",
            summary="本事故证据",
            created_by="test",
        )
        await session.commit()

        claims = [
            {"claim": "valid", "evidence_ids": [evidence.evidence_id]},
            {"claim": "empty", "evidence_ids": []},
            {"claim": "missing", "evidence_ids": ["00000000-0000-0000-0000-00000000dead"]},
            {"claim": "invalid", "evidence_ids": ["not-a-uuid"]},
        ]
        kept, dropped = await partition_claims(session, incident_a, claims)
        cross_kept, cross_dropped = await partition_claims(
            session, incident_b, [{"claim": "cross", "evidence_ids": [evidence.evidence_id]}]
        )

    assert [item["claim"] for item in kept] == ["valid"]
    assert {item["claim"] for item in dropped} == {"empty", "missing", "invalid"}
    assert cross_kept == []
    assert [item["claim"] for item in cross_dropped] == ["cross"]


@pytest.mark.parametrize("bad_id", ["not-a-uuid", "", "00000000-0000-0000-0000-00000000dead"])
async def test_partition_claims_drops_bad_ids(
    client: AsyncClient, created_incidents: list, bad_id: str
) -> None:
    incident_id = await _create_incident(client, created_incidents)
    async with SessionFactory() as session:
        kept, dropped = await partition_claims(
            session, incident_id, [{"claim": "bad", "evidence_ids": [bad_id]}]
        )
    assert kept == []
    assert len(dropped) == 1
    assert UUID(incident_id)  # 确认事故 id 本身合法
