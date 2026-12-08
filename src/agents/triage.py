"""Triage v1:指标 → 证据 → 结构化分诊。

两种分析器,输出契约一致:
- `llm`:配置了远程模型时使用,提示词版本见 prompts.TRIAGE_PROMPT_VERSION;
- `rules-v1`:未配置模型、或模型调用/解析失败时兜底,保证 CI 与单测确定性。
两种路径的 facts 都必须挂真实 evidence_id,经引用校验后才进入状态。
"""

from typing import Any

from src.agents.llm import LLMError, get_llm_client
from src.agents.prompts import TRIAGE_PROMPT_VERSION, TRIAGE_SYSTEM, triage_user_prompt
from src.agents.tool_io import capture_tool_result
from src.context.briefer import build_brief
from src.context.evidence_store import partition_claims
from src.db.audit import write_audit
from src.db.session import SessionFactory
from src.graph.state import SUMMARY_MAX, IncidentState
from src.tools.http_client import get_mcp_client
from src.tools.mock_mcp.fixtures import DEFAULT_SCENARIO, default_services

AGENT = "agent:triage"
ANALYZER_RULES = "rules-v1"
ANALYZER_LLM = "llm"
LLM_CALL_EVENT = "llm.call.completed"
LLM_FALLBACK_EVENT = "llm.fallback"
CLAIM_REJECTED = "evidence.claim.rejected"
WINDOW_MINUTES = 15


def _pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def _clamp01(value: Any, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return min(1.0, max(0.0, number))


def _metrics_summary(service: str, metrics: dict[str, Any]) -> str:
    window = metrics.get("window_minutes", WINDOW_MINUTES)
    parts: list[str] = []
    if "error_rate" in metrics:
        parts.append(f"错误率 {_pct(metrics['error_rate'])}")
    if "p99_latency_ms" in metrics:
        parts.append(f"P99 {metrics['p99_latency_ms']}ms")
    if "cpu_utilization" in metrics:
        parts.append(f"CPU {_pct(metrics['cpu_utilization'])}")
    if "connections_max" in metrics:
        parts.append(f"连接池 {metrics.get('connections_used', 0)}/{metrics['connections_max']}")
    if "pool_wait_p99_ms" in metrics:
        parts.append(f"取连接等待 P99 {metrics['pool_wait_p99_ms']}ms")
    if "slow_queries" in metrics:
        parts.append(f"慢查询 {metrics['slow_queries']} 条")
    return f"{service} 指标(近 {window} 分钟):" + "、".join(parts or ["无可用指标"])


def _facts_from_metrics(
    service: str, metrics: dict[str, Any], evidence_id: str
) -> list[dict[str, Any]]:
    window = metrics.get("window_minutes", WINDOW_MINUTES)
    facts: list[dict[str, Any]] = []

    def add(claim: str, confidence: float) -> None:
        facts.append({"claim": claim, "evidence_ids": [evidence_id], "confidence": confidence})

    error_rate = metrics.get("error_rate")
    if error_rate is not None and error_rate >= 0.05:
        add(f"{service} 请求错误率 {_pct(error_rate)}(近 {window} 分钟)", 0.95)

    p99 = metrics.get("p99_latency_ms")
    if p99 is not None and p99 >= 2000:
        add(f"{service} P99 时延 {p99}ms(近 {window} 分钟)", 0.95)

    used, total = metrics.get("connections_used"), metrics.get("connections_max")
    if used is not None and total and used / total >= 0.9:
        add(f"{service} 连接池已打满 {used}/{total}", 0.98)

    cpu = metrics.get("cpu_utilization")
    if cpu is not None and cpu >= 0.85:
        add(f"{service} CPU 利用率 {_pct(cpu)}", 0.9)

    pool_wait = metrics.get("pool_wait_p99_ms")
    if pool_wait is not None and pool_wait >= 1000:
        add(f"{service} 取连接等待 P99 {pool_wait}ms", 0.92)

    slow_queries = metrics.get("slow_queries")
    if slow_queries is not None and slow_queries >= 10:
        add(f"{service} 近 {window} 分钟慢查询 {slow_queries} 条", 0.9)

    return facts


def _suspects_from_metrics(
    service: str, metrics: dict[str, Any], evidence_id: str
) -> list[dict[str, Any]]:
    suspects: list[dict[str, Any]] = []

    used, total = metrics.get("connections_used"), metrics.get("connections_max")
    if used is not None and total and used / total >= 0.9:
        suspects.append(
            {
                "component": service,
                "reason": f"连接池 {used}/{total} 已打满",
                "confidence": 0.92,
                "evidence_ids": [evidence_id],
            }
        )

    cpu = metrics.get("cpu_utilization")
    if cpu is not None and cpu >= 0.85:
        suspects.append(
            {
                "component": service,
                "reason": f"CPU 利用率 {_pct(cpu)}",
                "confidence": 0.85,
                "evidence_ids": [evidence_id],
            }
        )

    error_rate = metrics.get("error_rate")
    if error_rate is not None and error_rate >= 0.1:
        suspects.append(
            {
                "component": service,
                "reason": f"错误率 {_pct(error_rate)}",
                "confidence": 0.8,
                "evidence_ids": [evidence_id],
            }
        )

    return suspects


def _rules_triage(
    state: IncidentState,
    services: list[str],
    observations: list[tuple[str, dict[str, Any], str]],
    evidence_ids: list[str],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """确定性规则:无模型或模型不可用时保证仍有可用分诊。"""
    facts: list[dict[str, Any]] = []
    suspects: list[dict[str, Any]] = []
    max_error_rate: float | None = None

    for service, metrics, evidence_id in observations:
        facts.extend(_facts_from_metrics(service, metrics, evidence_id))
        suspects.extend(_suspects_from_metrics(service, metrics, evidence_id))
        error_rate = metrics.get("error_rate")
        if error_rate is not None:
            max_error_rate = max(max_error_rate or 0.0, error_rate)

    suspects.sort(key=lambda item: item["confidence"], reverse=True)
    if max_error_rate is None:
        severity_level = 3
    elif max_error_rate >= 0.3:
        severity_level = 1
    elif max_error_rate >= 0.1:
        severity_level = 2
    else:
        severity_level = 3

    if max_error_rate is not None:
        impact_scope = f"{services[0]} 等 {len(services)} 个服务;错误率 {_pct(max_error_rate)}"
    else:
        impact_scope = f"{services[0]} 等 {len(services)} 个服务;指标无错误率"

    triage = {
        "recommended_severity": min(state["severity"], severity_level),
        "impact_scope": impact_scope,
        "suspected_components": [item["component"] for item in suspects],
        "confidence": max((item["confidence"] for item in suspects), default=0.4),
        "evidence_ids": evidence_ids,
        "analyzer": ANALYZER_RULES,
        "reasoning": [f"{item['component']}:{item['reason']}" for item in suspects],
    }
    return triage, facts


def _normalize_llm_triage(
    data: dict[str, Any],
    *,
    state: IncidentState,
    services: list[str],
    evidence: list[dict[str, Any]],
    rule_triage: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """把模型输出收敛到平台契约:类型、范围、证据引用都要合法。"""
    evidence_ids = [item["evidence_id"] for item in evidence]
    valid_ids = set(evidence_ids)

    severity = data.get("recommended_severity")
    if not isinstance(severity, int) or not 1 <= severity <= 3:
        severity = rule_triage["recommended_severity"]

    impact_scope = data.get("impact_scope")
    if not isinstance(impact_scope, str) or not impact_scope.strip():
        impact_scope = rule_triage["impact_scope"]

    components = [
        item
        for item in data.get("suspected_components") or []
        if isinstance(item, str) and item in services
    ]
    if not components:
        components = rule_triage["suspected_components"]

    cited = [eid for eid in data.get("evidence_ids") or [] if eid in valid_ids]
    if not cited:
        cited = evidence_ids

    facts: list[dict[str, Any]] = []
    for row in data.get("facts") or []:
        if not isinstance(row, dict):
            continue
        claim = row.get("claim")
        ids = [eid for eid in row.get("evidence_ids") or [] if eid in valid_ids]
        if not isinstance(claim, str) or not claim.strip() or not ids:
            continue
        facts.append(
            {
                "claim": claim.strip(),
                "evidence_ids": ids,
                "confidence": _clamp01(row.get("confidence"), 0.6),
            }
        )

    reasoning = data.get("reasoning")
    triage = {
        "recommended_severity": severity,
        "impact_scope": impact_scope.strip(),
        "suspected_components": components,
        "confidence": _clamp01(data.get("confidence"), rule_triage["confidence"]),
        "evidence_ids": cited,
        "reasoning": reasoning.strip() if isinstance(reasoning, str) else None,
    }
    return triage, facts


async def triage_incident(state: IncidentState) -> dict[str, Any]:
    """拉取各服务指标 → 证据入库 → LLM/规则分诊 → 引用校验。"""
    scenario = state.get("scenario") or DEFAULT_SCENARIO
    services = state.get("services") or default_services(scenario)
    incident_id = state["incident_id"]

    evidence: list[dict[str, Any]] = []
    observations: list[tuple[str, dict[str, Any], str]] = []

    # 第一阶段:只做只读工具调用与证据落库,不长期持有事务
    async with get_mcp_client() as client, SessionFactory() as session:
        for service in services:
            result = await client.call(
                "query_metrics",
                {"service": service, "window_minutes": WINDOW_MINUTES, "scenario": scenario},
            )
            metrics = result.payload.get("metrics")
            if not metrics:
                continue
            evidence_item = await capture_tool_result(
                session,
                incident_id=incident_id,
                agent=AGENT,
                result=result,
                kind="metric",
                summary=_metrics_summary(service, metrics),
            )
            evidence.append(evidence_item.as_dict())
            observations.append((service, metrics, evidence_item.evidence_id))
        await session.commit()

    evidence_ids = [item["evidence_id"] for item in evidence]
    rule_triage, rule_facts = _rules_triage(state, services, observations, evidence_ids)

    triage: dict[str, Any] | None = None
    facts: list[dict[str, Any]] = []

    llm_client = get_llm_client()
    if llm_client is not None and evidence:
        response = None
        try:
            response = await llm_client.complete_json(
                system=TRIAGE_SYSTEM,
                user=triage_user_prompt(
                    brief=build_brief(state, role="triage", evidence=evidence).text,
                    severity=state["severity"],
                    services=services,
                ),
            )
        except LLMError as exc:
            async with SessionFactory() as session:
                await write_audit(
                    session,
                    actor=AGENT,
                    event_type=LLM_FALLBACK_EVENT,
                    incident_id=incident_id,
                    detail={"agent": "triage", "reason": str(exc)},
                )
                await session.commit()

        if response is not None:
            candidate_triage, candidate_facts = _normalize_llm_triage(
                response.data,
                state=state,
                services=services,
                evidence=evidence,
                rule_triage=rule_triage,
            )
            async with SessionFactory() as session:
                kept, dropped = await partition_claims(session, incident_id, candidate_facts)
                for claim in dropped:
                    await write_audit(
                        session,
                        actor=AGENT,
                        event_type=CLAIM_REJECTED,
                        incident_id=incident_id,
                        detail={"claim": claim.get("claim"), "reason": "证据引用无效"},
                    )
                await write_audit(
                    session,
                    actor=AGENT,
                    event_type=LLM_CALL_EVENT,
                    incident_id=incident_id,
                    detail={
                        "agent": "triage",
                        "model": response.model,
                        "prompt_version": TRIAGE_PROMPT_VERSION,
                        "prompt_tokens": response.prompt_tokens,
                        "completion_tokens": response.completion_tokens,
                    },
                )
                await session.commit()

            if kept:
                triage = {
                    **candidate_triage,
                    "analyzer": ANALYZER_LLM,
                    "model": response.model,
                    "prompt_version": TRIAGE_PROMPT_VERSION,
                }
                facts = kept
            else:
                async with SessionFactory() as session:
                    await write_audit(
                        session,
                        actor=AGENT,
                        event_type=LLM_FALLBACK_EVENT,
                        incident_id=incident_id,
                        detail={"agent": "triage", "reason": "模型输出没有可溯源事实"},
                    )
                    await session.commit()

    if triage is None:
        triage = rule_triage
        facts = rule_facts

    components_text = "、".join(triage["suspected_components"]) or "待定"
    summary = (
        f"分诊完成({triage['analyzer']}):疑似 {components_text} 异常,"
        f"建议 SEV-{triage['recommended_severity']};{triage['impact_scope']}。"
    )[:SUMMARY_MAX]
    return {"triage": triage, "facts": facts, "evidence": evidence, "summary": summary}
