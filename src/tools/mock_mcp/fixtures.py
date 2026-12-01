"""回放数据(固定,不随时间变化):W3 用于人工事故与后续回放测评。

场景由事故 payload 的 `scenario` 字段选择;未指定时用 DEFAULT_SCENARIO。
数据只包含原始观测(指标 / 日志 / 链路),分诊与根因结论由 Agent 生成,
避免把结论直接写进"证据"里。
"""

from typing import Any

DEFAULT_SCENARIO = "db_pool_exhausted"

SCENARIOS: dict[str, dict[str, Any]] = {
    # 数据库连接池耗尽 → API 5xx
    "db_pool_exhausted": {
        "services": ["api", "db"],
        "metrics": {
            "api": {
                "window_minutes": 15,
                "request_rate_per_min": 1240,
                "error_rate": 0.382,
                "p99_latency_ms": 4200,
                "cpu_utilization": 0.61,
            },
            "db": {
                "window_minutes": 15,
                "connections_used": 100,
                "connections_max": 100,
                "pool_wait_p99_ms": 3800,
                "slow_queries": 27,
            },
        },
        "logs": {
            "api": [
                {
                    "ts": "2026-11-20T03:12:04Z",
                    "level": "ERROR",
                    "message": "upstream db timeout after 3000ms (connection pool acquire)",
                },
                {
                    "ts": "2026-11-20T03:12:31Z",
                    "level": "WARN",
                    "message": "circuit breaker opened for db dependency, error rate 38%",
                },
            ],
            "db": [
                {
                    "ts": "2026-11-20T03:11:58Z",
                    "level": "FATAL",
                    "message": (
                        "remaining connection slots are reserved for non-replication "
                        "superuser connections"
                    ),
                },
                {
                    "ts": "2026-11-20T03:12:02Z",
                    "level": "ERROR",
                    "message": "too many connections: max_connections=100 reached",
                },
            ],
        },
        "traces": {
            "api": [
                {
                    "trace_id": "tr-8f21c4",
                    "service": "api",
                    "operation": "GET /orders",
                    "duration_ms": 4400,
                    "status": "error",
                    "spans": [
                        {"service": "api", "operation": "db.acquire", "duration_ms": 3800},
                        {"service": "db", "operation": "SELECT orders", "duration_ms": 120},
                    ],
                }
            ]
        },
    },
    # 入口流量突增 → CPU 饱和
    "traffic_surge": {
        "services": ["api", "db"],
        "metrics": {
            "api": {
                "window_minutes": 15,
                "request_rate_per_min": 9100,
                "error_rate": 0.064,
                "p99_latency_ms": 2600,
                "cpu_utilization": 0.94,
            },
            "db": {
                "window_minutes": 15,
                "connections_used": 42,
                "connections_max": 100,
                "pool_wait_p99_ms": 30,
                "slow_queries": 3,
            },
        },
        "logs": {
            "api": [
                {
                    "ts": "2026-11-20T14:05:11Z",
                    "level": "WARN",
                    "message": "request queue depth 1800, cpu throttled 42%",
                },
                {
                    "ts": "2026-11-20T14:05:40Z",
                    "level": "ERROR",
                    "message": "upstream timeout after 2000ms for GET /search",
                },
            ]
        },
        "traces": {
            "api": [
                {
                    "trace_id": "tr-31ab07",
                    "service": "api",
                    "operation": "GET /search",
                    "duration_ms": 2700,
                    "status": "error",
                    "spans": [
                        {"service": "api", "operation": "handler.search", "duration_ms": 2500},
                        {"service": "db", "operation": "SELECT items", "duration_ms": 80},
                    ],
                }
            ]
        },
    },
}


def scenario_data(name: str | None) -> dict[str, Any]:
    """未知场景回落到默认场景,保证回放永远有数据。"""
    return SCENARIOS.get(name or "", SCENARIOS[DEFAULT_SCENARIO])


def default_services(name: str | None) -> list[str]:
    return list(scenario_data(name)["services"])
