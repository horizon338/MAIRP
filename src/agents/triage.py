"""Triage v1:基于只读监控指标的结构化分诊。

输出:recommended_severity / impact_scope / suspected_components / confidence,
并把每条量化观测写成带 evidence_id 的 fact。
W3 未接入模型凭证,先用确定性规则分析器(analyzer=rules-v1),保证可复现;
后续换 LLM 时保持同一结构化契约即可。
"""

from typing import Any

from src.agents.tool_io import capture_tool_result
from src.db.session import SessionFactory
from src.graph.state import IncidentState
from src.tools.client import MockMCPClient
from src.tools.mock_mcp.fixtures import DEFAULT_SCENARIO, default_services

AGENT = "agent:triage"
ANALYZER = "rules-v1"
WINDOW_MINUTES = 15


def _pct(value: float) -> str:
    return f"{value * 100:.1f}%"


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


async def triage_incident(state: IncidentState) -> dict[str, Any]:
    """拉取各服务指标 → 证据入库 → 生成结构化分诊。"""
    scenario = state.get("scenario") or DEFAULT_SCENARIO
    services = state.get("services") or default_services(scenario)

    facts: list[dict[str, Any]] = []
    evidence: list[dict[str, str]] = []
    suspects: list[dict[str, Any]] = []
    max_error_rate: float | None = None

    async with MockMCPClient() as client, SessionFactory() as session:
        for service in services:
            result = await client.call(
                "query_metrics",
                {
                    "service": service,
                    "window_minutes": WINDOW_MINUTES,
                    "scenario": scenario,
                },
            )
            metrics = result.payload.get("metrics")
            if not metrics:
                continue

            evidence_item = await capture_tool_result(
                session,
                incident_id=state["incident_id"],
                agent=AGENT,
                result=result,
                kind="metric",
                summary=_metrics_summary(service, metrics),
            )
            evidence.append(evidence_item.as_dict())
            facts.extend(_facts_from_metrics(service, metrics, evidence_item.evidence_id))
            suspects.extend(_suspects_from_metrics(service, metrics, evidence_item.evidence_id))

            error_rate = metrics.get("error_rate")
            if error_rate is not None:
                max_error_rate = max(max_error_rate or 0.0, error_rate)
        await session.commit()

    suspects.sort(key=lambda item: item["confidence"], reverse=True)
    suspected_components = [item["component"] for item in suspects]
    evidence_ids = [item["evidence_id"] for item in evidence]

    if max_error_rate is None:
        severity_level = 3
    elif max_error_rate >= 0.3:
        severity_level = 1
    elif max_error_rate >= 0.1:
        severity_level = 2
    else:
        severity_level = 3
    recommended_severity = min(state["severity"], severity_level)

    if max_error_rate is not None:
        impact_scope = f"{services[0]} 等 {len(services)} 个服务;错误率 {_pct(max_error_rate)}"
    else:
        impact_scope = f"{services[0]} 等 {len(services)} 个服务;指标无错误率"

    confidence = max((item["confidence"] for item in suspects), default=0.4)
    components_text = "、".join(suspected_components) if suspected_components else "待定"
    triage = {
        "recommended_severity": recommended_severity,
        "impact_scope": impact_scope,
        "suspected_components": suspected_components,
        "confidence": confidence,
        "evidence_ids": evidence_ids,
        "analyzer": ANALYZER,
        "reasoning": [f"{item['component']}:{item['reason']}" for item in suspects],
    }

    return {
        "triage": triage,
        "facts": facts,
        "evidence": evidence,
        "summary": (
            f"分诊完成:疑似 {components_text} 异常,建议 SEV-{recommended_severity};{impact_scope}。"
        ),
    }
