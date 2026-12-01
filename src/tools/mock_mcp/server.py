"""Mock MCP Server:只暴露监控 / 日志 / 链路三类只读工具。

- 所有工具都以固定回放数据作答,便于离线测评与可复现测试;
- 工具返回值是 JSON 字符串,平台侧再落 artifacts 并生成摘要;
- 不提供任何写操作(重启 / 扩缩容 / 删数据等),风险等级 W8 由注册表标注。
"""

import json
from typing import Any

from mcp.server.mcpserver import MCPServer

from src.tools.mock_mcp.fixtures import DEFAULT_SCENARIO, scenario_data

SERVER_NAME = "mairp-mock-infra"

mock_server = MCPServer(
    SERVER_NAME,
    instructions="只读基础设施回放数据:monitoring / logs / traces,用于事故侦查。",
)


def _dump(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


@mock_server.tool()
def query_metrics(service: str, window_minutes: int = 15, scenario: str = DEFAULT_SCENARIO) -> str:
    """只读:查询服务指标(错误率、P99 时延、CPU、连接池水位)。"""
    data = scenario_data(scenario)["metrics"].get(service)
    if data is None:
        return _dump(
            {
                "tool": "query_metrics",
                "service": service,
                "window_minutes": window_minutes,
                "error": "no_data",
            }
        )
    return _dump(
        {
            "tool": "query_metrics",
            "service": service,
            "window_minutes": window_minutes,
            "metrics": data,
        }
    )


@mock_server.tool()
def search_logs(
    service: str,
    query: str = "",
    limit: int = 20,
    scenario: str = DEFAULT_SCENARIO,
) -> str:
    """只读:按关键字检索服务日志,返回最近 limit 条。"""
    logs = scenario_data(scenario)["logs"].get(service, [])
    keyword = query.strip().lower()
    matched = [row for row in logs if not keyword or keyword in row["message"].lower()][:limit]
    return _dump(
        {
            "tool": "search_logs",
            "service": service,
            "query": query,
            "count": len(matched),
            "logs": matched,
        }
    )


@mock_server.tool()
def get_traces(service: str, window_minutes: int = 15, scenario: str = DEFAULT_SCENARIO) -> str:
    """只读:查询服务链路,返回请求耗时与内部 span 明细。"""
    traces = scenario_data(scenario)["traces"].get(service, [])
    return _dump(
        {
            "tool": "get_traces",
            "service": service,
            "window_minutes": window_minutes,
            "count": len(traces),
            "traces": traces,
        }
    )
