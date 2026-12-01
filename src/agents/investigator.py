"""Investigator v1:只读日志 / 链路 → 证据链 → 假设。

两种分析器,输出契约一致:
- `llm`:配置了远程模型时使用,提示词版本见 prompts.INVESTIGATOR_PROMPT_VERSION;
- `rules-v1`:未配置模型、或模型调用/解析失败时兜底。
所有 fact / hypothesis 必须挂真实 evidence_id,校验不过的不进入状态并写审计。
"""

from typing import Any

from src.agents.llm import LLMError, get_llm_client
from src.agents.prompts import (
    INVESTIGATOR_PROMPT_VERSION,
    INVESTIGATOR_SYSTEM,
    investigator_user_prompt,
)
from src.agents.tool_io import capture_tool_result
from src.context.evidence_store import partition_claims
from src.db.audit import write_audit
from src.db.session import SessionFactory
from src.graph.state import IncidentState
from src.tools.client import MockMCPClient
from src.tools.mock_mcp.fixtures import DEFAULT_SCENARIO, default_services

AGENT = "agent:investigator"
ANALYZER_RULES = "rules-v1"
ANALYZER_LLM = "llm"
LLM_CALL_EVENT = "llm.call.completed"
LLM_FALLBACK_EVENT = "llm.fallback"
CLAIM_REJECTED = "evidence.claim.rejected"
WINDOW_MINUTES = 15
MAX_LOG_FACTS = 3

POOL_PATTERNS = ("connection slots", "too many connections", "connection pool")
CPU_PATTERNS = ("cpu", "throttl", "queue depth")
TIMEOUT_PATTERNS = ("timeout",)


def _pct(value: float) -> str:
    return f"{value * 100:.0f}%"


def _logs_summary(service: str, payload: dict[str, Any]) -> str:
    logs = payload.get("logs") or []
    if not logs:
        return f"{service} 近 {WINDOW_MINUTES} 分钟无匹配日志"
    lines = "; ".join(f"[{row.get('level')}] {str(row.get('message'))[:140]}" for row in logs[:3])
    return (
        f"{service} 近 {WINDOW_MINUTES} 分钟匹配日志 {payload.get('count', len(logs))} 条:{lines}"
    )


def _traces_summary(service: str, payload: dict[str, Any]) -> str:
    traces = payload.get("traces") or []
    if not traces:
        return f"{service} 近 {WINDOW_MINUTES} 分钟无链路数据"
    slowest = max(traces, key=lambda item: item.get("duration_ms", 0))
    spans = slowest.get("spans") or []
    span_text = ""
    if spans:
        span = max(spans, key=lambda item: item.get("duration_ms", 0))
        span_text = (
            f";最慢 span {span.get('service')}/{span.get('operation')} {span.get('duration_ms')}ms"
        )
    return (
        f"{service} 近 {WINDOW_MINUTES} 分钟链路 {payload.get('count', len(traces))} 条;"
        f"最慢请求 {slowest.get('operation')} {slowest.get('duration_ms')}ms"
        f"({slowest.get('status')}){span_text}"
    )


def _slowest_span(traces: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]] | None:
    best: tuple[dict[str, Any], dict[str, Any]] | None = None
    best_duration = -1
    for trace in traces:
        for span in trace.get("spans") or []:
            duration = span.get("duration_ms", 0)
            if duration > best_duration:
                best_duration = duration
                best = (trace, span)
    return best


def _log_claims(service: str, evidence_id: str, logs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    claims: list[dict[str, Any]] = []
    for row in logs:
        if row.get("level") not in {"ERROR", "FATAL", "WARN"}:
            continue
        claims.append(
            {
                "claim": (
                    f"{service} 日志({row.get('ts')}) [{row.get('level')}] {row.get('message')}"
                ),
                "evidence_ids": [evidence_id],
                "confidence": 0.9,
            }
        )
        if len(claims) >= MAX_LOG_FACTS:
            break
    return claims


def _hypotheses(
    *,
    log_messages: list[str],
    slowest: tuple[dict[str, Any], dict[str, Any]] | None,
    trace_evidence_id: str | None,
    log_evidence_ids: list[str],
    metric_evidence_ids: list[str],
) -> list[dict[str, Any]]:
    text = " ".join(log_messages).lower()
    log_metric_ids = [*log_evidence_ids, *(metric_evidence_ids[:1] or [])]
    hypotheses: list[dict[str, Any]] = []

    if any(pattern in text for pattern in POOL_PATTERNS):
        hypotheses.append(
            {
                "text": "数据库连接池耗尽:连接数达到上限,新请求排队等待可用连接",
                "evidence_ids": log_metric_ids,
                "status": "supported",
                "confidence": 0.82,
            }
        )

    if any(pattern in text for pattern in CPU_PATTERNS):
        hypotheses.append(
            {
                "text": "入口流量超过实例处理能力,CPU 饱和导致请求排队",
                "evidence_ids": log_metric_ids,
                "status": "supported",
                "confidence": 0.78,
            }
        )

    if any(pattern in text for pattern in TIMEOUT_PATTERNS):
        hypotheses.append(
            {
                "text": "下游依赖超时触发级联失败,需确认超时源",
                "evidence_ids": log_metric_ids,
                "status": "open",
                "confidence": 0.55,
            }
        )

    if slowest is not None and trace_evidence_id:
        trace, span = slowest
        total = trace.get("duration_ms") or 0
        share = (span.get("duration_ms", 0) / total) if total else 0
        if share >= 0.5:
            hypotheses.append(
                {
                    "text": (
                        f"慢依赖 {span.get('service')}/{span.get('operation')} "
                        f"主导请求时延({_pct(share)})"
                    ),
                    "evidence_ids": [trace_evidence_id],
                    "status": "supported",
                    "confidence": 0.8,
                }
            )

    if not hypotheses:
        fallback_ids = [*log_evidence_ids, *metric_evidence_ids[:1]]
        hypotheses.append(
            {
                "text": "现有证据不足以定位根因,建议人工补充信号",
                "evidence_ids": fallback_ids,
                "status": "open",
                "confidence": 0.2,
            }
        )

    return hypotheses


def _normalize_llm_investigation(
    data: dict[str, Any], valid_ids: set[str]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """模型输出收敛:只保留类型合法、引用本事故证据的事实与假设。"""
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
                "confidence": row.get("confidence"),
            }
        )

    hypotheses: list[dict[str, Any]] = []
    for row in data.get("hypotheses") or []:
        if not isinstance(row, dict):
            continue
        text = row.get("text")
        ids = [eid for eid in row.get("evidence_ids") or [] if eid in valid_ids]
        if not isinstance(text, str) or not text.strip() or not ids:
            continue
        status = row.get("status")
        hypotheses.append(
            {
                "text": text.strip(),
                "evidence_ids": ids,
                "status": status if status in {"supported", "open"} else "open",
                "confidence": row.get("confidence"),
            }
        )

    for item in [*facts, *hypotheses]:
        confidence = item.get("confidence")
        try:
            item["confidence"] = min(1.0, max(0.0, float(confidence)))
        except (TypeError, ValueError):
            item["confidence"] = 0.5

    return facts, hypotheses


async def _validated(
    incident_id: str,
    facts: list[dict[str, Any]],
    hypotheses: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """引用校验并记录被拒 claim;返回可进入状态的部分。"""
    async with SessionFactory() as session:
        kept_facts, dropped_facts = await partition_claims(session, incident_id, facts)
        kept_hypotheses, dropped_hypotheses = await partition_claims(
            session, incident_id, hypotheses
        )
        for claim in [*dropped_facts, *dropped_hypotheses]:
            await write_audit(
                session,
                actor=AGENT,
                event_type=CLAIM_REJECTED,
                incident_id=incident_id,
                detail={
                    "claim": claim.get("claim") or claim.get("text"),
                    "reason": "证据引用无效",
                },
            )
        await session.commit()
    return kept_facts, kept_hypotheses


async def investigate_incident(state: IncidentState) -> dict[str, Any]:
    """按疑似组件拉日志、按服务链路取样,产出可溯源的事实与假设。"""
    scenario = state.get("scenario") or DEFAULT_SCENARIO
    services = state.get("services") or default_services(scenario)
    incident_id = state["incident_id"]
    triage = state.get("triage") or {}
    log_targets = list(triage.get("suspected_components") or services[:1])[:2]
    trace_targets = services[:3]

    evidence: list[dict[str, Any]] = []
    log_evidence_ids: list[str] = []
    trace_evidence_id: str | None = None
    log_messages: list[str] = []
    candidate_rules_facts: list[dict[str, Any]] = []
    slowest: tuple[dict[str, Any], dict[str, Any]] | None = None
    slowest_duration = -1

    # 第一阶段:只读工具 + 证据落库
    async with MockMCPClient() as client, SessionFactory() as session:
        for service in log_targets:
            result = await client.call(
                "search_logs",
                {"service": service, "scenario": scenario, "limit": 20},
            )
            logs = result.payload.get("logs") or []
            evidence_item = await capture_tool_result(
                session,
                incident_id=incident_id,
                agent=AGENT,
                result=result,
                kind="log",
                summary=_logs_summary(service, result.payload),
            )
            evidence.append(evidence_item.as_dict())
            log_evidence_ids.append(evidence_item.evidence_id)
            log_messages.extend(row.get("message", "") for row in logs)
            candidate_rules_facts.extend(_log_claims(service, evidence_item.evidence_id, logs))

        for service in trace_targets:
            result = await client.call(
                "get_traces",
                {"service": service, "window_minutes": WINDOW_MINUTES, "scenario": scenario},
            )
            traces = result.payload.get("traces") or []
            if not traces:
                continue
            evidence_item = await capture_tool_result(
                session,
                incident_id=incident_id,
                agent=AGENT,
                result=result,
                kind="trace",
                summary=_traces_summary(service, result.payload),
            )
            evidence.append(evidence_item.as_dict())
            found = _slowest_span(traces)
            if found is not None:
                trace, span = found
                span_duration = span.get("duration_ms", 0)
                # 跨服务取全局最慢 span,假设引用的证据与之一致
                if span_duration > slowest_duration:
                    slowest = found
                    slowest_duration = span_duration
                    trace_evidence_id = evidence_item.evidence_id
                total = trace.get("duration_ms") or 0
                share = (span_duration / total) if total else 0
                candidate_rules_facts.append(
                    {
                        "claim": (
                            f"最慢 span {span.get('service')}/{span.get('operation')} "
                            f"{span_duration}ms,占请求 {total}ms 的 {_pct(share)}"
                        ),
                        "evidence_ids": [evidence_item.evidence_id],
                        "confidence": 0.85,
                    }
                )
        await session.commit()

    metric_evidence_ids = [
        item["evidence_id"] for item in state.get("evidence", []) if item.get("kind") == "metric"
    ]
    candidate_rules_hypotheses = _hypotheses(
        log_messages=log_messages,
        slowest=slowest,
        trace_evidence_id=trace_evidence_id,
        log_evidence_ids=log_evidence_ids,
        metric_evidence_ids=metric_evidence_ids,
    )

    facts: list[dict[str, Any]] = []
    hypotheses: list[dict[str, Any]] = []

    llm_client = get_llm_client()
    if llm_client is not None and evidence:
        response = None
        try:
            response = await llm_client.complete_json(
                system=INVESTIGATOR_SYSTEM,
                user=investigator_user_prompt(
                    incident_summary=state["summary"],
                    triage=state.get("triage"),
                    services=services,
                    evidence=evidence,
                ),
            )
        except LLMError as exc:
            async with SessionFactory() as session:
                await write_audit(
                    session,
                    actor=AGENT,
                    event_type=LLM_FALLBACK_EVENT,
                    incident_id=incident_id,
                    detail={"agent": "investigator", "reason": str(exc)},
                )
                await session.commit()

        if response is not None:
            valid_ids = {item["evidence_id"] for item in evidence} | set(metric_evidence_ids)
            candidate_facts, candidate_hypotheses = _normalize_llm_investigation(
                response.data, valid_ids
            )
            kept_facts, kept_hypotheses = await _validated(
                incident_id, candidate_facts, candidate_hypotheses
            )
            async with SessionFactory() as session:
                await write_audit(
                    session,
                    actor=AGENT,
                    event_type=LLM_CALL_EVENT,
                    incident_id=incident_id,
                    detail={
                        "agent": "investigator",
                        "model": response.model,
                        "prompt_version": INVESTIGATOR_PROMPT_VERSION,
                        "prompt_tokens": response.prompt_tokens,
                        "completion_tokens": response.completion_tokens,
                    },
                )
                await session.commit()
            if kept_hypotheses:
                facts, hypotheses = kept_facts, kept_hypotheses
                if not facts:
                    # 模型只给了假设时,用规则事实补齐可核实的观测
                    rule_facts, _ = await _validated(incident_id, candidate_rules_facts, [])
                    facts = rule_facts
            else:
                async with SessionFactory() as session:
                    await write_audit(
                        session,
                        actor=AGENT,
                        event_type=LLM_FALLBACK_EVENT,
                        incident_id=incident_id,
                        detail={"agent": "investigator", "reason": "模型输出没有可溯源假设"},
                    )
                    await session.commit()

    if not hypotheses:
        facts, hypotheses = await _validated(
            incident_id, candidate_rules_facts, candidate_rules_hypotheses
        )

    top_hypothesis = max(hypotheses, key=lambda item: item.get("confidence", 0), default=None)
    hypothesis_text = top_hypothesis["text"] if top_hypothesis else "暂无假设"
    summary = (
        f"{state['summary']}调查完成:新增证据 {len(evidence)} 条,"
        f"事实 {len(facts)} 条,首要假设:{hypothesis_text}。"
    )
    return {
        "facts": facts,
        "hypotheses": hypotheses,
        "evidence": evidence,
        "summary": summary,
    }
